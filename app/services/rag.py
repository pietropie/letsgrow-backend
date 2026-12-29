import logging
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.ai_config import AIConfig
from app.models.bob import BobMemory
from app.models.grow import Grow
from app.models.knowledge import AIConversation, KnowledgeChunk
from app.models.plant import Plant
from app.models.sensor import SensorDevice, SensorReading
from app.rag import content_policy
from app.rag.prompts import build_customer_context, build_grow_context, build_plant_context, build_system_prompt
from app.rag.retriever import retrieve_chunks
from app.services import ai_provider, ai_usage, chat_sources
from app.services.strain_catalog import catalog_for_prompt, wants_strain_catalog

logger = logging.getLogger(__name__)

# ─── Cache de configuração + clients de IA ───────────────────────────────────
#
# A config (provider/modelo/dimensões) agora vive na tabela ai_config e é
# editável em runtime pelo painel admin (letsgrow-admin, página IA) — sem redeploy.
#
# Para não bater no banco a cada mensagem de chat / chunk indexado, mantemos
# um cache em memória do processo com TTL curto. Quando o TTL expira, relemos
# a config; se ela mudou desde a última leitura, reconstruímos os clients
# (LangChain) — caso contrário reaproveitamos os já instanciados.
_CACHE_TTL_SECONDS = 60

_cache: dict = {
    "config": None,
    "llm": None,
    "embeddings": None,
    "fetched_at": 0.0,
}


def _fallback_config() -> AIConfig:
    """Usado apenas se a tabela ai_config estiver vazia (não deveria acontecer
    após a migration de seed — é uma rede de segurança)."""
    return AIConfig(
        provider="gemini",
        chat_model=settings.GEMINI_MODEL,
        temperature=0.3,
        embedding_provider="gemini",
        embedding_model=settings.EMBEDDING_MODEL,
        embedding_dimensions=settings.EMBEDDING_DIMENSIONS,
    )


def _signature(config: AIConfig) -> tuple:
    return (
        config.provider,
        config.chat_model,
        config.temperature,
        config.embedding_provider,
        config.embedding_model,
        config.embedding_dimensions,
    )


async def _load_config(db: AsyncSession) -> AIConfig:
    result = await db.execute(select(AIConfig).order_by(AIConfig.created_at.asc()).limit(1))
    config = result.scalar_one_or_none()
    return config if config is not None else _fallback_config()


async def _refresh_cache(db: AsyncSession) -> AIConfig:
    config = await _load_config(db)
    rebuild = _cache["config"] is None or _signature(_cache["config"]) != _signature(config)

    if rebuild:
        logger.info(
            "Config de IA (re)carregada — chat: %s/%s | embeddings: %s/%s (%dd)",
            config.provider, config.chat_model,
            config.embedding_provider, config.embedding_model, config.embedding_dimensions,
        )
        _cache["llm"] = ai_provider.build_llm(config.provider, config.chat_model, config.temperature)
        _cache["embeddings"] = ai_provider.build_embeddings(config.embedding_provider, config.embedding_model)

    # Armazena uma cópia transient (desvinculada de qualquer Session) para
    # evitar o erro "Instance is not bound to a Session" quando o cache é
    # acessado em requisições futuras (onde a sessão original já fechou).
    _cache["config"] = AIConfig(
        provider=config.provider,
        chat_model=config.chat_model,
        temperature=config.temperature,
        embedding_provider=config.embedding_provider,
        embedding_model=config.embedding_model,
        embedding_dimensions=config.embedding_dimensions,
    )
    _cache["fetched_at"] = time.monotonic()
    return _cache["config"]


async def get_ai_context(db: AsyncSession) -> tuple[AIConfig, object, object]:
    """
    Retorna (config, llm, embeddings) já prontos para uso, lendo da ai_config
    no banco e respeitando o cache de ~60s. É o ponto único de entrada usado
    por chat() (abaixo), retriever.py e scripts/index_brain.py — assim, trocar
    o provedor/modelo no painel admin reflete em todo o app sem redeploy.
    """
    now = time.monotonic()
    if _cache["config"] is None or (now - _cache["fetched_at"]) > _CACHE_TTL_SECONDS:
        await _refresh_cache(db)
    return _cache["config"], _cache["llm"], _cache["embeddings"]


