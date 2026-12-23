"""Run synthetic support evaluation; live database/provider checks are separate."""

import asyncio
import json
from time import perf_counter

from app.support.service import answer
from app.support.tools import TOOLS
from tests.unit.test_support import CASES, context


async def main() -> None:
    status_matches = reason_matches = fact_matches = tool_matches = fallback_matches = 0
    times = []
    for question, status, changes, reason in CASES:
        ctx = context(status, changes)
        start = perf_counter()
        response = await answer(question, ctx)
        times.append((perf_counter() - start) * 1000)
        status_matches += response.status == status
        reason_matches += response.delay_reason == reason
        fact_matches += response.eta_seconds == changes.get("eta_seconds") and response.grounded
        tool_matches += set(response.tools_used) <= set(TOOLS) and bool(response.tools_used)
        fallback_matches += response.response_mode == "deterministic_fallback"
    n = len(CASES)
    print(
        json.dumps(
            {
                "mode": "synthetic_unit_fixtures_not_live_llm",
                "cases": n,
                "status_matches": status_matches,
                "delay_matches": reason_matches,
                "eta_and_grounding_matches": fact_matches,
                "tool_allowlist_matches": tool_matches,
                "fallback_matches": fallback_matches,
                "render_latency_ms_avg": round(sum(times) / n, 3),
                "render_latency_ms_max": round(max(times), 3),
                "database_unauthorized_disclosures": "not measured by synthetic script",
                "live_llm_unsupported_claims": "not measured by synthetic script",
            },
            indent=2,
        )
    )
    assert status_matches == reason_matches == fact_matches == tool_matches == fallback_matches == n


if __name__ == "__main__":
    asyncio.run(main())
