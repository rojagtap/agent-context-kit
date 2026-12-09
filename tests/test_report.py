"""Synthetic accounting regressions adapted from the source logmetrics tests."""
import collections
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from kit.cli import main
from kit import report


class ReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ack-report-")
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def transcript(self, relative, records):
        path = self.home / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in records))
        return path

    def assistant(self, uid, response, timestamp, context, output=10, read=0, write=0, model="model-a"):
        return dict(type="assistant", uuid=uid, timestamp=timestamp, cwd="/projects/example",
                    message=dict(id=response, model=model,
                                 usage=dict(input_tokens=context, output_tokens=output,
                                            cache_read_input_tokens=read, cache_creation_input_tokens=write)))

    def claude(self, records, suffix="main.jsonl"):
        return self.transcript(".claude/projects/encoded/" + suffix, records)

    def codex(self, records, suffix="main.jsonl", sid="session-a", **meta):
        return self.transcript(".codex/sessions/day/" + suffix,
                               [dict(type="session_meta", payload=dict(id=sid, cwd="/projects/example", **meta)),
                                dict(type="turn_context", payload={"model": "model-b"}), *records])

    def usage(self, response, timestamp, usage, thread="session-a"):
        return dict(type="token_usage_record", timestamp=timestamp,
                    payload=dict(thread_id=thread, response_id=response, usage=usage))

    def counter(self, timestamp, total, last=None):
        return dict(type="event_msg", timestamp=timestamp,
                    payload=dict(type="token_count", info=dict(total_token_usage=total, last_token_usage=last)))

    def prices(self):
        return {"model-a": dict(input_per_mtok=2, cache_read_per_mtok=1,
                                cache_write_per_mtok=3, output_per_mtok=4),
                "model-b": dict(input_per_mtok=2, cache_read_per_mtok=1,
                                cache_write_per_mtok=3, output_per_mtok=4)}

    def call(self, *args):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = main(["report", *args])
        return code, output.getvalue(), errors.getvalue()

    def snapshot(self):
        return {str(path.relative_to(self.home)): (path.read_bytes(), path.stat().st_mtime_ns)
                for path in self.home.rglob("*") if path.is_file()}

    def test_both_shapes_duplicates_malformed_and_session_copies(self):
        records = [self.assistant("a", "r1", "2026-01-01T00:00:00Z", 100, 10, 20, 30),
                   self.assistant("b", "r1", "2026-01-01T00:00:01Z", 100, 20, 20, 30)]
        first = self.claude(records)
        self.claude(records, "copy.jsonl")
        with first.open("ab") as stream:
            stream.write(b"not-json\n[]\n")
        row = self.usage("r2", "2026-01-01T00:00:00Z",
                         dict(input_tokens=1000, cached_input_tokens=800, cache_write_input_tokens=150, output_tokens=20))
        self.codex([row, row])
        self.codex([row, row], "copy.jsonl")
        before = self.snapshot()
        data = report.build_report(self.home)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(data["totals"], dict(sessions=2, api_responses=2, input_tokens=150,
                                              cache_read_tokens=820, cache_write_tokens=180,
                                              output_tokens=40, total_tokens=1190))
        self.assertEqual(data["cold_start_median_tokens"], 575)
        self.assertEqual(data["quality"]["malformed_lines"], 1)
        self.assertEqual(data["quality"]["non_object_records"], 1)
        self.assertGreater(data["quality"]["copied_history_records_skipped"], 0)

    def test_copied_response_with_new_uuids_and_session_id(self):
        self.claude([self.assistant("a", "r1", "2026-01-01T00:00:00Z", 100)])
        self.claude([self.assistant("b", "r1", "2026-01-01T00:00:00Z", 100)], "copy.jsonl")
        row = self.usage("r2", "2026-01-01T00:00:00Z", {"input_tokens": 100})
        self.codex([row])
        row["payload"]["thread_id"] = "session-copy"
        self.codex([row], "copy.jsonl", sid="session-copy")
        data = report.build_report(self.home)
        self.assertEqual(data["totals"]["sessions"], 2)
        self.assertEqual(data["totals"]["api_responses"], 2)
        self.assertEqual(data["quality"]["copied_response_ids_skipped"], 2)

    def test_codex_precise_and_counter_fallback(self):
        usage = dict(input_tokens=1000, cached_input_tokens=800, cache_write_input_tokens=150, output_tokens=20)
        newer = dict(input_tokens=2200, cached_input_tokens=1800, cache_write_input_tokens=300, output_tokens=50)
        self.codex([self.usage("r", "2026-01-01T00:00:00Z", usage),
                    self.counter("2026-01-01T00:00:01Z", usage, usage),
                    self.counter("2026-01-01T00:00:02Z", usage),
                    self.counter("2026-01-01T00:00:03Z", newer)])
        data = report.build_report(self.home)
        self.assertEqual(data["totals"], dict(sessions=1, api_responses=2, input_tokens=100,
                                              cache_read_tokens=1800, cache_write_tokens=300,
                                              output_tokens=50, total_tokens=2250))
        self.assertEqual(data["quality"]["codex_mirrored_counters_skipped"], 1)
        self.assertEqual(data["quality"]["codex_unchanged_counters_skipped"], 1)

    def test_codex_counter_reset_and_copied_counter_file(self):
        records = [self.counter("2026-01-01T00:00:00Z", {"input_tokens": 100, "output_tokens": 10}),
                   self.counter("2026-01-01T00:00:01Z", {"input_tokens": 20, "output_tokens": 3})]
        self.codex(records)
        self.codex(records, "copy.jsonl")
        data = report.build_report(self.home)
        self.assertEqual(data["totals"]["total_tokens"], 133)
        self.assertEqual(data["totals"]["api_responses"], 2)

    def test_codex_fork_identity_excludes_inherited_history(self):
        self.codex([dict(type="session_meta", payload={"id": "root"}),
                    self.usage("parent", "2026-01-01T00:00:00Z", {"input_tokens": 999}, "root"),
                    self.usage("old", "2026-01-01T00:00:00Z", {"input_tokens": 999}, "child"),
                    self.usage("child-r", "2026-01-01T00:01:01Z", {"input_tokens": 20}, "child")],
                   sid="child", session_id="root", parent_thread_id="root", timestamp="2026-01-01T00:01:00Z")
        data = report.build_report(self.home)
        self.assertEqual(data["totals"]["sessions"], 1)
        self.assertEqual(data["totals"]["input_tokens"], 20)

    def test_nested_subagent_and_workflow_journal(self):
        self.claude([self.assistant("a", "r1", "2026-01-01T00:00:00Z", 10)],
                    "main/subagents/workflows/wf-1/agent-a.jsonl")
        self.claude([self.assistant("b", "r2", "2026-01-01T00:00:00Z", 999)],
                    "main/subagents/workflows/wf-1/journal.jsonl")
        data = report.build_report(self.home)
        self.assertEqual(data["totals"]["input_tokens"], 10)
        self.assertEqual(data["quality"]["non_transcript_jsonl_files"], 1)

    def test_idle_cache_writes_and_inclusive_peak_share(self):
        self.claude([self.assistant("a", "r1", "2026-01-01T00:00:00Z", 100, 0, write=10),
                     # Exactly five minutes is not idle.
                     self.assistant("b", "r2", "2026-01-01T00:05:00Z", 100, 0, write=20),
                     dict(type="user", uuid="u1", timestamp="2026-01-01T00:11:00Z", message={}),
                     dict(type="user", uuid="u2", timestamp="2026-01-01T00:17:00Z", message={}),
                     self.assistant("c", "r3", "2026-01-01T00:17:01Z", 399930, 0, write=70)])
        self.claude([self.assistant("d", "r4", "2026-01-01T00:00:00Z", 200, 0)], "small.jsonl")
        data = report.build_report(self.home)
        self.assertEqual(data["cache_writes_after_idle"]["tokens"], 70)
        self.assertAlmostEqual(data["cache_writes_after_idle"]["share"], .7)
        self.assertEqual(data["peak"]["sessions"], 1)
        self.assertAlmostEqual(data["peak"]["spend_share"], 400230 / 400430)
        priced = report.build_report(self.home, prices=self.prices())
        self.assertAlmostEqual(priced["peak"]["spend_share"], .80056 / .80096)

    def test_codex_tool_activity_prevents_false_idle_gap(self):
        self.codex([self.usage("r1", "2026-01-01T00:00:00Z", {"input_tokens": 10}),
                    dict(type="event_msg", timestamp="2026-01-01T00:04:00Z",
                         payload={"type": "item_completed", "item": {"type": "CommandExecution", "id": "tool"}}),
                    self.usage("r2", "2026-01-01T00:08:00Z", {"input_tokens": 10, "cache_write_input_tokens": 5})])
        self.assertEqual(report.build_report(self.home)["cache_writes_after_idle"]["tokens"], 0)

    def test_handoff_hand_computed_prices_on_and_off(self):
        self.claude([self.assistant("a", "r1", "2026-01-01T00:00:00Z", 100, 10)], "small.jsonl")
        self.claude([self.assistant("b", "r2", "2026-01-01T00:00:00Z", 100, 10),
                     self.assistant("c", "r3", "2026-01-01T00:01:00Z", 900, 10)], "large.jsonl")
        data = report.build_report(self.home, peak=400, handoff_tokens=50, prices=self.prices())
        handoff = data["handoff"]
        # Small: 100*2 + 10*4 = 240 / million. Large: (100+900)*2 + 20*4 = 2080 / million.
        # Three chunks: 3*240 + 2*(100 cold + 50 handoff)*2 = 1320 / million.
        self.assertAlmostEqual(handoff["under_mean"], .00024)
        self.assertAlmostEqual(handoff["large_mean"], .00208)
        self.assertAlmostEqual(handoff["estimated_split_spend"], .00132)
        self.assertAlmostEqual(handoff["estimated_saving"], .00076)
        tokens = report.build_report(self.home, peak=400, handoff_tokens=50)
        self.assertEqual(tokens["handoff"]["estimated_split_spend"], 630)
        self.assertEqual(tokens["handoff"]["estimated_saving"], 390)
        self.assertNotIn("cost_usd", json.dumps(tokens))

    def test_handoff_without_small_cohort_is_unavailable(self):
        self.claude([self.assistant("a", "r1", "2026-01-01T00:00:00Z", 400000)])
        data = report.build_report(self.home)
        self.assertIsNone(data["handoff"]["estimated_saving"])
        self.assertEqual(data["peak"]["spend_share"], 1)

    def test_multi_model_session_counts_and_missing_rates(self):
        self.claude([self.assistant("a", "r1", "2026-01-01T00:00:00Z", 100),
                     self.assistant("b", "r2", "2026-01-01T00:01:00Z", 200, model="model-missing")])
        data = report.build_report(self.home, prices=self.prices())
        self.assertEqual(data["totals"]["sessions"], 1)
        self.assertEqual([row["sessions"] for row in data["models"]], [1, 1])
        self.assertIsNone(data["totals"]["cost_usd"])
        self.assertIsNone(data["models"][1]["cost_usd"])
        self.assertIsNone(data["peak"]["spend_share"])

    def test_price_missing_rate_and_one_hour_cache(self):
        row = dict(model="model-a", input_tokens=1000000, cache_read_tokens=0,
                   cache_write_tokens=1000000, output_tokens=0, _write_1h=1000000)
        self.assertEqual(report.price_turn(row, {"model-a": {"input_per_mtok": 2, "cache_write_per_mtok": 3}}), 8)
        self.assertIsNone(report.price_turn(row, {}))
        self.assertIsNone(report.price_turn(row, {"model-a": {"input_per_mtok": 2}}))

    def test_recorded_one_hour_writes_and_unused_price_classes(self):
        row = self.assistant("a", "r1", "2026-01-01T00:00:00Z", 1000000, 0, write=1000000)
        row["message"]["usage"]["cache_creation"] = {"ephemeral_1h_input_tokens": 1000000}
        self.claude([row])
        data = report.build_report(self.home, prices={"model-a": {"input_per_mtok": 2, "cache_write_per_mtok": 3}})
        self.assertEqual(data["totals"]["cost_usd"], 8)
        self.assertEqual(data["totals"]["cache_write_tokens"], 1000000)

    def test_codex_overlapping_cache_is_capped_to_inclusive_input(self):
        self.codex([self.usage("r1", "2026-01-01T00:00:00Z",
                               {"input_tokens": 100, "cached_input_tokens": 120, "cache_write_input_tokens": 30})])
        data = report.build_report(self.home)
        self.assertEqual(data["totals"]["total_tokens"], 100)
        self.assertEqual(data["totals"]["input_tokens"], 0)
        self.assertEqual(data["totals"]["cache_write_tokens"], 0)
        self.assertEqual(data["quality"]["cache_components_exceed_input"], 1)

    def test_handoff_missing_uncached_restart_rate_is_unavailable(self):
        self.claude([self.assistant("a", "r1", "2026-01-01T00:00:00Z", 0, 0, read=100)], "small.jsonl")
        self.claude([self.assistant("b", "r2", "2026-01-01T00:00:00Z", 0, 0, read=400000)])
        data = report.build_report(self.home, prices={"model-a": {"cache_read_per_mtok": 1}})
        self.assertAlmostEqual(data["totals"]["cost_usd"], .4001)
        self.assertIsNone(data["handoff"]["estimated_split_spend"])
        self.assertIsNone(data["handoff"]["estimated_saving"])

    def test_partial_snapshot_line_is_counted_not_fatal(self):
        path = self.claude([self.assistant("a", "r1", "2026-01-01T00:00:00Z", 10)])
        quality = collections.Counter()
        self.assertEqual(list(report.records(path, 5, quality)), [])
        self.assertEqual(quality["malformed_lines"], 1)

    def test_filters_whole_session_generic_cwd_and_rerun_read_only(self):
        records = [self.assistant("a", "r1", "2025-01-01T00:00:00Z", 100),
                   self.assistant("b", "r2", "2026-01-01T00:00:00Z", 200)]
        for row in records:
            row["cwd"] = "/arbitrary/project/nested"
        self.claude(records)
        self.codex([self.usage("r3", "2026-01-01T00:00:00Z", {"input_tokens": 999})])
        before = self.snapshot()
        args = ("--since", "2026-01-01", "--project", "/arbitrary/project", "--format", "json")
        code, output, errors = self.call(*args)
        self.assertEqual((code, errors), (0, ""))
        data = json.loads(output)
        self.assertEqual(data["totals"]["api_responses"], 2)
        self.assertEqual(data["cold_start_median_tokens"], 100)
        self.assertEqual(self.call(*args)[1], output)
        self.assertEqual(self.snapshot(), before)

    def test_byte_snapshot_does_not_read_appends(self):
        path = self.claude([self.assistant("a", "r1", "2026-01-01T00:00:00Z", 10)])
        size = path.stat().st_size
        with path.open("a") as stream:
            stream.write(json.dumps(self.assistant("b", "r2", "2026-01-01T00:01:00Z", 999)) + "\n")
        quality = collections.Counter()
        self.assertEqual(len(list(report.records(path, size, quality))), 1)
        self.assertEqual(quality, {})

    def test_invalid_usage_and_synthetic_records_are_skipped(self):
        bad = self.assistant("a", "r1", "2026-01-01T00:00:00Z", "bad")
        synthetic = self.assistant("b", "r2", "2026-01-01T00:00:00Z", 999, model="<synthetic>")
        self.claude([bad, synthetic, self.assistant("c", "r3", "2026-01-01T00:00:00Z", 10)])
        data = report.build_report(self.home)
        self.assertEqual(data["totals"]["api_responses"], 1)
        self.assertEqual(data["quality"]["malformed_records"], 1)
        self.assertEqual(data["quality"]["synthetic_assistant_records"], 1)

    def test_empty_report_and_cli_prices_text_json(self):
        self.assertEqual(json.loads(self.call("--format", "json")[1])["totals"]["sessions"], 0)
        self.claude([self.assistant("a", "r1", "2026-01-01T00:00:00Z", 100)])
        prices = self.home / "prices.json"
        prices.write_text(json.dumps(self.prices()))
        code, output, errors = self.call("--prices", str(prices), "--format", "json")
        self.assertEqual((code, errors), (0, ""))
        self.assertAlmostEqual(json.loads(output)["totals"]["cost_usd"], .00024)
        self.assertIn("Cost (USD)", self.call("--prices", str(prices))[1])
        text = self.call()[1]
        for section in ("Vendor/model", "Cold-start median", "Peak >=", "Cache writes", "Handoff", "Assumptions:"):
            self.assertIn(section, text)
        self.assertNotIn("USD", text)

    def test_invalid_cli_arguments_and_prices(self):
        for args in (("--since", "not-a-date"), ("--since", "2026-W01-1"), ("--since", "2026-01-01T00:00:00Z"),
                     ("--peak", "0"), ("--handoff-tokens", "-1"), ("--format", "csv")):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as error:
                    self.call(*args)
                self.assertEqual(error.exception.code, 2)
        prices = self.home / "prices.json"
        for invalid in ([], {"model-a": 1}):
            prices.write_text(json.dumps(invalid))
            self.assertEqual(self.call("--prices", str(prices))[0], 2)
        # A bad or missing rate leaves that model unpriced instead of rejecting the file.
        from kit.report import load_prices
        rates = {"input_per_mtok": 1, "cache_read_per_mtok": 1, "cache_write_per_mtok": 1, "output_per_mtok": 1}
        for bad in ({"input_per_mtok": -1}, {"input_per_mtok": float("nan")}, {"input_per_mtok": None}, {}):
            prices.write_text(json.dumps({"model-a": {**rates, **bad} if bad else {}, "model-b": rates}))
            self.assertEqual(set(load_prices(prices)), {"model-b"})


if __name__ == "__main__":
    unittest.main()