def invalidate_cache() -> None:
    """Chamado pelo endpoint PUT /admin/ai-config logo após salvar uma nova
    config, para que a mudança valha já na próxima requisição (em vez de
    esperar até 60s pelo TTL natural)."""
    _cache["config"] = None
    _cache["fetched_at"] = 0.0


@dataclass
class PreparedChat:
    """Prompt pronto para o LLM e as fontes que entraram nele."""
    lc_messages: list
    text_only_messages: list          # mesmo prompt sem as imagens (fallback sem visao)
    sources: list[dict]
    record_count: int
    has_images: bool
    user_id: object = None             # dono da conversa (registro do consumo de IA)
    meter: object = None               # ai_usage.UsageMeter da cobranca (None = tarefa sem cobranca)
    # Estado do streaming, para registrar o consumo se o cliente cancelar no meio
    stream_config: object = None
    stream_feature: str = "chat"
    stream_total: object = None         # soma dos pedacos recebidos (pode trazer usage_metadata)
    stream_messages: list = field(default_factory=list)
    stream_parts: list = field(default_factory=list)
    stream_recorded: bool = True        # True = nada pendente de registro


# Pergunta sobre o cultivo como um todo: aí as cobranças de todas as plantas fazem sentido
_GENERAL_CARE = re.compile(
    r"o que (eu )?(preciso|devo|tenho que|falta) fazer|pend[êe]nci|atrasad|cobran[çc]|tarefas?\b"
    r"|como est[ãa]o (as |minhas )?plantas|resumo do (dia|cultivo)|tudo certo|o que fazer hoje",
    re.IGNORECASE,
)


async def follow_up_plants(db: AsyncSession, user_id, plant: Plant | None, user_message: str) -> set | None:
    """Plantas cujas cobranças entram no contexto: a planta em foco e as citadas pelo nome.

    None (todas) só quando a pergunta é sobre o que fazer no cultivo. Em outro assunto,
    o Bobby não cobra rega de uma planta que não está na conversa.
    """
    if _GENERAL_CARE.search(user_message or ""):
        return None
    ids = {plant.id} if plant is not None else set()
    lowered = (user_message or "").lower()
    rows = (
        await db.execute(
            select(Plant.id, Plant.display_name, Plant.strain_name)
            .where(Plant.user_id == user_id, Plant.is_active == True)  # noqa: E712
        )
    ).all()
    for plant_id, display_name, strain_name in rows:
        if any(name and re.search(rf"\b{re.escape(name.lower())}\b", lowered) for name in (display_name, strain_name)):
            ids.add(plant_id)
    return ids


def _attachment_block(data_uri: str) -> dict:
    """Foto vai como image_url; PDF vai como bloco `media` (documento), que o Gemini lê inteiro."""
    if data_uri.startswith("data:application/pdf"):
        return {"type": "media", "mime_type": "application/pdf", "data": data_uri.split(",", 1)[1]}
    return {"type": "image_url", "image_url": {"url": data_uri}}


