"""Read-only, on-demand urgent commission analysis for the selected ALAS instance."""
from datetime import date, timedelta
from html import escape
from pathlib import Path

from pywebio.output import clear, put_buttons, put_html, put_scope, put_text, toast, use_scope
from pywebio.pin import pin, pin_on_change, pin_update

from dev_tools.commission_efficiency import ENTRY_OIL, analyze_dashboard
from module.webui import lang
from module.webui.lang import t
from module.webui.pin import put_checkbox, put_select
from module.webui.utils import filepath_css


def _label(key, *args):
    return t("Gui.CommissionEfficiency." + key, *args)


def _logs(name, folder=Path("log")):
    """Use the logger's exact date_instance.txt format, including names with underscores."""
    logs = {}
    for path in folder.glob("????-??-??_*.txt"):
        if path.name[10:] != f"_{name}.txt" or path.is_symlink() or not path.is_file():
            continue
        try:
            day = date.fromisoformat(path.name[:10])
        except ValueError:
            continue
        logs[day.isoformat()] = path
    return logs


def _number(value):
    if value is None:
        return "—"
    return f"{value:,.2f}" if isinstance(value, float) else f"{value:,}"


def _table(keys, rows):
    def cell(value):
        if isinstance(value, tuple):
            rate, runs = value
            note = _label("RunCount", _number(runs))
            return f'<td class="ce-rate">{escape(_number(rate))}<small>{escape(note)}</small></td>'
        return f"<td>{escape(str(value))}</td>"

    headings = "".join(f"<th>{escape(_label(key))}</th>" for key in keys)
    body = "".join("<tr>" + "".join(cell(value) for value in row) + "</tr>" for row in rows)
    return (f'<div class="ce-scroll"><table><thead><tr>{headings}</tr></thead>'
            f'<tbody>{body}</tbody></table></div>')


def _basis(row, averages):
    if row["reference_oil"] is not None:
        parts = [_label("Measured")] if row["valid"] else []
        if row["inferred_sorties"]:
            parts.append(_label("InferredCount", row["inferred_sorties"]))
        if row["estimated_sorties"]:
            parts.append(_label("Filled", row["estimated_sorties"]))
        if row["mixed"]:
            parts.append(_label("MixedFarming"))
        if row["backfilled"]:
            parts.append(_label("Backfilled", row["backfilled"]))
        return " · ".join(parts)
    reasons = row["invalid_reasons"]
    for reason, label in (
        ("opsi_combat", "OpsiCombat"),
        ("time_unmatched", "TimeUnmatched"),
        ("map_changed_between_scans", "Mixed"), ("no_complete_sortie", "NoSortie"),
        ("commission_uncertain", "Uncertain"), ("baseline_uncertain", "Uncertain"),
        ("sortie_incomplete", "Interrupted"), ("incomplete_scan", "Interrupted"),
        ("orphan_campaign_end", "Interrupted"), ("interval_unknown_map", "UnknownStage"),
        ("interval_anomaly", "Anomaly"), ("interval_time_reversed", "Anomaly"),
    ):
        if reason in reasons:
            return _label(label)
    return _label("MissingOil" if row["map_name"] in averages else "NoSamples")


def _stage_label(name):
    folder, _, stage = name.partition("/")
    if not stage or not folder.startswith("event_"):
        return name
    title = lang.dic_lang.get(lang.LANG, {}).get("Campaign.Event." + folder)
    return f"{title} · {stage.upper()}" if title and title != folder else name


def _comparison(measured, reference):
    stages = sorted(set(reference["by_map"]) | set(reference["averages"]))
    if not stages:
        return ""
    rows = []
    for name in stages:
        actual = measured["by_map"].get(name, {})
        ref = reference["by_map"].get(name, {})
        inferred = ref.get("with_inference", {})
        seconds = measured["duration_seconds"].get(name, {}).get("median")
        duration = "—" if seconds is None else "{:d}:{:02d}".format(*divmod(round(seconds), 60))
        rows.append([_stage_label(name),
                     (actual.get("valid_interval_efficiency"), actual.get("measured_sortie_count", 0)),
                     (inferred.get("efficiency"), inferred.get("runs", 0)),
                     (ref.get("efficiency"), ref.get("runs", 0)),
                     _number(reference["averages"].get(name)), reference["sample_counts"].get(name, 0),
                     ref.get("inferred", 0), ref.get("estimated", 0), duration])
    return (f'<h3>{_label("Maps")}</h3>' +
            _table(["Stage", "Measured", "WithInference", "Reference", "Mean", "Samples",
                    "Inferred", "Estimated", "Median"], rows))


def _details(intervals, averages, interval_count=None):
    rows = []
    for row in reversed(intervals):
        start, end = row["interval_start"], row["interval_end"]
        period = start[:16] + " – " + (end[11:16] if end[:10] == start[:10] else end[:16])
        oil = _number(row["reference_oil"])
        if row["reference_oil"] is not None and row["estimated_sorties"]:
            oil = "≈ " + oil
        stages = ", ".join(_stage_label(name) for name in row["map_names_seen"])
        new = "—" if "time_unmatched" in row["invalid_reasons"] else row["confirmed_new_count"]
        rows.append([period, stages or "—", row["sortie_count"], new, oil, _basis(row, averages)])
    count = len(rows) if interval_count is None else interval_count
    return (f'<details><summary>{_label("Details")} · {count}</summary>' +
            _table(["Interval", "Stage", "Runs", "New", "Oil", "Basis"], rows) + "</details>")


