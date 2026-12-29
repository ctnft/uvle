"""V0.3.1 instrumentation: tool grouping per assistant message, workload metrics, read-only metrics view."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from tests.support import needs_ffmpeg
from tests.test_cli_v02 import run
from tests.test_learning import FakeLearner, _LessonCase
from tests.test_v03_acceptance_fixes import snapshot_file
from uvle.ai.runner import ClaudeCodeRunner
from uvle.learning import metrics
from uvle.learning.engine import LearningEngine
from uvle.learning.records import ANSWERS_SCHEMA
from uvle.util.proc import ProcResult, ProcStats


def _read(path):
    return {"type": "tool_use", "name": "Read", "input": {"file_path": path}}


def _proc(events) -> ProcResult:
    lines = [json.dumps({"type": "system", "subtype": "init"})]
    for e in events:
        lines.append(e if isinstance(e, str) else json.dumps(e))
    lines.append(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "",
                             "session_id": "s", "structured_output": {"answers": []},
                             "usage": {"output_tokens": 1}, "num_turns": 4}))
    return ProcResult(0, "\n".join(lines).encode("utf-8"), "", ProcStats(0.1))


def _assistant(mid, *blocks):
    message = {"content": list(blocks)}
    if mid is not None:
        message["id"] = mid
    return {"type": "assistant", "message": message}


class ToolGroupingTests(unittest.TestCase):
    def test_sequential_reads_are_one_request_per_message(self):
        p = _proc([_assistant("m1", _read("frames/a.png")), _assistant("m2", _read("frames/b.png")),
                   _assistant("m3", {"type": "tool_use", "name": "StructuredOutput", "input": {}})])
        r = ClaudeCodeRunner.classify_stream(p, ANSWERS_SCHEMA, Path.cwd())
        self.assertEqual(r.tool_groups, [{"message": 0, "tools": ["Read"]}, {"message": 1, "tools": ["Read"]},
                                         {"message": 2, "tools": ["StructuredOutput"]}])
        g = metrics.grouping_summary(r.tool_groups)
        self.assertEqual((g["read_messages"], g["max_reads_per_message"], g["grouped_read_ratio"]), (2, 1, 0.0))
        self.assertEqual(g["structured_output_requests"], 1)
        self.assertEqual(g["concurrent_execution"], "not observable from CLI output")

    def test_grouped_reads_split_over_events_of_one_message_are_one_group(self):
        # The CLI may emit one event per content block; the message id ties them together.
        p = _proc([_assistant("m1", {"type": "text", "text": "reading"}, _read("frames/a.png")),
                   _assistant("m1", _read("frames/b.png")), _assistant("m1", _read("frames/c.png")),
                   _assistant("m2", _read("frames/d.png")),
                   _assistant("m3", {"type": "text", "text": "done"})])
        r = ClaudeCodeRunner.classify_stream(p, ANSWERS_SCHEMA, Path.cwd())
        self.assertEqual([g["tools"] for g in r.tool_groups], [["Read", "Read", "Read"], ["Read"], []])
        self.assertEqual(r.tool_uses, {"Read": 4})
        self.assertEqual(r.files_read, ["frames/a.png", "frames/b.png", "frames/c.png", "frames/d.png"])
        g = metrics.grouping_summary(r.tool_groups)
        self.assertEqual(g["assistant_messages"], 3)
        self.assertEqual(g["messages_with_tool_requests"], 2)
        self.assertEqual((g["max_reads_per_message"], g["messages_with_multiple_reads"]), (3, 1))
        self.assertEqual((g["mean_reads_per_read_message"], g["grouped_read_ratio"]), (2.0, 0.5))

    def test_missing_ids_and_malformed_lines_do_not_merge_or_break_groups(self):
        p = _proc([_assistant(None, _read("frames/a.png")), "{not json", "plain text line",
                   _assistant(None, _read("frames/b.png")), {"type": "user", "message": {"content": [
                       {"type": "tool_result", "content": "x"}]}}])
        r = ClaudeCodeRunner.classify_stream(p, ANSWERS_SCHEMA, Path.cwd())
        self.assertEqual(r.outcome, "complete")
        self.assertEqual([g["tools"] for g in r.tool_groups], [["Read"], ["Read"]])     # never merged by guess

    def test_calls_without_recorded_grouping_report_none(self):
        self.assertIsNone(metrics.grouping_summary(None))
        self.assertEqual(metrics.grouping_summary([])["read_messages"], 0)


def _call(run_id=1, kind="learn_visual", version="v1", *, turns=4, frames=3, cc=100, cr=300, out=60, inp=2,
          groups=None, followup=False, attempts=1, wall=10.0, prompt_bytes=1000):
    return {"run_id": run_id, "kind": kind, "prompt_version": version, "followup": followup, "attempts": attempts,
            "wall_seconds": wall, "turns": turns,
            "tokens": {"input_tokens": inp, "cache_creation_input_tokens": cc, "cache_read_input_tokens": cr,
                       "output_tokens": out, "thinking_tokens": 5},
            "tool_grouping": metrics.grouping_summary(groups),
            "payload": {"frames": frames, "prompt_bytes": prompt_bytes, "frame_bytes": 0}}


class AggregationTests(unittest.TestCase):
    def test_scope_rows_and_derived_ratios(self):
        calls = [_call(turns=4, frames=3), _call(turns=6, frames=5, followup=True, attempts=2,
                                                 groups=[{"message": 0, "tools": ["Read", "Read"]},
                                                         {"message": 1, "tools": ["Read"]}]),
                 _call(kind="learn_synthesis", version="s1", turns=3, frames=0, cc=50, cr=0, out=40)]
        rows = metrics.aggregate(calls, source_minutes=2.0, accepted_records=4)
        visual = next(r for r in rows if r.get("kind") == "learn_visual")
        self.assertEqual((visual["calls"], visual["followup_calls"], visual["retry_calls"]), (2, 1, 1))
        self.assertEqual((visual["turns"], visual["supplied_frames"]), (10, 8))
        self.assertEqual(visual["turns_per_frame"], 1.25)
        self.assertEqual(visual["cache_read_per_turn"], 60.0)
        self.assertEqual(visual["cache_read_amplification"], 3.0)
        self.assertEqual(visual["cache_reuse"], round(600 / (600 + 200 + 4), 3))
        self.assertEqual(visual["tokens"]["cache_read_input_tokens"], 600)          # categories kept apart
        self.assertNotIn("total_tokens", visual["tokens"])
        self.assertEqual((visual["grouping_recorded_calls"], visual["max_reads_per_message"]), (1, 2))
        self.assertEqual(visual["grouped_read_ratio"], 0.5)
        self.assertEqual(visual["assistant_messages"], 2)                           # only calls that recorded it
        self.assertEqual(visual["per_source_minute"]["calls"], 1.0)
        synth = next(r for r in rows if r.get("kind") == "learn_synthesis")
        self.assertIsNone(synth["turns_per_frame"])
        self.assertIsNone(synth["cache_read_amplification"] if synth["tokens"]["cache_creation_input_tokens"] == 0
                          else None)
        self.assertIsNone(synth["grouped_read_ratio"])                              # not recorded != zero
        per_record = rows[-1]
        self.assertEqual(per_record["accepted_records"], 4)
        self.assertEqual(per_record["cache_read_input_tokens"], 150)

    def test_scopes_separate_runs_and_prompt_versions(self):
        rows = metrics.aggregate([_call(version="v1"), _call(version="v2"), _call(run_id=2, version="v1")],
                                 source_minutes=None, accepted_records=None)
        self.assertEqual([(r["run_id"], r["prompt_version"]) for r in rows], [(1, "v1"), (1, "v2"), (2, "v1")])
        self.assertTrue(all("per_source_minute" not in r for r in rows))


class FileBytesTests(unittest.TestCase):
    def test_hardlinks_count_once_physically(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "a.bin"
            a.write_bytes(b"x" * 1000)
            b = Path(tmp) / "b.bin"
            try:
                os.link(a, b)
            except (OSError, NotImplementedError):
                self.skipTest("hardlinks unsupported here")
            c = Path(tmp) / "c.bin"
            c.write_bytes(b"y" * 10)
            r = metrics.files_bytes([a, b, c, Path(tmp) / "missing"])
            self.assertEqual(r, {"files": 3, "logical_bytes": 2010, "physical_bytes": 1010})


@needs_ffmpeg
class MetricsViewTests(_LessonCase):
    def setUp(self):
        super().setUp()
        self.verify()
        summary = LearningEngine(self.ws, self.episode, domain="test-domain").run(self.runner(FakeLearner()),
                                                                                 self.run_id)
        self.assertEqual(summary["status"], "complete", summary)

    def tree(self):
        base = self.ws.path("episodes")
        return sorted((str(p.relative_to(base)), p.stat().st_size, p.stat().st_mtime_ns)
                      for p in base.rglob("*") if p.is_file())

    def test_report_reproduces_stored_calls(self):
        n_calls = self.ws.store.one("SELECT COUNT(*) AS n FROM ai_calls")["n"]
        data = metrics.report(self.ws, self.episode, run_id=self.run_id)
        self.assertEqual(sum(r["calls"] for r in data["scopes"] if "kind" in r), n_calls)
        kinds = {r["kind"] for r in data["scopes"] if "kind" in r}
        self.assertEqual(kinds, {"learn_visual", "learn_synthesis", "learn_comprehension"})
        visual = next(r for r in data["scopes"] if r.get("kind") == "learn_visual")
        # The fake emits one Read per message without ids: recorded, and never reported as grouped.
        self.assertEqual(visual["grouping_recorded_calls"], visual["calls"])
        self.assertEqual((visual["max_reads_per_message"], visual["grouped_read_ratio"]), (1, 0.0))
        self.assertGreater(visual["supplied_frames"], 0)
        self.assertEqual(data["metrics_version"], metrics.METRICS_VERSION)
        self.assertGreater(data["storage"]["combined"]["logical_bytes"], 0)

    def test_cli_metrics_is_a_view(self):
        path = self.ws.store.path
        self.ws.close()
        before, files = snapshot_file(path), self.tree()
        code, out, err = run("--project-root", str(self.root), "learn", "metrics", "-w", "test-ws", "-e",
                             self.episode, "--json", "--calls")
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertTrue(data["calls"])
        self.assertIn("tool_grouping", data["calls"][0])
        code, out, err = run("--project-root", str(self.root), "learn", "metrics", "-w", "test-ws", "-e",
                             self.episode)
        self.assertEqual(code, 0, err)
        self.assertIn("never summed", out)
        self.assertEqual(snapshot_file(path), before)
        self.assertEqual(self.tree(), files)


if __name__ == "__main__":
    unittest.main()