async def prepare_chat(
    db: AsyncSession,
    user_id,
    history: list[dict],
    user_message: str,
    grow: Grow | None = None,
    plant: Plant | None = None,
    images: list[str] | None = None,
    image_keys: list[str | None] | None = None,
) -> PreparedChat:
    """Monta o prompt (contexto da conta, foco, base, preferencias) e registra as fontes injetadas.

    `history` sao as mensagens anteriores da conversa; `image_keys` (mesmo tamanho de `images`)
    identifica fotos vindas de upload, para a fonte apontar para o arquivo.
    """
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

    collector = chat_sources.SourceCollector()
    with chat_sources.collecting(collector):
        # Contexto completo do cliente (todos grows + plantas + eventos recentes)
        # injetado em TODA conversa, independentemente de grow/planta selecionados.
        with chat_sources.scope("account"):
            follow_up = await follow_up_plants(db, user_id, plant, user_message)
            customer_ctx = await build_customer_context(db, user_id, follow_up_plant_ids=follow_up)

        # Contexto focado: planta específica (com grow vinculado) ou grow selecionado
        plant_ctx = ""
        grow_ctx = ""
        with chat_sources.scope("focus"):
            if plant:
                plant_grow: Grow | None = None
                if plant.grow_id:
                    plant_grow = await db.get(Grow, plant.grow_id)
                plant_ctx = await build_plant_context(db, plant, plant_grow)
            elif grow:
                grow_ctx = await build_grow_context(db, grow)

        # Retrieve relevant knowledge chunks
        chunks = await retrieve_chunks(db, user_message, grow, top_k=4, user_id=user_id)
        # Política da Play também na busca: chunks antigos (ainda não reindexados) e os
        # aprovados de conversas passam pelo mesmo filtro da indexação.
        texts = [
            (chunk, content_policy.sanitize_markdown(chunk.content or ""))
            for chunk in chunks if not content_policy.is_blocked_path(chunk.source_file or "")
        ]
        texts = [(chunk, text) for chunk, text in texts if text]
        logger.info(
            "RAG: %d trechos: %s", len(texts), ", ".join(c.source_file for c, _ in texts) or "nenhum",
        )
        for chunk, _ in texts:
            chat_sources.note_knowledge(chunk)
        rag_context = "\n\n---\n\n".join(text for _, text in texts)

        # Receita, laudo ou perfil de THC/CBD: o Bobby só pode sugerir genéticas desta lista
        catalog = ""
        recent_questions = [m.get("content") or "" for m in (history or [])[-6:] if m.get("role") == "user"]
        if any(wants_strain_catalog(text) for text in [user_message, *recent_questions]):
            catalog = await catalog_for_prompt(db)
            if catalog:
                chat_sources.note_strain_catalog()

        # Fotos e PDF (receita, laudo): o Gemini lê os dois pelo mesmo formato de data URI
        images = [img for img in (images or []) if img.startswith(chat_sources.ATTACHMENT_PREFIXES)][:4]
        keys = list(image_keys or [None] * len(images))[: len(images)]
        for index, key in enumerate(keys):
            chat_sources.note_photo(key, index, is_pdf=images[index].startswith("data:application/pdf"))

    memories = (
        await db.execute(
            select(BobMemory.content)
            .where(BobMemory.user_id == user_id)
            .order_by(BobMemory.created_at.asc())
        )
    ).scalars().all()

    system_prompt = build_system_prompt(
        grow_ctx, rag_context, plant_ctx, customer_ctx, user_preferences=list(memories),
        strain_catalog=catalog,
    )

    # Build message history (last 6 messages to save tokens)
    base: list = [SystemMessage(content=system_prompt)]
    for msg in (history or [])[-6:]:
        if msg["role"] == "assistant":
            base.append(AIMessage(content=msg["content"]))
        else:
            base.append(HumanMessage(content=msg["content"]))

    text_only = [*base, HumanMessage(content=user_message)]
    if images:
        content_blocks: list[dict] = [{"type": "text", "text": user_message}]
        for data_uri in images:
            content_blocks.append(_attachment_block(data_uri))
        lc_messages = [*base, HumanMessage(content=content_blocks)]
    else:
        lc_messages = text_only
    return PreparedChat(
        lc_messages=lc_messages, text_only_messages=text_only, sources=collector.items,
        record_count=collector.record_count, has_images=bool(images), user_id=user_id,
    )


# Vai para o chat: não cita modelo, provedor de IA nem como a resposta é montada.
VISION_FALLBACK_NOTE = (
    "\n\n_(Não consegui analisar a imagem desta vez. Respondi só pelo texto; "
    "tente enviar a foto de novo.)_"
)


async def _record_usage(config, message, feature: str, user_id, meter=None) -> None:
    await ai_usage.record(
        message, feature=feature, provider=getattr(config, "provider", ""),
        model=getattr(config, "chat_model", ""), user_id=user_id, meter=meter,
    )


