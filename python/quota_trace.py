#!/usr/bin/env python3
"""Codex quota trace: local, metadata-only diagnostic. Python 3.9+.
No network, API key, prompt, tool content, session path, or billing estimate in output.
"""
import argparse
import collections
import datetime as dt
import glob
import json
import os
from pathlib import Path

UTC = dt.timezone.utc
FIELDS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")
def timestamp(s):
    try:
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else None
    except (AttributeError, TypeError, ValueError):
        return None

def tokens(v):
    if not isinstance(v, dict): return None
    if not all(k in v for k in FIELDS[:3]): return None
    a = tuple(v.get(k, 0) for k in FIELDS)
    if not all(isinstance(x, int) and not isinstance(x, bool) and x >= 0 for x in a): return None
    return a if a[1] <= a[0] else None

def read_events(lines, sid, since=None):
    counts = collections.Counter()
    events, snapshots = [], []
    prev = None
    prev_record = None
    for line in lines:
        try: rec = json.loads(line)
        except (ValueError, TypeError): 
            counts["invalid_json"] += 1
            continue
        if not isinstance(rec, dict): continue
        payload = rec.get("payload")
        if not isinstance(payload, dict) or payload.get("type") != "token_count": continue
        t = timestamp(rec.get("timestamp"))
        if t is None: 
            counts["invalid_timestamp"] += 1
            continue
        info = payload.get("info") or {}
        if not isinstance(info, dict): continue
        rates = payload.get("rate_limits") or {}
        if isinstance(rates, dict) and (since is None or t >= since):
            for window in ("primary", "secondary"):
                w = rates.get(window) or {}
                if not isinstance(w, dict): continue
                lim = rates.get("limit_id") or "unknown"
                # Treat independent quota windows and cycles separately.
                pct, mins, reset = (w.get(k) for k in ("used_percent","window_minutes","resets_at"))
                if (isinstance(lim,str) and all(isinstance(x,(int,float)) and not isinstance(x,bool) for x in (pct,mins,reset))
                    and 0 <= pct <= 100 and mins > 0 and reset > t.timestamp()):
                    snapshots.append((t, lim, window, int(mins), int(reset), float(pct)))
        total = tokens(info.get("total_token_usage"))
        last = tokens(info.get("last_token_usage"))
        if total is None or last is None:
            counts["invalid_usage"] += 1
            continue
        if prev is not None and total == prev:
            counts["duplicate_usage_rows"] += 1
            continue
        if prev is not None:
            delta = tuple(a-b for a,b in zip(total,prev))
            if any(x < 0 for x in delta):
                counts["counter_resets"] += 1
                prev, prev_record = total, None
                continue
            if delta != last:
                counts["nonmatching_delta_rows"] += 1
                prev, prev_record = total, None
                continue
        elif total != last:
            counts["initial_partial_counter"] += 1
            prev = total
            continue
        prev = total
        if last[0] == 0:
            ratio = None
        else:
            ratio = last[1]/last[0]
        gap = (t-prev_record["time"]).total_seconds()/60 if prev_record else None
        e = {"time":t,"sid":sid,"input":last[0],"cached":last[1],"output":last[2],
             "reasoning":last[3],"cache_ratio":ratio,"gap_minutes":gap,
             "previous_cache_ratio":prev_record["cache_ratio"] if prev_record else None}
        prev_record = e
        if since is None or t >= since: events.append(e)
    return events, snapshots, counts

