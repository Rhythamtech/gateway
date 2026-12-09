from datetime import datetime
from uuid import uuid4

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from backend.core.database import Base


def new_id() -> str:
    return str(uuid4())


class ProviderAccount(Base):
    __tablename__ = "provider_accounts"
    __table_args__ = (
        UniqueConstraint("provider_id", "subject_hash"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    provider_id: Mapped[str] = mapped_column(
        ForeignKey("providers.id", ondelete="CASCADE"), index=True
    )
    subject_hash: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(String(255))
    credentials: Mapped[str | None] = mapped_column(Text)
    model_names: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    disconnected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cooldown_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cooldown_reason: Mapped[str | None] = mapped_column(String(20))
    generation: Mapped[int] = mapped_column(default=0)
    refresh_lease: Mapped[str | None] = mapped_column(String(36))
    refresh_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AccountSignIn(Base):
    __tablename__ = "provider_account_sign_ins"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    provider_id: Mapped[str] = mapped_column(
        ForeignKey("providers.id", ondelete="CASCADE"), index=True
    )
    account_id: Mapped[str | None] = mapped_column(
        ForeignKey("provider_accounts.id", ondelete="CASCADE")
    )
    account_generation: Mapped[int | None]
    actor_id: Mapped[str] = mapped_column(String(36))
    state_hash: Mapped[str] = mapped_column(String(64))
    exchange_context: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