async def run_chat(db: AsyncSession, prepared: PreparedChat) -> str:
    config, llm, _ = await get_ai_context(db)
    if not prepared.has_images:
        response = await llm.ainvoke(prepared.lc_messages)
        await _record_usage(config, response, "chat", prepared.user_id, prepared.meter)
        return _reply_text(response)
    try:
        response = await llm.ainvoke(prepared.lc_messages)
        await _record_usage(config, response, "chat", prepared.user_id, prepared.meter)
        return _reply_text(response)
    except Exception as vision_err:
        logger.warning(
            "Falha ao processar imagens com o LLM configurado (%s). "
            "Retentando sem imagens.", vision_err
        )
        # Fallback: remove o bloco multimodal e tenta só com texto
        try:
            response = await llm.ainvoke(prepared.text_only_messages)
            await _record_usage(config, response, "chat_text_retry", prepared.user_id, prepared.meter)
            return _reply_text(response) + VISION_FALLBACK_NOTE
        except Exception as text_err:
            logger.error("Falha total no chat, inclusive sem imagens: %s", text_err)
            raise


def _reply_text(response) -> str:
    """Texto da resposta do chat. Vazio conta como falha: a reserva volta e nada e gravado."""
    text = ai_provider.response_text(response)
    if not text.strip():
        raise RuntimeError("O modelo respondeu sem texto")
    return text


async def stream_chat(db: AsyncSession, prepared: PreparedChat):
    """Gera os pedacos de texto da resposta (LLM em streaming), com o mesmo fallback de visao.

    Se o cliente cancelar no meio, o gerador para sem registrar: quem consome chama
    record_cancelled_stream, que grava o que ja foi gerado (ver PreparedChat.stream_*)."""
    config, llm, _ = await get_ai_context(db)
    prepared.stream_config = config
    sent = False
    _start_stream(prepared, "chat", prepared.lc_messages)
    try:
        async for chunk in llm.astream(prepared.lc_messages):
            prepared.stream_total = ai_usage.merge_chunks(prepared.stream_total, chunk)
            piece = _piece_text(chunk)
            if piece:
                sent = True
                prepared.stream_parts.append(piece)
                yield piece
    except Exception as err:
        if not prepared.has_images or sent:
            await _record_stream(prepared)
            raise
        logger.warning("Streaming com imagens falhou (%s). Retentando sem imagens.", err)
        prepared.stream_recorded = True  # tentativa com imagens sem resposta: nada a registrar (como antes)
        _start_stream(prepared, "chat_text_retry", prepared.text_only_messages)
        try:
            async for chunk in llm.astream(prepared.text_only_messages):
                prepared.stream_total = ai_usage.merge_chunks(prepared.stream_total, chunk)
                piece = _piece_text(chunk)
                if piece:
                    prepared.stream_parts.append(piece)
                    yield piece
        except Exception:
            await _record_stream(prepared)
            raise
        await _record_stream(prepared)
        yield VISION_FALLBACK_NOTE
        return
    await _record_stream(prepared)


def _piece_text(chunk) -> str:
    return ai_provider.response_text(chunk)


def _start_stream(prepared: PreparedChat, feature: str, messages: list) -> None:
    prepared.stream_feature = feature
    prepared.stream_messages = messages
    prepared.stream_total = None
    prepared.stream_parts = []
    prepared.stream_recorded = False


async def _record_stream(prepared: PreparedChat, *, estimate: bool = False) -> None:
    """Registra a chamada em streaming uma vez so. estimate=True (cancelamento): sem a contagem
    do fornecedor, os tokens sao estimados pelo prompt e pelo texto ja gerado."""
    if prepared.stream_recorded:
        return
    prepared.stream_recorded = True
    config = prepared.stream_config
    fallback = (
        ai_usage.estimated_usage(prepared.stream_messages, "".join(prepared.stream_parts)) if estimate else None
    )
    await ai_usage.record(
        prepared.stream_total, feature=prepared.stream_feature, provider=getattr(config, "provider", ""),
        model=getattr(config, "chat_model", ""), user_id=prepared.user_id, meter=prepared.meter,
        fallback_usage=fallback,
    )


