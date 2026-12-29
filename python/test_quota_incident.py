import collections
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest

from quota_incident import analyze, markdown, render_html, scan_file, UTC

DAY = "2026-12-29"
START = dt.datetime(2026, 12, 29, 0, tzinfo=UTC)

def event(kind, at, payload):
    return json.dumps({"type":kind,"timestamp":f"{DAY}T{at}:00Z","payload":payload})

def meta(s="private-session", a="private-account"):
    return event("session_meta","08:00",{"session_id":s,"creator_account_id":a,
        "cwd":"/Users/private-person/private-project","base_instructions":"SENSITIVE_PROMPT"})

def turn(at, t, model="gpt-6.3-astra", effort="high"):
    return event("turn_context",at,{"turn_id":t,"model":model,"effort":effort,
        "cwd":"/Users/private-person/private-project"})

def usage(at, rid, t, cached, model="gpt-6.3-astra", s="private-session", inp=20000):
    return event("token_usage_record", at, {"response_id":rid,"session_id":s,"turn_id":t,"model":model,
        "usage":{"input_tokens":inp,"cached_input_tokens":cached,"output_tokens":10,"reasoning_output_tokens":3,
                 "total_tokens":inp+10}})

def snap(at,pct,reset=1798704000):
    tok = {"input_tokens":20000,"cached_input_tokens":19000,"output_tokens":10,"reasoning_output_tokens":3}
    return event("event_msg",at,{"type":"token_count","info":{"total_token_usage":tok,"last_token_usage":tok},
        "rate_limits":{"limit_id":"codex","primary":{"window_minutes":300,"used_percent":pct,"resets_at":reset}}})

def example():
    return [meta(),turn("08:00","t1"),usage("08:00","response1","t1",19800),
        snap("09:59",5),turn("10:00","t2"),usage("10:00","response2","t2",1000),snap("10:01",9,1798704002),
        usage("10:02","response3","t2",19800)]

