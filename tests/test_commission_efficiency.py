"""Offline tests. All input logs are temporary and synthetic."""
from __future__ import annotations

import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dev_tools import commission_efficiency as efficiency
from dev_tools.commission_efficiency import analyze_dashboard, analyze_files, main, parse_sorties


FARM = "Scheduler: Start task `GemsFarming`"
RUN = 'Campaign run: event="campaign_main", name=campaign_12_1'
END = "<<< CAMPAIGN END >>>"
START = "[BattleUI] PAUSE"
DONE = "Combat end."
ENTER = "<<< ENTER MAP >>>"


def oil(value):
    return f"[OCR_OIL 0.010s] {value}"


def card(name="A8", expire="2:00:00", genre="urgent_book", status="pending"):
    suffix = f", Expire: {expire}" if expire is not None else ""
    return (f"[Commission] {name} (Genre: {genre}, Status: {status}, "
            f"Duration: 2:00:00{suffix})")


def scan(*cards):
    lines = ["COMMISSION SCAN", "SCAN DAILY", "SCAN URGENT", "SHOWING COMMISSION",
             "Daily commission"]
    if cards:
        lines += ["Urgent commission", *cards]
    return lines + ["[Running] 0/4", FARM]


def sortie(before=100, after=93, run=RUN):
    return [run, "BATTLE_0", oil(before), START, DONE, oil(after), END]


def timed_scan(lines, name="A8", fight=-1, offset=0):
    """Each fixture line is one second. A two-hour book offer lasts ten hours."""
    end = [i for i, text in enumerate(lines) if text == DONE][fight]
    remaining = 36000 - (len(lines) + 3 - end) - 3 + offset
    clock = str(timedelta(seconds=remaining))
    result = scan(card(name, clock))
    result.insert(3, f"[EXPIRE 0.010s] {clock}")
    return result