async def record_cancelled_stream(prepared: PreparedChat | None) -> None:
    """Resposta cancelada pelo cliente: grava os tokens ja consumidos (estimados se preciso)."""
    if prepared is not None:
        await _record_stream(prepared, estimate=True)


async def chat(
    db: AsyncSession,
    conversation: AIConversation,
    user_message: str,
    grow: Grow | None = None,
    plant: Plant | None = None,
    images: list[str] | None = None,
) -> str:
    """Compatibilidade: resposta inteira, sem fontes (use prepare_chat + run_chat para ter as fontes)."""
    prepared = await prepare_chat(db, conversation.user_id, conversation.messages or [], user_message, grow, plant, images)
    return await run_chat(db, prepared)


# ─── Dicas contextuais do Bob ────────────────────────────────────────────────
#
# Uma unica fonte de regras: compute_bob_steps. A mensagem do BobStep ja vem
# pronta (voz do Jardineiro). Sem segundo motor de threshold.

_TIP_CACHE_TTL = 4 * 3600  # 4 horas
_tip_cache: dict = {}   # plant_id_str -> {"scenario": str, "response": dict, "at": float}

_TIER_PRIORITY = {"critical": 0, "anomaly": 1, "attention": 2, "info": 3}

_ACTION_TO_TIP: dict[str, tuple[str, str, str]] = {
    # action -> (scenario legado, priority, icon)
    "watering":    ("water_due",    "warning", "💧"),
    "temperature": ("env_critical", "urgent",  "🌡️"),
    "humidity":    ("env_critical", "urgent",  "💨"),
    "flush":       ("pre_harvest",  "urgent",  "🌾"),
    "harvest":     ("pre_harvest",  "urgent",  "🌾"),
    "tricomas":    ("pre_harvest",  "warning", "🔍"),
    "flip":        ("flip_soon",    "warning", "⚡"),
    "topping":     ("topping",      "warning", "✂️"),
    "lst":         ("training",     "warning", "🌿"),
    "desfolha":    ("defoliation",  "warning", "🍃"),
    "mkp":         ("fert_due",     "info",    "🌿"),
}

_TIER_TO_PRIORITY = {
    "critical": "urgent",
    "anomaly":  "warning",
    "attention": "warning",
    "info":     "info",
}


def _step_to_tip(step) -> dict:
    scenario, _fallback_prio, icon = _ACTION_TO_TIP.get(
        step.action, (step.action, "info", "🌱")
    )
    return {
        "scenario": scenario,
        "tip": step.message,
        "priority": _TIER_TO_PRIORITY.get(step.tier, "info"),
        "icon": icon,
    }


async def generate_plant_tip(db, *, plant: Plant, events: list) -> dict | None:
    """Dica da planta a partir do motor unificado. Cache 4h por (planta, action)."""
    import time as _time
    from datetime import date as _date

    from app.services.bob_env import load_latest_env
    from app.services.bob_rules import compute_bob_steps
    from app.services.phase_proposals import flower_proposed

    latest_temp, latest_humidity = await load_latest_env(db, plant.id)
    steps = await compute_bob_steps(
        plant,
        list(events),
        _date.today(),
        latest_temp=latest_temp,
        latest_humidity=latest_humidity,
        flower_proposed=await flower_proposed(db, plant),
    )
    if not steps:
        return None

    top = min(steps, key=lambda s: _TIER_PRIORITY.get(s.tier, 9))
    cache_key = f"{top.action}:{top.tier}"

    plant_key = str(plant.id)
    cached = _tip_cache.get(plant_key)
    if (
        cached
        and (_time.monotonic() - cached["at"]) < _TIP_CACHE_TTL
        and cached["scenario"] == cache_key
    ):
        return cached["response"]

    result = _step_to_tip(top)
    _tip_cache[plant_key] = {
        "scenario": cache_key,
        "response": result,
        "at": _time.monotonic(),
    }
    return result


def invalidate_plant_tip_cache(plant_id) -> None:
    """Chame após criar evento para forçar regerar a dica na próxima requisição."""
    _tip_cache.pop(str(plant_id), None)


