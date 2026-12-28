"""Admin endpoints for the conversation → RAG pipeline.

Flow:
  1. Admin lists all customer conversations (GET /admin/ai/conversations)
  2. Admin (or an automated job) triggers extraction for a specific conversation
     (POST /admin/ai/conversations/{id}/extract)
     → LLM analyses the conversation and creates KnowledgeChunk(s) with status="draft"
  3. Admin reviews draft chunks — edits content, reads confidence + reasoning
  4. Admin approves (PATCH .../approve) → status="active" → chunk enters the RAG
     Admin rejects (PATCH .../reject) → status="rejected" → chunk never surfaces

All routes require a valid ADMIN_TOKEN header (reusing the existing admin dependency).
"""

import json
import logging
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.admin import require_admin_token as require_admin
from app.database import get_db
from app.models.knowledge import AIConversation, KnowledgeChunk
from app.models.user import User
from app.services import ai_provider, ai_usage

router = APIRouter()
logger = logging.getLogger(__name__)


# ─── Schemas ──────────────────────────────────────────────────────────────────


class ConversationAdminItem(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    user_email: str | None
    title: str | None
    plant_id: uuid.UUID | None
    grow_id: uuid.UUID | None
    message_count: int
    created_at: datetime
    updated_at: datetime
    extracted: bool  # True if at least one draft/active chunk was extracted


class DraftChunkOut(BaseModel):
    id: uuid.UUID
    content: str
    source_type: str
    phase_relevance: list | None
    tags: list | None
    confidence_score: float | None
    extraction_reasoning: str | None
    status: str
    created_at: datetime

    model_config = {"from_attributes": True}


class ExtractResponse(BaseModel):
    conversation_id: uuid.UUID
    chunks_created: int
    chunks: list[DraftChunkOut]


class PatchChunkBody(BaseModel):
    content: str | None = None
    source_type: str | None = None
    phase_relevance: list | None = None
    tags: list | None = None


# ─── Extraction prompt ────────────────────────────────────────────────────────

_EXTRACT_SYSTEM = """Voce e um especialista em cannabis indoor/outdoor e seu papel e extrair conhecimento anonimizado de conversas entre cultivadores e um consultor de cultivo (Bob).

Seu objetivo e identificar INSIGHTS DE CULTIVO uteis e generalizaveis que possam beneficiar outros cultivadores.

Para cada insight identificado, retorne um objeto JSON com:
- "content": texto do conhecimento em portugues, anonimizado, sem mencionar o usuario, escrito como fato/tecnica/recomendacao generica (max 400 chars)
- "source_type": um de: concept | technique | problem | strain | insumo | user_experience
- "phase_relevance": lista de fases relevantes de: ["all"] ou subconjunto de ["germination","seedling","veg","flower","harvest"]
- "tags": lista de palavras-chave curtas relevantes (max 6)
- "confidence": numero 0.0 a 1.0 indicando qualidade/utilidade do insight
- "reasoning": breve justificativa em portugues de por que este trecho e valioso (max 150 chars)

Retorne APENAS um array JSON valido. Se nao houver insights uteis, retorne [].
Nao invente informacoes que nao estejam na conversa.
Foque em insights praticos, especificos e verificaveis.
Ignore perguntas triviais, saudacoes e respostas genericas sem valor educacional."""


def _build_extract_prompt(conversation: AIConversation) -> str:
    lines = ["Conversa a analisar:\n"]
    for msg in conversation.messages:
        role = "Cultivador" if msg.get("role") == "user" else "Bob (consultor)"
        content = msg.get("content", "")
        if isinstance(content, list):
            # multimodal — pega só o texto
            content = " ".join(
                block.get("text", "") for block in content if isinstance(block, dict)
            )
        lines.append(f"{role}: {content}")
    return "\n".join(lines)


# ─── Routes ───────────────────────────────────────────────────────────────────


@router.get("/ai/conversations", response_model=list[ConversationAdminItem])
async def admin_list_conversations(
    limit: int = 50,
    offset: int = 0,
    _: None = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Lista todas as conversas de clientes com o Bob, mais recentes primeiro."""
    result = await db.execute(
        select(AIConversation)
        .order_by(AIConversation.updated_at.desc())
        .limit(limit)
        .offset(offset)
    )
    conversations = result.scalars().all()

    # Collect IDs with extracted chunks in one query
    conv_ids = [c.id for c in conversations]
    extracted_ids: set[uuid.UUID] = set()
    if conv_ids:
        chunk_result = await db.execute(
            select(KnowledgeChunk.source_conversation_id).where(
                KnowledgeChunk.source_conversation_id.in_(conv_ids),
                KnowledgeChunk.status.in_(["draft", "active"]),
            )
        )
        extracted_ids = {row[0] for row in chunk_result.fetchall()}

    # Fetch user emails
    user_ids = list({c.user_id for c in conversations})
    user_map: dict[uuid.UUID, str] = {}
    if user_ids:
        users_result = await db.execute(select(User).where(User.id.in_(user_ids)))
        for u in users_result.scalars().all():
            user_map[u.id] = u.email

    return [
        ConversationAdminItem(
            id=c.id,
            user_id=c.user_id,
            user_email=user_map.get(c.user_id),
            title=c.title,
            plant_id=c.plant_id,
            grow_id=c.grow_id,
            message_count=len(c.messages),
            created_at=c.created_at,
            updated_at=c.updated_at,
            extracted=c.id in extracted_ids,
        )
        for c in conversations
    ]


@router.get("/ai/conversations/{conversation_id}/chunks", response_model=list[DraftChunkOut])
async def admin_get_conversation_chunks(
    conversation_id: uuid.UUID,
    _: None = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Retorna todos os chunks (draft/active/rejected) extraídos de uma conversa."""
    result = await db.execute(
        select(KnowledgeChunk)
        .where(KnowledgeChunk.source_conversation_id == conversation_id)
        .order_by(KnowledgeChunk.created_at.desc())
    )
    return result.scalars().all()


_SOURCE_TYPES = {"concept", "technique", "problem", "strain", "insumo", "user_experience"}


def _json_array(text: str, *, keys: tuple[str, ...] = ()) -> list | None:
    """Array JSON da resposta do LLM, tolerando cercas de markdown e texto em volta.

    Aceita tambem um objeto com a lista numa das `keys`. None = nao ha JSON utilizavel."""
    text = (text or "").strip()
    candidates = [text]
    if "```" in text:
        candidates += [part[4:] if part.startswith("json") else part for part in text.split("```")[1::2]]
    for opening, closing in (("[", "]"), ("{", "}")):
        start, end = text.find(opening), text.rfind(closing)
        if start != -1 and end > start:
            candidates.append(text[start:end + 1])
    for candidate in candidates:
        try:
            data = json.loads(candidate.strip())
        except ValueError:
            continue
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            for key in keys:
                if isinstance(data.get(key), list):
                    return data[key]
    return None


def _str_list(value) -> list[str] | None:
    if not isinstance(value, list):
        return None
    items = [v.strip() for v in value if isinstance(v, str) and v.strip()]
    return items or None


def _chunk_fields(item) -> dict | None:
    """Campos de um rascunho a partir de um item do LLM; None se o item nao serve."""
    if not isinstance(item, dict):
        return None
    content = item.get("content")
    if not isinstance(content, str) or not content.strip():
        return None
    source_type = item.get("source_type")
    try:
        confidence = min(max(float(item.get("confidence", 0.5)), 0.0), 1.0)
    except (TypeError, ValueError):
        confidence = 0.5
    reasoning = item.get("reasoning")
    return {
        "content": content.strip(),
        "source_type": source_type if source_type in _SOURCE_TYPES else "user_experience",
        "phase_relevance": _str_list(item.get("phase_relevance")),
        "tags": _str_list(item.get("tags")),
        "confidence_score": confidence,
        "extraction_reasoning": reasoning.strip() if isinstance(reasoning, str) and reasoning.strip() else None,
    }


@router.post("/ai/conversations/{conversation_id}/extract", response_model=ExtractResponse)
async def admin_extract_conversation(
    conversation_id: uuid.UUID,
    _: None = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Usa o LLM para extrair insights da conversa e criar KnowledgeChunks com status=draft."""
    conv_result = await db.execute(
        select(AIConversation).where(AIConversation.id == conversation_id)
    )
    conversation = conv_result.scalar_one_or_none()
    if not conversation:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversa nao encontrada")

    if not conversation.messages:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Conversa sem mensagens para extrair",
        )

    # Load LLM
    from app.services.rag import get_ai_context
    from langchain_core.messages import HumanMessage, SystemMessage

    config, llm, _ = await get_ai_context(db)

    user_prompt = _build_extract_prompt(conversation)
    lc_messages = [
        SystemMessage(content=_EXTRACT_SYSTEM),
        HumanMessage(content=user_prompt),
    ]

    try:
        response = await llm.ainvoke(lc_messages)
    except Exception:
        logger.exception("Extração com IA falhou ao chamar o modelo (conversa %s)", conversation_id)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail="A IA não respondeu agora. Tente de novo em instantes.")
    await ai_usage.record(response, feature="admin_extract", provider=config.provider, model=config.chat_model)
    extracted = _json_array(ai_provider.response_text(response), keys=("insights", "items", "chunks"))
    if extracted is None:
        logger.warning("Extração com IA: resposta fora do formato JSON (conversa %s)", conversation_id)
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail="A IA respondeu fora do formato esperado. Tente extrair de novo.")

    # Lista vazia e resultado valido ("nenhum insight"). Itens malformados sao ignorados.
    created_chunks: list[KnowledgeChunk] = []
    for item in extracted:
        fields = _chunk_fields(item)
        if fields is None:
            continue
        chunk = KnowledgeChunk(
            source_file=f"conversation:{conversation_id}",
            status="draft",
            source_conversation_id=conversation_id,
            **fields,
            # embedding will be generated on approve
        )
        db.add(chunk)
        created_chunks.append(chunk)

    await db.commit()
    for chunk in created_chunks:
        await db.refresh(chunk)

    return ExtractResponse(
        conversation_id=conversation_id,
        chunks_created=len(created_chunks),
        chunks=[DraftChunkOut.model_validate(c) for c in created_chunks],
    )


@router.patch("/ai/knowledge-chunks/{chunk_id}", response_model=DraftChunkOut)
async def admin_update_chunk(
    chunk_id: uuid.UUID,
    body: PatchChunkBody,
    _: None = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Edita o conteudo/metadata de um chunk draft antes de aprovar."""
    result = await db.execute(select(KnowledgeChunk).where(KnowledgeChunk.id == chunk_id))
    chunk = result.scalar_one_or_none()
    if not chunk:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chunk nao encontrado")

    if body.content is not None:
        chunk.content = body.content
    if body.source_type is not None:
        chunk.source_type = body.source_type
    if body.phase_relevance is not None:
        chunk.phase_relevance = body.phase_relevance
    if body.tags is not None:
        chunk.tags = body.tags

    await db.commit()
    await db.refresh(chunk)
    return chunk


@router.post("/ai/knowledge-chunks/{chunk_id}/approve", response_model=DraftChunkOut)
async def admin_approve_chunk(
    chunk_id: uuid.UUID,
    _: None = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Aprova um chunk draft: gera o embedding e define status=active para entrar no RAG."""
    result = await db.execute(select(KnowledgeChunk).where(KnowledgeChunk.id == chunk_id))
    chunk = result.scalar_one_or_none()
    if not chunk:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chunk nao encontrado")

    if chunk.status == "active":
        return chunk  # idempotente

    # Generate embedding
    from app.services import ai_provider
    from app.services.rag import get_ai_context

    config, _, embeddings = await get_ai_context(db)
    vector = await ai_provider.embed_query(
        embeddings,
        chunk.content,
        provider=config.embedding_provider,
        model=config.embedding_model,
        dimensions=config.embedding_dimensions,
    )
    from app.services import ai_usage

    await ai_usage.record_embedding(
        [chunk.content], feature="admin_embedding", provider=config.embedding_provider, model=config.embedding_model,
    )
    chunk.embedding = vector
    chunk.status = "active"

    await db.commit()
    await db.refresh(chunk)
    return chunk


@router.post("/ai/knowledge-chunks/{chunk_id}/reject", response_model=DraftChunkOut)
async def admin_reject_chunk(
    chunk_id: uuid.UUID,
    _: None = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Rejeita um chunk draft — nao entra no RAG."""
    result = await db.execute(select(KnowledgeChunk).where(KnowledgeChunk.id == chunk_id))
    chunk = result.scalar_one_or_none()
    if not chunk:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chunk nao encontrado")

    chunk.status = "rejected"
    await db.commit()
    await db.refresh(chunk)
    return chunk


# ─── Injection message improvement ────────────────────────────────────────────


class ImproveInjectionMessageRequest(BaseModel):
    current_message: str = ""


class ImproveInjectionMessageResponse(BaseModel):
    suggestions: list[str]


_IMPROVE_SYSTEM = """Você é um especialista em UX de chatbots com um senso de humor afiado.

Sua tarefa é gerar variações criativas e divertidas de uma mensagem de erro que é exibida quando alguém tenta manipular um assistente de cultivo de cannabis chamado Bob.

Regras:
- As mensagens devem ser engraçadas, criativas e levemente irônicas
- Devem manter o tom de que Bob é um consultor de cultivo — não um robô hackeável
- Podem fazer referências à cultura de cultivo (plantas, colheita, nutrição, etc.)
- Devem ser curtas (máx. 120 caracteres)
- Devem estar em português brasileiro
- NÃO devem ser ofensivas ou grosseiras
- Devem deixar claro que a tentativa foi detectada e não vai funcionar

Retorne APENAS um array JSON com exatamente 5 strings. Exemplo:
["mensagem 1", "mensagem 2", "mensagem 3", "mensagem 4", "mensagem 5"]"""


@router.post("/ai/injection-message/improve", response_model=ImproveInjectionMessageResponse)
async def improve_injection_message(
    body: ImproveInjectionMessageRequest,
    _: None = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Usa o LLM para gerar variações criativas/divertidas da mensagem de bloqueio por injection."""
    from app.services.rag import get_ai_context
    from langchain_core.messages import HumanMessage, SystemMessage

    config, llm, _ = await get_ai_context(db)

    user_prompt = (
        f"Mensagem atual: \"{body.current_message or 'Mensagem não permitida. O Bob é um consultor de cultivo e não pode processar esse tipo de instrução.'}\"\n\n"
        "Gere 5 variações criativas e engraçadas para essa mensagem."
    )

    lc_messages = [
        SystemMessage(content=_IMPROVE_SYSTEM),
        HumanMessage(content=user_prompt),
    ]

    try:
        response = await llm.ainvoke(lc_messages)
    except Exception:
        logger.exception("Melhorar mensagem de bloqueio: falha ao chamar o modelo")
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail="A IA não respondeu agora. Tente de novo em instantes.")
    await ai_usage.record(response, feature="admin_improve", provider=config.provider, model=config.chat_model)
    parsed = _json_array(ai_provider.response_text(response), keys=("suggestions", "mensagens"))
    if parsed is None:
        logger.warning("Melhorar mensagem de bloqueio: resposta fora do formato JSON")
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY,
                            detail="A IA respondeu fora do formato esperado. Tente de novo.")
    suggestions = [s.strip() for s in parsed if isinstance(s, str) and s.strip()][:5]

    return ImproveInjectionMessageResponse(suggestions=suggestions)
