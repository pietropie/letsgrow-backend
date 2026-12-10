from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, field_validator

Headline = Annotated[str, StringConstraints(min_length=1, max_length=100)]
Description = Annotated[str, StringConstraints(min_length=1, max_length=420)]
Label = Annotated[str, StringConstraints(min_length=1, max_length=48)]
Tracking = Annotated[str, StringConstraints(max_length=120)]
Interest = Literal["app", "sensores"]
CONSENT_VERSION = "landing-v1"


class EditorialModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Feature(EditorialModel):
    title: Headline
    description: Description


class Sensor(Feature):
    label: Label = "Em breve"


class Question(EditorialModel):
    question: Headline
    answer: Description


class LandingGuide(EditorialModel):
    demo_title: Headline = "Pergunte ao Bobby e tire as dúvidas de cada cultivo."
    demo_description: Description = (
        "Explore conversas de exemplo e veja como o Bobby cruza seu diário de Cannabis, fotos e leituras "
        "da tenda mostrando a base de cada resposta."
    )
    start_title: Headline = "Da primeira anotação à primeira resposta do Bobby."
    steps: list[Feature] = Field(default_factory=lambda: [
        Feature(
            title="Cadastre sua tenda e planta",
            description="Crie sua conta grátis em 1 minuto, defina o ambiente, iluminação e fase atual de cada planta.",
        ),
        Feature(
            title="Registre regas, fotos e clima",
            description="Anote pH, PPM, nutrição, fotos e temperatura no calendário em poucos segundos.",
        ),
        Feature(
            title="Converse com o Bobby",
            description="Tire dúvidas sobre o ciclo, revise as fontes usadas na resposta e colha com mais tranquilidade.",
        ),
    ], min_length=3, max_length=3)


