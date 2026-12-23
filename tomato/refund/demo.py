"""Short-lived, isolated copies of the reference orders."""

import hashlib
import secrets
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import delete, func, select

from tomato.db.refund import RefundOrder
from tomato.refund.orders import SAMPLES

TTL = timedelta(minutes=30)


def identity(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:32]


async def authenticate(sessions, token):
    owner = identity(token)
    async with sessions() as db:
        valid = await db.scalar(
            select(RefundOrder.id)
            .where(RefundOrder.owner == owner, RefundOrder.reported_at > func.now() - TTL)
            .limit(1)
        )
    if valid is None:
        raise HTTPException(401, "Demo session unavailable")
    return owner


async def create_session(sessions, persona):
    token = "demo_" + secrets.token_urlsafe(32)
    owner = identity(token)
    async with sessions.begin() as db:
        # Serialize only session creation across replicas, never gateway calls.
        await db.execute(select(func.pg_advisory_xact_lock(501023)))
        now = await db.scalar(func.clock_timestamp())
        demo = func.length(RefundOrder.owner) == 32
        await db.execute(
            delete(RefundOrder)
            .where(demo, RefundOrder.reported_at <= now - TTL - timedelta(minutes=2))
            .execution_options(synchronize_session=False)
        )
        count = await db.scalar(select(func.count()).select_from(RefundOrder).where(demo))
        if count + 4 > 4000:
            raise HTTPException(429, "Demo capacity reached")
        for code, name, item, amount, verified, hours in SAMPLES:
            if name == persona:
                db.add(
                    RefundOrder(
                        id=owner[:11] + code,
                        owner=owner,
                        item=item,
                        amount=amount,
                        verified=verified,
                        reported_at=now,
                        delivered_at=now - timedelta(hours=hours),
                        state="open",
                    )
                )
    return {"token": token, "expires_at": (now + TTL).isoformat()}
