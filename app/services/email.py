"""
Serviço de e-mail transacional via Resend.

Layout do UX item 32 (Figma "E-mails", só fundo claro): tabela de até 600 px, CSS inline,
Arial/Helvetica, sem SVG, só o logo e uma pose do Bobby (PNG 2x em /email-assets, com alt).
Título, código e botão são texto, então o e-mail se entende sem imagens. Todo envio leva
também a versão em texto simples e uma prévia (preheader) escondida no topo.
"""

import html
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import resend

from app.config import settings

# Cores do item 30
PAPER = "#f8f5f2"
WHITE = "#ffffff"
LINE = "#bbbcc0"
INK = "#454846"
MUTED = "#6b6e6c"
TAG_GRAY = "#e2e1e0"
TAG_YELLOW = "#fffd98"
TAG_PINK = "#fdb6e6"
PRI = "#485d50"
CALM = "#bee5d1"

FONT = "Arial,Helvetica,sans-serif"
FONT_TITLE = "'Arial Black',Arial,Helvetica,sans-serif"

HELP_URL = "https://letsgrowapp.com.br"  # provisório até existir letsgrowapp.com.br/ajuda
SITE_URL = "https://letsgrowapp.com.br"

# Poses do Bobby (arquivo, largura e altura em px de tela; o PNG tem o dobro)
BOBBY_CALMO = ("bobby-calmo.png", 56, 74)
BOBBY_LENDO = ("bobby-lendo.png", 56, 74)
BOBBY_FELIZ = ("bobby-feliz.png", 72, 96)
BOBBY_ALT = "Bobby, o assistente do LetsGrow"
# Logo (wordmark do app, PNG 2x de 169×52)
LOGO = ("logo-letsgrow.png", 85, 26)

_SP = ZoneInfo("America/Sao_Paulo")
_MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto",
          "setembro", "outubro", "novembro", "dezembro"]
_MESES_CURTOS = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def _configure() -> None:
    resend.api_key = settings.RESEND_API_KEY


def _esc(value: str) -> str:
    return html.escape(value or "")


def _local(value: datetime) -> datetime:
    return value.astimezone(_SP)


def _date_long(value: datetime) -> str:
    """19 de dezembro"""
    d = _local(value)
    return f"{d.day} de {_MESES[d.month - 1]}"


def _date_short(value: datetime) -> str:
    """19 dez 2026"""
    d = _local(value)
    return f"{d.day} {_MESES_CURTOS[d.month - 1]} {d.year}"


def _date_br(value: datetime) -> str:
    return _local(value).strftime("%d/%m/%Y")


# ── Peças do layout ───────────────────────────────────────────────────────────

def _row(content: str, *, pad: str = "0 32px 16px") -> str:
    return f'<tr><td style="padding:{pad};">{content}</td></tr>'


def _tag(text: str, color: str = TAG_GRAY) -> str:
    return (
        f'<span style="display:inline-block;background:{color};border-radius:2px;padding:2px 6px;'
        f'font-family:{FONT};font-size:12px;line-height:14px;letter-spacing:0.5px;color:{INK};'
        f'text-transform:uppercase;">{_esc(text)}</span>'
    )


def _title(text: str, *, size: int = 24, line: int = 30) -> str:
    return (
        f'<h1 style="margin:0;font-family:{FONT_TITLE};font-weight:900;font-size:{size}px;'
        f'line-height:{line}px;color:{INK};">{_esc(text)}</h1>'
    )


def _bobby_title(text: str, pose: tuple[str, int, int]) -> str:
    file, width, height = pose
    src = _asset(file)
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
        f'<td width="{width}" style="padding:0 16px 0 0;vertical-align:middle;">'
        f'<img src="{src}" width="{width}" height="{height}" alt="{BOBBY_ALT}" '
        f'style="display:block;border:0;width:{width}px;height:{height}px;"></td>'
        f'<td style="vertical-align:middle;">{_title(text)}</td>'
        '</tr></table>'
    )


def _para(text: str) -> str:
    return f'<p style="margin:0;font-family:{FONT};font-size:16px;line-height:24px;color:{INK};">{text}</p>'


