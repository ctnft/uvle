import unittest

import tests  # noqa: F401
from uvle.evaluation.coverage import compare
from uvle.visual.analysis import Grid, Params, cell_diffs, coverage, detect, select

COLS, ROWS, FPS = 4, 4, 4.0
DARK = (16, 16, 16)
RED, GREEN = (200, 60, 60), (40, 140, 40)        # isoluminant pair (luma ~101.8 vs ~98.8)


def frame(cells: dict[int, tuple[int, int, int]] | None = None, base=DARK) -> bytes:
    out = bytearray()
    for i in range(COLS * ROWS):
        out += bytes((cells or {}).get(i, base))
    return bytes(out)


def grid(frames: list[bytes]) -> Grid:
    return Grid(FPS, COLS, ROWS, frames)


def params(n_frames: int, **kw) -> Params:
    kw.setdefault("baseline_interval", 1000.0)          # isolate detector behaviour from baseline sampling
    kw.setdefault("transcript_guided", False)
    return Params(duration=n_frames / FPS, **kw)


def reasons_at(candidates, ms):
    return {r for c in candidates if c.ms == ms for r in c.reasons}


class DetectorTests(unittest.TestCase):
    def test_isoluminant_colour_change_is_detected_and_flagged(self):
        frames = [frame({5: RED})] * 8 + [frame({5: GREEN})] * 8
        rgb, luma = cell_diffs(frames[0], frames[-1])
        self.assertLess(max(luma), 0.02)                   # a grayscale hash would not see this
        candidates, _, changes, _ = detect(grid(frames), params(len(frames)))
        self.assertTrue(any("colour_change" in c.reasons for c in candidates))
        self.assertTrue(changes and changes[0].colour_only)

    def test_small_annotation_in_one_cell_is_detected(self):
        frames = [frame()] * 8 + [frame({10: (40, 40, 40)})] * 8      # one cell +24 levels: global diff ~0.006
        _, _, changes, _ = detect(grid(frames), params(len(frames)))
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].changed_cells, 1)
        self.assertEqual(changes[0].bbox, [0.5, 0.5, 0.75, 0.75])

    def test_sub_threshold_noise_is_ignored(self):
        frames = [frame()] * 4 + [frame({3: (20, 20, 20)}), frame()] * 6
        _, _, changes, _ = detect(grid(frames), params(len(frames)))
        self.assertEqual(changes, [])

    def test_transient_highlight_captures_its_peak(self):
        frames = [frame()] * 6 + [frame({0: (120, 120, 120)}), frame({0: (230, 230, 230)})] + [frame()] * 8
        candidates, _, changes, _ = detect(grid(frames), params(len(frames)))
        self.assertTrue(any(c.transient for c in changes))
        self.assertIn("transient_peak", reasons_at(candidates, 1750))

    def test_brief_hold_between_motions_is_captured(self):
        # step 1 appears (moving), holds for one frame, then a second step animates in and settles.
        seq = [frame()] * 4
        seq += [frame({1: (60, 60, 60)}), frame({1: (120, 120, 120)})]                   # motion
        seq += [frame({1: (120, 120, 120)})]                                               # 0.25 s hold
        seq += [frame({1: (120, 120, 120), 2: (90, 90, 90)})]                              # motion again
        seq += [frame({1: (120, 120, 120), 2: (180, 180, 180)})] * 6                       # settles
        candidates, _, _, _ = detect(grid(seq), params(len(seq)))
        self.assertIn("brief_hold", reasons_at(candidates, 1500))

    def test_scene_cut_keeps_frames_either_side(self):
        frames = [frame()] * 6 + [frame(base=(200, 200, 200))] * 6
        candidates, scenes, _, _ = detect(grid(frames), params(len(frames)))
        self.assertEqual([ms for ms, _ in scenes], [1500])
        self.assertIn("scene_cut", reasons_at(candidates, 1500))
        self.assertIn("pre_scene_cut", reasons_at(candidates, 1250))


class SelectionTests(unittest.TestCase):
    def test_baseline_duplicates_are_suppressed_but_small_changes_kept(self):
        frames = [frame()] * 12 + [frame({10: (40, 40, 40)})] * 12
        sel = select(grid(frames), params(len(frames), baseline_interval=1.0), [])
        kept = [c.ms for c in sel.retained]
        self.assertIn(0, kept)
        self.assertTrue(any(2900 <= ms <= 3600 for ms in kept), kept)          # the one-cell change
        self.assertTrue(any(reason == "duplicate" for _, reason, _ in sel.suppressed))
        dup_sources = {c.ms for c, reason, _ in sel.suppressed if reason == "duplicate"}
        self.assertIn(1000, dup_sources)                                         # identical to the initial frame

    def test_suppressed_duplicate_reasons_are_inherited(self):
        frames = [frame()] * 12
        cues = [{"id": "CUE-x-1", "start_ms": 900, "end_ms": 1100, "text": "lihat titik 5"}]
        sel = select(grid(frames), params(len(frames), transcript_guided=True, merge_tolerance=0.05), cues)
        self.assertEqual(len(sel.retained), 1)
        self.assertIn("transcript_cue", sel.retained[0].reasons)
        self.assertIn("CUE-x-1", sel.retained[0].cue_ids)

    def test_merge_prefers_visually_motivated_timestamp(self):
        frames = [frame()] * 8 + [frame({5: (200, 200, 200)})] * 8
        cues = [{"id": "CUE-x-1", "start_ms": 3800, "end_ms": 4000, "text": "angka 3"}]
        sel = select(grid(frames), params(len(frames), transcript_guided=True), cues)
        change = next(c for c in sel.retained if "visual_change" in c.reasons)
        self.assertIn("transcript_cue", change.reasons)
        self.assertNotIn(3850, [c.ms for c in sel.retained])

    def test_frame_cap_keeps_highest_priority_and_records_suppressions(self):
        frames = []
        for k in range(10):
            frames += [frame({k % 16: (230, 230, 230)})] * 4
        sel = select(grid(frames), params(len(frames), baseline_interval=0.5, max_frames=3), [])
        self.assertEqual(len(sel.retained), 3)
        self.assertIn(0, [c.ms for c in sel.retained])
        self.assertTrue(any(reason == "frame_cap" for _, reason, _ in sel.suppressed))

    def test_selection_is_deterministic(self):
        frames = [frame({i % 16: (i * 10 % 255, 50, 90)}) for i in range(40)]
        a = select(grid(frames), params(len(frames), baseline_interval=1.0), [])
        b = select(grid(frames), params(len(frames), baseline_interval=1.0), [])
        self.assertEqual([(c.ms, c.reasons) for c in a.retained], [(c.ms, c.reasons) for c in b.retained])


class CoverageTests(unittest.TestCase):
    def test_adaptive_beats_sparse_fixed_sampling_on_short_states(self):
        frames = [frame()] * 8 + [frame({3: (230, 230, 230)})] * 3 + [frame()] * 9   # 0.75 s state at 2.0 s
        g = grid(frames)
        sel = select(g, params(len(frames), baseline_interval=3.0), [])
        report = compare(g, {"fixed_3s": [0, 3000], "adaptive": [c.ms for c in sel.retained]}, 0.035)
        self.assertGreater(report["strategies"]["fixed_3s"]["unrepresented_held_seconds"], 0)
        self.assertEqual(report["strategies"]["adaptive"]["unrepresented_held_seconds"], 0)
        state_cov = coverage(sel.states, [c.ms for c in sel.retained])
        self.assertEqual(state_cov["missed"], [])


if __name__ == "__main__":
    unittest.main()
