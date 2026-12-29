#!/usr/bin/env python3
"""Evidence-first local Codex incident reporting. No network or prompt export."""
import argparse
import bisect
import collections
import datetime as dt
import glob
import html
import json
import math
import os
import re
from pathlib import Path

from quota_trace import read_events, timestamp, tokens, UTC

VERSION = "1.0"
EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
CAVEATS = [
    "Local response records are observations, not billing or server-side telemetry. No claim of a provider defect.",
    "Account quota readings are rounded, asynchronous, and can include activity outside the scanned files or devices.",
    "A candidate is an observed idle gap and cache drop, not proof the prefix was eligible for caching; settings may be unreported.",
    "Compaction is excluded only when observed in the local logs. Gaps, truncation, invalid records, and legacy logs limit completeness.",
    "Input totals include cached input; reasoning tokens are never added to output. No dollar or quota cost estimates.",
]

def safe_model(value):
    if isinstance(value, str) and re.fullmatch(r"(?:gpt|o[1-9]|codex|chatgpt)[a-zA-Z0-9._-]{0,64}", value):
        return value.lower()
    return "unreported"

def safe_effort(value):
    return value if isinstance(value, str) and value in EFFORTS else "unreported"

def identifier(value):
    return value if isinstance(value, str) and value and len(value) < 300 else None

def finite_number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False

def valid_usage(value):
    v = tokens(value)
    if v is None:
        return None
    if "total_tokens" in value and (type(value["total_tokens"]) is not int or value["total_tokens"] != v[0] + v[2]):
        return None
    if v[3] > v[2]:
        return None
    return v

