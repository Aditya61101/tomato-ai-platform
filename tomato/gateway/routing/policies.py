from decimal import Decimal
from math import ceil

from tomato.contracts.chat import ChatRequest
from tomato.contracts.teams import Policy
from tomato.gateway.providers.config import GatewaySettings
from tomato.gateway.routing.candidates import Candidate


def rank_candidates(
    candidates: list[Candidate],
    policy: Policy,
    request: ChatRequest,
    settings: GatewaySettings,
    observed: dict[str, float],
) -> list[tuple[Candidate, Decimal | float | None]]:
    estimated_input = ceil(
        len(
            request.model_dump_json(
                include={"messages", "tools", "response_format"}, exclude_none=True
            ).encode()
        )
        / 4
    )

    def score(candidate: Candidate) -> Decimal | float | None:
        route = candidate.route
        if policy == "fastest":
            baseline = (
                route.baseline_first_token_ms if request.stream else route.baseline_latency_ms
            )
            return observed.get(candidate.scope, baseline)
        if policy == "best_quality":
            return -route.quality_score if route.quality_score is not None else None
        if (
            route.input_per_million is None
            or route.output_per_million is None
            or (route.input_per_million == 0 and route.output_per_million == 0)
        ):
            return None
        output = request.max_completion_tokens or request.max_tokens
        if output is None:
            output = min(
                settings.unrequested_output_estimate,
                route.max_output_tokens or settings.unrequested_output_estimate,
            )
        conversion = settings.usd_to_inr if route.price_currency == "USD" else Decimal(1)
        return (
            (estimated_input * route.input_per_million + output * route.output_per_million)
            * conversion
            / 1_000_000
        )

    return sorted(
        [(candidate, score(candidate)) for candidate in candidates],
        key=lambda item: (
            item[0].route.alias != request.model,
            item[1] is None,
            item[1] or 0,
            item[0].route.priority,
            item[0].route.alias,
        ),
    )