class IncidentTests(unittest.TestCase):
    def collect(self, files, start=START, times=False):
        counts=collections.Counter()
        events,snaps,comp=[],[],[]
        with tempfile.TemporaryDirectory() as d:
            for i,rows in enumerate(files):
                path=Path(d)/f"PRIVATE_NAME_{i}.jsonl"
                path.write_text("\n".join(rows), encoding="utf-8")
                e,s,c=scan_file(path,f"file-{i}",counts)
                events.extend(e);snaps.extend(s);comp.extend(c)
        return analyze(events,snaps,comp,counts,start,times)

    def test_modern_dedup_and_quota_drift(self):
        r=self.collect([example(),example()])
        self.assertEqual(r["responses"],3)
        self.assertEqual(r["modern_responses"],3)
        self.assertEqual(r["input_tokens"],60000)
        self.assertEqual(r["incident_candidates"],1)
        e=r["candidates"][0]
        self.assertEqual(e["uncached_input"],19000)
        self.assertEqual(e["current_cache_pct"],5)
        self.assertEqual(e["followup_cache_pct"],99)
        self.assertEqual(r["recovered_candidates"],1)
        self.assertEqual(e["quota_observations"][0]["observed_change_pp"],4)
        self.assertEqual(e["quota_observations"][0]["interval_seconds"],120)
        self.assertEqual(r["exclusions"]["duplicate_response_records"],3)

    def test_quota_other_responses_not_attributed(self):
        other=[meta("other"),turn("10:00","o"),usage("10:00","other-response","o",10000,s="other")]
        r=self.collect([example(),other])
        self.assertEqual(r["candidates"][0]["quota_observations"][0]["other_observed_responses"],1)

    def test_no_cross_account_link(self):
        r=self.collect([example()[:3]+example()[4:6]+example()[7:],
                        [meta("other","different-account"),snap("09:59",5),snap("10:01",40)]])
        self.assertFalse(r["candidates"][0]["quota_observations"])

    def test_zero_baseline_after_resume_and_unknown_account(self):
        rows=[meta(a=None),turn("08:00","t1"),usage("08:00","response1","t1",19800),
              turn("10:00","t2"),usage("10:00","response2","t2",1000),
              snap("10:01",0),snap("10:02",17)]
        r=self.collect([rows])
        q=r["candidates"][0]["quota_observations"][0]
        self.assertEqual(q["before_pct"],0)
        self.assertEqual(q["observed_change_pp"],17)
        self.assertEqual(q["observation"],"first-to-next after response")
        self.assertEqual(q["scope"],"same log file; account unreported")

    def test_unscoped_snapshots_never_cross_files(self):
        r=self.collect([[meta(a=None),turn("08:00","t1"),usage("08:00","a","t1",19800),
            turn("10:00","t2"),usage("10:00","b","t2",1000)],
            [meta(a=None),snap("09:59",0),snap("10:01",17)]])
        self.assertEqual(r["incident_candidates"],1)
        self.assertFalse(r["candidates"][0]["quota_observations"])

    def test_quota_cycles_not_merged(self):
        rows=example()
        rows[6]=snap("10:01",9,1798704060)
        r=self.collect([rows])
        self.assertFalse(r["candidates"][0]["quota_observations"])

    def test_compaction_and_config_changes(self):
        compact=example()
        compact.insert(4,event("compacted","09:30",{"message":"DO_NOT_EXPORT"}))
        r=self.collect([compact])
        self.assertEqual(r["incident_candidates"],0)
        self.assertEqual(r["exclusions"]["candidate_compaction_excluded"],1)
        changed=example()
        changed[4]=turn("10:00","t2",effort="low")
        r=self.collect([changed])
        self.assertEqual(r["incident_candidates"],0)
        self.assertEqual(r["exclusions"]["candidate_config_change_excluded"],1)

    def test_conflicting_response_quarantined(self):
        conflict=[meta(),turn("10:00","t2"),usage("10:00","response2","t2",9999)]
        r=self.collect([example(),conflict])
        self.assertEqual(r["responses"],2)
        self.assertEqual(r["exclusions"]["conflicting_response_ids"],1)

    def test_legacy_no_double_count(self):
        legacy=[meta(),snap("08:00",5)]
        r=self.collect([example(),legacy])
        self.assertEqual(r["legacy_responses"],0)
        self.assertEqual(r["responses"],3)
        self.assertEqual(r["exclusions"]["legacy_rows_in_modern_sessions_excluded"],1)
        r=self.collect([legacy])
        self.assertEqual(r["legacy_responses"],1)

    def test_date_cutoff_uses_pre_period_baseline(self):
        r=self.collect([example()], dt.datetime(2026,12,29,9,30,tzinfo=UTC))
        self.assertEqual(r["responses"],2)
        self.assertEqual(r["incident_candidates"],1)

    def test_report_privacy_and_empty(self):
        r=self.collect([example()+[event("response_item","10:03",{"type":"message","content":"SENSITIVE_CONTENT"})]])
        for rendered in (json.dumps(r),render_html(r),markdown(r)):
            for secret in ("private-session","private-account","response1","PRIVATE_NAME","private-person","SENSITIVE_PROMPT","SENSITIVE_CONTENT","2026-12-29T10:00"):
                self.assertNotIn(secret,rendered)
        self.assertIn("2026-12-29T10:00:00",markdown(self.collect([example()],times=True)))
        empty=self.collect([["bad json","[]"]])
        self.assertEqual(empty["responses"],0)
        self.assertIsNone(empty["cache_pct"])
        self.assertIn("No candidates matched",render_html(empty))

    def test_shared_session_distinct_threads_do_not_create_false_incident(self):
        first=json.loads(usage("08:00","a","t1",19900))
        second=json.loads(usage("10:00","b","t2",100))
        first["payload"]["thread_id"]="worker-one"
        second["payload"]["thread_id"]="worker-two"
        rows=[meta(),turn("08:00","t1"),json.dumps(first),turn("10:00","t2"),json.dumps(second)]
        r=self.collect([rows])
        self.assertEqual(r["sessions"],2)
        self.assertEqual(r["incident_candidates"],0)

    def test_malformed_modern_not_recounted_as_legacy(self):
        r=self.collect([[meta(),event("token_usage_record","08:00",{"response_id":"bad"}),snap("08:01",5)]])
        self.assertEqual(r["responses"],0)
        self.assertEqual(r["exclusions"]["invalid_response_records"],1)

if __name__=="__main__":
    unittest.main()
