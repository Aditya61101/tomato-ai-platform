from collections import Counter, defaultdict
from decimal import Decimal, localcontext
from statistics import mean

from sqlalchemy import func, select

from tomato.contracts.evaluation import AccountingView, ComparisonView
from tomato.db.evaluation import EvaluationCell
from tomato.db.phase2 import UsageLedger, UsageReservation


async def progress(session, run_ids):
    rows = await session.execute(
        select(EvaluationCell.run_id, EvaluationCell.status, func.count())
        .where(EvaluationCell.run_id.in_(run_ids))
        .group_by(EvaluationCell.run_id, EvaluationCell.status)
    )
    result = defaultdict(dict)
    for id_, status, count in rows:
        result[id_][status] = count
    return result


async def attempts_by_request(session, team_id, cells):
    lookup = defaultdict(list)
    if cells:
        rows = await session.execute(
            select(UsageReservation.request_id, UsageReservation.state, UsageLedger)
            .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(
                UsageReservation.team_id == team_id,
                UsageReservation.request_id.in_([cell.request_id for cell in cells]),
            )
        )
        for request_id, state, entry in rows:
            lookup[request_id].append((state, entry))
    return lookup


def account(requests) -> AccountingView:
    requests = list(requests)
    attempts = [row for rows in requests for row in rows]
    confirmed = [entry for state, entry in attempts if state == "confirmed" and entry is not None]
    charges = [entry.charge_inr for entry in confirmed if entry.charge_inr is not None]
    priced_requests = sum(
        any(
            state == "confirmed" and entry is not None and entry.charge_inr is not None
            for state, entry in rows
        )
        for rows in requests
    )
    counts = Counter(state for state, _ in attempts)
    with localcontext() as ctx:
        ctx.prec = 64
        confirmed_inr = (
            sum(charges, Decimal(0))
            if charges or (attempts and len(attempts) == counts["released"])
            else None
        )
        average = confirmed_inr / priced_requests if priced_requests else None
    return AccountingView(
        attempts=len(attempts),
        confirmed_attempts=len(confirmed),
        unconfirmed_attempts=counts["unconfirmed"],
        outstanding_attempts=counts["reserved"] + counts["dispatched"],
        unpriced_confirmed_attempts=len(confirmed) - len(charges),
        prompt_tokens=sum(entry.prompt_tokens for entry in confirmed) if confirmed else None,
        completion_tokens=sum(entry.completion_tokens for entry in confirmed)
        if confirmed
        else None,
        total_tokens=sum(entry.total_tokens for entry in confirmed) if confirmed else None,
        confirmed_inr=confirmed_inr,
        average_confirmed_inr=average,
    )


def percentile(ordered, fraction):
    if not ordered:
        return None
    rank = (len(ordered) - 1) * fraction
    lower = int(rank)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (rank - lower) * (ordered[upper] - ordered[lower])


def comparison(cells, ledger):
    groups = defaultdict(list)
    for cell in cells:
        groups[cell.prompt_version, cell.model].append(cell)
    result = []
    for (version, alias), group in sorted(groups.items()):
        totals = Counter(cell.status for cell in group)
        success = totals["scored"]
        correct = sum(cell.correct is True for cell in group if cell.status == "scored")
        latency = sorted(cell.latency_ms for cell in group if cell.latency_ms is not None)
        result.append(
            ComparisonView(
                prompt_version=version,
                model=alias,
                expected=len(group),
                completed=success,
                correct=correct,
                incorrect=success - correct,
                failed=totals["failed"],
                indeterminate=totals["indeterminate"],
                cancelled=totals["cancelled"],
                end_to_end_accuracy=correct / len(group),
                successful_response_accuracy=correct / success if success else None,
                execution_success_rate=success / len(group),
                mean_latency_ms=mean(latency) if latency else None,
                p50_latency_ms=percentile(latency, 0.50),
                p95_latency_ms=percentile(latency, 0.95),
                **account(ledger[cell.request_id] for cell in group).model_dump(),
            )
        )
    return result
