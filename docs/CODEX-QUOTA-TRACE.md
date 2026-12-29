# Codex Quota Trace

A no-network, dependency-free diagnostic for Codex quota and prompt-cache behavior. If your quota usage jumps after returning to a long conversation, start with evidence, not a guess.

## Run
```sh
python3 python/quota_trace.py --days 14 --max-files 100
python3 python/test_quota_trace.py
```

The default reads the newest 100 local JSONL session files under ~/.codex/sessions. Explicit file arguments select only those files. No model calls; no API key. It reads numeric usage, timestamps, and rate-limit snapshots; it does not output prompts, source code, tool results, or local paths. Review the JSON before sharing: aggregate usage and timestamps may still be sensitive.

## What the report means

- Validated request rows: cumulative token counter changes must agree with per-request counts. Repeated snapshots, partial initial counters and divergent/reset counters are excluded.
- Weighted cache ratio: cached input / all input, not an unweighted average of individual requests. Uncached input = input minus cached input.
- Cold-resume candidates: after at least 60 minutes, a session's cache ratio falls from >=80% to <=20% with >=10,000 input tokens.
- Observed quota changes: account-wide percent snapshots in the same quota cycle, with interval length. This is not a per-request attribution or a server-side billing trace. Exact reset timestamps are grouped conservatively; small clock differences can split groups.
- No dollar savings or subscription credit claims. No proof that a particular cache miss violated a provider guarantee.

Start with your busiest sessions. If the report shows high uncached input after re-opening old conversations, compare a small reproducible task in a fresh session and an existing one. Record quality, elapsed time and usage; do not assume a cache miss was avoidable.

## Why this diagnostic exists

Recent user reports describe [persistent-cache misses on resume](https://github.com/openai/codex/issues/70858), [high cached-context consumption](https://github.com/openai/codex/issues/67551) and [long-running subagent cache degradation](https://github.com/openai/codex/issues/69997). These reports are observations, not confirmed root causes. Quota Trace turns local telemetry into a reproducible summary instead of treating issue anecdotes as verified bugs.

## Tests

Six synthetic regression tests: duplicate counting, cold-resume detection, cumulative-vs-last mismatches, partial initial counters and counter resets, quota cycle separation, malformed/nonusage records, and empty input. Run locally without network access.

For teams that want a deeper repository-level investigation, see the existing [agent cost audit scope](https://sravan27.github.io/money-27-proof/agent-cost-leak-audit.html). The diagnostic is free; a paid audit should validate actual workflow outcomes and bills before promising savings.

## New: incident evidence report

For a shareable on-device HTML report, response-ID deduplication, thread-aware cache recovery and reset-window evidence, use [Quota Incident](QUOTA-INCIDENT.md).
