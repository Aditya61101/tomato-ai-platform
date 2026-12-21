# ADR 0001 — Translate public chat requests per deployment

**Status** Accepted in Phase 1.

Keep the OpenAI request contract at the API boundary. Prepare a separate request for each compatible route, with one upstream output-limit parameter. A route that declares interchangeable token limits can accept either public alias. Set `interchangeable_token_limits=false` when a reasoning deployment distinguishes output tokens from a combined reasoning and output budget. Filter incompatible roles, tools, formats, temperature, streaming, usage and output limits before attempts. Keep a requested enabled alias first when compatible and healthy.

Compute cheapest ranking in INR using Decimal. Estimate input as the UTF-8 byte length of the serialized messages, tool definitions and response format divided by four and rounded up. Estimate output from the request limit or a configured default bounded by any deployment maximum. Rank a route with omitted pricing or two zero placeholders after priced candidates. Fastest uses an observed EWMA, then a configured baseline for unmeasured routes, then deterministic priority and alias order. Best-quality ranks descending configured scores, with priority and alias as tie-breakers. Configured quality scores are deployment assumptions. Real evaluation scores can replace them later.

Validate one result per pending tool call ID before requesting continuation. Sign opaque tool metadata with its tenant and originating deployment scope. Accept that metadata only for the signed scope and strip the routing marker before upstream replay. SDK clients should replay the complete tool call, including its `extra_content` extension. Plain function-call histories can use any compatible route. Gemini's streamed calls get stable per-choice indices when its compatible endpoint omits them.

Forwarding the same JSON body to all providers would reject valid requests during fallback. Removing opaque metadata would invalidate provider continuation. Stateless origin binding keeps replay independent of a database session, a conversation lookup, or a specific replica.