def scan_file(path, fallback, counts):
    # Only retain numeric usage and limited non-content identifiers in memory.
    direct, snapshots, compactions = [], [], []
    contexts = {}
    session, account, provider = fallback, None, None
    modern = False
    with path.open(encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                row = json.loads(line)
            except (ValueError, TypeError):
                counts["invalid_json"] += 1
                continue
            if not isinstance(row, dict):
                continue
            p = row.get("payload")
            if not isinstance(p, dict):
                continue
            kind = row.get("type")
            t = timestamp(row.get("timestamp"))
            if kind == "session_meta":
                session = identifier(p.get("id")) or identifier(p.get("session_id")) or session
                account = identifier(p.get("creator_account_id"))
                provider = identifier(p.get("model_provider"))
            elif kind == "turn_context":
                tid = identifier(p.get("turn_id"))
                if tid:
                    value = (safe_model(p.get("model")), safe_effort(p.get("effort")))
                    if tid not in contexts:
                        contexts[tid] = value
                    elif contexts[tid] != value:
                        contexts[tid] = ("unreported", "unreported")
            elif kind == "compacted" and t:
                compactions.append((session, t))
            elif kind == "token_usage_record":
                modern = True
                usage = valid_usage(p.get("usage"))
                rid = identifier(p.get("response_id"))
                sid = identifier(p.get("thread_id")) or identifier(p.get("session_id")) or session
                if not t or not rid or usage is None:
                    counts["invalid_response_records"] += 1
                    continue
                direct.append(dict(time=t, sid=sid, account=account, quota_scope=("account",account) if account else ("file",fallback), provider=provider, rid=rid,
                    turn=identifier(p.get("turn_id")), model=safe_model(p.get("model")),
                    input=usage[0], cached=usage[1], output=usage[2], reasoning=usage[3],
                    source="response"))
            if t and p.get("type") == "token_count":
                rates = p.get("rate_limits")
                if not isinstance(rates, dict):
                    continue
                limit = identifier(rates.get("limit_id")) or "unknown"
                for slot in ("primary", "secondary"):
                    w = rates.get(slot)
                    if not isinstance(w, dict):
                        continue
                    pct, minutes, reset = (w.get(k) for k in ("used_percent", "window_minutes", "resets_at"))
                    if not all(finite_number(v) for v in (pct, minutes, reset)):
                        continue
                    if not (0 <= pct <= 100 and 0 < minutes <= 100000 and t.timestamp() < reset <= 4102444800):
                        continue
                    snapshots.append((("account",account) if account else ("file",fallback), limit, slot, int(minutes), int(reset), t, float(pct)))
    for e in direct:
        context_model, effort = contexts.get(e.pop("turn"), ("unreported", "unreported"))
        e["effort"] = effort if context_model in ("unreported", e["model"]) else "unreported"
    if modern:
        # Never count the cumulative compatibility events in a modern file as well.
        counts["modern_files"] += 1
        return direct, snapshots, compactions
    counts["legacy_files"] += 1
    with path.open(encoding="utf-8", errors="replace") as f:
        legacy, _, excluded = read_events(f, session)
    for key, count in excluded.items():
        # Invalid JSON was already counted in the metadata pass.
        if key != "invalid_json":
            counts["legacy_" + key] += count
    for e in legacy:
        e.update(account=account, quota_scope=("account",account) if account else ("file",fallback), provider=provider, rid=None, model="unreported",
                 effort="unreported", source="legacy")
    return legacy, snapshots, compactions

def unique_responses(events, counts):
    by_id, conflicted, legacy = {}, set(), {}
    modern_sessions = {e["sid"] for e in events if e["rid"]}
    core = ("sid", "model", "input", "cached", "output", "reasoning")
    for e in events:
        rid = e["rid"]
        if not rid:
            # Exact timestamp+usage+session duplicates only; IDs are unavailable.
            key = (e["sid"], e["time"], e["input"], e["cached"], e["output"], e["reasoning"])
            if key in legacy:
                counts["duplicate_legacy_rows"] += 1
            else:
                legacy[key] = e
            continue
        if rid in conflicted:
            continue
        if rid not in by_id:
            by_id[rid] = e
            continue
        prior = by_id[rid]
        if any(prior[k] != e[k] for k in core) or (prior["account"] and e["account"] and prior["account"] != e["account"]):
            conflicted.add(rid)
            del by_id[rid]
            counts["conflicting_response_ids"] += 1
            continue
        counts["duplicate_response_records"] += 1
        # Keep the first timestamp and only metadata that does not conflict.
        prior["time"] = min(prior["time"], e["time"])
        prior["account"] = prior["account"] or e["account"]
        if prior["account"]:
            prior["quota_scope"] = ("account",prior["account"])
        if prior["effort"] != e["effort"]:
            prior["effort"] = "unreported"
    safe_legacy = [e for e in legacy.values() if e["sid"] not in modern_sessions]
    counts["legacy_rows_in_modern_sessions_excluded"] += len(legacy) - len(safe_legacy)
    return sorted([*by_id.values(), *safe_legacy], key=lambda e: (e["time"], e["sid"]))

def quota_cycles(snapshots, counts):
    # Documented accounts can be joined across files; unknown accounts stay within one file.
    buckets = collections.defaultdict(list)
    for scope, limit, slot, minutes, reset, t, pct in snapshots:
        if scope[0] == "file":
            counts["same_file_unscoped_quota_snapshots"] += 1
        buckets[(scope, limit, slot, minutes)].append((reset, t, pct))
    cycles = []
    for key, rows in buckets.items():
        groups = []
        for reset, t, pct in sorted(rows):
            # Anchor reset groups to the first observed reset to prevent chain-merging.
            if not groups or reset - groups[-1][0] > 5:
                groups.append((reset, []))
            groups[-1][1].append((t, pct))
        for reset, readings in groups:
            at = collections.defaultdict(set)
            for t, pct in readings:
                at[t].add(pct)
            counts["conflicting_quota_timestamps"] += sum(len(v) > 1 for v in at.values())
            ordered = sorted((t, next(iter(p))) for t, p in at.items() if len(p) == 1)
            if ordered:
                cycles.append((key, reset, ordered))
    return cycles

def cache(e):
    return e["cached"] / e["input"] if e["input"] else None

def pct(e):
    v = cache(e)
    return round(v * 100, 2) if v is not None else None

def iso(t):
    return t.astimezone(UTC).isoformat(timespec="seconds")

def quota_near(event, cycles, events):
    result = []
    for (scope, limit, slot, minutes), reset, ordered in cycles:
        if scope != event["quota_scope"]:
            continue
        times = [t for t, _ in ordered]
        index = bisect.bisect_right(times, event["time"])
        before = ordered[index-1] if index > 0 else None
        after = ordered[index] if index < len(ordered) else None
        mode = "bracketing"
        if not (before and after and (event["time"]-before[0]).total_seconds() <= 600
                and (after[0]-event["time"]).total_seconds() <= 600):
            # On a resume into a new quota cycle, the first snapshot may appear
            # just after the response, with no preceding same-cycle reading.
            first = bisect.bisect_left(times, event["time"])
            if first+1 >= len(ordered) or (ordered[first][0]-event["time"]).total_seconds() > 60:
                continue
            before, after = ordered[first], ordered[first+1]
            if (after[0]-before[0]).total_seconds() > 600:
                continue
            mode = "first-to-next after response"
        delta = after[1] - before[1]
        other = sum(e is not event and e["quota_scope"] == scope and before[0] <= e["time"] <= after[0] for e in events)
        result.append(dict(window_minutes=minutes, window=slot,
            limit="codex" if limit == "codex" else "other/unreported",
            scope="observed account" if scope[0]=="account" else "same log file; account unreported",
            observation=mode, before_pct=before[1], after_pct=after[1], observed_change_pp=round(delta, 2),
            interval_seconds=round((after[0] - before[0]).total_seconds()),
            other_observed_responses=other))
    return result

def analyze(events, snapshots, compactions, counts, since, include_times=False):
    events = unique_responses(events, counts)
    periods = collections.defaultdict(list)
    groups = collections.defaultdict(list)
    for s, t in compactions:
        periods[s].append(t)
    for e in events:
        groups[e["sid"]].append(e)
    relevant = [e for e in events if e["time"] >= since]
    active_ids = {e["sid"] for e in relevant}
    aliases = {s: f"S{i:03}" for i, s in enumerate(sorted(active_ids), 1)}
    cycles = quota_cycles(snapshots, counts)
    candidates = []
    for sid, rows in groups.items():
        comp = sorted(set(periods[sid]))
        for i in range(1, len(rows)):
            previous, current = rows[i-1], rows[i]
            gap = (current["time"] - previous["time"]).total_seconds() / 60
            pc, cc = cache(previous), cache(current)
            if current["time"] < since or gap < 60 or current["input"] < 10000 or pc is None or cc is None or pc < .8 or cc > .2:
                continue
            if any(previous["time"] <= t <= current["time"] for t in comp):
                counts["candidate_compaction_excluded"] += 1
                continue
            known_change = any(previous[k] != current[k] and "unreported" not in (previous[k], current[k]) for k in ("model", "effort"))
            if known_change:
                counts["candidate_config_change_excluded"] += 1
                continue
            same_known = all(previous[k] == current[k] and current[k] != "unreported" for k in ("model", "effort"))
            follow = None
            for next_e in rows[i+1:i+4]:
                if (next_e["time"] - current["time"]).total_seconds() > 900:
                    break
                if any(current["time"] <= t <= next_e["time"] for t in comp):
                    break
                if any(current[k] != next_e[k] for k in ("model", "effort")):
                    break
                if cache(next_e) is not None:
                    follow = next_e
                    if cache(next_e) >= .8:
                        break
            item = dict(session=aliases[sid], model=current["model"], effort=current["effort"],
                comparison="same reported model and effort" if same_known else "configuration not fully reported",
                source=current["source"], idle_minutes=round(gap, 1), previous_input=previous["input"],
                previous_cache_pct=pct(previous), current_input=current["input"],
                current_cache_pct=pct(current), uncached_input=current["input"]-current["cached"],
                followup_cache_pct=pct(follow) if follow else None,
                followup_delay_seconds=round((follow["time"]-current["time"]).total_seconds()) if follow else None,
                quota_observations=quota_near(current, cycles, events))
            if include_times:
                item["utc"] = iso(current["time"])
            candidates.append(item)
    candidates.sort(key=lambda e: e["uncached_input"], reverse=True)
    total_input = sum(e["input"] for e in relevant)
    total_cached = sum(e["cached"] for e in relevant)
    return dict(version=VERSION, schema="context-os/quota-incident/v1",
        date_scope="UTC timestamps included" if include_times else "response times omitted",
        observed_span_hours=round((relevant[-1]["time"]-relevant[0]["time"]).total_seconds()/3600,1) if relevant else 0,
        responses=len(relevant), modern_responses=sum(e["source"]=="response" for e in relevant),
        legacy_responses=sum(e["source"]=="legacy" for e in relevant), sessions=len(active_ids),
        input_tokens=total_input, cached_input_tokens=total_cached, uncached_input_tokens=total_input-total_cached,
        cache_pct=round(100*total_cached/total_input, 2) if total_input else None,
        output_tokens=sum(e["output"] for e in relevant),
        incident_candidates=len(candidates), same_reported_configuration=sum(e["comparison"].startswith("same") for e in candidates),
        candidate_uncached_input=sum(e["uncached_input"] for e in candidates),
        recovered_candidates=sum((e["followup_cache_pct"] or 0)>=80 for e in candidates),
        candidates=candidates[:25], exclusions=dict(sorted((k,v) for k,v in counts.items() if v)),
        caveats=CAVEATS)

def fmt(n):
    return "—" if n is None else f"{n:,}"

def markdown(report):
    lines=["# Codex quota incident evidence", "",
        f"Scanned responses: **{fmt(report['responses'])}** ({fmt(report['modern_responses'])} response-ID records; {fmt(report['legacy_responses'])} legacy estimates).",
        f"Weighted cache: **{fmt(report['cache_pct'])}{'%' if report['cache_pct'] is not None else ''}**; uncached input: **{fmt(report['uncached_input_tokens'])}** tokens.",
        f"Cache-drop candidates: **{report['incident_candidates']}** ({report['same_reported_configuration']} same reported model/effort; {report['recovered_candidates']} recovered in next comparable responses).",
        "", "| Session | Gap (min) | Cache before | Cache after | Next observed cache | Uncached input | Configuration |",
        "|---|---:|---:|---:|---:|---:|---|"]
    for e in report["candidates"]:
        label=e["session"] + (" " + e["utc"] if "utc" in e else "")
        lines.append(f"| {label} | {e['idle_minutes']} | {e['previous_cache_pct']}% | {e['current_cache_pct']}% | {fmt(e['followup_cache_pct'])} | {fmt(e['uncached_input'])} | {e['model']} / {e['effort']} ({e['comparison']}) |")
    observations=[]
    for e in report["candidates"]:
        for q in e["quota_observations"]:
            observations.append(f"- {e['session']}: {q['window_minutes']} min {q['window']} window changed {q['observed_change_pp']:+g} pp over {q['interval_seconds']}s ({q['observation']}; {q['scope']}); {q['other_observed_responses']} other observed responses in the interval.")
    lines.extend(["", "## Nearby quota readings (not attributed)", *observations] if observations else ["", "No eligible nearby quota readings were available for these candidates."])
    lines.extend(["", "## Limits", *["- "+x for x in report["caveats"]], "",
        "Generated locally by Context OS Quota Incident. Review before sharing."])
    return "\n".join(lines)+"\n"

def render_html(report):
    esc = lambda x: html.escape(str(x))
    def card(label,value,sub):
        return f'<div class="card"><span>{esc(label)}</span><b>{esc(value)}</b><small>{esc(sub)}</small></div>'
    def bar(label,value):
        width=0 if value is None else max(0,min(100,value))
        return f'<div class="barrow"><span>{esc(label)}</span><div class="track"><i style="width:{width}%"></i></div><strong>{esc(fmt(value))}{"" if value is None else "%"}</strong></div>'
    cards="".join([card("Validated responses",fmt(report["responses"]),f'{report["sessions"]} pseudonymized threads'),
        card("Weighted cache",fmt(report["cache_pct"])+"%" if report["cache_pct"] is not None else "—","Cached input ÷ total input"),
        card("Uncached input",fmt(report["uncached_input_tokens"]),"Tokens, not dollars"),
        card("Candidate incidents",report["incident_candidates"],f'{report["same_reported_configuration"]} same reported configuration')])
    entries=[]
    for e in report["candidates"]:
        notes="".join(f'<li>{esc(q["window_minutes"])} min window: <b>{esc(q["observed_change_pp"])} pp</b> over {esc(q["interval_seconds"])}s; {esc(q["other_observed_responses"])} other observed responses. {esc(q["observation"])} · {esc(q["scope"])}.</li>' for q in e["quota_observations"])
        entries.append(f'<article><div class="incident-head"><div><h3>{esc(e["session"])} · {esc(e["model"])}</h3><p>{esc(e["comparison"])} · effort {esc(e["effort"])} · {esc(e.get("utc","time redacted"))}</p></div><div class="miss"><b>{esc(fmt(e["uncached_input"]))}</b><small>uncached tokens</small></div></div><div class="gap">{esc(e["idle_minutes"])} min observed gap</div>{bar("Before",e["previous_cache_pct"])}{bar("After",e["current_cache_pct"])}{bar("Follow-up",e["followup_cache_pct"])}<p class="muted">Input: {esc(fmt(e["previous_input"]))} → {esc(fmt(e["current_input"]))} tokens.</p><div class="quota"><strong>Nearby account readings · not attributed</strong>{("<ul>"+notes+"</ul>") if notes else "<p>No eligible nearby readings.</p>"}</div></article>')
    if not entries:
        entries.append('<article><h3>No candidates matched</h3><p>That is not proof the quota meter was correct. Check coverage and compare controlled test runs.</p></article>')
    caveats="".join("<li>"+esc(c)+"</li>" for c in report["caveats"])
    metadata="".join(f"<tr><td>{esc(k.replace('_',' '))}</td><td>{esc(fmt(v))}</td></tr>" for k,v in report["exclusions"].items()) or "<tr><td>No exclusions recorded</td><td>0</td></tr>"
    style="""*{box-sizing:border-box}body{margin:0;background:#0b1324;color:#e9eef6;font:15px system-ui,sans-serif}main{max-width:1050px;margin:auto;padding:48px 24px}header{border-bottom:1px solid #30415a;padding-bottom:24px;margin-bottom:24px}h1{font-size:clamp(32px,5vw,52px);letter-spacing:-.045em;line-height:1.05;margin:8px 0 14px}h2{margin:32px 0 14px}h3{margin:0;font-size:19px}.tag{color:#78e3ce;text-transform:uppercase;font-weight:700;letter-spacing:.15em;font-size:11px}p,li,small{color:#aabbd1;line-height:1.5}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px}.card,article{background:#142139;border:1px solid #30415a;border-radius:14px;padding:20px}.card b{font-size:28px;display:block;margin:12px 0;letter-spacing:-.04em}.card span,small{display:block}.card span{color:#aabbd1;font-size:13px}article{margin-bottom:12px}.incident-head{display:flex;justify-content:space-between;gap:15px;align-items:start}.incident-head p{margin:5px 0}.miss{text-align:right}.miss b{font-size:24px;color:#ffcc80}.gap{font-size:13px;color:#78e3ce;margin:14px 0}.barrow{display:grid;grid-template-columns:85px 1fr 65px;gap:10px;align-items:center;margin:9px 0}.track{height:12px;background:#2c3a51;border-radius:8px;overflow:hidden}.track i{display:block;height:100%;background:#78e3ce;border-radius:8px}.barrow:nth-of-type(4) .track i{background:#ffbf77}.barrow strong{text-align:right}.muted{font-size:13px}.quota{padding:12px;background:#0b1324;border-radius:9px}.quota p,.quota li{margin:4px 0;font-size:13px}table{width:100%;border-collapse:collapse}td{padding:9px;border-bottom:1px solid #30415a}td:last-child{text-align:right;color:#78e3ce}footer{margin-top:26px;font-size:12px;color:#93a7c3}@media(max-width:500px){main{padding:24px 12px}.incident-head{flex-direction:column}.miss{text-align:left}}@media print{body{background:white;color:#142139}.card,article,.quota{background:white;border-color:#ddd;color:#142139}p,li,small,.muted,.card span{color:#374151}.tag{color:#14675c}.miss b{color:#834900}.barrow strong{color:#142139}article{break-inside:avoid}td:last-child{color:#14675c}}"""
    return f'<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Context OS · Quota Incident Report</title><style>{style}</style><main><header><div class="tag">Context OS / local evidence</div><h1>Quota Incident Report</h1><p>What the local logs show. Not a billing statement or a claim of provider fault.</p><p>{esc(report["date_scope"])} · {report["modern_responses"]} response-ID records · {report["legacy_responses"]} legacy estimates</p></header><div class="cards">{cards}</div><h2>Largest cache-drop candidates</h2><p>Observed gap ≥60 min, prior cache ≥80%, new cache ≤20%, input ≥10k. Top 25 by uncached input; changes in reported configuration and observed compaction excluded.</p>{"".join(entries)}<h2>Data quality & exclusions</h2><table>{metadata}</table><h2>Interpretation limits</h2><ul>{caveats}</ul><footer>Produced entirely on-device. No prompts, source code, raw IDs or paths exported. Review before sharing.</footer></main></html>'

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("files",nargs="*",help="Explicit JSONL files; default: newest local Codex session files")
    p.add_argument("--days",type=int,default=14)
    p.add_argument("--max-files",type=int,default=100)
    p.add_argument("--format",choices=["json","markdown","html"],default="html")
    p.add_argument("--include-times",action="store_true",help="Include candidate UTC times; omit by default")
    p.add_argument("--output",type=Path,help="Write report to a new file (refuses overwrite)")
    args=p.parse_args()
    if args.days<1 or args.max_files<1:
        p.error("days and max-files must be positive")
    files=args.files or sorted(glob.glob(str(Path.home()/".codex/sessions/**/*.jsonl"),recursive=True),
                                key=os.path.getmtime,reverse=True)[:args.max_files]
    paths=list(dict.fromkeys(Path(f).resolve() for f in files))
    events,snapshots,compactions=[],[],[]
    counts=collections.Counter()
    for i,path in enumerate(paths,1):
        try:
            e,s,c=scan_file(path,f"file-{i}",counts)
        except OSError:
            counts["unreadable_files"]+=1
            continue
        counts["files_opened"]+=1
        events.extend(e);snapshots.extend(s);compactions.extend(c)
    report=analyze(events,snapshots,compactions,counts,dt.datetime.now(UTC)-dt.timedelta(days=args.days),args.include_times)
    if args.format=="json":
        rendered=json.dumps(report,indent=2)+"\n"
    elif args.format=="markdown":
        rendered=markdown(report)
    else:
        rendered=render_html(report)
    if args.output:
        with args.output.open("x",encoding="utf-8") as f:
            f.write(rendered)
    else:
        print(rendered)

if __name__=="__main__":
    main()
