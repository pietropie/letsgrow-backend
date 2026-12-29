"""O dia do cultivo é o dia de Brasília: 22h de terça é terça, mesmo que em UTC já seja quarta."""
from datetime import date, datetime, timedelta, timezone

BRAZIL_TZ = timezone(timedelta(hours=-3))


def brazil_local(when: datetime) -> datetime:
    """O instante no relógio de Brasília; sem fuso, o valor é lido como UTC."""
    return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).astimezone(BRAZIL_TZ)


def brazil_date(when: datetime) -> date:
    """Dia de Brasília de um instante; sem fuso, o valor é lido como UTC."""
    return brazil_local(when).date()


def brazil_today() -> date:
    return brazil_date(datetime.now(timezone.utc))
