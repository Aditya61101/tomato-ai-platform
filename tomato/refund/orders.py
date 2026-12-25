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


def eligibility_reason(row, now):
    outcome = decision(row, now)
    if outcome == "outside_window":
        return "outside_window"
    if outcome != "review" and row.state != "escalated":
        return outcome
    if row.reported_at < row.delivered_at or row.reported_at > now:
        return "invalid_report_time"
    if row.amount > 100000:
        return "above_limit"
    if not row.verified:
        return "unverified"
    return "review"


def view(row, now):
    state = row.state
    if state == "pending" and (
        now >= row.expires_at or row.amount != row.quoted_amount or decision(row, now) != "eligible"
    ):
        state = "expired"
    if state in {"open", "expired"} and decision(row, now) == "outside_window":
        state = "rejected"
    return dict(
        order_id=row.id[-5:],
        item=row.item,
        amount_paise=row.amount,
        reported_at=row.reported_at.isoformat(),
        delivered_at=row.delivered_at.isoformat(),
        state=state,
        reference=str(row.reference)
        if state in {"pending", "refunded", "escalated", "declined"}
        else None,
        expires_at=row.expires_at.isoformat() if state == "pending" else None,
        eligibility=decision(row, now),
        eligibility_reason=eligibility_reason(row, now),
    )


async def catalog(sessions, owner):
    async with sessions() as db:
        rows = await db.scalars(
            select(RefundOrder).where(RefundOrder.owner == owner).order_by(RefundOrder.id)
        )
        now = await db.scalar(select(func.clock_timestamp()))
        return [view(row, now) for row in rows]


async def locked(db, owner, order_id):
    if len(owner) == 32:
        order_id = owner[:11] + order_id
    row = await db.scalar(
        select(RefundOrder)
        .where(RefundOrder.id == order_id, RefundOrder.owner == owner)
        .with_for_update()
    )
    if row is None:
        raise HTTPException(404, "Order unavailable")
    return row, await db.scalar(select(func.clock_timestamp()))


async def begin_turn(sessions, owner, order_id, conversation_id):
    async with sessions.begin() as db:
        row, now = await locked(db, owner, order_id)
        if conversation_id and conversation_id != row.conversation_id:
            raise HTTPException(404, "Conversation unavailable")
        if row.turn_id and row.turn_until > now:
            raise HTTPException(409, "A turn is in progress for this order")
        active = row.conversation_until and row.conversation_until > now
        if conversation_id and not active:
            raise HTTPException(410, "Conversation expired. Start a new chat.")
        row.turn_id = uuid4()
        row.turn_until = now + timedelta(seconds=105)
        return row.turn_id, view(row, now), row.history if active else []


async def release(sessions, owner, order_id, turn):
    async with sessions.begin() as db:
        row, _ = await locked(db, owner, order_id)
        if row.turn_id == turn:
            row.turn_id = row.turn_until = None


def apply_action(row, now, action):
    current = view(row, now)
    if current["state"] not in {"open", "declined", "expired"}:
        return
    if action == "issue_refund" and current["eligibility"] == "eligible":
        row.state = "pending"
        row.reference = uuid4()
        row.quoted_amount = row.amount
        row.resolved_at = None
        row.expires_at = now + timedelta(minutes=10)
    elif action == "escalate_to_human" and current["eligibility"] == "review":
        row.state = "escalated"
        row.reference = uuid4()
        row.resolved_at = now
        row.expires_at = None


async def finish(sessions, owner, order_id, turn, history, intent, action, ttl):
    async with sessions.begin() as db:
        row, now = await locked(db, owner, order_id)
        if row.turn_id != turn or row.turn_until <= now:
            raise HTTPException(409, "Turn superseded. Refresh order status.")
        apply_action(row, now, action)
        current = view(row, now)
        if not history:
            row.conversation_id = uuid4()
        row.history = [*history, {"intent": intent, "state": current["state"], "action": action}][
            -6:
        ]
        row.conversation_until = now + timedelta(seconds=ttl)
        row.turn_id = row.turn_until = None
        return row.conversation_id, current


async def resolve(sessions, owner, order_id, action, reference: UUID):
    async with sessions.begin() as db:
        row, now = await locked(db, owner, order_id)
        target = {"confirm": "refunded", "decline": "declined"}[action]
        current = view(row, now)
        if reference != row.reference or current["state"] not in {"pending", target}:
            raise HTTPException(409, "No matching active refund offer")
        if row.state != target:
            row.state = target
            row.resolved_at = now
            row.expires_at = None
            row.turn_id = row.turn_until = None
        return view(row, now)