def _small(text: str) -> str:
    return f'<p style="margin:0;font-family:{FONT};font-size:13px;line-height:20px;color:{MUTED};">{text}</p>'


def _code(code: str) -> str:
    """Código em 6 células escuras com dígitos claros, em texto (copiável)."""
    cells = "".join(
        f'<td align="center" width="56" bgcolor="{INK}" style="width:56px;height:44px;background:{INK};'
        f'border-radius:6px;font-family:{FONT_TITLE};font-weight:900;font-size:36px;line-height:44px;'
        f'color:{CALM};">{_esc(ch)}</td>'
        + ('<td width="6" style="width:6px;font-size:0;line-height:0;"></td>' if i < len(code) - 1 else "")
        for i, ch in enumerate(code)
    )
    return f'<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>{cells}</tr></table>'


def _button(label: str, url: str) -> str:
    """Botão "bulletproof" em tabela; no Outlook os cantos ficam retos."""
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0"><tr>'
        f'<td bgcolor="{PRI}" style="background:{PRI};border-radius:10px;">'
        f'<a href="{_esc(url)}" style="display:inline-block;padding:15px 24px;font-family:{FONT};'
        f'font-weight:bold;font-size:15px;line-height:18px;color:{WHITE};text-decoration:none;'
        f'border-radius:10px;">{_esc(label)}&nbsp;&nbsp;&rarr;</a></td>'
        '</tr></table>'
    )


def _block(inner: str, *, bordered: bool = False) -> str:
    style = (f"background:{WHITE};border:1px solid {LINE};" if bordered else f"background:{PAPER};")
    bg = WHITE if bordered else PAPER
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>'
        f'<td bgcolor="{bg}" style="{style}border-radius:10px;padding:16px;">{inner}</td>'
        '</tr></table>'
    )


def _label(text: str) -> str:
    return (f'<p style="margin:0 0 8px;font-family:{FONT};font-size:12px;line-height:14px;'
            f'letter-spacing:0.5px;color:{INK};text-transform:uppercase;">{_esc(text)}</p>')


def _list_block(items: list[str]) -> str:
    lines = "".join(
        f'<p style="margin:0 0 {8 if i < len(items) - 1 else 0}px;font-family:{FONT};font-weight:bold;'
        f'font-size:15px;line-height:22px;color:{INK};">{_esc(item)}</p>'
        for i, item in enumerate(items)
    )
    return _block(lines)


def _field_block(fields: list[tuple[str, str]]) -> str:
    parts = []
    for i, (label, value) in enumerate(fields):
        last = i == len(fields) - 1
        parts.append(_label(label))
        parts.append(f'<p style="margin:0 0 {0 if last else 12}px;font-family:{FONT};font-size:14px;'
                     f'line-height:18px;color:{INK};">{value}</p>')
    return _block("".join(parts))


def _asset(file: str) -> str:
    return f"{settings.EMAIL_ASSETS_URL.rstrip('/')}/{file}"


def _logo() -> str:
    file, width, height = LOGO
    # Sem imagens, o alt aparece como texto no lugar do logo
    return (
        f'<img src="{_asset(file)}" width="{width}" height="{height}" alt="LetsGrow" '
        f'style="display:block;border:0;width:{width}px;height:{height}px;font-family:{FONT};'
        f'font-size:20px;font-weight:bold;color:{INK};">'
    )


def _layout(*, title: str, preheader: str, tag: str, body: str, why: str, help_line: bool = True) -> str:
    help_html = (
        f'<p style="margin:0 0 6px;font-family:{FONT};font-size:12px;line-height:18px;color:{MUTED};">'
        f'Precisa de ajuda? <a href="{HELP_URL}" style="color:{MUTED};text-decoration:underline;">'
        'letsgrowapp.com.br</a></p>'
        if help_line else ""
    )
    # Prévia escondida + espaçadores, para o cliente não puxar o corpo para a prévia
    filler = "&#8199;&#65279;&#847; " * 40
    return f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="color-scheme" content="light">