class TestEfficiency(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.path = self.folder / "2026-12-30_71测试.txt"

    def write(self, lines, path=None, start=datetime(2026, 12, 30, 10)):
        with (path or self.path).open("w", encoding="utf8") as f:
            for index, body in enumerate(lines):
                stamp = (start + timedelta(seconds=index)).isoformat(" ", timespec="milliseconds")
                f.write(f"{stamp} | INFO | {body}\n")

    def analyze(self, lines):
        self.write(lines)
        self.records, self.stats = analyze_files([self.path])
        self.trips = [r for r in self.records if r["record_type"] == "sortie"]
        self.scans = [r for r in self.records if r["record_type"] == "commission_scan"]
        return [r for r in self.records if r["record_type"] == "commission_interval"]

    def interval(self, lines, start=None, end=None):
        rows = self.analyze((start or scan()) + lines + (end or scan(card())))
        self.assertEqual(len(rows), 1)
        return rows[0]

    def test_single_map_and_real_delta(self):
        r = self.interval(sortie(121, 104))
        self.assertTrue(r["valid"])
        self.assertEqual((r["map_name"], r["map_status"]), ("12-1", "single_map"))
        self.assertEqual((r["oil_used_total"], r["confirmed_new_count"]), (27, 1))
        self.assertEqual(self.stats["combat_oil_used_total"], 17)
        self.assertAlmostEqual(r["efficiency"], 10000 / 27)
        self.assertEqual(self.trips[0]["duration_seconds"], 6)
        self.assertEqual(self.trips[0]["oil_before_rule"], "after_first_header")

    def test_two_or_three_maps_including_incomplete_run(self):
        for extra in ([], [RUN.replace("12_1", "16_3")]):
            r = self.interval(sortie() + sortie(run=RUN.replace("12_1", "13_1")) + extra)
            self.assertFalse(r["valid"])
            self.assertEqual(r["map_status"], "map_changed")
            self.assertEqual(len(r["map_names_seen"]), 2 + len(extra))
            self.assertIn("map_changed_between_scans", r["invalid_reasons"])
            self.assertEqual(r["campaign_end_count"], 2)
            self.assertEqual(r["campaign_run_count"], 2 + len(extra))
            self.assertIsNone(r["efficiency"])
            self.assertEqual(self.stats["oil_used_total"], 0)

    def test_same_stage_different_events(self):
        r = self.interval(sortie(run='Campaign run: event="event_a", name=t5')
                          + sortie(run='Campaign run: event="war_archives_b", name=t5'))
        self.assertEqual(r["map_status"], "map_changed")

    def test_missing_run_never_uses_stale_context(self):
        rows = self.analyze(sortie() + scan() + ["CAMPAIGN_16_3"] + sortie()[1:] + scan())
        self.assertEqual(rows[0]["map_status"], "unknown")
        self.assertEqual(rows[0]["campaign_run_count"], 0)
        self.assertEqual(rows[0]["campaign_end_count"], 1)
        self.assertIn("interval_unknown_map", rows[0]["invalid_reasons"])

    def test_legacy_main_and_modern_counter_do_not_double_count(self):
        old = ["CAMPAIGN_16_3", "Count: 0", ENTER] + sortie()[1:]
        new = ["CAMPAIGN_16_3", RUN.replace("12_1", "16_3"), "Count: 1", ENTER] + sortie()[1:]
        row = self.interval(old + new, end=scan())
        self.assertEqual((row["map_name"], row["sortie_count"], row["oil_used_total"]), ("16-3", 2, 34))
        self.assertEqual(analyze_dashboard([self.path])[1]["oil"], 34)

    def test_legacy_event_needs_matching_stage_in_this_task(self):
        origin = "Stage name b3 is from event event_a"
        trip = ["B3", "Count remain: 2", ENTER] + sortie()[1:]
        row = self.interval([origin] + trip + trip)
        self.assertEqual((row["map_name"], row["oil_used_total"]), ("event_a/b3", 34))
        for prefix in ([], [origin, "Scheduler: End task `GemsFarming`"],
                       [origin, "Scheduler: Start task `Event2`"], [origin.replace("b3", "d3")]):
            self.assertEqual(self.interval(prefix + trip)["map_status"], "unknown")
        row = self.interval([origin] + trip + [origin.replace("event_a", "event_b")] + trip)
        self.assertEqual(row["map_status"], "map_changed")

    def test_pre_entry_emotion_delay_and_fleet_change(self):
        for stop in ("Emotion control", "<<< FINDING FLAGSHIP >>>", "<<< FINDING VANGUARD >>>"):
            row = self.interval(sortie() + [RUN, "Count: 1", oil(93), stop] + sortie())
            self.assertTrue(row["valid"])
            self.assertEqual((row["sortie_count"], row["entry_oil_total"], row["oil_used_total"]), (2, 20, 34))
            self.assertEqual(len(self.trips), 2)

    def test_other_stage_cancelled_before_or_after_entry(self):
        main = ["CAMPAIGN_16_3", "Count: 0", ENTER] + sortie()[1:]
        event = ["B3", "Count: 0"]
        delayed = event + ["Delay current task to prevent emotion control in the future",
                           "<<< SCRIPT END >>>", "Emotion control"]
        row = self.interval(delayed + main)
        self.assertEqual((row["map_name"], row["oil_used_total"]), ("16-3", 17))
        row = self.interval(main + event + [ENTER, "<<< ENTER MAP CANCEL >>>"] + main)
        self.assertIn("sortie_incomplete", row["invalid_reasons"])
        self.assertIsNone(row["inferred_oil"])

    def test_pre_entry_change_breaks_oil_continuity(self):
        missing = [RUN, ENTER, "BATTLE_0", oil(200), START, END]
        change = [RUN, "<<< FINDING FLAGSHIP >>>"]
        self.write(scan() + missing + change + [RUN, ENTER] + sortie(169, 162)[1:] + scan())
        _, ref, _ = analyze_dashboard([self.path])
        self.assertEqual((ref["runs"], ref["inferred"], ref["estimated"], ref["oil"]), (2, 0, 1, 34))

    def test_preparation_does_not_hide_real_interruptions(self):
        for partial in ([], [ENTER, "Emotion control"], ["BATTLE_0", "<<< FINDING FLAGSHIP >>>"]):
            row = self.interval(sortie() + [RUN] + partial)
            self.assertIn("sortie_incomplete", row["invalid_reasons"])
        self.assertTrue(self.interval([RUN, "<<< FINDING FLAGSHIP >>>", ENTER] + sortie()[1:])["valid"])

    def test_no_sortie(self):
        r = self.interval([oil(123)])
        self.assertEqual(r["map_status"], "unknown")
        self.assertIn("no_complete_sortie", r["invalid_reasons"])
        self.assertIsNone(r["oil_used_total"])
        self.assertIsNone(self.stats["valid_interval_efficiency"])

    def test_external_oil_between_sorties(self):
        r = self.interval(sortie(100, 93) + ["Mail", oil(253), "Reward receive"] + sortie(253, 242))
        self.assertTrue(r["valid"])
        self.assertEqual(r["oil_used_total"], 38)
        self.assertEqual(r["sortie_count"], 2)
        self.assertEqual(self.stats["oil_used_total"], 38)
        self.assertEqual(self.stats["combat_oil_used_total"], 18)
        self.assertEqual(self.stats["entry_oil_total"], 20)

    def test_increase_inside_sortie_including_transient(self):
        for lines in [sortie(100, 101), [RUN, "BATTLE_0", oil(100), oil(110), START, DONE, oil(95), END],
                      [RUN, "BATTLE_0", oil(100), START, DONE, oil(95), oil(97), oil(90), END]]:
            r = self.interval(lines)
            self.assertIn("oil_external_change_suspected", self.trips[0]["oil_reasons"])
            self.assertIn("oil_denominator_unknown", r["invalid_reasons"])
            self.assertFalse(r["valid"])

    def test_missing_before_limit_is_not_balance(self):
        r = self.interval([RUN, "BATTLE_0", "[OCR_OIL_LIMIT 0.01s] 123", START, DONE, oil(91), END])
        self.assertIsNone(self.trips[0]["oil_before"])
        self.assertEqual(self.trips[0]["oil_after"], 91)
        self.assertFalse(r["valid"])

    def test_missing_after_no_borrowing(self):
        r = self.interval([RUN, "BATTLE_0", oil(100), START, DONE, END, oil(97)] + sortie(97, 92))
        self.assertIsNone(self.trips[0]["oil_after"])
        self.assertIn("oil_denominator_unknown", r["invalid_reasons"])
        self.assertEqual(self.trips[1]["oil_used"], 5)
        self.assertIsNone(r["oil_used_total"])

    def test_pre_header_and_latest_after(self):
        r = self.interval([RUN, oil(101), "BATTLE_0", START, DONE, oil(96), oil(92), END, oil(1001)])
        self.assertEqual(r["oil_used_total"], 19)
        self.assertEqual(self.trips[0]["oil_before_rule"], "before_first_header")
        self.assertEqual(self.trips[0]["oil_after"], 92)

    def test_trailing_title_is_not_a_fight(self):
        lines = [RUN, oil(110), ENTER, "BATTLE_0", oil(100), START, DONE, "BATTLE_1",
                 oil(97), START, DONE, "BATTLE_2", "Auto search moving", oil(92), END]
        r = self.interval(lines)
        s = self.trips[0]
        self.assertTrue(r["valid"])
        self.assertEqual((s["battle_headers"], s["combat_end_count"]), (3, 2))
        self.assertEqual([b["oil_used"] for b in s["battles"][:2]], [3, 5])
        self.assertEqual((s["oil_before"], s["oil_after"], s["oil_used"]), (100, 92, 8))
        self.assertEqual(s["entry_oil_used"], 10)
        self.assertEqual(r["oil_used_total"], 18)
        self.assertEqual(r["full_oil_used_total"], 18)

    def test_last_fight_did_start(self):
        r = self.interval(sortie()[:-1] + ["BATTLE_1", oil(93), START, END])
        self.assertFalse(r["valid"])
        self.assertIn("battle_boundary_unclear", self.trips[0]["oil_reasons"])
        self.assertIsNone(self.trips[0]["oil_after"])

    def test_no_fake_final_when_only_a_new_header(self):
        r = self.interval(sortie()[:-2] + ["BATTLE_1", END])
        self.assertFalse(r["valid"])
        self.assertIsNone(self.trips[0]["oil_after"])

    def test_zero_used_or_bad_ocr(self):
        for lines in [sortie(99, 99), sortie(99, 0), sortie("bad", 79), sortie(99, "9x"),
                      [RUN, "BATTLE_0", oil(100), DONE, "BATTLE_1", START, DONE, oil(98), END]]:
            r = self.interval(lines)
            self.assertEqual(self.trips[0]["oil_status"], "invalid")
            self.assertFalse(r["valid"])

    def test_complete_zero_is_valid(self):
        r = self.interval(sortie(), end=scan())
        self.assertTrue(r["valid"])
        self.assertEqual(r["efficiency"], 0)
        self.assertEqual(self.stats["oil_used_total"], 17)

    def test_uncertain_zero_and_nonzero_both_separate(self):
        for extra in ([], [card("B", "5:00:00", "urgent_ship")]):
            r = self.interval(sortie(), start=scan(card("A")),
                              end=scan(card("B", "1:59:46"), *extra))
            self.assertEqual(r["confirmed_new_count"], len(extra))
            self.assertEqual(r["uncertain_count"], 1)
            self.assertFalse(r["valid"])
            self.assertIsNone(r["efficiency"])
            self.assertEqual(self.stats["confirmed_new_total"], 0)

    def test_unknown_expiry_and_invalid_card(self):
        for item in (card(expire=None), card(expire="0:00:00"), "[Commission] ? (Invalid)"):
            r = self.interval(sortie(), end=scan(item))
            self.assertEqual(r["uncertain_count"], 1)
            self.assertFalse(r["valid"])

    def test_first_complete_is_baseline_even_after_aborted_scan(self):
        self.assertEqual(self.analyze(["COMMISSION SCAN"] + sortie() + scan(card())), [])
        self.assertFalse(self.scans[0]["scan_complete"])
        self.assertEqual(self.scans[1]["new_urgent_candidates"], [])

    def test_incomplete_scan_does_not_split_interval(self):
        r = self.interval(sortie() + ["COMMISSION SCAN", "SCAN DAILY"] + sortie(92, 87),
                          start=scan(card()), end=scan(card(expire="1:59:36")))
        self.assertEqual(r["sortie_count"], 2)
        self.assertEqual((r["confirmed_new_count"], r["uncertain_count"]), (0, 0))
        self.assertIn("incomplete_scan", r["invalid_reasons"])

    def test_a8_reappears_and_same_deadline_is_not_uncertain(self):
        for expiry,count in [("1:59:30", 0), ("4:00:00", 1)]:
            rows = self.analyze(scan(card()) + sortie() + scan() + sortie(93, 83) + scan(card(expire=expiry)))
            self.assertEqual(rows[-1]["uncertain_count"], 0)
            self.assertEqual(rows[-1]["confirmed_new_count"], count)
            self.assertAlmostEqual(self.stats["valid_interval_efficiency"], count*10000/37)

    def test_filtered_and_popup(self):
        items = [card(genre=g) for g in ("night_oil", "daily_event", "daily_resource", "extra_cube")]
        items.extend(card(status=s, expire=None) for s in ("running", "finished"))
        r = self.interval(sortie() + ["Get urgent commission"] * 4, end=scan(*items))
        self.assertEqual((r["confirmed_new_count"], r["uncertain_count"]), (0, 0))
        self.assertTrue(r["valid"])

    def test_partial_and_orphan_must_not_disappear(self):
        for missing in ([RUN, "BATTLE_0", oil(100)], [END], ["Campaign run: event=bad", END]):
            r = self.interval(sortie() + missing)
            self.assertFalse(r["valid"])
            self.assertIn("oil_denominator_unknown", r["invalid_reasons"])

    def test_sortie_anomaly_does_not_migrate(self):
        lines = sortie()[:-1] + ["GameStuckError: Wait too long", END] + sortie()
        r = self.interval(lines)
        self.assertIn("game_stuck", self.trips[0]["anomaly_flags"])
        self.assertFalse(self.trips[1]["anomaly_flags"])
        self.assertFalse(r["valid"])

    def test_clock_reversal(self):
        self.interval(sortie())
        self.path.write_text(self.path.read_text(encoding="utf8").replace(
            "10:00:09.000", "09:59:59.000"), encoding="utf8")
        self.assertFalse(parse_sorties(self.path)[0].oil_valid)

    def test_cross_file_reset(self):
        self.write(scan(card()))
        second = self.folder / "2026-12-31_71测试.txt"
        self.write(scan(card("B", "7:00:00")), second, datetime(2026, 12, 31))
        for reset,count in ((False,1),(True,0)):
            records, summary = analyze_files([self.path, second], reset)
            self.assertEqual(summary["interval_count"], 0)
            self.assertEqual(summary["observed_new_total"], count)

    def test_auto_search_settlement_after_six_actual_battles(self):
        # Same event sequence as 2026-12-28_71测试 lines 11750-11932.
        stages = [RUN, ENTER]
        for i, v in enumerate([16928, 16925, 16922, 16919, 16914, 16913]):
            stages += [f"BATTLE_{i}", "Auto search moving", oil(v), START,
                       "Auto Search combat execute", DONE]
        stages.extend(["BATTLE_6", "Auto search moving", oil(16910), END])
        r = self.interval(stages)
        self.assertEqual((r["oil_used_total"], r["full_oil_used_total"]), (28, None))
        self.assertEqual(r["entry_oil_total"], 10)
        s = self.trips[0]
        self.assertEqual((s["battle_headers"], s["combat_end_count"]), (7, 6))
        self.assertTrue(s["settlement_header"])

    def test_nonzero_uncertainty_at_baseline(self):
        r = self.interval(sortie(), start=scan(card("A", expire=None)), end=scan(card("B")))
        self.assertEqual(r["confirmed_new_count"], 1)
        self.assertEqual(r["baseline_uncertain_count"], 1)
        self.assertIn("baseline_uncertain", r["invalid_reasons"])
        self.assertIsNone(r["efficiency"])

    def test_entry_is_charged_once_and_raw_ocr_is_independent(self):
        rows = self.analyze(scan() + [RUN, oil(115), ENTER] + sortie()[1:] + scan()
                            + [RUN, ENTER] + sortie(82, 70)[1:] + scan())
        self.assertEqual([s["oil_used"] for s in self.trips], [7, 12])
        self.assertEqual([s["full_oil_used"] for s in self.trips], [22, None])
        self.assertEqual(self.stats["oil_used_total"], 39)
        self.assertEqual(self.stats["combat_oil_used_total"], 19)
        self.assertEqual(self.stats["full_oil_used_total"], 22)
        self.assertEqual(rows[1]["full_efficiency"], None)

    def test_anomalies_stay_in_their_interval(self):
        for problem in ("ConnectionError: device offline", "Account logged out", "Page timeout",
                        "Task call: Restart", "App stop: game"):
            first, second = self.analyze(scan() + sortie() + [problem] + scan() + sortie() + scan())
            self.assertFalse(first["valid"])
            self.assertIn("interval_anomaly", first["invalid_reasons"])
            self.assertTrue(second["valid"])

    def test_explicit_external_action_inside_sortie(self):
        r = self.interval(sortie()[:-2] + ["<<< REWARD RECEIVE >>>", oil(93), END])
        self.assertFalse(r["valid"])
        self.assertIn("oil_external_change_suspected", self.trips[0]["oil_reasons"])

    def test_no_sortie_leak_across_scan(self):
        r = self.interval([RUN, "BATTLE_0", oil(122), START])
        self.assertFalse(r["valid"])
        self.assertEqual(len(self.trips), 1)
        self.assertFalse(self.trips[0]["complete"])
        self.assertEqual(r["map_status"], "unknown")

    def test_2_4_and_12_to_16_normalize(self):
        names = ["2-4"] + [f"{i}-{j}" for i in range(12, 17) for j in range(1, 5)]
        for name in names:
            r = self.interval(sortie(run=RUN.replace("12_1", name.replace("-", "_"))))
            self.assertEqual(r["map_name"], name)
            self.assertTrue(r["valid"])

    def test_cli_paths_and_output(self):
        self.interval(sortie())
        raw = self.path.read_bytes()
        target, summary = self.folder / "full.jsonl", self.folder / "stats.json"
        alias = self.folder / "alias.txt"
        os.link(self.path, alias)
        for out, dest in [(self.path, summary), (target,self.path), (target,target), (alias,summary)]:
            with redirect_stderr(io.StringIO()):
                self.assertEqual(main([str(self.path),"--output",str(out),"--summary",str(dest)]),2)
            self.assertFalse(target.exists())
            self.assertEqual(self.path.read_bytes(), raw)
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main([str(self.path),"--output",str(target),"--summary",str(summary)]),0)
        self.assertEqual(json.loads(summary.read_text(encoding="utf8"))["valid_interval_count"], 1)
        self.assertEqual(len(target.read_text(encoding="utf8").splitlines()),4)

    def test_dashboard_estimates_only_the_missing_sortie(self):
        # Actual logs sometimes return to the map menu without a final Combat end/OCR.
        missing = [RUN, "BATTLE_0", oil(90), START, END]
        lines = scan() + sortie(103, 93)
        lines += timed_scan(lines) + sortie(93, 73) + missing
        self.write(lines + timed_scan(lines, "B"))
        measured, reference, rows = analyze_dashboard([self.path])
        self.assertEqual(measured, analyze_files([self.path])[1])
        self.assertEqual((measured["confirmed_new_total"], measured["oil_used_total"]), (1, 20))
        self.assertEqual(reference["averages"], {"12-1": 25})
        self.assertEqual(reference["sample_counts"], {"12-1": 2})
        self.assertEqual([r["reference_oil"] for r in rows], [20, 55])
        self.assertEqual((reference["intervals"], reference["estimated"]), (2, 1))
        self.assertAlmostEqual(reference["efficiency"], 20000 / 75)
        self.assertIsNone(rows[1]["efficiency"])

    def test_dashboard_matches_only_the_same_map_across_logs(self):
        other = self.folder / "2026-12-31_71测试.txt"
        self.write(scan() + sortie(100, 93) + scan())
        different = RUN.replace("12_1", "13_1")
        lines = scan() + sortie(80, 60, different) + scan() + [RUN, "BATTLE_0", oil(50), START, DONE, END]
        self.write(lines + timed_scan(lines), other)
        alone, ref, rows = analyze_dashboard([other])
        self.assertIsNone(rows[-1]["reference_oil"])
        self.assertIsNone(ref["by_map"]["12-1"]["efficiency"])
        self.assertEqual(ref["efficiency"], 0)
        measured, ref, rows = analyze_dashboard([other, self.path])
        self.assertEqual(measured, analyze_files([self.path, other])[1])
        self.assertEqual(len(rows), 3)
        self.assertEqual(ref["averages"], {"12-1": 17, "13-1": 30})
        self.assertEqual(ref["by_map"]["12-1"]["oil"], 34)
        self.assertAlmostEqual(ref["efficiency"], 10000 / 64)

    def test_dashboard_does_not_estimate_unreliable_intervals(self):
        missing = [RUN, "BATTLE_0", oil(90), START, END]
        for trips, board in [
            (missing[:-1], scan(card())),
            (missing + sortie(run=RUN.replace("12_1", "13_1")), scan(card())),
            (missing, scan(card(expire=None))),
            (missing + ["GameStuckError"], scan(card())),
            (sortie(90, 100), scan(card())),
            ([RUN, "BATTLE_0", START, END], scan(card())),
            ([RUN, "BATTLE_0", oil(90), START, "BATTLE_1", oil(88), START, END], scan(card())),
        ]:
            with self.subTest(trips=trips, board=board):
                self.write(scan() + sortie() + scan() + trips + board)
                measured, ref, rows = analyze_dashboard([self.path])
                self.assertIsNone(rows[-1]["reference_oil"])
                self.assertEqual(ref["estimated"], 0)
                self.assertEqual(ref["oil"], measured["oil_used_total"])

    def test_dashboard_empty_and_zero_are_distinct(self):
        self.write(scan())
        measured, ref, rows = analyze_dashboard([self.path])
        self.assertFalse(rows)
        self.assertIsNone(ref["efficiency"])
        self.write(scan() + sortie() + scan())
        measured, ref, rows = analyze_dashboard([self.path])
        self.assertEqual(measured["valid_interval_efficiency"], 0)
        self.assertEqual(ref["efficiency"], 0)

    def test_continuous_entry_recovers_last_fight_instead_of_using_mean(self):
        # 12-1: 12728 in-map, last reading 12710, next in-map 12697.
        # The first sortie used 21 combat oil plus 10 entry, not the other run's 17.
        missing = [RUN, oil(12738), ENTER, "BATTLE_0", oil(12728), START, DONE,
                   "BATTLE_1", oil(12710), START, END]
        for pre in ([], [oil(12707)]):
            following = [RUN, "In auto search menu, skip ensure_campaign_ui."] + pre + [ENTER]
            lines = scan() + missing + following + sortie(12697, 12690)[1:]
            self.write(lines + timed_scan(lines))
            measured, ref, rows = analyze_dashboard([self.path])
            self.assertIsNone(measured["valid_interval_efficiency"])
            self.assertEqual(list(rows[0]["inferred_costs"].values()), [31])
            self.assertEqual((ref["inferred"], ref["estimated"], ref["measured"]), (1, 0, 1))
            self.assertEqual(ref["averages"], {"12-1": 17})
            self.assertEqual(ref["with_inference"]["oil"], 48)
            self.assertAlmostEqual(ref["efficiency"], 10000 / 48)

    def test_inference_then_mean_within_one_interval(self):
        # Two missing tails followed by a direct run and a final missing tail.
        def missing(n):
            return [RUN, ENTER, "BATTLE_0", oil(n), START, END]

        trips = missing(200) + missing(169) + [RUN, ENTER] + sortie(137, 130)[1:] + missing(120)
        self.write(scan() + trips + timed_scan(trips))
        measured, ref, rows = analyze_dashboard([self.path])
        self.assertEqual((ref["measured"], ref["inferred"], ref["estimated"]), (1, 2, 1))
        self.assertEqual(ref["oil"], 31 + 32 + 17 + 17)
        self.assertIsNone(ref["with_inference"]["efficiency"])
        self.assertFalse(rows[0]["valid"])

    def test_no_inference_after_task_change_or_external_oil_change(self):
        missing = [RUN, ENTER, "BATTLE_0", oil(200), START, END]
        for gap in (["Scheduler: Start task `Research`", FARM], ["<<< REWARD RECEIVE >>>"], ["Buy oil"]):
            self.write(scan() + missing + gap + [RUN, ENTER] + sortie(169, 162)[1:] + scan())
            _, ref, rows = analyze_dashboard([self.path])
            self.assertEqual((ref["inferred"], ref["estimated"], ref["oil"]), (0, 1, 34))
        self.write(scan() + missing + [RUN, ENTER] + sortie(250, 243)[1:] + scan())
        self.assertEqual(analyze_dashboard([self.path])[1]["inferred"], 0)

    def test_no_inference_across_boards_and_no_mean_without_a_sample(self):
        missing = [RUN, ENTER, "BATTLE_0", oil(200), START, END]
        self.write(scan() + missing + scan())
        self.assertIsNone(analyze_dashboard([self.path])[1]["efficiency"])
        self.write(scan() + missing + scan() + [RUN, ENTER] + sortie(169, 162)[1:] + scan())
        _, ref, rows = analyze_dashboard([self.path])
        self.assertEqual((ref["inferred"], ref["estimated"]), (0, 1))
        self.assertEqual(rows[0]["reference_oil"], 17)

    def test_farming_dashboard_accepts_main_range_and_normal_event_only(self):
        stages = [f"{i}-{j}" for i in range(12, 17) for j in range(1, 5)]
        events = ["a1", "b3", "t5", "t6"]
        main = [RUN.replace("12_1", s.replace("-", "_")) for s in stages + ["2-4", "10-4", "11-4", "16-5", "17-1"]]
        event = [f'Campaign run: event="event_demo", name={s}' for s in events + ["c1", "d3", "ht6", "sp", "ex"]]
        archive = 'Campaign run: event="war_archives_demo", name=t5'
        lines = scan()
        for run in main + event + [archive]:
            lines += sortie(run=run) + scan()
        self.write(lines)
        m, ref, rows = analyze_dashboard([self.path])
        allowed = set(stages + ["event_demo/" + s for s in events])
        self.assertEqual({r["map_name"] for r in rows}, allowed)
        for values in (m["by_map"], m["duration_seconds"], ref["by_map"], ref["averages"], ref["sample_counts"]):
            self.assertEqual(set(values), allowed)
        self.assertEqual(ref["runs"], len(allowed))
        self.assertEqual(len(parse_sorties(self.path)), len(main) + len(event) + 1)

    def test_only_farming_task_counts_even_on_the_same_map(self):
        main = "Scheduler: Start task `Main3`"
        other = "Scheduler: Start task `Event2`"
        event = 'Campaign run: event="event_demo", name=t6'
        self.write(scan() + [main] + sortie(200, 90) + scan(card())
                   + sortie() + scan(card()) + [other] + sortie(run=event) + scan()
                   + ["Scheduler: End task `GemsFarming`"] + sortie() + scan())
        m, ref, rows = analyze_dashboard([self.path], exclude_opsi=False)
        self.assertEqual((len(rows), m["observed_new_total"], ref["new"]), (1, 0, 0))
        self.assertEqual(ref["averages"], {"12-1": 17})
        self.assertEqual(ref["sample_counts"], {"12-1": 1})

    def test_out_of_scope_sorties_do_not_transfer_drops_or_join_intervals(self):
        lines = (scan() + sortie() + [RUN.replace("12_1", "10_4")] + sortie()[1:] + scan(card())
                 + sortie() + ["Scheduler: Start task `Main`"] + sortie() + scan() + sortie())
        self.write(lines + timed_scan(lines, "B"))
        for exclude_opsi in (False, True):
            with patch.object(efficiency, "_last_report", (None, None)):
                m, ref, rows = analyze_dashboard([self.path], exclude_opsi=exclude_opsi)
            self.assertEqual((m["valid_interval_count"], m["observed_new_total"], ref["runs"]), (1, 1, 1))
            self.assertTrue(all(r["map_names_seen"] == ["12-1"] for r in rows))
            self.assertTrue(all(r["reference_oil"] is None for r in rows[:-1]))
            self.assertEqual(ref["oil"], 17)

    def test_opsi_filter_uses_actual_combat_inside_task_boundaries(self):
        for task in ("OpsiHazard1Leveling", "OpsiExplore", "OpsiDaily"):
            start = "Scheduler: Start task `" + task + "`"
            end = "Scheduler: End task `" + task + "`"
            for events, excluded in (([start, DONE, DONE, end], True), ([start, end, DONE], False),
                                     ([start, "Scheduler: Start task `Event2`", DONE], False),
                                     (["Task call: " + task, DONE], False)):
                lines = scan() + sortie() + events
                self.write(lines + timed_scan(lines, fight=0) + sortie() + scan())
                m, ref, rows = analyze_dashboard([self.path])
                self.assertEqual(m["valid_interval_count"], 1 if excluded else 2)
                self.assertEqual(ref["intervals"], m["valid_interval_count"])
                self.assertEqual(ref["with_inference"]["intervals"], ref["intervals"])
                self.assertEqual(ref["new"], 0 if excluded else 1)
                self.assertEqual(m["observed_new_total"], 1)
                self.assertEqual("opsi_combat" in rows[0]["invalid_reasons"], excluded)
                self.assertTrue(rows[1]["valid"])

    def test_opsi_toggle_preserves_inference_means_and_disk_cache(self):
        mixed = ["Scheduler: Start task `OpsiExplore`", DONE, "Scheduler: End task `OpsiExplore`"]
        missing = [RUN, ENTER, "BATTLE_0", oil(200), START, END]
        self.write(scan() + mixed + [FARM] + missing + [RUN, ENTER] + sortie(169, 162)[1:] + scan()
                   + missing + mixed + scan())
        m, ref, rows = analyze_dashboard([self.path])
        self.assertEqual(m["invalid_reason_counts"]["opsi_combat"], 2)
        self.assertEqual((ref["intervals"], ref["by_map"]["12-1"]["intervals"]), (0, 0))
        self.assertIsNone(ref["with_inference"]["efficiency"])
        self.assertEqual(ref["averages"], {"12-1": 17})
        with patch.object(efficiency, "analyze_files", side_effect=AssertionError("reparsed")):
            _, all_ref, _ = analyze_dashboard([self.path], exclude_opsi=False)
            self.assertEqual((all_ref["runs"], all_ref["inferred"], all_ref["estimated"]), (3, 1, 1))
            self.assertEqual(analyze_dashboard([self.path]), (m, ref, rows))
        with patch.object(efficiency, "_last_report", (None, None)), \
                patch.object(efficiency, "_read_log", side_effect=AssertionError("reread")):
            self.assertEqual(analyze_dashboard([self.path]), (m, ref, rows))

    def test_timing_uses_actual_ocr_clock_and_known_lifetime(self):
        from dev_tools.commission_timing import estimate_end, milliseconds
        # Observed at 16:44:09, but earned in the preceding 14:44–15:29 interval.
        saved = milliseconds("2026-10-12 16:44:09.291")
        actual = milliseconds("2026-10-12 15:29:10.625")
        card_info = dict(genre_str="box", duration_seconds=3600, expire_seconds=14698)
        self.assertEqual(estimate_end(card_info, {14698: saved}) - actual, -334)
        self.assertIsNone(estimate_end(card_info, {}))
        self.assertIsNone(estimate_end(dict(card_info, duration_seconds=61), {14698: saved}))

    def test_mixed_event_fights_count_only_the_farming_map(self):
        b3 = 'Campaign run: event="event_demo", name=b3'
        d3 = 'Campaign run: event="event_demo", name=d3'
        lines = scan() + [b3, ENTER] + sortie()[1:] + ["Scheduler: Start task `Event2`", d3, ENTER] + sortie(90, 40)[1:]
        for fight, total in ((0, 1), (1, 0)):
            self.write(lines + timed_scan(lines, fight=fight))
            m, ref, rows = analyze_dashboard([self.path])
            self.assertEqual((ref["runs"], ref["oil"], ref["new"]), (1, 17, total))
            self.assertEqual(m["confirmed_new_total"], total)
            self.assertTrue(rows[0]["mixed"])
            self.assertEqual(list(ref["by_map"]), ["event_demo/b3"])

    def test_delayed_offer_moves_to_original_map_once_across_scans(self):
        lines = scan() + sortie() + scan() + sortie() + scan() + sortie(run=RUN.replace("12_1", "16_3"))
        board = timed_scan(lines, fight=0)
        self.write(lines + board + scan() + board)
        m, ref, rows = analyze_dashboard([self.path])
        self.assertEqual([r["confirmed_new_count"] for r in rows], [1, 0, 0])
        self.assertEqual([r["backfilled"] for r in rows], [1, 0, 0])
        self.assertEqual((m["confirmed_new_total"], ref["new"]), (1, 1))
        self.assertEqual(ref["by_map"]["16-3"]["new"], 0)

    def test_two_farming_stages_share_one_window_and_do_not_borrow_oil(self):
        other = RUN.replace("12_1", "16_3")
        lines = scan() + [RUN, ENTER] + sortie()[1:] + [other, ENTER] + sortie(90, 74)[1:]
        self.write(lines + timed_scan(lines, fight=1))
        m, ref, rows = analyze_dashboard([self.path])
        self.assertEqual((len(rows), m["interval_count"], m["valid_interval_count"], ref["intervals"]), (2, 1, 1, 1))
        self.assertEqual((ref["runs"], ref["mixed_runs"], ref["oil"], ref["new"]), (2, 2, 43, 1))
        self.assertEqual([ref["by_map"][k]["new"] for k in ("12-1", "16-3")], [0, 1])
        self.assertEqual([r["oil_used_total"] for r in rows], [17, 26])

    def test_does_not_backfill_an_unpaired_run_outside_scan_boundaries(self):
        lines = [FARM] + sortie() + scan() + sortie()
        self.write(lines + timed_scan(lines, fight=0))
        _, ref, rows = analyze_dashboard([self.path])
        self.assertEqual(ref["runs"], 0)
        self.assertIn("time_unmatched", rows[0]["invalid_reasons"])

    def test_ocr_from_a_later_commission_action_is_not_the_scan_timer(self):
        lines = scan() + sortie()
        board = timed_scan(lines)
        board.append(board.pop(3))
        self.write(lines + board)
        _, ref, rows = analyze_dashboard([self.path])
        self.assertIn("time_unmatched", rows[0]["invalid_reasons"])
        self.assertEqual(ref["runs"], 0)

    def test_deferred_assignment_recomputed_when_later_log_grows(self):
        lines = scan() + sortie() + scan() + sortie()
        self.write(lines)
        self.assertEqual(analyze_dashboard([self.path])[1]["new"], 0)
        self.write(lines + timed_scan(lines, fight=0))
        _, ref, rows = analyze_dashboard([self.path])
        self.assertEqual((ref["new"], ref["backfilled"]), (1, 1))
        self.assertEqual([r["confirmed_new_count"] for r in rows], [1, 0])

    def test_cross_file_backfill_requires_same_profile_and_selected_history(self):
        day = datetime(2026, 12, 30, 23, 59, 30)
        lines = scan() + sortie() + scan()
        later = self.folder / "2026-12-31_71测试.txt"
        other = self.folder / "2026-12-31_other.txt"
        self.write(lines, start=day)
        report = timed_scan(lines + [""] * (30 - len(lines)))
        for path in (later, other):
            self.write(report, path, day + timedelta(seconds=30))
        self.assertEqual(analyze_dashboard([self.path])[1]["new"], 0)
        self.assertEqual(analyze_dashboard([self.path, other])[1]["new"], 0)
        _, result, rows = analyze_dashboard([self.path, later])
        self.assertEqual((result["new"], rows[0]["backfilled"]), (1, 1))
        self.assertEqual(analyze_dashboard([later])[1]["new"], 0)

    def test_only_unique_fights_are_used_and_zero_is_not_assumed(self):
        lines = scan() + sortie()
        for offset, expected in [(-4, 0), (-3, 1), (0, 1), (3, 1), (4, 0)]:
            self.write(lines + timed_scan(lines, offset=offset))
            _, ref, rows = analyze_dashboard([self.path])
            self.assertEqual(ref["new"], expected)
            self.assertEqual(rows[0]["valid"], bool(expected))
        close = lines + [DONE]
        self.write(close + timed_scan(close, fight=0))
        _, ref, rows = analyze_dashboard([self.path])
        self.assertIn("time_unmatched", rows[0]["invalid_reasons"])
        self.assertIsNone(ref["efficiency"])
        self.assertFalse(rows[0]["observed_zero"])
        self.write(lines + scan(card()))
        self.assertIsNone(analyze_dashboard([self.path])[1]["efficiency"])

    def test_multiple_offers_cannot_claim_the_same_fight(self):
        lines = scan() + sortie()
        board = timed_scan(lines)
        board.insert(-2, board[-3].replace("A8", "B9"))
        self.write(lines + board)
        m, ref, rows = analyze_dashboard([self.path])
        self.assertIn("time_unmatched", rows[0]["invalid_reasons"])
        self.assertEqual((rows[0]["confirmed_new_count"], ref["new"]), (0, 0))
        self.assertEqual(m["valid_interval_count"], 0)

    def test_late_unmatched_offer_excludes_both_affected_intervals(self):
        lines = scan() + sortie() + ["wait"] * 10 + scan() + sortie()
        self.write(lines + timed_scan(lines, fight=0, offset=6))
        _, ref, rows = analyze_dashboard([self.path])
        self.assertTrue(all("time_unmatched" in r["invalid_reasons"] for r in rows))
        self.assertIsNone(ref["efficiency"])

    def test_cache_reuses_only_unchanged_logs_and_refreshes_after_append(self):
        second = self.folder / "2026-12-31_71测试.txt"
        self.write(scan(card()) + sortie() + scan())
        lines = scan() + sortie(100, 92)
        self.write(lines + timed_scan(lines, "B"), second, start=datetime(2026, 12, 31, 10))
        paths = [self.path, second]
        with patch.object(efficiency, "_read_log", wraps=efficiency._read_log) as read:
            before = analyze_dashboard(paths)
            self.assertEqual(read.call_count, 2)
            with patch.object(efficiency, "analyze_files", side_effect=AssertionError("unexpected reanalysis")):
                self.assertEqual(analyze_dashboard(reversed(paths)), before)
            self.assertEqual(analyze_dashboard([second])[0]["file_count"], 1)
            self.assertEqual(analyze_dashboard(paths), before)
            self.assertEqual(read.call_count, 2)
            with second.open("a", encoding="utf8") as stream:
                stream.write("2026-12-31 12:00:01.000 | INFO | COMMISSION SCAN\n")
            after = analyze_dashboard(paths)
            self.assertEqual(read.call_count, 3)
            self.assertEqual(read.call_args[0][0], second.resolve())
            self.assertEqual(after[0]["scan_count"], before[0]["scan_count"] + 1)
        self.assertEqual(after[0], analyze_files(paths)[1])

    def test_cache_across_many_files_and_new_day(self):
        paths = []
        for index in range(131):
            date = datetime(2026, 1, 1) + timedelta(days=index)
            log = self.folder / (date.strftime("%Y-%m-%d") + "_test.txt")
            self.write(scan() + sortie() + scan(), log, start=date)
            paths.append(log)
        old = analyze_dashboard(paths[:-1])
        with patch.object(efficiency, "_read_log", wraps=efficiency._read_log) as read:
            new = analyze_dashboard(paths)
            self.assertEqual(read.call_count, 1)
            self.assertEqual(new[0]["oil_used_total"], len(paths) * 17)
            self.assertEqual(analyze_dashboard(paths[:-1]), old)
            self.assertEqual(read.call_count, 1)

    def test_cache_follows_rewrites_and_isolates_profiles(self):
        other = self.folder / "2026-12-30_other.txt"
        self.write(scan() + sortie(99, 89) + scan())
        self.write(scan() + sortie(99, 88) + scan(), other)
        self.assertEqual(analyze_dashboard([self.path])[0]["oil_used_total"], 20)
        self.assertEqual(analyze_dashboard([other])[0]["oil_used_total"], 21)
        info = self.path.stat()
        self.write(scan() + sortie(99, 79) + scan())
        self.assertEqual(self.path.stat().st_size, info.st_size)
        os.utime(self.path, ns=(info.st_atime_ns, info.st_mtime_ns + 2000000000))
        self.assertEqual(analyze_dashboard([self.path])[0]["oil_used_total"], 30)

    def test_unreadable_cache_and_unwritable_cache_use_original_log(self):
        self.write(scan() + sortie() + scan(card()) + ["PRIVATE TEST LINE"])
        original = self.path.read_bytes()
        paths = [self.path]
        expected = analyze_dashboard(paths)
        cache, = (self.folder / ".cache" / "commission").glob("*.json")
        self.assertNotIn(b"PRIVATE TEST LINE", cache.read_bytes())
        cache.write_bytes(b"unfinished")
        with patch.object(efficiency, "_last_report", (None, None)), \
                patch.object(efficiency, "atomic_write", side_effect=PermissionError):
            self.assertEqual(analyze_dashboard(paths), expected)
        self.assertEqual(self.path.read_bytes(), original)

    def test_disk_cache_rebuilds_candidate_history_per_range(self):
        other = self.folder / "2026-12-31_71测试.txt"
        self.write(scan(card(expire="10:00:00")), start=datetime(2026, 12, 30, 23, 59, 30))
        lines = scan() + sortie()
        self.write(lines + timed_scan(lines), other, start=datetime(2026, 12, 31, 0, 0))
        whole = analyze_dashboard([self.path, other])
        self.assertEqual(whole[0]["confirmed_new_total"], 0)
        self.assertEqual(analyze_dashboard([other])[0]["confirmed_new_total"], 1)
        self.assertEqual(analyze_dashboard([self.path, other]), whole)


if __name__ == "__main__":
    unittest.main()