def _metric(title, rate, new, oil, count, runs):
    text = _label("Counts", new, _number(oil), count) if count else _label("NoData")
    note = _label("RunCount", runs)
    return (f'<section><header>{_label(title)}<small>{note}</small></header>'
            f'<div><strong>{_number(rate)}</strong> {_label("Unit")}</div><span>{text}</span></section>')


def _report(name, days, measured, reference, intervals):
    dates = days[0] if len(days) == 1 else days[0] + " – " + days[-1]
    meta = (f'<div class="ce-meta"><span><b>{escape(name)}</b> · {dates} · {_label("Files", len(days))}</span>'
            f'<span>{_label("Entry", ENTRY_OIL)}</span></div>')
    if not intervals:
        count = measured["complete_scan_count"]
        message = _label("NoScans", count) if count < 2 else _label("NoData")
        return meta + f'<p>{message}</p><p>{_label("FarmingScope")}</p>'

    actual = _metric("Measured", measured["valid_interval_efficiency"], measured["confirmed_new_total"],
                     measured["oil_used_total"], measured["valid_interval_count"], measured["measured_sortie_count"])
    ref = reference["with_inference"]
    inferred = _metric("WithInference", ref["efficiency"], ref["new"], ref["oil"], ref["intervals"], ref["runs"])
    combined = _metric("Reference", reference["efficiency"], reference["new"], reference["oil"],
                       reference["intervals"], reference["runs"])
    counts = _label("EstimateCount", reference["measured"], reference["inferred"], reference["estimated"])
    counts += " " + _label("TimingCount", reference["mixed_runs"], reference["backfilled"])
    observed = _label("Observed", measured["observed_new_total"], measured["observed_uncertain_total"],
                      measured["interval_count"], measured["interval_count"] - reference["intervals"])
    excluded = measured["invalid_reason_counts"].get("opsi_combat", 0)
    if excluded:
        observed += " " + _label("OpsiExcluded", excluded)
    rules = [_label("FarmingScope"), _label("Formula"), _label("TimingRule"), _label("Method"), _label("OpsiRule")]
    return (meta + f'<div class="ce-rates">{actual}{inferred}{combined}</div><p>{counts}</p><p>{observed}</p>'
            + _comparison(measured, reference)
            + _details(intervals, reference["averages"], measured["interval_count"])
            + f'<details><summary>{_label("Rules")}</summary>'
            + "".join(f"<p>{rule}</p>" for rule in rules) + "</details>")


def show_commission_efficiency(gui):
    name = gui.alas_name
    logs = _logs(name)
    if not logs:
        put_text(_label("NoLogs", name))
        return
    dates = sorted(logs)
    exclude_opsi = True

    def set_filter(value):
        nonlocal exclude_opsi
        exclude_opsi = bool(value)
        analyze("Analyze")

    def analyze(action):
        nonlocal dates
        if gui.scope_expired("commission_page", output):
            return
        # A new daily log may appear while the page is open. Only list on demand.
        current = _logs(name)
        if not current:
            clear(output)
            put_text(_label("NoLogs", name), scope=output)
            return
        available = sorted(current)
        latest = available[-1]
        if action == "Analyze":
            start, end = pin["commission_from"], pin["commission_to"]
            if start not in current or end not in current or start > end:
                toast(_label("BadRange"), color="warn")
                return
            days = [d for d in available if start <= d <= end]
        elif action == "Latest":
            days = [latest]
        elif action == "Week":
            first = (date.fromisoformat(latest) - timedelta(days=6)).isoformat()
            days = [d for d in available if d >= first]
        else:
            days = available
        if dates != available:
            dates = available
            pin_update("commission_from", options=dates[::-1], value=days[0])
            pin_update("commission_to", options=dates[::-1], value=days[-1])
        elif action != "Analyze":
            pin["commission_from"], pin["commission_to"] = days[0], days[-1]

        # Navigation clears the GUI scope. A second request supersedes the first.
        job = object()
        gui.scope_add("commission_job", job)

        def progress(index, total):
            if not gui.alive or gui.scope_expired("commission_job", job):
                raise InterruptedError
            clear(output)
            put_text(_label("Progress", index, total), scope=output)

        try:
            report = analyze_dashboard([current[d] for d in days], progress=progress, exclude_opsi=exclude_opsi)
            html = _report(name, days, *report)
        except InterruptedError:
            return
        except (OSError, ValueError):
            html = escape(_label("ReadError"))
        if gui.alive and not gui.scope_expired("commission_job", job):
            clear(output)
            put_html(html, scope=output)

    with use_scope("commission_efficiency"):
        css = Path(filepath_css("commission")).read_text(encoding="utf-8")
        put_html(f"<style>{css}</style>")
        buttons = [dict(label=_label(key), value=key, color="on" if key == "Analyze" else "off")
                   for key in ("Analyze", "Latest", "Week", "All")]
        put_scope("commission_filters", [
            put_select("commission_from", options=dates[::-1], value=dates[-1], label=_label("From")),
            put_select("commission_to", options=dates[::-1], value=dates[-1], label=_label("To")),
            put_checkbox("commission_exclude_opsi", options=[
                dict(label=_label("ExcludeOpsi"), value=True, selected=exclude_opsi)
            ]),
            put_buttons(buttons, onclick=analyze, group=True),
        ])
        with use_scope() as output:
            gui.scope_add("commission_page", output)
            pin_on_change("commission_exclude_opsi", set_filter, clear=True)
            analyze("Latest")