<meta name="supported-color-schemes" content="light">
<title>{_esc(title)}</title>
</head>
<body style="margin:0;padding:0;background:{PAPER};">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;mso-hide:all;">{_esc(preheader)}{filler}</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="{PAPER}" style="background:{PAPER};">
<tr><td align="center" style="padding:20px;">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" bgcolor="{WHITE}"
       style="width:100%;max-width:600px;background:{WHITE};border:1px solid {LINE};border-radius:16px;border-collapse:separate;">
<tr><td style="padding:24px 32px 0;">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>
<td style="vertical-align:middle;">{_logo()}</td>
<td align="right" style="vertical-align:middle;">{_tag(tag)}</td>
</tr></table>
</td></tr>
<tr><td style="padding:20px 32px;"><div style="height:1px;line-height:1px;font-size:0;background:{LINE};">&nbsp;</div></td></tr>
{body}
<tr><td bgcolor="{TAG_GRAY}" style="background:{TAG_GRAY};padding:16px 32px 24px;border-radius:0 0 16px 16px;">
<p style="margin:0 0 6px;font-family:{FONT};font-size:12px;line-height:18px;color:{MUTED};">{_esc(why)}</p>
{help_html}<p style="margin:0;font-family:{FONT};font-size:12px;line-height:16px;color:{INK};">LetsGrow · <a href="{SITE_URL}" style="color:{INK};text-decoration:none;">letsgrowapp.com.br</a></p>
</td></tr>
</table>
</td></tr>
</table>
</body>
</html>"""


# ── Texto simples ─────────────────────────────────────────────────────────────

_LINK = re.compile(r'<a\s[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.I | re.S)
_BLOCK_END = re.compile(r"</(p|h1|h2|h3|div|tr|table)>|<br\s*/?>", re.I)
_TAG_RE = re.compile(r"<[^>]+>")


def _text_from_html(body: str) -> str:
    """Versão em texto simples do corpo (parte "text" do e-mail; ajuda na entrega)."""
    def link(m: re.Match) -> str:
        label = html.unescape(_TAG_RE.sub("", m.group(2))).replace("\xa0", " ").strip(" →")
        return f"{label}: {html.unescape(m.group(1))}"

    body = _LINK.sub(link, body)
    text = html.unescape(_TAG_RE.sub("", _BLOCK_END.sub("\n", body))).replace("\xa0", " ")
    lines = [" ".join(line.split()) for line in text.splitlines()]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def _plain(body: str, why: str, help_line: bool) -> str:
    footer = [why]
    if help_line:
        footer.append(f"Precisa de ajuda? {HELP_URL}")
    footer.append(f"LetsGrow · {SITE_URL}")
    return _text_from_html(body) + "\n\n--\n" + "\n".join(footer) + "\n"


def _send(
    to: list[str], subject: str, title: str, body: str, reply_to: str | None = None, *,
    preheader: str = "", tag: str = "", why: str = "", help_line: bool = True,
) -> None:
    if not settings.RESEND_API_KEY:
        raise RuntimeError("RESEND_API_KEY não configurada")
    _configure()
    payload = {
        "from": settings.RESEND_FROM_EMAIL,
        "to": to,
        "subject": subject,
        "html": _layout(title=title, preheader=preheader, tag=tag, body=body, why=why, help_line=help_line),
        "text": _plain(body, why, help_line),
    }
    if reply_to:
        payload["reply_to"] = reply_to
    resend.Emails.send(payload)


def _app_url() -> str:
    return settings.WEB_APP_URL


# ── E1 · Confirmação de cadastro ──────────────────────────────────────────────

async def send_verification_email(to_email: str, name: str, code: str) -> None:
    """Envia o código OTP de verificação de e-mail no cadastro."""
    greeting = f"Oi, {_esc(name)}." if name else "Oi."
    body = (
        _row(_bobby_title("Confirme seu e-mail", BOBBY_CALMO))
        + _row(_para(f"{greeting} Digite este código no app para terminar o cadastro."))
        + _row(_code(code))
        + _row(_tag("Vale por 15 min", TAG_YELLOW))
        + _row(_small("Não foi você? Pode ignorar. Sem o código, nenhuma conta é criada."), pad="0 32px 20px")
    )
    _send(
        [to_email], "Seu código do LetsGrow", "Confirme seu e-mail", body,
        preheader="Use o código em até 15 minutos para confirmar seu e-mail.",
        tag="Confirmar e-mail",
        why="Você recebeu este e-mail porque alguém criou uma conta no LetsGrow com este endereço.",
    )


# ── E2 · Boas-vindas ──────────────────────────────────────────────────────────

async def send_welcome_email(to_email: str, name: str) -> None:
    """Envia e-mail de boas-vindas após a verificação."""
    if not settings.RESEND_API_KEY:
        return  # silencioso: boas-vindas não é crítico
    title = f"Que bom ter você aqui, {name}." if name else "Que bom ter você aqui."
    body = (
        _row(_bobby_title(title, BOBBY_FELIZ))
        + _row(_para("Seu painel já está pronto. Por onde começar:"))
        + _row(_list_block([
            "1. Registrar a primeira nota, com foto",
            "2. Marcar a fase atual da planta",
            "3. Perguntar ao Bobby quando tiver dúvida",
        ]))
        + _row(_button("ABRIR O LETSGROW", _app_url()), pad="0 32px 20px")
    )
    _send(
        [to_email], "Sua conta no LetsGrow está pronta", "Conta confirmada", body,
        preheader="Seu painel está montado. O primeiro passo é uma nota com foto.",
        tag="Conta confirmada",
        why="Você recebeu este e-mail porque você confirmou sua conta no LetsGrow.",
    )


# ── E3 · Redefinição de senha ─────────────────────────────────────────────────

async def send_password_reset_email(to_email: str, code: str) -> None:
    """Envia o código OTP de redefinição de senha."""
    body = (
        _row(_bobby_title("Seu código para criar uma nova senha", BOBBY_LENDO))
        + _row(_para("Digite este código no app, na tela &ldquo;Nova senha&rdquo;."))
        + _row(_code(code))
        + _row(_tag("Vale por 15 min", TAG_YELLOW))
        + _row(_small("Não pediu? Ignore este e-mail. Sua senha atual continua valendo."), pad="0 32px 20px")
    )
    _send(
        [to_email], "Código para redefinir sua senha", "Redefinição de senha", body,
        preheader="Vale por 15 minutos. Se não foi você, sua senha continua a mesma.",
        tag="Redefinir senha",
        why="Você recebeu este e-mail porque alguém pediu para redefinir a senha desta conta.",
    )


# ── E5 · Suporte, cópia interna ───────────────────────────────────────────────

async def send_support_to_inbox(
    inbox: str, *, message_id: str, user_email: str, subject: str, message: str,
    account: str | None = None, sent_at: datetime | None = None,
) -> None:
    """Encaminha a mensagem do usuário para a caixa de suporte (responder vai ao usuário)."""
    fields = [("De", f"{_esc(user_email)} (responder vai direto para a pessoa)")]
    if account:
        fields.append(("Conta", _esc(account)))
    fields.append(("Mensagem ID", _esc(message_id)))
    if sent_at:
        local = _local(sent_at)
        fields.append(("Enviada", f"{_date_short(sent_at)} · {local:%H:%M}"))
    body = (
        _row(_title(subject, size=22, line=28))
        + _row(_field_block(fields))
        + _row(_block(_label("Mensagem") + f'<p style="margin:0;font-family:{FONT};font-size:15px;'
                      f'line-height:22px;color:{INK};">{_esc(message).replace(chr(10), "<br>")}</p>',
                      bordered=True), pad="0 32px 20px")
    )
    _send(
        [inbox], f"[Suporte] {subject}", "Mensagem de suporte", body, reply_to=user_email,
        preheader=f"De {user_email} · responda direto para a pessoa",
        tag="Suporte · interno",
        why="Você recebeu este e-mail porque é a cópia interna de uma mensagem ao suporte.",
        help_line=False,
    )


# ── E4 · Recibo de suporte ────────────────────────────────────────────────────

async def send_support_receipt(to_email: str, *, subject: str) -> None:
    body = (
        _row(_bobby_title("Recebemos sua mensagem", BOBBY_LENDO))
        + _row(_para("Uma pessoa da equipe vai ler e responder neste mesmo endereço."))
        + _row(_block(_label("Seu assunto") + f'<p style="margin:0;font-family:{FONT};font-weight:bold;'
                      f'font-size:16px;line-height:20px;color:{INK};">{_esc(subject)}</p>'))
        + _row(_small("Enviar mensagem ao suporte não consome créditos."), pad="0 32px 20px")
    )
    _send(
        [to_email], "Recebemos sua mensagem", "Mensagem recebida", body,
        preheader=f"A resposta chega neste mesmo e-mail. Assunto: {subject}",
        tag="Suporte",
        why="Você recebeu este e-mail porque você enviou uma mensagem ao suporte do LetsGrow.",
    )


# ── E6 · Exportação pronta (sem link de download) ─────────────────────────────

async def send_export_ready(to_email: str, *, expires_at) -> None:
    body = (
        _row(_bobby_title("Sua cópia dos dados está pronta", BOBBY_LENDO))
        + _row(_para("Para baixar, abra o LetsGrow e entre em Conta &rsaquo; Privacidade e dados "
                     "&rsaquo; Cópia dos seus dados."))
        + _row(_tag(f"Disponível até {_date_short(expires_at)}", TAG_YELLOW))
        + _row(_button("ABRIR O LETSGROW", _app_url()))
        + _row(_small("Por segurança, o arquivo só é baixado com a sua conta conectada. "
                      "Este e-mail não tem link de download."), pad="0 32px 20px")
    )
    _send(
        [to_email], "Sua cópia dos dados está pronta", "Cópia dos dados", body,
        preheader=f"Baixe pelo app até {_date_long(expires_at)}. Por segurança, não há link neste e-mail.",
        tag="Privacidade",
        why="Você recebeu este e-mail porque você pediu uma cópia dos seus dados.",
    )


# ── E7 · Exclusão agendada ────────────────────────────────────────────────────

async def send_deletion_scheduled(to_email: str, *, scheduled_for) -> None:
    when = _date_short(scheduled_for)
    body = (
        _row(_bobby_title(f"Sua conta será excluída em {when}", BOBBY_CALMO))
        + _row(_para("Até essa data você ainda pode entrar e cancelar, em Conta &rsaquo; Privacidade "
                     "e dados &rsaquo; Excluir minha conta."))
        + _row(_tag(f"Exclusão em {when}", TAG_PINK))
        + _row(_block(_label("Não foi você?") + f'<p style="margin:0;font-family:{FONT};font-size:15px;'
                      f'line-height:22px;color:{INK};">Entre no app, cancele a exclusão e troque sua senha.</p>',
                      bordered=True))
        + _row(_button("ENTRAR E CANCELAR", _app_url()), pad="0 32px 20px")
    )
    _send(
        [to_email], "Pedido de exclusão da sua conta", "Exclusão de conta", body,
        preheader=f"A exclusão acontece em {_date_long(scheduled_for)}. Até lá, dá para cancelar no app.",
        tag="Exclusão de conta",
        why="Você recebeu este e-mail porque foi pedida a exclusão desta conta.",
    )


# ── E8 · Exclusão concluída ───────────────────────────────────────────────────

async def send_deletion_completed(to_email: str) -> None:
    body = (
        _row(_bobby_title("Sua conta foi excluída", BOBBY_CALMO))
        + _row(_para("Excluímos sua conta e tudo o que estava nela:"))
        + _row(_list_block(["Ambientes, plantas e registros", "Fotos", "Conversas e memória do Bobby"]))
        + _row(_small("Registros de compra, se existirem, ficam guardados sem ligação com você "
                      "pelo prazo da lei fiscal."), pad="0 32px 20px")
    )
    _send(
        [to_email], "Sua conta foi excluída", "Conta excluída", body,
        preheader="Ambientes, plantas, registros e fotos foram apagados.",
        tag="Conta excluída",
        why="Você recebeu este e-mail porque esta conta foi excluída a pedido.",
    )
