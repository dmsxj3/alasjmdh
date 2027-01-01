"""Run from the repository root. The WebUI session uses only synthetic local logs."""
import json
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    sys.modules.setdefault("pytest", None)  # Disable the ALAS file logger.

from pywebio import session
from pywebio.session.threadbased import ThreadBasedSession

with patch("module.webui.fake_pil_module.import_fake_pil_module"):
    from module.webui import app, commission, lang


class TestCommissionPage(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.log = self.root / "2027-01-01_test_1.txt"
        self.log.write_text("", encoding="utf-8")

    def test_only_selected_instance_and_exact_dates(self):
        for filename in ("2027-01-01_test_10.txt", "2027-01-01_test_1_extra.txt",
                         "2027-13-02_test_1.txt", "2027-01-01_gui.txt", "test_1.txt"):
            (self.root / filename).touch()
        self.assertEqual(commission._logs("test_1", self.root), {"2027-01-01": self.log})
        self.assertEqual(commission._logs("test", self.root), {})

    def test_tool_click_does_not_start_or_stop_a_task(self):
        web = ThreadBasedSession(None, {})
        web.register_thread(threading.current_thread())
        self.addCleanup(web.close, nonblock=True)
        gui = object.__new__(app.AlasGUI)
        gui.alive, gui.scope = True, {}
        gui.alas_name, gui.alas_mod = "test_1", "alas"
        gui.ALAS_MENU = json.loads(Path("module/config/argument/menu.json").read_bytes())
        gui.alas_overview = Mock()
        gui.task_handler = SimpleNamespace(remove_pending_task=Mock())
        gui.alas = Mock()
        logs = commission._logs
        with patch.object(session, "_active_session_cls", [ThreadBasedSession]), \
                patch.object(app, "t", lambda key: key), patch.object(commission, "t", lambda key, *a: key), \
                patch.object(commission, "_logs", side_effect=lambda name: logs(name, self.root)), \
                patch.object(commission, "pin", {}), \
                patch.object(commission, "analyze_dashboard", wraps=commission.analyze_dashboard) as analyze:
            gui.alas_set_menu()
            menu = web.get_task_commands()
            tools = next(cmd["spec"]["data"]["contents"] for cmd in menu
                         if cmd.get("spec", {}).get("data", {}).get("title") == "Menu.Tool.name")
            button = next(b for b in tools if b["buttons"][0]["label"] == "Gui.CommissionEfficiency.Title")
            web.callbacks[button["callback_id"]][0](0)
            self.assertEqual(analyze.call_args[0][0], [self.log])
            commands = web.get_task_commands()
            self.assertIn("Gui.CommissionEfficiency.NoScans", str(commands))
            controls = next(cmd["spec"]["contents"] for cmd in commands
                            if cmd["spec"].get("dom_id") == "pywebio-scope-commission_filters")
            checkbox = next(c["input"] for c in controls if c.get("input", {}).get("type") == "checkbox")
            self.assertTrue(checkbox["options"][0]["selected"])
            binding = next(c["spec"] for c in commands if c["command"] == "pin_onchange"
                           and c["spec"]["name"] == checkbox["name"])
            toggle = web.callbacks[binding["callback_id"]][0]
            refresh = web.callbacks[next(c["callback_id"] for c in controls if c["type"] == "buttons")][0]
            self.assertTrue(analyze.call_args[1]["exclude_opsi"])
            toggle([])
            self.assertFalse(analyze.call_args[1]["exclude_opsi"])
            web.get_task_commands()
            next_day = self.root / "2027-01-02_test_1.txt"
            next_day.touch()
            refresh(1)
            self.assertEqual(analyze.call_args[0][0], [next_day])
            messages = web.get_task_commands()
            selectors = [cmd["spec"] for cmd in messages if cmd["command"] == "pin_update"]
            self.assertEqual([s["name"] for s in selectors], ["commission_from", "commission_to"])
            self.assertTrue(all(s["attributes"]["value"] == "2027-01-02" for s in selectors))
            refresh(3)
            self.assertEqual(analyze.call_args[0][0], [self.log, next_day])
            self.assertFalse(analyze.call_args[1]["exclude_opsi"])
            toggle([True])
            self.assertEqual(analyze.call_args[0][0], [self.log, next_day])
            self.assertTrue(analyze.call_args[1]["exclude_opsi"])
            web.get_task_commands()
            gui.scope_clear()
            gui.alas_name = "test_2"
            refresh(1)
            toggle([])
            self.assertEqual(analyze.call_count, 5)
            self.assertFalse(gui.alas.mock_calls)
        self.assertEqual(self.log.read_bytes(), b"")

    def test_all_languages_and_escaped_log_names(self):
        keys = set()
        for language in ("zh-CN", "zh-TW", "en-US", "ja-JP"):
            gui = json.loads(Path(f"module/config/i18n/{language}.json").read_bytes())["Gui"]
            labels = gui["CommissionEfficiency"]
            keys = keys or set(labels)
            self.assertEqual(set(labels), keys)
            for text in labels.values():
                self.assertTrue(text and not text.startswith("Gui."))
                text.format(1, 2, 3, 4)
            with patch.object(commission, "t", lambda key, *a: labels[key.split(".")[-1]].format(*a)):
                html = commission._table(["Stage"], [["<test>"]])
                self.assertIn("&lt;test&gt;", html)
                self.assertNotIn("<test>", html)

    def test_comparison_uses_each_rate_sample_instead_of_mean_samples(self):
        measured = {"by_map": {"12-1": {"valid_interval_efficiency": 0.0, "measured_sortie_count": 1}},
                    "duration_seconds": {}}
        reference = {"by_map": {"12-1": {"efficiency": 90.48, "runs": 145,
                                         "with_inference": {"efficiency": 91.87, "runs": 70}},
                                "7-4": {}},
                     "averages": {"12-1": 31.31}, "sample_counts": {"12-1": 149}}
        for language in ("zh-CN", "zh-TW", "en-US", "ja-JP"):
            labels = json.loads(Path(f"module/config/i18n/{language}.json").read_bytes())["Gui"]["CommissionEfficiency"]
            with patch.object(commission, "t", lambda key, *a: labels[key.split(".")[-1]].format(*a)):
                html = commission._comparison(measured, reference)
            for rate, runs in (("0.00", 1), ("91.87", 70), ("90.48", 145)):
                self.assertIn(f'{rate}<small>{labels["RunCount"].format(runs)}</small>', html)
            self.assertEqual(html.count(f'—<small>{labels["RunCount"].format(0)}</small>'), 3)
            self.assertIn("<td>149</td>", html)

    def test_event_names_in_comparison_and_interval_details(self):
        stages = ["event_20240815_cn/b3", "event_20250520_cn/b3", "event_20261022_cn/t6", "12-1"]
        measured = {"by_map": {}, "duration_seconds": {}}
        reference = {"by_map": {s: {} for s in stages}, "averages": {}, "sample_counts": {}}
        row = dict(interval_start="2026-10-11 13:38", interval_end="2026-10-11 13:45",
                   reference_oil=None, map_names_seen=stages, sortie_count=4,
                   confirmed_new_count=1, valid=False, invalid_reasons=["map_changed_between_scans"])
        for locale in ("zh-CN", "zh-TW", "en-US", "ja-JP"):
            data = json.loads(Path(f"module/config/i18n/{locale}.json").read_bytes())
            events = data["Campaign"]["Event"]
            labels = data["Gui"]["CommissionEfficiency"]
            translations = {"Campaign.Event." + k: v for k, v in events.items()}
            with patch.object(lang, "LANG", locale), patch.dict(lang.dic_lang, {locale: translations}), \
                    patch.object(commission, "t", lambda key, *a: labels[key.split(".")[-1]].format(*a)):
                table = commission._comparison(measured, reference)
                details = commission._details([row], {})
                self.assertEqual(commission._stage_label("event_unknown/b3"), "event_unknown/b3")
            for html in (table, details):
                for key in stages[:3]:
                    folder, stage = key.split("/")
                    self.assertIn(events[folder] + " · " + stage.upper(), html)
                    self.assertNotIn(key, html)
                self.assertIn("12-1", html)
            self.assertEqual(list(reference["by_map"]), stages)

    def test_no_farming_runs_explains_scope_instead_of_missing_scans(self):
        with patch.object(commission, "t", lambda key, *args: key):
            html = commission._report("test_1", ["2027-01-01"], {"complete_scan_count": 2}, {}, [])
        self.assertIn("Gui.CommissionEfficiency.FarmingScope", html)
        self.assertIn("Gui.CommissionEfficiency.NoData", html)
        self.assertNotIn("Gui.CommissionEfficiency.NoScans", html)

    def test_interval_labels_separate_mixed_backfilled_and_unmatched(self):
        labels = json.loads(Path("module/config/i18n/zh-CN.json").read_bytes())["Gui"]["CommissionEfficiency"]
        good = dict(interval_start="2026-10-12 14:44", interval_end="2026-10-12 15:29",
                    map_names_seen=["event_demo/b3"], reference_oil=504, estimated_sorties=0,
                    inferred_sorties=0, sortie_count=18, confirmed_new_count=4, invalid_reasons=[],
                    mixed=True, valid=True, backfilled=1)
        unknown = dict(good, valid=False, reference_oil=None, confirmed_new_count=0,
                       invalid_reasons=["time_unmatched"])
        with patch.object(commission, "t", lambda k, *args: labels[k.split(".")[-1]].format(*args)):
            html = commission._details([good, unknown], {})
        self.assertIn(labels["MixedFarming"], html)
        self.assertIn(labels["Backfilled"].format(1), html)
        self.assertIn("<td>—</td><td>—</td><td>" + labels["TimeUnmatched"] + "</td>", html)

    def test_report_distinguishes_direct_inferred_and_mean_costs(self):
        from datetime import datetime, timedelta
        board = ["COMMISSION SCAN", "SHOWING COMMISSION", "Daily commission", "[Running] 0/4"]
        farm = ["Scheduler: Start task `GemsFarming`"]
        start = ['Campaign run: event="campaign_main", name=campaign_12_1', '<<< ENTER MAP >>>', 'BATTLE_0']
        end = "<<< CAMPAIGN END >>>"
        lines = (board + farm + start + ["[OCR_OIL 0.1s] 200", "[BattleUI] PAUSE", end]
                 + start + ["[OCR_OIL 0.1s] 169", "[BattleUI] PAUSE", "Combat end.", "[OCR_OIL 0.1s] 162", end]
                 + start + ["[OCR_OIL 0.1s] 152", "[BattleUI] PAUSE", end] + board
                 + ["Scheduler: Start task `OpsiDaily`", "Combat end.", "Scheduler: End task `OpsiDaily`"]
                 + farm + start + ["[OCR_OIL 0.1s] 132", "[BattleUI] PAUSE", end] + board)
        with self.log.open("w", encoding="utf-8") as stream:
            for i, body in enumerate(lines):
                stamp = datetime(2027, 1, 1) + timedelta(seconds=i)
                print(f"{stamp}.000 | INFO | {body}", file=stream)
        data = commission.analyze_dashboard([self.log])
        unfiltered = commission.analyze_dashboard([self.log], exclude_opsi=False)
        for language in ("zh-CN", "zh-TW", "en-US", "ja-JP"):
            labels = json.loads(Path(f"module/config/i18n/{language}.json").read_bytes())["Gui"]["CommissionEfficiency"]
            with patch.object(commission, "t", lambda key, *a: labels[key.split(".")[-1]].format(*a)):
                html = commission._report("test_1", ["2027-01-01"], *data)
                full = commission._report("test_1", ["2027-01-01"], *unfiltered)
            self.assertIn(labels["OpsiExcluded"].format(1), html)
            self.assertIn(f'<small>{labels["RunCount"].format(3)}</small></td>', html)
            self.assertIn(f'<small>{labels["RunCount"].format(4)}</small></td>', full)
            self.assertIn("<td>" + labels["OpsiCombat"] + "</td>", html)
            self.assertNotIn("≈ —", html)
            self.assertNotIn(labels["OpsiExcluded"].format(1), full)
            self.assertIn("≈ 17.00", full)
            self.assertIn(labels["Entry"].format(10), html)
            self.assertIn(labels["EstimateCount"].format(1, 1, 1), html)
            self.assertIn(labels["TimingCount"].format(0, 0), html)
            self.assertIn(labels["WithInference"], html)
            self.assertIn(labels["InferredCount"].format(1), html)
            self.assertIn(labels["Filled"].format(1), html)
            self.assertIn("≈ 65.00", html)


if __name__ == "__main__":
    unittest.main()
