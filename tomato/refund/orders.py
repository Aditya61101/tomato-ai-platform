from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from tomato.db.refund import RefundOrder

POLICY = (
    "Missing items only. For claims reported within 48 hours of delivery, verified items up to "
    "INR 1000 "
    "can be refunded after confirmation. Unverified or higher amounts require review. "
    "Older claims are outside the window."
)
SAMPLES = [
    ("T-101", "asha", "Paneer roll", 15000, True, 1),
    ("T-102", "asha", "Party platter", 300000, True, 2),
    ("T-103", "asha", "Fruit bowl", 17500, True, 72),
    ("T-104", "asha", "Veg thali", 24000, False, 3),
    ("T-201", "kabir", "Masala dosa", 18000, True, 1),
]


async def seed(sessions):
    async with sessions.begin() as db:
        now = await db.scalar(select(func.clock_timestamp()))
        for code, owner, item, amount, verified, hours in SAMPLES:
            await db.execute(
                insert(RefundOrder)
                .values(
                    id=code,
                    owner=owner,
                    item=item,
                    amount=amount,
                    verified=verified,
                    reported_at=now,
                    delivered_at=now - timedelta(hours=hours),
                    state="open",
                )
                .on_conflict_do_nothing(index_elements=["id"])
            )


def decision(row, now):
    if row.state in {"refunded", "escalated"}:
        return row.state
    if row.reported_at - row.delivered_at > timedelta(hours=48):
        return "outside_window"
    if (
        not row.verified
        or row.amount > 100000
        or row.reported_at < row.delivered_at
        or row.reported_at > now
    ):
        return "review"
    return "eligible"


def view(row, now):
    state = row.state
    if state == "pending" and (
        now >= row.expires_at or row.amount != row.quoted_amount or decision(row, now) != "eligible"
    ):
        state = "open"
    return dict(
        order_id=row.id,
        item=row.item,
        amount_paise=row.amount,
        reported_at=row.reported_at.isoformat(),
        delivered_at=row.delivered_at.isoformat(),
        state=state,
        reference=str(row.reference) if state != "open" else None,
        expires_at=row.expires_at.isoformat() if state == "pending" else None,
        eligibility=decision(row, now),
    )


async def catalog(sessions, owner):
    async with sessions() as db:
        rows = await db.scalars(
            select(RefundOrder).where(RefundOrder.owner == owner).order_by(RefundOrder.id)
        )
        now = await db.scalar(select(func.clock_timestamp()))
        return [view(row, now) for row in rows]


async def resolve(sessions, owner, order_id, action="read", reference: UUID | None = None):
    async with sessions.begin() as db:
        query = select(RefundOrder).where(RefundOrder.id == order_id, RefundOrder.owner == owner)
        row = await db.scalar(query if action == "read" else query.with_for_update())
        if not row:
            raise HTTPException(404, "Order unavailable")
        now = await db.scalar(select(func.clock_timestamp()))
        current = view(row, now)
        if action == "confirm":
            if (
                reference is None
                or row.reference != reference
                or current["state"] not in {"pending", "refunded"}
            ):
                raise HTTPException(409, "No matching active refund offer")
            if row.state != "refunded":
                row.state = "refunded"
                row.resolved_at = now
                row.expires_at = None
        elif (
            action == "issue_refund"
            and current["state"] == "open"
            and current["eligibility"] == "eligible"
        ):
            row.state = "pending"
            row.reference = uuid4()
            row.quoted_amount = row.amount
            row.expires_at = now + timedelta(minutes=10)
        elif (
            action == "escalate_to_human"
            and current["state"] == "open"
            and current["eligibility"] == "review"
        ):
            row.state = "escalated"
            row.reference = uuid4()
            row.resolved_at = now
            row.expires_at = None
        return view(row, now)
