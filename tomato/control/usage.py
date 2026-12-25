from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from typing import Annotated, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import func, or_, select

from tomato.accounting.service import Accounting
from tomato.contracts.chat import Usage
from tomato.db.models import Team
from tomato.db.phase2 import TeamUsageWindow, Trace, TraceAttempt, UsageLedger, UsageReservation
from tomato.runtime import ApiError, sessions

TeamIDs = Annotated[list[UUID] | None, Query(min_length=1, max_length=50)]


def scope_receipt(team_ids: list[UUID] | None) -> dict:
    # Guest callers fail closed against older controls that ignore unknown filters.
    return {"applied_team_ids": team_ids} if team_ids is not None else {}


Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=10_000)]
RequestId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


class Reconciliation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: Literal["confirmed", "nonbillable"]
    usage: Usage | None = None
    evidence_ref: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_.:/-]{1,120}$")]
    charge_inr: Decimal | None = Field(default=None, ge=0, max_digits=50, decimal_places=20)

    @model_validator(mode="after")
    def check_evidence(self) -> Self:
        if self.outcome == "confirmed" and self.usage is None and self.charge_inr is None:
            raise ValueError(
                "Confirmed reconciliation requires actual usage or an authoritative charge."
            )
        if self.outcome == "nonbillable" and (
            self.usage is not None or self.charge_inr is not None
        ):
            raise ValueError("Non-billable reconciliation does not accept usage or a charge.")
        return self


def amount(value: Decimal | None) -> str | None:
    if value is None:
        return None
    rendered = format(value, "f")
    return rendered.rstrip("0").rstrip(".") if "." in rendered else rendered


def time_range(start: datetime | None, end: datetime | None) -> tuple[datetime, datetime]:
    end = end or datetime.now(UTC)
    start = start or end - timedelta(days=1)
    if end <= start or end - start > timedelta(days=31):
        raise ApiError(400, "invalid_time_range", "Use a positive interval no longer than 31 days.")
    return start, end


def trace_payload(trace: Trace) -> dict:
    return {column.name: getattr(trace, column.name) for column in Trace.__table__.columns}


def reservation_payload(row: UsageReservation, entry: UsageLedger | None) -> dict:
    return {
        "reservation_id": row.id,
        "request_id": row.request_id,
        "attempt": row.attempt,
        "provider": row.provider,
        "operation_kind": row.operation_kind,
        "route": row.route,
        "key_id": row.key_id,
        "window_start": row.window_start,
        "state": row.state,
        "created_at": row.created_at,
        "expires_at": row.expires_at,
        "estimated_prompt_tokens": row.estimated_input,
        "output_limit": row.output_limit,
        "reserved_inr": amount(row.reserved_inr),
        "prompt_tokens": entry.prompt_tokens if entry else None,
        "completion_tokens": entry.completion_tokens if entry else None,
        "total_tokens": entry.total_tokens if entry else None,
        "charge_inr": amount(entry.charge_inr) if entry else None,
        "outcome": entry.outcome if entry else None,
        "settled_at": entry.settled_at if entry else None,
        "reconciled_at": entry.reconciled_at if entry else None,
        "evidence_ref": entry.evidence_ref if entry else None,
        "charge_reconciled_at": entry.charge_reconciled_at if entry else None,
        "charge_evidence_ref": entry.charge_evidence_ref if entry else None,
        "pricing": {
            "currency": row.currency,
            "input_per_million": amount(row.input_price),
            "output_per_million": amount(row.output_price),
            "fx_to_inr": amount(row.fx_to_inr),
        },
    }


