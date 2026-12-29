# Context OS · Quota Incident

**Turn a cache-drop anecdote into a reproducible bug-report packet.** Most usage tools aggregate tokens and estimate costs. Quota Incident is for a different job: finding a first-request cache drop after an observed idle gap, checking whether cache reuse returns, and showing nearby quota readings without claiming that the request caused the charge.

[Open the synthetic demo](quota-incident-demo.html) (download the HTML and open locally if GitHub shows source). All demo data is synthetic.

## Get it

Download this branch as a ZIP, extract it, then run from its root. Python 3.9+; no Python dependencies, login, API key or network access required by the reporter itself.

```bash
python3 python/quota_incident.py --days 14 --max-files 100 --output quota-incident.html
python3 python/quota_incident.py --days 14 --max-files 100 --format markdown --output support-note.md
```

On Windows PowerShell use `py -3` instead of `python3`, if needed. The default reads the newest JSONL files in `~/.codex/sessions`. Supply explicit paths for a different log location (including a WSL export):

```bash
py -3 python/quota_incident.py "C:\\path\\to\\session.jsonl" --format markdown --include-times --output support-note.md
```

Open `quota-incident.html` in your browser; print to PDF if desired. Existing output files are never overwritten. The default does not expose incident UTC times; **`--include-times`** explicitly adds them for reproduction if desired. Review before sharing, even when no times are included.

For personal plans, [OpenAI’s current guidance](https://help.openai.com/en/articles/11369540-using-codex-with-your-chatgpt-plan) says Support cannot investigate unexpectedly early limits or excess credit usage. Use this independent tool for self-diagnosis or a maintainer-ready reproduction, not to seek a quota reversal or determine refunds. Quota percentages in the report are **used**, not remaining.

## What makes the evidence useful

- Modern `token_usage_record` rows use the actual response identifier, globally deduplicated. Conflicting IDs are quarantined. Thread IDs are preferred over shared session IDs to avoid joining separate subagents into a fictitious incident. Old log files fall back to validated cumulative/last-token deltas. Modern and legacy counters are never added together for the same known thread.
- A candidate means a gap of at least 60 minutes, previous cache ≥80%, current cache ≤20%, and at least 10,000 input tokens. Known model/effort changes and observed intervening compaction are excluded. Configuration not recorded is labeled uncertain. The next three same-thread, comparable responses within 15 minutes are checked for recovery.
- Quota readings are grouped by account (if recorded), limit, slot, duration and reset cycle (up to five seconds of reset timestamp drift). Conflicts at identical timestamps are dropped. If older logs lack account ID, readings only associate within the same file. First-to-next readings immediately after a response preserve a real **0% → 17%** reset-window observation instead of dropping zero baselines. Both bracketing and post-response data are labeled. The number of other observed responses is shown; it is a lower bound, not proof of causation.
- Outputs contain numeric counts, known model labels and pseudonymized threads. No raw prompts, message content, source code, tool outputs, file paths, account IDs or response IDs. No automatic upload, subscription invoice estimate or quota cost claim.

## Verification

```bash
python3 -m unittest discover -s python -p 'test_quota*.py' -v
```

19 tests cover old and new parsers, deduplication, mismatches, empty files, conflicting records, thread isolation, configuration and compaction, UTC redaction, separate accounts, nearby reset windows, zero baselines, and recovery. The parser was also exercised against real local response metadata. No private log data is included in this repo.

The incident pattern is observable in public reports such as [#70858](https://github.com/openai/codex/issues/70858) and [#71543](https://github.com/openai/codex/issues/71543); those observations do not establish a provider fault or billable cost. The tool is independent, free and not affiliated with OpenAI.

For engineering teams requiring a deeper workflow-level assessment, Context OS offers a separate [private agent cost audit](https://sravan27.github.io/money-27-proof/agent-cost-leak-audit.html) that includes controlled tests and validation against actual bills where available. This free diagnostic requires neither an account nor purchase.