def summarize(events, snapshots, counts, files):
    inp=sum(e["input"] for e in events)
    cached=sum(e["cached"] for e in events)
    misses=[e for e in events if e["gap_minutes"] is not None and e["gap_minutes"]>=60
            and e["previous_cache_ratio"] is not None and e["previous_cache_ratio"]>=.8
            and e["cache_ratio"] is not None and e["cache_ratio"]<=.2 and e["input"]>=10000]
    examples=[]
    for e in sorted(misses,key=lambda e:e["input"]-e["cached"],reverse=True)[:5]:
        examples.append({"session":e["sid"],"idle_minutes":round(e["gap_minutes"]),
                         "previous_cache_pct":round(100*e["previous_cache_ratio"],1),
                         "current_cache_pct":round(100*e["cache_ratio"],1),
                         "uncached_input":e["input"]-e["cached"]})
    groups=collections.defaultdict(list)
    for row in snapshots: groups[row[1:5]].append((row[0],row[5]))
    windows=[]
    for (lim,slot,minutes,reset), rows in groups.items():
        # Equal timestamps may reflect concurrent captures; omit conflicting readings.
        at=collections.defaultdict(set)
        for t,p in rows: at[t].add(p)
        seq=sorted((t,next(iter(p))) for t,p in at.items() if len(p)==1)
        if not seq: continue
        jumps=[(p-bp,(t-bt).total_seconds()/60) for (bt,bp),(t,p) in zip(seq,seq[1:]) if p>bp]
        windows.append({"limit":lim,"slot":slot,"window_minutes":minutes,
                        "reset_utc":dt.datetime.fromtimestamp(reset,UTC).isoformat(),
                        "observed_first_pct":seq[0][1],"observed_last_pct":seq[-1][1],
                        "largest_observed_increase_pp":round(max((j[0] for j in jumps),default=0),2),
                        "largest_increase_interval_minutes":round(max(jumps,key=lambda j:j[0])[1],2) if jumps else None,
                        "increases_3pp_or_more":sum(j[0]>=3 for j in jumps),
                        "last_snapshot_utc":seq[-1][0].isoformat()})
    windows.sort(key=lambda x:x["last_snapshot_utc"],reverse=True)
    return {"files_scanned":files,"validated_request_rows":len(events),"input_tokens":inp,
            "cached_input_tokens":cached,"uncached_input_tokens":inp-cached,
            "weighted_cache_pct":round(100*cached/inp,2) if inp else None,
            "output_tokens":sum(e["output"] for e in events),
            "reasoning_tokens_in_output_or_separately_reported":sum(e["reasoning"] for e in events),
            "cold_resume_candidates":len(misses),"candidate_uncached_input_tokens":sum(e["input"]-e["cached"] for e in misses),
            "cold_resume_examples":examples,"quota_windows":windows,
            "excluded_or_duplicate_rows":dict(counts),
            "caveats":["Only observed local metadata; not invoices or server-side truth.",
                       "Quota snapshots are account-wide, rounded and asynchronous; no causal per-session attribution. Exact reset timestamps define groups; near-identical reset times may split a window.",
                       "Cold-resume candidates are heuristic (gap >=60 min, previous cache >=80%, new cache <=20%, input >=10k); no proof a cache should survive.",
                       "Cumulative/last token mismatches and counter resets are excluded, not imputed. Cross-file duplicate requests are unverified.",
                       "Reasoning tokens are reported separately, never added to output. No assumptions about subscription pricing."]}
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("files",nargs="*",help="Explicit Codex JSONL session files; default ~/.codex/sessions")
    p.add_argument("--days",type=int,default=14)
    p.add_argument("--max-files",type=int,default=100)
    args=p.parse_args()
    if args.days<1 or args.max_files<1: p.error("days and max-files must be positive")
    files=args.files or sorted(glob.glob(str(Path.home()/".codex/sessions/**/*.jsonl"),recursive=True),
                               key=os.path.getmtime,reverse=True)[:args.max_files]
    files=list(dict.fromkeys(os.path.realpath(f) for f in files))
    since=dt.datetime.now(UTC)-dt.timedelta(days=args.days)
    all_e,all_s,counts=[],[],collections.Counter()
    opened=0
    for n,f in enumerate(files,1):
        try:
            with open(f,encoding="utf-8",errors="replace") as lines:
                e,s,c=read_events(lines,f"S{n:03}",since)
        except OSError:
            counts["unreadable_files"]+=1
            continue
        opened+=1
        counts.update(c); all_e.extend(e); all_s.extend(s)
    print(json.dumps(summarize(all_e,all_s,counts,opened),indent=2))
if __name__=="__main__": main()