def register_usage_routes(app, require_admin) -> None:
    router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])

    @router.get("/teams/{team_id}/usage")
    async def team_usage(
        request: Request,
        team_id: UUID,
        window_start: date | None = None,
        limit: Limit = 25,
        offset: Offset = 0,
    ) -> dict:
        if window_start is not None and window_start.day != 1:
            raise ApiError(
                400,
                "invalid_window",
                "The budget window must start on the first UTC day of a month.",
            )
        async with sessions(request)() as session:
            team = await session.get(Team, team_id)
            if team is None:
                raise ApiError(404, "team_not_found", "Team not found.")
            now = await session.scalar(select(func.clock_timestamp()))
            month = window_start or now.astimezone(UTC).date().replace(day=1)
            window = await session.get(TeamUsageWindow, (team_id, month))
            query = (
                select(UsageReservation, UsageLedger)
                .outerjoin(UsageLedger)
                .where(UsageReservation.team_id == team_id, UsageReservation.window_start == month)
                .order_by(UsageReservation.created_at.desc(), UsageReservation.id.desc())
                .limit(limit + 1)
                .offset(offset)
            )
            entries = (await session.execute(query)).all()
            ct, rt, ht = (
                (window.confirmed_tokens, window.reserved_tokens, window.unconfirmed_tokens)
                if window
                else (0, 0, 0)
            )
            ci, ri, hi = (
                (window.confirmed_inr, window.reserved_inr, window.unconfirmed_inr)
                if window
                else (Decimal(0),) * 3
            )
            unpriced = window.unpriced_attempts if window else 0
            with localcontext() as ctx:
                ctx.prec = 64
                remaining_inr = (
                    None
                    if team.budget_inr is None
                    else Decimal(0)
                    if unpriced
                    else max(Decimal(0), team.budget_inr - ci - ri - hi)
                )
            return {
                "team_id": team_id,
                "window_start": month,
                "window_timezone": "UTC",
                "budget_tokens": team.budget_tokens,
                "budget_inr": amount(team.budget_inr),
                "confirmed_tokens": ct,
                "reserved_tokens": rt,
                "unconfirmed_tokens": ht,
                "confirmed_inr": amount(ci),
                "reserved_inr": amount(ri),
                "unconfirmed_inr": amount(hi),
                "unpriced_attempts": unpriced,
                "remaining_tokens": None
                if team.budget_tokens is None
                else max(0, team.budget_tokens - ct - rt - ht),
                "remaining_inr": amount(remaining_inr),
                "attempts": [reservation_payload(*row) for row in entries[:limit]],
                "next_offset": offset + limit
                if len(entries) > limit and offset + limit <= 10_000
                else None,
            }

    @router.post("/teams/{team_id}/usage/{reservation_id}/reconcile")
    async def reconcile(
        request: Request, team_id: UUID, reservation_id: UUID, body: Reconciliation
    ) -> dict:
        service = Accounting(
            sessions(request), request.app.state.settings.accounting_timeout_seconds
        )
        result = await service.reconcile(
            team_id, reservation_id, body.usage, body.evidence_ref, charge_inr=body.charge_inr
        )
        return {
            "reservation_id": reservation_id,
            "state": result.state,
            "total_tokens": result.actual_tokens,
            "charge_inr": amount(result.charge_inr),
        }

    @router.get("/traces")
    async def traces(
        request: Request,
        team_id: UUID | None = None,
        team_ids: TeamIDs = None,
        start: AwareDatetime | None = None,
        end: AwareDatetime | None = None,
        limit: Limit = 25,
        offset: Offset = 0,
    ) -> dict:
        start, end = time_range(start, end)
        query = select(Trace).where(Trace.occurred_at >= start, Trace.occurred_at < end)
        if team_id is not None:
            query = query.where(Trace.team_id == team_id)
        if team_ids is not None:
            query = query.where(Trace.team_id.in_(team_ids))
        query = (
            query.order_by(Trace.occurred_at.desc(), Trace.request_id.desc())
            .limit(limit + 1)
            .offset(offset)
        )
        async with sessions(request)() as session:
            rows = list(await session.scalars(query))
            return {
                **scope_receipt(team_ids),
                "items": [trace_payload(row) for row in rows[:limit]],
                "next_offset": offset + limit
                if len(rows) > limit and offset + limit <= 10_000
                else None,
            }

    @router.get("/traces/{request_id}")
    async def trace(
        request: Request,
        request_id: RequestId,
        team_id: UUID | None = None,
        team_ids: TeamIDs = None,
    ) -> dict:
        query = select(Trace).where(Trace.request_id == request_id)
        if team_id is not None:
            query = query.where(Trace.team_id == team_id)
        if team_ids is not None:
            query = query.where(Trace.team_id.in_(team_ids))
        async with sessions(request)() as session:
            found = await session.scalar(query)
            if found is None:
                raise ApiError(404, "trace_not_found", "Request trace not found.")
            attempts = await session.scalars(
                select(TraceAttempt.evidence)
                .where(TraceAttempt.request_id == request_id)
                .order_by(TraceAttempt.attempt)
            )
            return scope_receipt(team_ids) | trace_payload(found) | {"attempts": list(attempts)}

    @router.get("/metrics")
    async def metrics(
        request: Request,
        team_id: UUID | None = None,
        team_ids: TeamIDs = None,
        start: AwareDatetime | None = None,
        end: AwareDatetime | None = None,
        limit: Limit = 25,
        offset: Offset = 0,
    ) -> dict:
        start, end = time_range(start, end)
        observed = [Trace.occurred_at >= start, Trace.occurred_at < end]
        durable = [UsageReservation.created_at >= start, UsageReservation.created_at < end]
        if team_id is not None:
            observed.append(Trace.team_id == team_id)
            durable.append(UsageReservation.team_id == team_id)
        if team_ids is not None:
            observed.append(Trace.team_id.in_(team_ids))
            durable.append(UsageReservation.team_id.in_(team_ids))
        traffic = select(
            func.count().label("requests"),
            func.coalesce(func.sum(Trace.attempt_count), 0).label("traced_attempts"),
            func.count()
            .filter(or_(Trace.error_code.is_not(None), Trace.http_status >= 400))
            .label("errors"),
            func.count().filter(Trace.fallback).label("fallbacks"),
            func.count().filter(Trace.cache_hit).label("hits"),
            func.count()
            .filter(Trace.details["cache_status"].astext == "exact")
            .label("cache_exact_hits"),
            func.count()
            .filter(Trace.details["cache_status"].astext == "semantic")
            .label("cache_semantic_hits"),
            func.count()
            .filter(Trace.details["cache_status"].astext == "miss")
            .label("cache_misses"),
            func.count()
            .filter(Trace.details["cache_status"].astext == "bypass")
            .label("cache_bypasses"),
            func.count()
            .filter(Trace.error_code.in_(("blocked_topic", "sensitive_structure")))
            .label("guardrail_rejections"),
            func.count()
            .filter(Trace.details["repair"].astext.in_(("attempted", "success", "failed")))
            .label("schema_repairs"),
            func.count()
            .filter(Trace.details["repair"].astext == "success")
            .label("schema_repair_successes"),
            func.percentile_cont(0.5).within_group(Trace.latency_ms).label("p50_ms"),
            func.percentile_cont(0.95).within_group(Trace.latency_ms).label("p95_ms"),
        ).where(*observed)
        spend = (
            select(
                func.count().label("accounting_attempts"),
                func.sum(UsageLedger.charge_inr).label("confirmed_inr"),
                func.sum(UsageLedger.charge_inr)
                .filter(UsageReservation.operation_kind == "embedding")
                .label("embedding_inr"),
                func.sum(UsageLedger.charge_inr)
                .filter(UsageReservation.operation_kind == "generation")
                .label("generation_inr"),
                func.count()
                .filter(UsageLedger.state == "confirmed", UsageLedger.charge_inr.is_(None))
                .label("unpriced_confirmed_attempts"),
                func.count()
                .filter(UsageLedger.state == "unconfirmed")
                .label("unconfirmed_attempts"),
            )
            .select_from(UsageReservation)
            .outerjoin(UsageLedger)
            .where(*durable)
        )
        provider = UsageReservation.provider
        team = UsageReservation.team_id
        trace_teams = (
            select(Trace.team_id, func.count().label("requests"))
            .where(*observed)
            .group_by(Trace.team_id)
            .subquery()
        )
        spend_teams = spend.add_columns(team.label("team_id")).group_by(team).subquery()
        breakdown = (
            select(
                Team.id.label("team_id"),
                func.coalesce(trace_teams.c.requests, 0).label("requests"),
                func.coalesce(spend_teams.c.accounting_attempts, 0).label("accounting_attempts"),
                spend_teams.c.confirmed_inr,
            )
            .outerjoin(trace_teams, Team.id == trace_teams.c.team_id)
            .outerjoin(spend_teams, Team.id == spend_teams.c.team_id)
            .where(or_(trace_teams.c.team_id.is_not(None), spend_teams.c.team_id.is_not(None)))
            .order_by(Team.id)
            .limit(limit + 1)
            .offset(offset)
        )
        async with sessions(request)() as session:
            counts = dict((await session.execute(traffic)).mappings().one())
            total = money_row((await session.execute(spend)).mappings().one())
            providers = (
                (
                    await session.execute(
                        spend.add_columns(provider).group_by(provider).order_by(provider)
                    )
                )
                .mappings()
                .all()
            )
            teams = (await session.execute(breakdown)).mappings().all()
        n = counts["requests"]
        eligible = counts["hits"] + counts["cache_misses"]
        repairs = counts["schema_repairs"]
        return {
            "start": start,
            "end": end,
            **scope_receipt(team_ids),
            **counts,
            **total,
            "error_rate": counts["errors"] / n if n else None,
            "fallback_rate": counts["fallbacks"] / n if n else None,
            "cache_hit_rate": counts["hits"] / n if n else None,
            "eligible_cache_hit_rate": counts["hits"] / eligible if eligible else None,
            "schema_repair_success_rate": counts["schema_repair_successes"] / repairs
            if repairs
            else None,
            "providers": [money_row(row) for row in providers],
            "teams": [money_row(row) for row in teams[:limit]],
            "next_offset": offset + limit
            if len(teams) > limit and offset + limit <= 10_000
            else None,
        }

    app.include_router(router)


def money_row(row) -> dict:
    return {name: amount(value) if name.endswith("_inr") else value for name, value in row.items()}
