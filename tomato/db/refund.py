from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from tomato.db.models import Base


class RefundOrder(Base):
    """One synthetic missing-item claim per order. All money is in paise."""

    __tablename__ = "refund_orders"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_refund_amount"),
        CheckConstraint(
            "state in ('open','pending','refunded','escalated','declined')", name="ck_refund_state"
        ),
    )
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    owner: Mapped[str] = mapped_column(String(32))
    item: Mapped[str] = mapped_column(String(64))
    amount: Mapped[int]
    verified: Mapped[bool]
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(String(16))
    reference: Mapped[UUID | None] = mapped_column(unique=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    quoted_amount: Mapped[int | None]
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    conversation_id: Mapped[UUID | None] = mapped_column(unique=True)
    conversation_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    history: Mapped[list | None] = mapped_column(JSONB)
    turn_id: Mapped[UUID | None]
    turn_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
