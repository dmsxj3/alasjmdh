from __future__ import annotations

import io
import json
import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dev_tools.commission_log_analyzer import (
    CandidateTracker,
    CommissionEntry,
    ScanSnapshot,
    analyze_paths,
    main,
    parse_clock_seconds,
    parse_commission_text,
)


def _commission_lines(
    timestamp: str,
    name: str,
    suffix_hash: str,
    genre: str,
    status: str,
    duration: str,
    expire: str | None,
) -> list[str]:
    expire_text = f", Expire: {expire}" if expire else ""
    return [
        f"{timestamp} | INFO | [Commission] {name} | {suffix_hash} (Genre: {genre},",
        f"Status: {status}, Duration: {duration}{expire_text})",
    ]


def _write_fixture(path: Path) -> None:
    hash_urgent = "a" * 32
    hash_night = "b" * 32
    lines = [
        "2026-12-31 10:00:00.000 | INFO | CAMPAIGN_16_3",
        "2026-12-31 10:00:00.001 | INFO | BATTLE_2",
        "2026-12-31 10:00:00.002 | INFO | [OCR_OIL 0.010s] 12345",
        "2026-12-31 10:00:01.000 | INFO | COMMISSION SCAN",
        "2026-12-31 10:00:01.001 | INFO | SCAN DAILY",
        "2026-12-31 10:00:01.002 | INFO | SHOWING COMMISSION",
        "2026-12-31 10:00:01.003 | INFO | Daily commission",
        *_commission_lines(
            "2026-12-31 10:00:01.004",
            "日常资源开发",
            "c" * 32,
            "daily_resource",
            "pending",
            "2:00:00",
            None,
        ),
        "2026-12-31 10:00:01.010 | INFO | Urgent commission",
        *_commission_lines(
            "2026-12-31 10:00:01.011",
            "支援测试岛",
            hash_urgent,
            "urgent_part",
            "pending",
            "0:30:00",
            "0:30:00",
        ),
        *_commission_lines(
            "2026-12-31 10:00:01.012",
            "大型油田开发",
            hash_night,
            "night_oil",
            "pending",
            "8:00:00",
            "3:00:00",
        ),
        *_commission_lines(
            "2026-12-31 10:00:01.013",
            "运行中的委托",
            "d" * 32,
            "urgent_cube",
            "running",
            "1:59:00",
            None,
        ),
        "2026-12-31 10:00:01.020 | INFO | [Running] 0/4",
        "2026-12-31 10:00:02.000 | INFO | Get urgent commission",
        "2026-12-31 10:00:03.000 | INFO | COMMISSION SCAN",
        "2026-12-31 10:00:03.001 | INFO | SHOWING COMMISSION",
        "2026-12-31 10:00:03.002 | INFO | Urgent commission",
        "2026-12-31 10:00:03.010 | INFO | [Running] 0/4",
        "2026-12-31 10:00:04.000 | INFO | COMMISSION SCAN",
        "2026-12-31 10:00:04.001 | INFO | SHOWING COMMISSION",
        "2026-12-31 10:00:04.002 | INFO | Urgent commission",
        *_commission_lines(
            "2026-12-31 10:00:04.003",
            "支援测试岛",
            hash_urgent,
            "urgent_part",
            "pending",
            "0:30:00",
            "3:00:00",
        ),
        "2026-12-31 10:00:04.010 | INFO | [Running] 0/4",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_parse_clock_seconds() -> None:
    assert parse_clock_seconds("3:02:58") == 10978
    assert parse_clock_seconds("0:30:00") == 1800
    assert parse_clock_seconds("1 day, 2:00:00") == 93600
    assert parse_clock_seconds(None) is None


def test_parse_commission_without_suffix_and_invalid() -> None:
    entry = parse_commission_text(
        "[Commission] 无后缀 (Genre: urgent_part, Status: pending, Duration: 0:30:00, Expire: 1:00:00)",
        1,
        "2026-12-31 10:00:00.000",
    )
    assert entry is not None
    assert entry.valid is True
    assert entry.suffix_hash == ""

    day_entry = parse_commission_text(
        "[Commission] 长时委托 (Genre: urgent_part, Status: pending, Duration: 1 day, 2:00:00, Expire: 1 day, 3:00:00)",
        3,
        "2026-12-31 10:00:02.000",
    )
    assert day_entry is not None
    assert day_entry.duration_seconds == 93600
    assert parse_clock_seconds(day_entry.expire) == 97200

    invalid = parse_commission_text(
        "[Commission] 无效委托 (Invalid)",
        2,
        "2026-12-31 10:00:01.000",
    )
    assert invalid is not None
    assert invalid.valid is False


def test_analyze_commission_snapshots_and_reappearance(tmp_path: Path) -> None:
    log_path = tmp_path / "2026-12-31_71测试.txt"
    _write_fixture(log_path)

    parsed_logs, summary = analyze_paths([log_path])

    assert len(parsed_logs) == 1
    parsed = parsed_logs[0]
    assert len(parsed.snapshots) == 3
    assert len(parsed.get_urgent_events) == 1
    assert parsed.snapshots[0].context["campaign"] == "CAMPAIGN_16_3"
    assert parsed.snapshots[0].context["battle_index"] == 2
    assert parsed.snapshots[0].context["oil"] == 12345

    first = parsed.snapshots[0]
    assert first.scan_complete is True
    assert len(first.urgent_all) == 3
    assert [entry.category_str for entry in first.urgent_all] == ["urgent", "night", "urgent"]
    assert len(first.to_dict()["urgent_filtered"]) == 2
    assert parsed.snapshots[1].urgent_all == []

    third = parsed.snapshots[2]
    assert len(third.new_urgent_candidates) == 1
    candidate = third.new_urgent_candidates[0]
    assert candidate["reason"] == "reappeared_with_expire_reset"
    assert candidate["previous_scan_index"] == 1
    assert candidate["expire_reset"] is True
    assert all(
        item["commission"]["name"] != "运行中的委托"
        for item in third.new_urgent_candidates
    )

    assert summary["commission_scan_count"] == 3
    assert summary["get_urgent_count"] == 1
    assert summary["urgent_category_counts"] == {"urgent": 3, "night": 1}
    assert summary["new_urgent_candidate_count"] == 1


def test_incomplete_scan_does_not_reset_baseline(tmp_path: Path) -> None:
    log_path = tmp_path / "incomplete.txt"
    entry_lines = _commission_lines(
        "2026-12-31 11:00:01.010",
        "连续委托",
        "e" * 32,
        "urgent_part",
        "pending",
        "0:30:00",
        "0:29:00",
    )
    log_path.write_text(
        "\n".join(
            [
                "2026-12-31 11:00:00.000 | INFO | COMMISSION SCAN",
                "2026-12-31 11:00:00.001 | INFO | SHOWING COMMISSION",
                "2026-12-31 11:00:00.002 | INFO | Urgent commission",
                *entry_lines,
                "2026-12-31 11:00:00.020 | INFO | [Running] 0/4",
                "2026-12-31 11:01:00.000 | INFO | COMMISSION SCAN",
                "2026-12-31 11:01:00.001 | INFO | SCAN DAILY",
                "2026-12-31 11:02:00.000 | INFO | COMMISSION SCAN",
                "2026-12-31 11:02:00.001 | INFO | SHOWING COMMISSION",
                "2026-12-31 11:02:00.002 | INFO | Urgent commission",
                *_commission_lines(
                    "2026-12-31 11:02:00.010",
                    "连续委托",
                    "e" * 32,
                    "urgent_part",
                    "pending",
                    "0:30:00",
                    "0:27:00",
                ),
                "2026-12-31 11:02:00.020 | INFO | [Running] 0/4",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    parsed_logs, summary = analyze_paths([log_path])

    assert len(parsed_logs[0].snapshots) == 3
    assert parsed_logs[0].snapshots[1].scan_complete is False
    assert parsed_logs[0].snapshots[2].new_urgent_candidates == []
    assert summary["incomplete_scan_count"] == 1


def _snapshot_with_entry(index: int, scan_time: str, entry: CommissionEntry) -> ScanSnapshot:
    snapshot = ScanSnapshot(
        source_file="fixture.txt",
        scan_index=index,
        scan_time=scan_time,
        source_line=index,
        showing_time=scan_time,
        running_marker_seen=True,
        urgent_heading=True,
        urgent_all=[entry],
        context={},
    )
    snapshot.scan_complete = True
    return snapshot


def _entry(name: str, repeat_count: int, expire: str | None) -> CommissionEntry:
    return CommissionEntry(
        name=name,
        suffix_hash="f" * 32,
        genre="urgent_box",
        status="pending",
        duration="1:00:00",
        expire=expire,
        repeat_count=repeat_count,
        source_line=1,
        source_time=None,
    )


def test_expire_at_matching_handles_punctuation_repeat_and_tag_changes() -> None:
    tracker = CandidateTracker()
    first = _snapshot_with_entry(
        1,
        "2026-12-31 12:00:00.000",
        _entry("NYB物资交接", 2, "1:00:00"),
    )
    second = _snapshot_with_entry(
        2,
        "2026-12-31 12:10:00.000",
        _entry("NYB物资交接。", 1, "0:50:00"),
    )
    third = _snapshot_with_entry(
        3,
        "2026-12-31 12:20:00.000",
        _entry("NYB物资交接", 1, "1:50:00"),
    )
    fourth = _snapshot_with_entry(
        4,
        "2026-12-31 12:30:00.000",
        _entry("BIW物资交接", 1, "1:40:00"),
    )

    tracker.annotate(first)
    tracker.annotate(second)
    tracker.annotate(third)
    tracker.annotate(fourth)

    assert second.new_urgent_candidates == []
    assert third.new_urgent_candidates[0]["expire_reset"] is True
    assert fourth.new_urgent_candidates[0]["commission"]["name"] == "BIW物资交接"
    assert fourth.new_urgent_candidates[0]["counts_as_new"] is True

    punctuation_tracker = CandidateTracker()
    punctuation_tracker.annotate(
        _snapshot_with_entry(
            1,
            "2026-12-31 13:00:00.000",
            _entry("解救商船", 1, "2:00:00"),
        )
    )
    punctuation_second = _snapshot_with_entry(
        2,
        "2026-12-31 13:10:00.000",
        replace(_entry("，解救商船", 1, "1:50:00"), suffix_hash="e" * 32),
    )
    punctuation_tracker.annotate(punctuation_second)
    assert punctuation_tracker.previous_entries is not None
    assert punctuation_second.new_urgent_candidates == []

    tracker.reset_baseline()
    reset_snapshot = _snapshot_with_entry(
        1,
        "2026-12-31 15:00:00.000",
        _entry("敌袭", 1, "1:00:00"),
    )
    tracker.annotate(reset_snapshot)
    assert reset_snapshot.new_urgent_candidates == []


def _check_conflict(snapshot, prior_index, delta):
    assert len(snapshot.new_urgent_candidates) == 1
    candidate = snapshot.new_urgent_candidates[0]
    assert candidate["reason"] == "reappeared_same_expire_name_conflict"
    assert candidate["previous_scan_index"] == prior_index
    assert candidate["expire_at_delta_seconds"] == delta
    assert candidate["expire_reset"] is False
    assert candidate["counts_as_new"] is False


def test_different_names_with_or_without_identical_suffix() -> None:
    # Deliberately give both books the same duration to isolate the name check.
    first = replace(_entry("支援玛丽岛", 1, "1:00:00"), genre="urgent_book", duration="2:00:00")
    for suffix in ("b" * 32, first.suffix_hash, ""):
        current = replace(first, name="支援特林岛", expire="0:59:00", suffix_hash=suffix)
        for stale in (False, True):
            tracker = CandidateTracker()
            if stale:
                tracker.annotate(_snapshot_with_entry(1, "2026-12-30 16:01:00.000", current))
            tracker.annotate(_snapshot_with_entry(2, "2026-12-31 16:00:00.000", first))
            last = _snapshot_with_entry(3, "2026-12-31 16:01:00.000", current)
            tracker.annotate(last)
            _check_conflict(last, 2, 0)


def test_expired_namesake_does_not_hide_current_conflict() -> None:
    # Observations at lines 36831 and 38924 of 2026-09-23_71测试.txt.
    prior = replace(_entry("敌袭", 1, "11:11:56"), genre="urgent_cube", duration="3:00:00")
    for suffix in ("a" * 32, prior.suffix_hash):
        current = replace(prior, name="敌袭Ⅱ", expire="10:53:59", suffix_hash=suffix)
        tracker = CandidateTracker()
        tracker.annotate(_snapshot_with_entry(1, "2026-09-22 12:51:34.703", current))
        tracker.annotate(_snapshot_with_entry(2, "2026-09-23 12:33:37.830", prior))
        last = _snapshot_with_entry(3, "2026-09-23 12:51:34.703", current)
        tracker.annotate(last)
        _check_conflict(last, 2, 0.127)


def test_deadline_index_boundaries_and_reset() -> None:
    # Neighbouring two-minute buckets across midnight. Actual thresholds are
    # still 120 seconds for a match and 10 seconds for a possible OCR conflict.
    for seconds, expected in [(120, "reappeared_same_expire"), (121, "reappeared_with_expire_reset")]:
        tracker = CandidateTracker()
        tracker.annotate(_snapshot_with_entry(1, "2026-12-31 23:50:00.000", _entry("Test", 1, "0:09:59")))
        tracker.annotate(_snapshot_with_entry(2, "2026-12-31 23:51:00.000", _entry("Other", 1, "1:00:00")))
        last = _snapshot_with_entry(3, "2026-12-31 23:52:00.000",
                                    _entry("Test", 1, "0:09:59" if seconds == 120 else "0:10:00"))
        tracker.annotate(last)
        assert last.new_urgent_candidates[0]["reason"] == expected
        tracker.reset_baseline()
        tracker.annotate(_snapshot_with_entry(4, "2026-12-31 23:51:00.000", _entry("Other", 1, "1:00:00")))
        tracker.annotate(last)
        assert last.new_urgent_candidates[0]["reason"] == "first_seen_after_baseline"
    for expire, expected in [("0:09:09", False), ("0:09:10", True)]:
        tracker = CandidateTracker()
        tracker.annotate(_snapshot_with_entry(1, "2026-12-31 23:50:00.000", _entry("A", 1, "0:09:59")))
        last = _snapshot_with_entry(2, "2026-12-31 23:51:00.000", _entry("B", 1, expire))
        tracker.annotate(last)
        assert last.new_urgent_candidates[0]["counts_as_new"] == expected


def test_deadline_index_preserves_ties_across_buckets() -> None:
    tracker = CandidateTracker()
    first = _snapshot_with_entry(1, "2026-12-31 11:00:00.000", _entry("same", 1, "1:01:00"))
    first.urgent_all.append(_entry("same", 2, "0:59:00"))
    tracker.annotate(first)
    tracker.annotate(replace(first, scan_index=2, urgent_all=[]))
    last = _snapshot_with_entry(3, "2026-12-31 11:01:00.000", _entry("same", 1, "0:59:00"))
    tracker.annotate(last)
    candidate, = last.new_urgent_candidates
    assert candidate["expire_at_delta_seconds"] == 60
    assert candidate["eq_compatible_with_previous"] is True


def test_a8_recovery_and_reset() -> None:
    tracker = CandidateTracker()
    for i, expire in enumerate(("0:04:00", "0:03:00", None, "0:01:00", "2:00:00"), 1):
        s = _snapshot_with_entry(i, f"2026-12-31 10:0{i}:00.000", _entry("A8", 1, expire))
        if expire is None:
            s.urgent_all.clear()
            s.urgent_heading = False
        tracker.annotate(s)
        if i <= 3:
            assert s.new_urgent_candidates == []
        elif i == 4:
            assert s.new_urgent_candidates[0]["reason"] == "reappeared_same_expire"
            assert s.new_urgent_candidates[0]["counts_as_new"] is False
        else:
            assert s.new_urgent_candidates[0]["reason"] == "reappeared_with_expire_reset"
            assert s.new_urgent_candidates[0]["counts_as_new"] is True


def test_missing_or_zero_expiry_then_recovery() -> None:
    for value in (None, "0:00:00"):
        tracker = CandidateTracker()
        missing = _snapshot_with_entry(1, "2026-12-31 10:00:00.000", _entry("A8", 1, value))
        tracker.annotate(missing)
        assert missing.new_urgent_candidates == []
        known = _snapshot_with_entry(2, "2026-12-31 10:01:00.000", _entry("A8", 1, "1:00:00"))
        tracker.annotate(known)
        assert known.new_urgent_candidates[0]["counts_as_new"] is False
        assert known.new_urgent_candidates[0]["reason"] == "reappeared_after_unknown_expire"
        assert missing.to_dict()["pending_expire_missing_lines"] == [1]
        assert missing.to_dict()["urgent_filtered"][0]["expire_at"] is None
        later = _snapshot_with_entry(3, "2026-12-31 10:02:00.000", _entry("A9", 1, value))
        tracker.annotate(later)
        assert later.new_urgent_candidates == []


def test_cli_keeps_unknowns_separate_from_zero_and_resets_batches(tmp_path: Path) -> None:
    inputs = []
    for day, time, timer in [
        ("2026-12-30", "23:59:00", "0:00:00"),
        ("2026-12-31", "00:01:00", "1:00:00"),
    ]:
        log = tmp_path / (day + "_71测试.txt")
        stamp = f"{day} {time}.000"
        lines = [
            f"{stamp} | INFO | COMMISSION SCAN",
            f"{stamp} | INFO | SHOWING COMMISSION",
            f"{stamp} | INFO | Daily commission",
            f"{stamp} | INFO | Urgent commission",
            *_commission_lines(stamp, "A8", "a" * 32, "urgent_cube", "pending", "1:00:00", timer),
            f"{stamp} | INFO | [Running] 0/4",
        ]
        log.write_text("\n".join(lines) + "\n", encoding="utf-8")
        inputs.append(str(log))
    output, summary = tmp_path / "board.jsonl", tmp_path / "summary.json"
    for flags, expected in [([], 1), (["--reset-baseline-between-files"], 0)]:
        with redirect_stderr(io.StringIO()):
            assert main([*inputs, "--output", str(output), "--summary", str(summary), *flags]) == 0
        first, second = map(json.loads, output.read_text(encoding="utf-8").splitlines())
        stats = json.loads(summary.read_text(encoding="utf-8"))
        assert first["pending_expire_missing_lines"] == [5]
        assert len(second["new_urgent_candidates"]) == expected
        assert stats["pending_expire_missing_count"] == 1
        assert stats["empty_urgent_board_scans"] == 0
        assert stats["uncertain_reappeared_count"] == expected
        assert stats["new_urgent_candidate_count"] == 0


def _check_path_conflict(folder: Path, *args: str) -> None:
    def contents():
        return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    before = contents()
    stderr, stdout = io.StringIO(), io.StringIO()
    with redirect_stderr(stderr), redirect_stdout(stdout):
        code = main(list(args))
    assert contents() == before, args
    assert code == 2 and "conflict" in stderr.getvalue(), args
    assert not stdout.getvalue()


def test_cli_rejects_output_over_input(tmp_path: Path) -> None:
    log = tmp_path / "71测试.txt"
    _write_fixture(log)
    _check_path_conflict(tmp_path, str(log), "--output", str(log))


def test_cli_rejects_summary_over_input_before_opening_output(tmp_path: Path) -> None:
    log = tmp_path / "71测试.txt"
    output = tmp_path / "kept.jsonl"
    _write_fixture(log)
    output.write_bytes(b"previous result")
    _check_path_conflict(tmp_path, str(log), "--output", str(output), "--summary", str(log))


def test_cli_rejects_shared_output_and_summary(tmp_path: Path) -> None:
    log = tmp_path / "71测试.txt"
    _write_fixture(log)
    target = tmp_path / "result.json"
    _check_path_conflict(tmp_path, str(log), "--output", str(target), "--summary", str(target))
    # On Windows, Python 3.7 can leave a missing file relative after resolve().
    cwd = Path.cwd()
    try:
        os.chdir(tmp_path)
        _check_path_conflict(tmp_path, log.name, "--output", target.name, "--summary", str(target))
    finally:
        os.chdir(cwd)
    target.write_bytes(b"keep")
    alias = tmp_path / "child" / ".." / target.name
    _check_path_conflict(tmp_path, str(log), "--output", str(target), "--summary", str(alias))
    assert not (tmp_path / "child").exists()


def test_cli_checks_all_expanded_inputs_and_aliases(tmp_path: Path) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    first, second = logs / "a.txt", logs / "b.txt"
    _write_fixture(first)
    _write_fixture(second)
    _check_path_conflict(tmp_path, str(logs / "*.txt"), "--summary", str(second))
    _check_path_conflict(tmp_path, str(logs), "--output", str(logs / ".." / "logs" / "b.txt"))
    if os.name == "nt":
        _check_path_conflict(tmp_path, str(first), "--output", str(logs / "A.TXT"))
    link = tmp_path / "alias.json"
    try:
        os.link(second, link)
    except (OSError, NotImplementedError):
        return  # Some filesystems do not support hard links.
    _check_path_conflict(tmp_path, str(logs), "--output", str(link))
    _check_path_conflict(tmp_path, str(first), "--output", str(link), "--summary", str(second))


def test_cli_allows_distinct_paths_and_stdout(tmp_path: Path) -> None:
    log = tmp_path / "71测试.txt"
    _write_fixture(log)
    original = log.read_bytes()
    output = tmp_path / "results" / "board.jsonl"
    summary = tmp_path / "results" / "summary.json"
    stdout = io.StringIO()
    with redirect_stderr(io.StringIO()), redirect_stdout(stdout):
        assert main([str(log), "--output", str(output), "--summary", str(summary)]) == 0
        assert stdout.getvalue() == ""
        assert main([str(log)]) == 0
    assert log.read_bytes() == original
    assert output.read_text(encoding="utf-8") == stdout.getvalue()
    stats = json.loads(summary.read_text(encoding="utf-8"))
    assert stats["commission_scan_count"] == 3 and stats["new_urgent_candidate_count"] == 1


if __name__ == "__main__":
    test_parse_clock_seconds()
    test_parse_commission_without_suffix_and_invalid()
    with TemporaryDirectory() as directory:
        test_analyze_commission_snapshots_and_reappearance(Path(directory))
        test_incomplete_scan_does_not_reset_baseline(Path(directory))
        test_cli_keeps_unknowns_separate_from_zero_and_resets_batches(Path(directory))
    test_expire_at_matching_handles_punctuation_repeat_and_tag_changes()
    test_different_names_with_or_without_identical_suffix()
    test_expired_namesake_does_not_hide_current_conflict()
    test_deadline_index_boundaries_and_reset()
    test_deadline_index_preserves_ties_across_buckets()
    test_a8_recovery_and_reset()
    test_missing_or_zero_expiry_then_recovery()
    for case in (
        test_cli_rejects_output_over_input,
        test_cli_rejects_summary_over_input_before_opening_output,
        test_cli_rejects_shared_output_and_summary,
        test_cli_checks_all_expanded_inputs_and_aliases,
        test_cli_allows_distinct_paths_and_stdout,
    ):
        with TemporaryDirectory() as directory:
            case(Path(directory))
    print("tests passed")
