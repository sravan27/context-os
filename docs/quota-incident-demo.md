**Synthetic demo only — no real user data.**

# Codex quota incident evidence

Scanned responses: **3** (3 response-ID records; 0 legacy estimates).
Weighted cache: **67.67%**; uncached input: **19,400** tokens.
Cache-drop candidates: **1** (1 same reported model/effort; 1 recovered in next comparable responses).

| Session | Gap (min) | Cache before | Cache after | Next observed cache | Uncached input | Configuration |
|---|---:|---:|---:|---:|---:|---|
| S001 | 120.0 | 99.0% | 5.0% | 99.0 | 19,000 | gpt-6.3-astra / high (same reported model and effort) |

## Nearby quota readings (not attributed)
- S001: 300 min primary window changed +4 pp over 120s (bracketing; observed account); 0 other observed responses in the interval.

## Limits
- Local response records are observations, not billing or server-side telemetry. No claim of a provider defect.
- Account quota readings are rounded, asynchronous, and can include activity outside the scanned files or devices.
- A candidate is an observed idle gap and cache drop, not proof the prefix was eligible for caching; settings may be unreported.
- Compaction is excluded only when observed in the local logs. Gaps, truncation, invalid records, and legacy logs limit completeness.
- Input totals include cached input; reasoning tokens are never added to output. No dollar or quota cost estimates.

Generated locally by Context OS Quota Incident. Review before sharing.
