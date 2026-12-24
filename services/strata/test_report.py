import json
from pathlib import Path
import unittest

import report


class CompactReport(unittest.TestCase):
    def setUp(self):
        self.events = []
        for case, indices in report.GROUPS.items():
            for i in indices:
                attrs = dict(model=report.ALIAS, case=case, index=i)
                self.events.extend([
                    dict(**attrs, event="start", utc_s=i*4, prompt_sha256=str(i)),
                    dict(**attrs, event="result", utc_s=i*4+3, prompt_tokens=59, completion_tokens=128,
                         waiting_s=.1, acquired_s=.2, ttft_s=.3+.1*i, total_s=3, e2e_tps=128/3,
                         engine=dict(predicted_per_second=100-i, cache_n=0))])
        self.samples = [dict(utc_s=i*.5, gpu_free_mib=1100, host_available_mib=9000, gpu_util_pct=80,
                             cpu_us=500000*i, oom_kills=0, read_mib=i, major_faults=i)
                        for i in range(-1, 82)]
        manifest = json.loads(Path(__file__).with_name("compact.manifest.json").read_text())
        self.samples[0]["system"] = {"strata": {"model_id": manifest["id"], "revision": manifest["version"]}}

    def test_medians_exclude_first_and_preserve_counts(self):
        data = report.summarize(self.events, self.samples)
        self.assertEqual(data["groups"]["short"]["median"]["ttft_s"], .5)
        self.assertEqual(data["groups"]["8k"]["median"]["predicted_per_second"], 92)
        self.assertEqual(data["groups"]["first"]["n"], 1)
        self.assertEqual(data["all_samples"]["container_cpu_cores_avg"], 1)
        self.assertFalse(data["issues"])

    def test_mixed_models_or_missing_samples_refused(self):
        with self.assertRaises(ValueError):
            report.summarize(self.events[:-2], self.samples)
        with self.assertRaises(ValueError):
            report.summarize(self.events, self.samples[2:])
        self.events[-1]["model"] = "other"
        with self.assertRaises(ValueError):
            report.summarize(self.events, self.samples)

    def test_cache_and_resource_warnings(self):
        self.events[5]["engine"]["cache_n"] = 20
        self.samples[2]["gpu_free_mib"] = 900
        data = report.summarize(self.events, self.samples)
        self.assertEqual(len(data["issues"]), 2)
        self.assertEqual(data["all_samples"]["gpu_free_min_mib"], 900)

    def test_mixed_sampler_runs_and_incorrect_revision_are_rejected(self):
        self.samples[8]["system"] = self.samples[0]["system"]
        with self.assertRaisesRegex(ValueError, "sampler session"):
            report.summarize(self.events, self.samples)
        del self.samples[8]["system"]
        self.samples[0]["system"]["strata"]["revision"] = "another revision"
        with self.assertRaisesRegex(ValueError, "revision"):
            report.summarize(self.events, self.samples)

    def test_restart_or_incomplete_reserve_measurement_invalidates_a_run(self):
        broken = [dict(p) for p in self.samples]
        broken[13]["cpu_us"] = 0
        with self.assertRaisesRegex(ValueError, "counter reset"):
            report.summarize(self.events, broken)
        self.samples[13]["gpu_free_mib"] = None
        with self.assertRaisesRegex(ValueError, "reserve"):
            report.summarize(self.events, self.samples)

    def test_optional_gpu_counter_and_memory_events(self):
        for p in self.samples:
            p["gpu_util_pct"] = None
        self.samples[-1].update(oom_kills=1, swap_mib=40)
        data = report.summarize(self.events, self.samples)
        self.assertIsNone(data["all_samples"]["gpu_util_median_pct"])
        self.assertEqual(len(data["issues"]), 2)

    def test_large_gap_at_start_of_request_is_not_hidden(self):
        sparse = [p for p in self.samples if not 0 <= p["utc_s"] < 2.5]
        data = report.summarize(self.events, sparse)
        self.assertEqual(data["issues"], ["0: gap in resource sampling"])

    def test_host_swap_warning_is_separate_from_container_usage(self):
        for i, p in enumerate(self.samples):
            p.update(host_swap_used_mib=1000 + i * 10, swap_mib=0)
        data = report.summarize(self.events, self.samples)
        self.assertEqual(data["all_samples"]["host_swap_peak_mib"], 1820)
        self.assertEqual(data["all_samples"]["container_swap_peak_mib"], 0)
        self.assertEqual(len(data["issues"]), 1)
        self.assertIn("host swap", data["issues"][0])


if __name__ == "__main__":
    unittest.main()
