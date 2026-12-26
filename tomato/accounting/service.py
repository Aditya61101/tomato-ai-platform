import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, localcontext
from typing import Literal
from uuid import UUID

from sqlalchemy import Date, cast, func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato.accounting.pricing import cost_inr, estimated_input_tokens
from tomato.contracts.chat import Usage
from tomato.db.keys import Principal
from tomato.db.models import Team
from tomato.db.phase2 import TeamUsageWindow, UsageLedger, UsageReservation
from tomato.gateway.routing.candidates import Candidate
from tomato.runtime import ApiError

ZERO = Decimal(0)
EVALUATOR_SCOPE_LOCK_ID = 501024


async def lock_evaluator_scope(session: AsyncSession) -> None:
    # All evaluator window writers serialize on this PostgreSQL transaction lock.
    await session.execute(select(func.pg_advisory_xact_lock(EVALUATOR_SCOPE_LOCK_ID)))


class BudgetExceeded(ApiError):
    def __init__(self, code: str, message: str):
        super().__init__(429, code, message, "rate_limit_error")


class AccountingUnavailable(ApiError):
    def __init__(self):
        super().__init__(
            503, "accounting_unavailable", "Usage accounting is unavailable.", "server_error"
        )


class ReconciliationConflict(ApiError):
    def __init__(self):
        super().__init__(
            409, "reconciliation_conflict", "Reconciliation conflicts with the recorded usage."
        )


@dataclass(frozen=True, slots=True)
class Settlement:
    state: str
    actual_tokens: int | None = None
    charge_inr: Decimal | None = None
    held_tokens: int = 0
    held_inr: Decimal | None = None


@dataclass(frozen=True, slots=True)
class OperationQuote:
    provider: str
    route: str
    model: str
    input_tokens: int
    output_tokens: int
    input_price: Decimal | None
    output_price: Decimal | None
    currency: str
    kind: Literal["generation", "embedding"] = "generation"