# ─── Análise de fotos de eventos do diário (multimodal) ──────────────────────
#
# Usa o mesmo `llm` resolvido via get_ai_context (cache de ~60s, configurável
# pelo painel admin) — mas aqui montamos uma mensagem multimodal (texto + N
# imagens em base64) seguindo o formato padrão de "content blocks" do
# LangChain (`image_url` com data URI), suportado nativamente por
# ChatGoogleGenerativeAI/ChatOpenAI/ChatAnthropic. Provedores sem suporte a
# visão (DeepSeek/Z.ai) vão simplesmente falhar na chamada — é o admin quem
# escolhe o provider/modelo no letsgrow-admin (página IA), então recomendamos Gemini.

def _build_photo_analysis_prompt(plant: Plant, event, grow: Grow | None = None) -> str:
    """Constrói o prompt de análise multimodal com contexto completo da planta e grow."""
    from datetime import date as _date

    today = _date.today()

    # ── Contexto da planta ───────────────────────────────────────────────────
    genetics_str = f" ({plant.genetics})" if plant.genetics else ""
    ctx_lines = [f"Planta: {plant.strain_name}{genetics_str} | Tipo: {plant.strain_type}"]

    phase_detail = plant.current_phase
    if plant.flip_date and plant.current_phase == "flower":
        flip_days = (today - plant.flip_date).days
        phase_detail = f"floração — {flip_days} dias de flora"
        if plant.expected_harvest_days:
            remaining = plant.expected_harvest_days - flip_days
            if remaining > 0:
                phase_detail += f" (previsão: ~{remaining} dias restantes)"
    elif plant.germination_date:
        germ_days = (today - plant.germination_date).days
        phase_detail = f"{plant.current_phase} — dia {germ_days}"

    ctx_lines.append(f"Fase: {phase_detail}")
    ctx_lines.append(f"Evento registrado: {event.event_type}")

    if plant.substrate:
        ctx_lines.append(f"Substrato: {plant.substrate}")
    if plant.pot_volume_liters:
        ctx_lines.append(f"Volume do vaso: {plant.pot_volume_liters}L")

    # ── Dados do evento analisado ────────────────────────────────────────────
    event_data = []
    if event.ppm:
        event_data.append(f"PPM: {event.ppm}")
    if event.ph_in:
        event_data.append(f"pH entrada: {event.ph_in}")
    if event.ph_out:
        event_data.append(f"pH saída: {event.ph_out}")
    if event.temperature_c:
        event_data.append(f"Temperatura: {event.temperature_c}°C")
    if event.humidity_rh:
        event_data.append(f"Umidade: {event.humidity_rh}%")
    if event_data:
        ctx_lines.append(f"Medições deste evento: {' | '.join(event_data)}")
    if event.notes:
        ctx_lines.append(f"Observações do cultivador: {event.notes}")

    # ── Ambiente do grow ─────────────────────────────────────────────────────
    if grow:
        env_parts = []
        if grow.lighting_watts:
            light_str = f"{grow.lighting_watts}W"
            if grow.light_type:
                light_str += f" {grow.light_type}"
            env_parts.append(light_str)
        if grow.photoperiod_hours:
            env_parts.append(f"fotoperíodo {grow.photoperiod_hours}")
        if grow.tent_width_cm:
            env_parts.append(f"tent {grow.tent_width_cm}×{grow.tent_depth_cm} cm")
        if grow.substrate_type:
            env_parts.append(f"substrato {grow.substrate_type}")
        if env_parts:
            ctx_lines.append(f"Ambiente: {' | '.join(env_parts)}")

    plant_context = "\n".join(ctx_lines)

    return (
        "Você é o Bobby, consultor especialista em cultivo de cannabis com linguagem acessível e direta.\n\n"
        f"## Contexto do Cultivo\n{plant_context}\n\n"
        "## Tarefa\n"
        "Analise as fotos enviadas acima e responda SOMENTE com um objeto JSON válido — sem texto antes ou depois do JSON:\n"
        '{\n'
        '  "status": "saudavel" ou "atencao" ou "critico",\n'
        '  "resumo": "1 a 2 frases descrevendo o estado geral da planta",\n'
        '  "problemas": ["problema visível 1", "problema visível 2"],\n'
        '  "recomendacoes": ["recomendacao pratica 1", "recomendacao pratica 2"],\n'
        '  "observacao_foto": null ou "nota caso a qualidade/angulo das fotos limite a analise"\n'
        '}\n\n'
        "Regras:\n"
        "- Liste SOMENTE o que e claramente visivel nas imagens (sem especulacao).\n"
        "- Use o contexto do cultivo acima para dar recomendacoes mais precisas.\n"
        "- Se a planta parecer saudavel, 'problemas' deve ser lista vazia [].\n"
        "- Use linguagem simples que um cultivador iniciante entenda.\n"
        "- Se a qualidade das fotos nao permitir analise confiavel, indique em 'observacao_foto'."
    )


