from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, DateTime, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class LandingPage(Base, TimestampMixin):
    __tablename__ = "landing_page"
    __table_args__ = (CheckConstraint("id = 1", name="ck_landing_page_singleton"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[dict] = mapped_column(JSON, nullable=False)


class LandingLead(Base):
    __tablename__ = "landing_leads"

    email: Mapped[str] = mapped_column(String(254), primary_key=True)
    interest: Mapped[str] = mapped_column(String(16), primary_key=True)
    consent_version: Mapped[str] = mapped_column(String(16), nullable=False)
    utm: Mapped[dict] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
