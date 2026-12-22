from decimal import Decimal, localcontext

from tomato.contracts.chat import ChatRequest


def estimated_input_tokens(request: ChatRequest) -> int:
    # A conservative byte-based estimate plus envelope overhead. It is not a tokenizer bound.
    return (
        len(request.model_dump_json(exclude_none=True).encode("utf-8", errors="surrogatepass"))
        + 16 * len(request.messages)
        + 64
    )


def cost_inr(
    prompt: int,
    completion: int,
    input_price: Decimal | None,
    output_price: Decimal | None,
    fx: Decimal,
) -> Decimal | None:
    if input_price is None or output_price is None or (input_price == 0 and output_price == 0):
        return None
    with localcontext() as ctx:
        ctx.prec = 64
        return (prompt * input_price + completion * output_price) * fx / 1_000_000
