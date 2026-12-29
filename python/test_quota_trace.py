import json
import unittest
import datetime as dt
from quota_trace import read_events, summarize
UTC=dt.timezone.utc
def row(hour, minute, accumulated, current, percent, reset=1798704000):
    def tok(v):
        return dict(zip(("input_tokens","cached_input_tokens","output_tokens","reasoning_output_tokens"),v))
    return json.dumps({"timestamp":f"2026-12-29T{hour:02}:{minute:02}:00Z","payload":{"type":"token_count",
      "info":{"total_token_usage":tok(accumulated),"last_token_usage":tok(current)},
      "rate_limits":{"limit_id":"codex","primary":{"used_percent":percent,"window_minutes":300,"resets_at":reset}}}})
class TestTrace(unittest.TestCase):
    def test_duplicate_and_resume(self):
        a=row(8,0,(20000,19800,2,1),(20000,19800,2,1),5)
        b=row(10,0,(40000,20800,4,2),(20000,1000,2,1),9)
        e,s,c=read_events([a,a,b],"S001")
        result=summarize(e,s,c,1)
        self.assertEqual(result["validated_request_rows"],2)
        self.assertEqual(result["cold_resume_candidates"],1)
        self.assertEqual(result["candidate_uncached_input_tokens"],19000)
        self.assertEqual(c["duplicate_usage_rows"],1)
        self.assertEqual(result["quota_windows"][0]["largest_observed_increase_pp"],4)
        self.assertEqual(result["quota_windows"][0]["largest_increase_interval_minutes"],120)
    def test_mismatch_excluded(self):
        a=row(8,0,(20,19,2,0),(20,19,2,0),5)
        b=row(8,1,(40,30,4,0),(15,10,2,0),5)
        e,s,c=read_events([a,b],"S001")
        self.assertEqual(len(e),1)
        self.assertEqual(c["nonmatching_delta_rows"],1)
    def test_partial_initial_and_reset(self):
        a=row(8,0,(100,90,4,0),(20,19,2,0),5)
        b=row(8,1,(10,8,1,0),(10,8,1,0),5)
        c=row(8,2,(20,16,2,0),(10,8,1,0),5)
        e,s,k=read_events([a,b,c],"S001")
        self.assertEqual(len(e),1)
        self.assertEqual(k["initial_partial_counter"],1)
        self.assertEqual(k["counter_resets"],1)
    def test_distinct_quota_cycles(self):
        a=row(8,0,(20,19,2,0),(20,19,2,0),25)
        b=row(8,1,(40,38,4,0),(20,19,2,0),2,1798800000)
        e,s,c=read_events([a,b],"S001")
        result=summarize(e,s,c,1)
        self.assertEqual(len(result["quota_windows"]),2)
        self.assertTrue(all(w["largest_observed_increase_pp"]==0 for w in result["quota_windows"]))
    def test_malformed_and_nonusage_ignored(self):
        e,s,c=read_events(["no json","[]",json.dumps({"payload":{"type":"message","text":"secret"}})],"S001")
        self.assertEqual((e,s),([],[]))
        self.assertEqual(c["invalid_json"],1)
    def test_empty(self):
        result=summarize([],[],{},0)
        self.assertIsNone(result["weighted_cache_pct"])
        self.assertEqual(result["validated_request_rows"],0)
if __name__=="__main__": unittest.main()