class LandingContent(EditorialModel):
    seo_title: Annotated[str, StringConstraints(min_length=1, max_length=65)] = "Bobby, seu assistente de cultivo de Cannabis com IA | LetsGrow"
    seo_description: Annotated[str, StringConstraints(min_length=1, max_length=170)] = (
        "Cultive Cannabis com menos achismo e mais colheita. O Bobby lê seu diário, fotos, "
        "pH, PPM, VPD e sensores da tenda para guiar cada fase do ciclo."
    )
    hero_label: Label = "Bobby, sua IA para cultivo de Cannabis"
    hero_title: Headline = "Menos dor de cabeça. Mais flores."
    hero_accent: Annotated[str, StringConstraints(max_length=60)] = "Mais flores."
    hero_description: Description = (
        "O aplicativo feito para growers de Cannabis. Organize da germinação à colheita "
        "e converse com o Bobby usando o histórico real do seu diário, fotos e clima da tenda."
    )
    primary_cta: Label = "Receber novidades do app e sensores"
    app_cta: Label = "Começar grátis com o Bobby"
    showcase_title: Headline = "Veja o LetsGrow por dentro."
    showcase_description: Description = (
        "Prints reais do aplicativo: acompanhe cada planta da vega à flora, registre regas "
        "com pH e PPM, controle o clima da tenda e tire dúvidas com o Bobby."
    )
    features_title: Headline = "Tudo conectado no que você registra."
    diary: Feature = Feature(
        title="Diário completo da vega à colheita",
        description="Registre regas, volume, pH, EC/PPM, nutrição, podas, fotos e notas no calendário de cada genética. O Bobby lê seu histórico real sempre que você perguntar.",
    )
    bobby: Feature = Feature(
        title="Bobby, seu consultor de cultivo com IA",
        description="Mande fotos das folhas ou pergunte o que mudou na tenda. O Bobby cruza seu diário, mostra exatamente quais registros usou e avisa quando faltam dados.",
    )
    environment: Feature = Feature(
        title="Tenda, clima, fotoperíodo e VPD",
        description="Compare temperatura e umidade com a faixa ideal de cada fase, controle LED e ciclo 18/6 ou 12/12 — manualmente ou com os sensores LetsGrow.",
    )
    plans_visible: bool = True
    plans_title: Headline = "Comece grátis. Evolua no ritmo do seu cultivo."
    plans_description: Description = (
        "Escolha o plano ideal para quantas plantas, tendas e consultas com o Bobby você precisa. "
        "Crie sua conta e contrate direto pela web, no cartão ou no Pix."
    )
    plans_cta_free: Label = "Começar grátis"
    plans_cta_paid: Label = "Assinar plano"
    plans_note: Description = (
        "Pagamento seguro via Mercado Pago no cartão ou Pix. O plano Free é grátis sem prazo; "
        "nos planos pagos, cancele a renovação quando quiser."
    )
    shop_visible: bool = True
    shop_title: Headline = "Sensores e Hub LetsGrow"
    shop_description: Description = (
        "Hardware próprio pensado para tendas de cultivo de Cannabis. Monitore ar, VPD, solo, "
        "luz e solução nutritiva em tempo real e controle 4 saídas de relé pelo app."
    )
    shop_cta: Label = "Entrar na lista dos sensores"
    sensors: list[Sensor] = Field(default_factory=lambda: [
        Sensor(
            title="Ar da tenda + VPD",
            description="Temperatura e umidade com cálculo automático de VPD e alerta fora da faixa ideal.",
        ),
        Sensor(
            title="Solo, luz e solução (EC/PPM)",
            description="Satélites sem fio no substrato, na copa e no reservatório integrados ao diário.",
        ),
        Sensor(
            title="Hub com 4 relés inteligentes",
            description="Automatize LED, exaustor e ventiladores por fotoperíodo, umidade ou toque no app.",
        ),
    ], max_length=8)
    faq_title: Headline = "Perguntas frequentes"
    faq: list[Question] = Field(default_factory=lambda: [
        Question(
            question="Como o Bobby ajuda no meu cultivo de Cannabis?",
            answer=(
                "O Bobby analisa o histórico real de cada planta — fase (germinação, vega, flora), regas com pH e PPM, "
                "fotos e leituras da tenda — para responder dúvidas e apontar mudanças com base nos seus registros."
            ),
        ),
        Question(
            question="Preciso comprar os sensores para usar o LetsGrow?",
            answer=(
                "Não. Você já pode cadastrar suas tendas e plantas, registrar regas, nutrição, fotos e clima "
                "manualmente e conversar com o Bobby desde o primeiro dia."
            ),
        ),
        Question(
            question="Posso contratar um plano pago direto pela landing page?",
            answer=(
                "Sim. Clique no plano escolhido para criar sua conta ou entrar e concluir o pagamento via "
                "Mercado Pago no cartão de crédito ou no Pix."
            ),
        ),
        Question(
            question="Como funciona o plano Free e o cancelamento?",
            answer=(
                "O plano Free é grátis para sempre e não exige cartão. Nos planos pagos, você cancela a renovação "
                "quando quiser em Conta › Planos e continua usando até o fim do período pago."
            ),
        ),
    ], max_length=10)
    lead_title: Headline = "Fique por dentro do LetsGrow."
    lead_description: Description = (
        "Receba novidades do Bobby, atualizações do app e o aviso de abertura dos sensores LetsGrow."
    )
    lead_cta: Label = "Inscrever"
    guide: LandingGuide = Field(default_factory=LandingGuide)


class LandingPublication(EditorialModel):
    revision: int = Field(ge=0, lt=2_147_483_647)
    content: LandingContent
    updated_at: datetime | None = None


class LandingUpdate(EditorialModel):
    revision: int = Field(ge=0, lt=2_147_483_647)
    content: LandingContent


class Campaign(EditorialModel):
    utm_source: Tracking = ""
    utm_medium: Tracking = ""
    utm_campaign: Tracking = ""
    utm_content: Tracking = ""
    utm_term: Tracking = ""


class LeadSignup(EditorialModel):
    email: Annotated[EmailStr, Field(max_length=254)]
    interests: list[Interest] = Field(min_length=1, max_length=2)
    consent: Literal[True]
    website: Annotated[str, StringConstraints(max_length=254)] = ""
    utm: Campaign = Field(default_factory=Campaign)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.lower()


class LeadOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    email: str
    interest: Interest
    utm: Campaign
    consent_version: str
    created_at: datetime


class LeadRemoval(EditorialModel):
    email: Annotated[EmailStr, Field(max_length=254)]
    interest: Interest

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.lower()


class LeadsPage(BaseModel):
    items: list[LeadOut]
    total: int