class Accounting:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        timeout: float,
        evaluator_budget_inr: Decimal | None = None,
    ):
        self.sessions = sessions
        self.timeout = timeout
        self.evaluator_budget_inr = evaluator_budget_inr

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncSession]:
        try:
            async with asyncio.timeout(self.timeout), self.sessions.begin() as session:
                yield session
        except (SQLAlchemyError, TimeoutError, OSError):
            raise AccountingUnavailable() from None

    async def reserve(
        self,
        reservation_id: UUID,
        principal: Principal,
        request_id: str,
        attempt: int,
        candidate: Candidate,
        fx_rate: Decimal,
        lease_seconds: float,
    ) -> None:
        route, body = candidate.route, candidate.request
        output_limit = body.max_completion_tokens or body.max_tokens
        if output_limit is None:
            raise AccountingUnavailable()
        await self.reserve_operation(
            reservation_id,
            principal,
            request_id,
            attempt,
            OperationQuote(
                route.provider,
                route.alias,
                route.upstream_model,
                estimated_input_tokens(body),
                output_limit,
                route.input_per_million,
                route.output_per_million,
                route.price_currency,
            ),
            fx_rate,
            lease_seconds,
        )

    async def reserve_operation(
        self,
        reservation_id: UUID,
        principal: Principal,
        request_id: str,
        attempt: int,
        quote: OperationQuote,
        fx_rate: Decimal,
        lease_seconds: float,
    ) -> None:
        fx = fx_rate if quote.currency == "USD" else Decimal(1)
        charge = cost_inr(
            quote.input_tokens, quote.output_tokens, quote.input_price, quote.output_price, fx
        )
        async with self.transaction() as session:
            team = (
                await session.execute(
                    select(Team.active, Team.budget_tokens, Team.budget_inr, Team.is_evaluator)
                    .where(Team.id == principal.team_id)
                    .with_for_update()
                )
            ).one_or_none()
            if team is None or not team.active:
                raise ApiError(401, "invalid_api_key", "A valid team API key is required.")
            # Read after taking the team lock so a waiting writer sees the preceding commit.
            clock = select(func.clock_timestamp().label("now")).cte()
            month = cast(func.date_trunc("month", func.timezone("UTC", clock.c.now)), Date)
            now, window_start, owner, existing_request, existing_attempt, window = (
                await session.execute(
                    select(
                        clock.c.now,
                        month,
                        UsageReservation.team_id,
                        UsageReservation.request_id,
                        UsageReservation.attempt,
                        TeamUsageWindow,
                    )
                    .select_from(clock)
                    .outerjoin(UsageReservation, UsageReservation.id == reservation_id)
                    .outerjoin(
                        TeamUsageWindow,
                        (TeamUsageWindow.team_id == principal.team_id)
                        & (TeamUsageWindow.window_start == month),
                    )
                )
            ).one()
            if owner is not None:
                if (owner, existing_request, existing_attempt) != (
                    principal.team_id,
                    request_id,
                    attempt,
                ):
                    raise AccountingUnavailable()
                return
            if window is None:
                window = TeamUsageWindow(team_id=principal.team_id, window_start=window_start)
                session.add(window)
                await session.flush()
            tokens = quote.input_tokens + quote.output_tokens
            if team.budget_tokens is not None and (
                window.confirmed_tokens
                + window.reserved_tokens
                + window.unconfirmed_tokens
                + tokens
                > team.budget_tokens
            ):
                raise BudgetExceeded(
                    "token_budget_exceeded", "The team's monthly token budget is exhausted."
                )
            with localcontext() as ctx:
                ctx.prec = 64
                if team.budget_inr is not None:
                    if team.budget_inr == 0:
                        raise BudgetExceeded(
                            "inr_budget_exceeded", "The team's monthly INR budget is exhausted."
                        )
                    if charge is None or window.unpriced_attempts:
                        raise BudgetExceeded(
                            "budget_pricing_unavailable",
                            "Verified prices are required to enforce the INR budget.",
                        )
                    if (
                        window.confirmed_inr + window.reserved_inr + window.unconfirmed_inr + charge
                        > team.budget_inr
                    ):
                        raise BudgetExceeded(
                            "inr_budget_exceeded", "The team's monthly INR budget is exhausted."
                        )
                if team.is_evaluator:
                    await lock_evaluator_scope(session)
                    await self.check_evaluator_budget(session, charge)
                window.reserved_tokens += tokens
                window.reserved_inr += charge or ZERO
                window.unpriced_attempts += int(charge is None)
            session.add(
                UsageReservation(
                    id=reservation_id,
                    request_id=request_id,
                    attempt=attempt,
                    team_id=principal.team_id,
                    key_id=principal.key_id,
                    window_start=window_start,
                    provider=quote.provider,
                    route=quote.route,
                    model=quote.model,
                    operation_kind=quote.kind,
                    estimated_input=quote.input_tokens,
                    output_limit=quote.output_tokens,
                    reserved_inr=charge,
                    input_price=quote.input_price,
                    output_price=quote.output_price,
                    currency=quote.currency,
                    fx_to_inr=fx,
                    expires_at=now + timedelta(seconds=lease_seconds),
                )
            )

    async def check_evaluator_budget(self, session: AsyncSession, charge: Decimal | None) -> None:
        limit = self.evaluator_budget_inr
        if limit is None:
            return
        # Sum all windows over the competition lifetime, including old unresolved holds.
        inr, unpriced = (
            await session.execute(
                select(
                    func.coalesce(
                        func.sum(
                            TeamUsageWindow.confirmed_inr
                            + TeamUsageWindow.reserved_inr
                            + TeamUsageWindow.unconfirmed_inr
                        ),
                        ZERO,
                    ),
                    func.coalesce(func.sum(TeamUsageWindow.unpriced_attempts), 0),
                )
                .join(Team, Team.id == TeamUsageWindow.team_id)
                .where(Team.is_evaluator)
            )
        ).one()
        if limit == 0:
            raise BudgetExceeded("evaluator_budget_exceeded", "The evaluator INR cap is exhausted.")
        if charge is None or unpriced:
            raise BudgetExceeded(
                "budget_pricing_unavailable", "Verified prices are required for evaluator spend."
            )
        if inr + charge > limit:
            raise BudgetExceeded("evaluator_budget_exceeded", "The evaluator INR cap is exhausted.")

    async def dispatch(self, reservation_id: UUID) -> None:
        async with self.transaction() as session:
            if not await self.lock_reservation_team(session, reservation_id):
                raise AccountingUnavailable()
            # Check expiry after the reservation lock is acquired, including after a lock wait.
            await session.scalar(
                select(UsageReservation.id)
                .where(UsageReservation.id == reservation_id)
                .with_for_update()
            )
            dispatched = await session.scalar(
                update(UsageReservation)
                .where(
                    UsageReservation.id == reservation_id,
                    UsageReservation.state == "reserved",
                    UsageReservation.expires_at > func.clock_timestamp(),
                )
                .values(state="dispatched")
                .returning(UsageReservation.id)
            )
            if dispatched is None:
                raise AccountingUnavailable()

    async def lock_reservation_team(
        self, session: AsyncSession, reservation_id: UUID, team_id: UUID | None = None
    ) -> bool:
        # Lock only the owning team here. Reservation reads/locks use a later statement snapshot.
        query = (
            select(Team.is_evaluator)
            .join(UsageReservation, UsageReservation.team_id == Team.id)
            .where(UsageReservation.id == reservation_id)
            .with_for_update(of=Team)
        )
        if team_id is not None:
            query = query.where(Team.id == team_id)
        is_evaluator = await session.scalar(query)
        if is_evaluator is None:
            return False
        if is_evaluator:
            await lock_evaluator_scope(session)
        return True

    async def lock_reservation(
        self, session: AsyncSession, reservation_id: UUID, team_id: UUID | None = None
    ) -> UsageReservation | None:
        # Every writer locks team before reservation/window rows.
        if not await self.lock_reservation_team(session, reservation_id, team_id):
            return None
        return await session.get(UsageReservation, reservation_id, with_for_update=True)

    async def settle(
        self,
        reservation_id: UUID,
        usage: Usage | None,
        outcome: str,
        *,
        nonbillable: bool = False,
    ) -> Settlement | None:
        async with self.transaction() as session:
            row = await self.lock_reservation(session, reservation_id)
            if row is None:
                return None
            state = (
                "confirmed"
                if usage is not None
                else ("released" if nonbillable or row.state == "reserved" else "unconfirmed")
            )
            return await self.finalize(session, row, state, usage, outcome)

    async def reconcile(
        self,
        team_id: UUID,
        reservation_id: UUID,
        usage: Usage | None,
        evidence_ref: str,
        *,
        charge_inr: Decimal | None = None,
    ) -> Settlement:
        async with self.transaction() as session:
            row = await self.lock_reservation(session, reservation_id, team_id)
            if row is None:
                raise ApiError(404, "reservation_not_found", "Usage reservation not found.")
            if row.state == "confirmed" and row.reserved_inr is None:
                ledger = await session.get(UsageLedger, row.id)
                return await self.reconcile_unpriced_charge(
                    session, row, ledger, usage, evidence_ref, charge_inr
                )
            state = "confirmed" if usage is not None else "released"
            if charge_inr is not None and (row.reserved_inr is not None or usage is None):
                raise ApiError(
                    400,
                    "invalid_reconciliation_charge",
                    "An authoritative charge requires usage and an unpriced reservation.",
                )
            if (
                row.state == "unconfirmed"
                and usage is not None
                and row.reserved_inr is None
                and charge_inr is None
            ):
                raise ApiError(
                    400,
                    "invalid_reconciliation_charge",
                    "Provide the authoritative INR charge when confirming unpriced usage.",
                )
            return await self.finalize(
                session, row, state, usage, "reconciled", evidence_ref, charge_inr
            )

    async def reconcile_unpriced_charge(
        self,
        session: AsyncSession,
        row: UsageReservation,
        ledger: UsageLedger | None,
        usage: Usage | None,
        evidence_ref: str,
        charge_inr: Decimal | None,
    ) -> Settlement:
        if ledger is None or ledger.state != "confirmed":
            raise AccountingUnavailable()
        if usage is not None and (
            usage.prompt_tokens,
            usage.completion_tokens,
            usage.total_tokens,
        ) != (
            ledger.prompt_tokens,
            ledger.completion_tokens,
            ledger.total_tokens,
        ):
            raise ReconciliationConflict()
        if charge_inr is None:
            if (
                usage is not None
                and ledger.evidence_ref == evidence_ref
                and (ledger.charge_inr is None or ledger.charge_evidence_ref is not None)
            ):
                # Replay the original response to a legacy usage-only reconciliation.
                return Settlement("confirmed", ledger.total_tokens)
            if usage is not None and ledger.charge_inr is None and ledger.evidence_ref is None:
                raise ApiError(
                    400, "invalid_reconciliation_charge", "Provide the authoritative INR charge."
                )
            raise ReconciliationConflict()
        if ledger.charge_inr is not None:
            if (ledger.charge_evidence_ref or ledger.evidence_ref, ledger.charge_inr) != (
                evidence_ref,
                charge_inr,
            ):
                raise ReconciliationConflict()
            return settlement(row, ledger)

        window = await session.get(TeamUsageWindow, (row.team_id, row.window_start))
        with localcontext() as ctx:
            ctx.prec = 64
            window.confirmed_inr += charge_inr
        window.unpriced_attempts -= 1
        ledger.charge_inr = charge_inr
        now = await session.scalar(select(func.clock_timestamp()))
        if ledger.evidence_ref is None:
            ledger.evidence_ref = evidence_ref
            ledger.reconciled_at = now
        else:
            ledger.charge_evidence_ref = evidence_ref
            ledger.charge_reconciled_at = now
        return settlement(row, ledger)

    async def finalize(
        self,
        session: AsyncSession,
        row: UsageReservation,
        state: str,
        usage: Usage | None,
        outcome: str,
        evidence_ref: str | None = None,
        authoritative_charge: Decimal | None = None,
    ) -> Settlement:
        ledger = await session.get(UsageLedger, row.id)
        actual = (
            (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens)
            if usage
            else (None, None, None)
        )
        charge = None
        if usage:
            charge = cost_inr(
                usage.prompt_tokens,
                usage.completion_tokens,
                row.input_price,
                row.output_price,
                row.fx_to_inr,
            )
            if authoritative_charge is not None:
                charge = authoritative_charge
        if evidence_ref is not None and row.state != "unconfirmed":
            if not ledger or (
                ledger.evidence_ref,
                ledger.state,
                ledger.prompt_tokens,
                ledger.completion_tokens,
                ledger.total_tokens,
                ledger.charge_inr,
            ) != (evidence_ref, state, *actual, charge):
                raise ReconciliationConflict()
        if ledger is not None and (ledger.state != "unconfirmed" or state == "unconfirmed"):
            return settlement(row, ledger)
        window = TeamUsageWindow
        held_inr = row.reserved_inr or ZERO
        if row.state in ("reserved", "dispatched"):
            changes = {
                window.reserved_tokens: window.reserved_tokens - row.tokens,
                window.reserved_inr: window.reserved_inr - held_inr,
            }
        else:
            changes = {
                window.unconfirmed_tokens: window.unconfirmed_tokens - row.tokens,
                window.unconfirmed_inr: window.unconfirmed_inr - held_inr,
            }
        if state == "confirmed":
            changes[window.confirmed_tokens] = window.confirmed_tokens + usage.total_tokens
            changes[window.confirmed_inr] = window.confirmed_inr + (charge or ZERO)
        elif state == "unconfirmed":
            changes[window.unconfirmed_tokens] = (
                changes.get(window.unconfirmed_tokens, window.unconfirmed_tokens) + row.tokens
            )
            changes[window.unconfirmed_inr] = (
                changes.get(window.unconfirmed_inr, window.unconfirmed_inr) + held_inr
            )
        if row.reserved_inr is None and (state == "released" or charge is not None):
            changes[window.unpriced_attempts] = window.unpriced_attempts - 1
        await session.execute(
            update(window)
            .where(window.team_id == row.team_id, window.window_start == row.window_start)
            .values(changes)
            .execution_options(synchronize_session=False)
        )
        if ledger is None:
            ledger = UsageLedger(reservation_id=row.id)
            session.add(ledger)
        row.state = ledger.state = state
        ledger.outcome = outcome
        ledger.prompt_tokens, ledger.completion_tokens, ledger.total_tokens = actual
        ledger.charge_inr = charge
        # Reconciliation uses the same database instant for both evidence timestamps.
        now = (
            await session.scalar(select(func.clock_timestamp()))
            if evidence_ref is not None
            else func.clock_timestamp()
        )
        ledger.settled_at = now
        ledger.evidence_ref = evidence_ref
        ledger.reconciled_at = now if evidence_ref else None
        return settlement(row, ledger)

    async def recover_expired(self, limit: int = 100) -> int:
        async with self.transaction() as session:
            expired = list(
                await session.scalars(
                    select(UsageReservation.id)
                    .where(
                        UsageReservation.state.in_(("reserved", "dispatched")),
                        UsageReservation.expires_at <= func.clock_timestamp(),
                    )
                    .order_by(UsageReservation.expires_at)
                    .limit(limit)
                )
            )
        changed = 0
        for identifier in expired:
            async with self.transaction() as session:
                row = await self.lock_reservation(session, identifier)
                if row is None or row.state not in ("reserved", "dispatched"):
                    continue
                now = await session.scalar(select(func.clock_timestamp()))
                if row.expires_at > now:
                    continue
                state = "released" if row.state == "reserved" else "unconfirmed"
                await self.finalize(session, row, state, None, "expired")
                changed += 1
        return changed


def settlement(row: UsageReservation, ledger: UsageLedger) -> Settlement:
    held = row.state == "unconfirmed"
    return Settlement(
        ledger.state,
        ledger.total_tokens,
        ledger.charge_inr,
        row.tokens if held else 0,
        row.reserved_inr if held else None,
    )