def _read_photo_object(object_key: str) -> tuple[bytes, str]:
    """Le os bytes de uma foto direto do MinIO (client interno - roda em thread,
    pois o SDK do MinIO e sincrono)."""
    from app.services.storage import BUCKET_EVENTS, get_minio_client

    response = get_minio_client().get_object(BUCKET_EVENTS, object_key)
    try:
        data = response.read()
        content_type = response.headers.get("Content-Type") or "image/jpeg"
        return data, content_type
    finally:
        response.close()
        response.release_conn()


async def analyze_event_photos(db: AsyncSession, *, plant: Plant, event, meter=None) -> dict:
    """Envia as fotos de um evento do diario para o LLM multimodal configurado
    e retorna dict estruturado com status, resumo, problemas e recomendacoes."""
    import asyncio
    import base64

    from langchain_core.messages import HumanMessage

    # Carrega o grow vinculado a planta para enriquecer o prompt
    grow: Grow | None = None
    if plant.grow_id:
        grow = await db.get(Grow, plant.grow_id)

    content_blocks: list[dict] = [
        {"type": "text", "text": _build_photo_analysis_prompt(plant, event, grow)}
    ]

    for object_key in (event.photo_keys or [])[:6]:
        try:
            data, content_type = await asyncio.to_thread(_read_photo_object, object_key)
        except Exception as exc:
            logger.warning("Falha ao baixar foto %s para analise de IA: %s", object_key, exc)
            continue
        b64 = base64.b64encode(data).decode("ascii")
        content_blocks.append({
            "type": "image_url",
            "image_url": {"url": f"data:{content_type};base64,{b64}"},
        })

    if len(content_blocks) == 1:
        raise RuntimeError("Nao foi possivel carregar nenhuma das fotos deste evento para analise.")

    config, llm, _ = await get_ai_context(db)
    response = await llm.ainvoke([HumanMessage(content=content_blocks)])
    await _record_usage(config, response, "photo_analysis", plant.user_id, meter)
    text = ai_provider.response_text(response)
    if not text.strip():
        raise RuntimeError("O modelo respondeu sem texto")

    # Tenta extrair JSON da resposta (o LLM as vezes envolve em ```json ... ```)
    import json as _json
    try:
        start = text.find('{')
        end = text.rfind('}') + 1
        if start == -1 or end == 0:
            raise ValueError("Nenhum objeto JSON encontrado na resposta do LLM")
        data = _json.loads(text[start:end])
        # Garante que os campos obrigatorios existem com tipos corretos
        return {
            "status": str(data.get("status", "atencao")),
            "resumo": str(data.get("resumo", text[:200])),
            "problemas": [str(p) for p in data.get("problemas", [])],
            "recomendacoes": [str(r) for r in data.get("recomendacoes", [])],
            "observacao_foto": data.get("observacao_foto") or None,
        }
    except Exception as parse_err:
        logger.warning("Falha ao parsear JSON do Bob (%s) -- usando resposta raw como resumo", parse_err)
        return {
            "status": "atencao",
            "resumo": text[:300],
            "problemas": [],
            "recomendacoes": [],
            "observacao_foto": "Resposta nao estruturada -- exibindo texto original.",
        }
