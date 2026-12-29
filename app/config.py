from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # App
    APP_NAME: str = "LetsGrow API"
    APP_VERSION: str = "0.1.0"
    DEBUG: bool = False

    # Database
    DATABASE_URL: str = "postgresql+asyncpg://letsgrow:letsgrow_dev@localhost:5432/letsgrow"

    # Redis
    REDIS_URL: str = "redis://localhost:6379/0"

    # Proteção da API (app/services/rate_limit.py). Limites "quantidade/segundos", folgados
    # para o uso real do app; estourar responde 429 com Retry-After.
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_AUTH_IP: str = "30/600"            # login, cadastro, código por e-mail, senha
    RATE_LIMIT_CHAT_USER: str = "40/60"           # mensagens ao Bobby (chat, stream, gerar de novo)
    RATE_LIMIT_CHAT_IP: str = "120/60"
    RATE_LIMIT_ATTACHMENTS_USER: str = "60/60"    # uploads e "Guardar no calendário"
    RATE_LIMIT_SHOP_CLICK_USER: str = "60/60"     # "Ver na loja"
    RATE_LIMIT_SHOP_CLICK_IP: str = "300/60"
    RATE_LIMIT_PUBLIC_IP: str = "120/60"          # rotas sem login
    RATE_LIMIT_DEFAULT_USER: str = "600/60"       # teto geral por usuário logado
    RATE_LIMIT_DEFAULT_IP: str = "1200/60"
    # Proxies cujo X-Forwarded-For vale (o Traefik do Coolify fica na rede privada do Docker)
    TRUSTED_PROXIES: str = "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,127.0.0.1/32,::1/128"
    # Segredo compartilhado com o BFF do web: com ele, X-LetsGrow-Client-IP vira o IP do cliente
    # (o Traefik descarta o X-Forwarded-For de fora). Vazio = recurso desligado.
    BFF_SHARED_SECRET: str = ""
    # Documentação da API (/api-docs). Desligada em produção: é o mapa de todas as rotas
    API_DOCS_ENABLED: bool = False

    # JWT
    SECRET_KEY: str = "change-me-in-production"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7

    # Google OAuth
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_ANDROID_CLIENT_ID: str = ""
    GOOGLE_IOS_CLIENT_ID: str = ""

    # Google AI (Gemini)
    GOOGLE_API_KEY: str = ""
    # gemini-2.0-flash / gemini-2.0-flash-exp foram desativados pelo Google em
    # 01/06/2026 — usar um modelo estável atual com suporte a visão.
    # gemini-2.5-flash foi desligado em 01/12/2026 e o Google o roteia para este modelo
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"
    # "models/text-embedding-004" foi descontinuado pela API do Gemini (404 NOT_FOUND
    # em embedContent na v1beta) — usar "models/gemini-embedding-001", que por padrão
    # gera vetores de 3072 dimensões. Para manter compatibilidade com a coluna
    # pgvector existente (Vector(768)), o EMBEDDING_DIMENSIONS abaixo é repassado como
    # `output_dimensionality` em cada chamada embed_query/embed_documents (ver
    # app/rag/indexer.py e app/rag/retriever.py).
    EMBEDDING_MODEL: str = "models/gemini-embedding-001"
    EMBEDDING_DIMENSIONS: int = 768

    # Provedores alternativos de IA — usados pelo painel admin (letsgrow-admin, página IA)
    # para permitir trocar de provider em runtime, sem redeploy (ver
    # app/services/ai_provider.py e app/models/ai_config.py). Deixe em branco
    # se não for usar o provedor — o erro só aparece se alguém selecionar esse
    # provider no painel sem a chave configurada.
    ANTHROPIC_API_KEY: str = ""
    OPENAI_API_KEY: str = ""
    # DeepSeek e Z.ai (GLM) expõem API compatível com a da OpenAI — usamos o
    # mesmo client ChatOpenAI, só trocando base_url + api_key (ver ai_provider.py).
    DEEPSEEK_API_KEY: str = ""
    ZAI_API_KEY: str = ""

    # Token compartilhado que protege o painel admin (letsgrow-admin, página IA) e os
    # endpoints /api/v1/admin/*. Gere algo forte com:
    #   python -c "import secrets; print(secrets.token_hex(32))"
    # e configure a MESMA string aqui (.env local) e no Coolify (produção).
    # Com string vazia, o painel fica bloqueado por padrão (nunca casa).
    ADMIN_TOKEN: str = ""

    # MQTT
    MQTT_HOST: str = "localhost"
    MQTT_PORT: int = 1883
    MQTT_USERNAME: str = ""
    MQTT_PASSWORD: str = ""
    # Endereço do broker que o Hub usa (TLS no Traefik), devolvido em POST /iot/hubs/activate
    MQTT_PUBLIC_HOST: str = "mqtt.letsgrowapp.com.br"
    MQTT_PUBLIC_PORT: int = 8883
    # Ativação do Hub (sem login; o código de vínculo é a prova): tentativas por IP e por MAC
    RATE_LIMIT_HUB_ACTIVATE_IP: str = "20/600"
    RATE_LIMIT_HUB_ACTIVATE_MAC: str = "10/600"

    # MinIO
    # MINIO_ENDPOINT é o host usado pelo backend para FALAR com o MinIO
    # internamente (em produção, o nome do serviço no docker-compose: "minio:9000",
    # só resolvível dentro da rede do compose).
    MINIO_ENDPOINT: str = "localhost:9000"
    MINIO_ACCESS_KEY: str = "letsgrow"
    MINIO_SECRET_KEY: str = "letsgrow_dev"
    MINIO_BUCKET: str = "letsgrow-media"
    MINIO_SECURE: bool = False

    # MINIO_PUBLIC_ENDPOINT é o host/porta usado para GERAR as URLs pré-assinadas
    # (upload/download) que vão para o app mobile — precisa ser um endereço que
    # o celular consegue resolver e alcançar pela internet (domínio público ou
    # IP:porta do servidor), nunca o nome interno "minio". Sem isso, o app
    # recebe uma URL com host "minio" e quebra com "Unable to resolve host".
    # Se ficar em branco, cai para MINIO_ENDPOINT/MINIO_SECURE (ok só em dev,
    # quando o host configurado já é algo alcançável pelo celular).
    MINIO_PUBLIC_ENDPOINT: str = ""
    # String (não bool) de propósito: deixamos "" significar "herdar
    # MINIO_SECURE" — um campo bool tradicional rejeitaria "" como valor de
    # env var. Aceita "true"/"false" (case-insensitive); qualquer outra coisa
    # (incl. "") cai no fallback. Ver _minio_public_secure() em storage.py.
    MINIO_PUBLIC_SECURE: str = ""

    # Subscription plan limits
    # free — isca de aquisição
    FREE_MAX_GROWS: int = 1
    FREE_MAX_POTS_PER_GROW: int = 3
    FREE_MAX_PLANTS: int = 1
    FREE_AI_QUERIES_PER_MONTH: int = 1

    # jardineiro — cultivador caseiro (R$24,90/mês)
    JARDINEIRO_MAX_GROWS: int = 1
    JARDINEIRO_MAX_POTS_PER_GROW: int = 3
    JARDINEIRO_MAX_PLANTS: int = 2
    JARDINEIRO_AI_QUERIES_PER_MONTH: int = 4   # ~1/semana

    # cultivador — grower mais avançado (R$44,90/mês)
    CULTIVADOR_MAX_GROWS: int = 2
    CULTIVADOR_MAX_POTS_PER_GROW: int = 10
    CULTIVADOR_MAX_PLANTS: int = 8

    # grower_pro — profissional (R$89,90/mês)
    PRO_MAX_GROWS: int = 9999
    PRO_MAX_POTS_PER_GROW: int = 9999
    PRO_MAX_PLANTS: int = 9999

    # Resend (e-mail transacional)
    RESEND_API_KEY: str = ""
    RESEND_FROM_EMAIL: str = "LetsGrow <ola@updates.letsgrowapp.com.br>"
    # Imagens dos e-mails (PNGs do Bobby em app/static/email, servidos em /email-assets)
    EMAIL_ASSETS_URL: str = "https://api.letsgrowapp.com.br/email-assets"

    # Clima (app/api/v1/weather.py): com a chave, WeatherAPI.com; vazia, Open-Meteo gratuito (so uso nao comercial)
    WEATHERAPI_KEY: str = ""

    # Compra de creditos: provedor de pagamento ("unconfigured" = compra indisponivel).
    # Precos, pacotes e custos ficam no painel admin, nao aqui.
    PAYMENT_PROVIDER: str = "unconfigured"

    # Pagamentos (analise-2026-10-16/PAGAMENTOS.md). Credenciais so nas variaveis do Coolify.
    # Mercado Pago (webapp): token TEST-... no sandbox; secret da assinatura dos webhooks.
    MP_ACCESS_TOKEN: str = ""
    MP_WEBHOOK_SECRET: str = ""
    MP_API_URL: str = "https://api.mercadopago.com"
    # Webapp: a volta do checkout vai para {WEB_APP_URL}/conta/creditos/retorno?purchase_id=
    # ou /conta/planos/retorno?subscription_id= (base fixa aqui, nunca vinda do cliente)
    WEB_APP_URL: str = "https://app.letsgrowapp.com.br"
    # URL publica desta API, usada como notification_url dos checkouts
    BILLING_PUBLIC_API_URL: str = "https://api.letsgrowapp.com.br/api/v1"
    # Dias de tolerancia apos a data de renovacao do cartao (MP tenta cobrar de novo)
    BILLING_GRACE_DAYS: int = 3
    # Plano que app e web destacam como sugerido em /billing/catalog (recommended_plan_key).
    # E uma sugestao editorial, nao popularidade. Vazio = nenhum; plano fora de venda = nenhum.
    BILLING_RECOMMENDED_PLAN: str = "cultivador"
    # Google Play Billing (app Android)
    GOOGLE_PLAY_PACKAGE_NAME: str = "com.letsgrow.app"
    # JSON da service account com acesso a Google Play Developer API (conteudo, nao caminho)
    GOOGLE_PLAY_SERVICE_ACCOUNT_JSON: str = ""
    # Push do Pub/Sub (RTDN): audience do token OIDC e e-mail da conta que assina o push
    GOOGLE_PLAY_RTDN_AUDIENCE: str = ""
    GOOGLE_PLAY_RTDN_SERVICE_ACCOUNT: str = ""

    # Copias de dados (LGPD): bucket privado no MinIO e validade do arquivo
    DATA_EXPORT_BUCKET: str = "exports"
    DATA_EXPORT_TTL_DAYS: int = 7

    # legado — mapeados internamente para cultivador/grower_pro em subscription.py
    GROWER_MAX_GROWS: int = 2
    GROWER_MAX_POTS_PER_GROW: int = 10
    GROWER_MAX_PLANTS: int = 8


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
