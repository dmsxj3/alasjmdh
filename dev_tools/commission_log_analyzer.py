"""Offline parser for ALAS commission and campaign logs.

The parser deliberately reads log files without importing the runtime.  It
keeps the full urgent-board snapshots, filters converted ``night`` entries
using ``category_str``, and reports ``Get urgent commission`` separately.
"""

from __future__ import annotations

import argparse
import collections
import glob
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Iterable, TextIO


TIMESTAMP_RE = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3})"
    r"\s+\|\s+(?P<level>[^|]+)\s+\|\s+(?P<body>.*)$"
)
COMMISSION_RE = re.compile(
    r"\[Commission\]\s*(?P<name>.*?)\s*"
    r"(?:\|\s*(?P<suffix_hash>[0-9a-f]{32}))?\s*"
    r"\(Genre:\s*(?P<genre>[^,)]+),"
)
INVALID_COMMISSION_RE = re.compile(
    r"\[Commission\]\s*(?P<name>.*?)\s*"
    r"(?:\|\s*(?P<suffix_hash>[0-9a-f]{32}))?\s*\(Invalid\)"
)
FIELD_RE = {
    "status": re.compile(r"Status:\s*([^,)]+)"),
    "duration": re.compile(r"Duration:\s*((?:\d+\s+days?,\s*)?\d+:\d{2}:\d{2})"),
    "expire": re.compile(r"Expire:\s*((?:\d+\s+days?,\s*)?\d+:\d{2}:\d{2})"),
    "repeat_count": re.compile(r"Repeat:\s*(\d+)"),
}
CAMPAIGN_RUN_RE = re.compile(r"Campaign run:.*?name=([^,\s]+)")
CAMPAIGN_HEADING_RE = re.compile(r"^CAMPAIGN_[A-Z0-9_]+$")
BATTLE_RE = re.compile(r"^BATTLE_(\d+)$")
OCR_OIL_RE = re.compile(r"\[OCR_OIL\s+[^]]+\]\s+([\d,]+)")
ANOMALY_PATTERNS = {
    "game_stuck": re.compile(r"Game stuck|GameStuckError", re.I),
    "connection_error": re.compile(r"ConnectionError", re.I),
    "timeout": re.compile(
        r"TimeoutError|timed out|(?:adb|page|loading|screenshot|request|connection|game|ui)[ _-]*timeout\b",
        re.I,
    ),
    "account_logout": re.compile(r"Account logged out", re.I),
}

SECTION_STOP_PREFIXES = (
    "[Running]",
    "[Commission Filter]",
    "[Filter_sort]",
    "Choose ",
    "No commission chose",
    "Commission run",
    "Commission finish",
    "Pending tasks:",
    "<<< COMMISSION START >>>",
)


def parse_timestamped_line(line: str) -> tuple[str, str] | None:
    """Return ``(timestamp, body)`` for a loguru line."""

    match = TIMESTAMP_RE.match(line.rstrip("\r\n"))
    if match is None:
        return None
    return match.group("timestamp"), match.group("body").strip()


@lru_cache(maxsize=2048)
def parse_clock_seconds(value: str | None) -> int | None:
    """Parse an ALAS duration string into seconds."""

    if not value:
        return None
    value = value.strip()
    day_seconds = 0
    if "," in value:
        day_text, value = value.split(",", 1)
        try:
            day_seconds = int(day_text.strip().split()[0]) * 86400
        except (IndexError, ValueError):
            return None
        value = value.strip()
    try:
        parts = [int(part) for part in value.split(":")]
    except ValueError:
        return None
    if len(parts) == 3:
        hours, minutes, seconds = parts
        return day_seconds + hours * 3600 + minutes * 60 + seconds
    if len(parts) == 2:
        minutes, seconds = parts
        return day_seconds + minutes * 60 + seconds
    return None


@dataclass
class CommissionEntry:
    name: str
    suffix_hash: str
    genre: str
    status: str
    duration: str
    expire: str | None
    repeat_count: int
    source_line: int
    source_time: str | None
    valid: bool = True

    @property
    def category_str(self) -> str:
        return self.genre.split("_", 1)[0]

    @property
    def normalized_name(self) -> str:
        return self.name.strip(" \t\r\n。．.、，,")

    @property
    def genre_str(self) -> str:
        return self.genre.split("_", 1)[1] if "_" in self.genre else self.genre

    @property
    def correlation_key(self) -> tuple[str, ...]:
        """Identity-like fields available in the log, excluding ``expire``."""

        return (
            self.normalized_name,
            self.suffix_hash,
            self.category_str,
            self.genre_str,
            self.status,
            self.duration,
            str(self.repeat_count),
        )

    @property
    def stable_row_key(self) -> tuple[str, ...]:
        """A fallback row key that tolerates suffix-image hash changes."""

        return (
            self.normalized_name,
            self.category_str,
            self.genre_str,
            self.status,
            self.duration,
        )

    @property
    def duration_seconds(self) -> int | None:
        return parse_clock_seconds(self.duration)

    @property
    def has_usable_expire(self) -> bool:
        return (parse_clock_seconds(self.expire) or 0) > 0

    def expire_at(self, scan_time: str | None) -> datetime | None:
        return _expiry_at(scan_time, self.expire)

    @property
    def equality_key(self) -> tuple[str, ...]:
        """The fields used by Commission.__eq__, excluding expire tolerance."""

        return (self.genre, self.status, self.duration, str(self.repeat_count))

    def to_dict(self, reference_time: str | None = None) -> dict[str, object]:
        expire_at = self.expire_at(reference_time or self.source_time)
        return {
            "name": self.name,
            "suffix_hash": self.suffix_hash,
            "category_str": self.category_str,
            "genre_str": self.genre_str,
            "genre": self.genre,
            "status": self.status,
            "duration": self.duration,
            "duration_seconds": parse_clock_seconds(self.duration),
            "expire": self.expire,
            "expire_seconds": parse_clock_seconds(self.expire),
            "expire_at": expire_at.isoformat(sep=" ") if expire_at else None,
            "repeat_count": self.repeat_count,
            "valid": self.valid,
            "source_line": self.source_line,
            "source_time": self.source_time,
        }


@dataclass
class ScanSnapshot:
    source_file: str
    scan_index: int
    scan_time: str | None
    source_line: int
    daily_heading: bool = False
    urgent_heading: bool = False
    showing_time: str | None = None
    running_marker_seen: bool = False
    scan_complete: bool = False
    invalid_commission_count: int = 0
    urgent_all: list[CommissionEntry] = field(default_factory=list)
    context: dict[str, object] = field(default_factory=dict)
    new_urgent_candidates: list[dict[str, object]] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        urgent_filtered = [entry for entry in self.urgent_all if entry.category_str == "urgent"]
        record = {
            "record_type": "commission_scan",
            "source_file": self.source_file,
            "scan_index": self.scan_index,
            "scan_time": self.scan_time,
            "source_line": self.source_line,
            "daily_heading": self.daily_heading,
            "urgent_heading": self.urgent_heading,
            "showing_time": self.showing_time,
            "running_marker_seen": self.running_marker_seen,
            "scan_complete": self.scan_complete,
            "invalid_commission_count": self.invalid_commission_count,
            "urgent_all": [entry.to_dict(self.scan_time) for entry in self.urgent_all],
            "urgent_filtered": [entry.to_dict(self.scan_time) for entry in urgent_filtered],
            "urgent_count": len(urgent_filtered),
            "new_urgent_candidates": self.new_urgent_candidates,
            "context": self.context,
        }
        missing = [
            e.source_line for e in urgent_filtered
            if e.status == "pending" and not e.has_usable_expire
        ]
        if missing:
            record["pending_expire_missing_lines"] = missing
        return record


@dataclass
class ParsedLog:
    source_file: str
    snapshots: list[ScanSnapshot] = field(default_factory=list)
    get_urgent_events: list[dict[str, object]] = field(default_factory=list)
    commission_entry_count: int = 0
    expire_field_count: int = 0
    expire_ocr_count: int = 0
    campaign_end_count: int = 0
    battle_count_markers: int = 0
    oil_ocr_count: int = 0
    urgent_show_entry_count: int = 0
    urgent_show_expire_count: int = 0
    urgent_show_invalid_count: int = 0
    pending_expire_missing_count: int = 0
    invalid_entry_count: int = 0
    anomaly_counts: dict[str, int] = field(default_factory=dict)


@dataclass
class _PendingCommission:
    text: str
    source_line: int
    source_time: str | None
    section: str | None
    snapshot: ScanSnapshot | None


def parse_commission_text(
    text: str,
    source_line: int,
    source_time: str | None,
) -> CommissionEntry | None:
    match = COMMISSION_RE.search(text)
    if match is None:
        invalid_match = INVALID_COMMISSION_RE.search(text)
        if invalid_match is not None:
            return CommissionEntry(
                name=invalid_match.group("name").strip(),
                suffix_hash=invalid_match.group("suffix_hash") or "",
                genre="",
                status="invalid",
                duration="",
                expire=None,
                repeat_count=1,
                source_line=source_line,
                source_time=source_time,
                valid=False,
            )
        return None

    values: dict[str, str | int | None] = {
        "status": None,
        "duration": None,
        "expire": None,
        "repeat_count": 1,
    }
    for field_name, field_regex in FIELD_RE.items():
        field_match = field_regex.search(text)
        if field_match is None:
            continue
        value = field_match.group(1).strip()
        if field_name == "repeat_count":
            values[field_name] = int(value)
        else:
            values[field_name] = value

    if not values["status"] or not values["duration"]:
        return None
    return CommissionEntry(
        name=match.group("name").strip(),
        suffix_hash=match.group("suffix_hash") or "",
        genre=match.group("genre").strip(),
        status=str(values["status"]),
        duration=str(values["duration"]),
        expire=str(values["expire"]) if values["expire"] else None,
        repeat_count=int(values["repeat_count"] or 1),
        source_line=source_line,
        source_time=source_time,
        valid=True,
    )


def _is_section_stop(body: str) -> bool:
    return body.startswith(SECTION_STOP_PREFIXES)


def _finish_pending(parsed: ParsedLog, pending: _PendingCommission | None) -> None:
    if pending is None:
        return
    entry = parse_commission_text(pending.text, pending.source_line, pending.source_time)
    if entry is None:
        return
    parsed.commission_entry_count += 1
    if not entry.valid:
        parsed.invalid_entry_count += 1
        if pending.snapshot is not None:
            pending.snapshot.invalid_commission_count += 1
        if pending.section == "urgent_show":
            parsed.urgent_show_invalid_count += 1
        return
    if entry.expire:
        parsed.expire_field_count += 1
    if pending.section == "urgent_show" and pending.snapshot is not None:
        pending.snapshot.urgent_all.append(entry)
        parsed.urgent_show_entry_count += 1
        if entry.has_usable_expire:
            parsed.urgent_show_expire_count += 1
        elif entry.status == "pending" and entry.category_str == "urgent":
            parsed.pending_expire_missing_count += 1


def parse_log_file(path: Path, *, track_anomalies: bool = True, on_line=None, boards_only=False) -> ParsedLog:
    """Parse one ALAS log file without retaining its raw text."""

    parsed = ParsedLog(source_file=str(path))
    scan_index = 0
    current_snapshot: ScanSnapshot | None = None
    section: str | None = None
    pending: _PendingCommission | None = None
    last_context: dict[str, object] = {
        "campaign": None,
        "campaign_run": None,
        "battle_index": None,
        "oil": None,
    }
    pending_anomalies: set[str] = set()

    def record_anomalies(text: str) -> None:
        matched: list[str] = []
        for anomaly_name, anomaly_regex in ANOMALY_PATTERNS.items():
            if anomaly_regex.search(text):
                parsed.anomaly_counts[anomaly_name] = (
                    parsed.anomaly_counts.get(anomaly_name, 0) + 1
                )
                matched.append(anomaly_name)
        if not matched:
            return
        if current_snapshot is None:
            pending_anomalies.update(matched)
            return
        flags = current_snapshot.context.setdefault("anomaly_flags", [])
        for anomaly_name in matched:
            if anomaly_name not in flags:
                flags.append(anomaly_name)

    def finish_snapshot() -> None:
        nonlocal current_snapshot
        if current_snapshot is not None:
            current_snapshot.scan_complete = (
                current_snapshot.showing_time is not None
                and current_snapshot.running_marker_seen
            )
            parsed.snapshots.append(current_snapshot)
            current_snapshot = None

    with path.open("r", encoding="utf-8", errors="replace") as stream:
        for line_number, raw_line in enumerate(stream, start=1):
            # The common ALAS INFO prefix has fixed columns. Keep the general
            # parser for wrapped rows, other levels and older log formats.
            if boards_only and raw_line[23:33] == " | INFO | " and raw_line.startswith("20"):
                timestamped = raw_line[:23], raw_line[33:].strip()
            else:
                timestamped = parse_timestamped_line(raw_line)
            if on_line is not None:
                on_line(line_number, raw_line, timestamped)
            if track_anomalies:
                record_anomalies(raw_line)
            if pending is not None and timestamped is not None:
                _finish_pending(parsed, pending)
                pending = None

            if timestamped is None:
                if pending is not None:
                    pending.text += " " + raw_line.strip()
                    if ")" in pending.text:
                        _finish_pending(parsed, pending)
                        pending = None
                continue

            timestamp, body = timestamped
            if body == "COMMISSION SCAN":
                _finish_pending(parsed, pending)
                pending = None
                finish_snapshot()
                scan_index += 1
                current_snapshot = ScanSnapshot(
                    source_file=str(path),
                    scan_index=scan_index,
                    scan_time=timestamp,
                    source_line=line_number,
                    context={
                        **last_context,
                        "anomaly_flags": sorted(pending_anomalies),
                    },
                )
                pending_anomalies.clear()
                section = None
                continue

            if not boards_only:
                if body == "Get urgent commission":
                    parsed.get_urgent_events.append(
                        {
                            "record_type": "get_urgent",
                            "source_file": str(path),
                            "timestamp": timestamp,
                            "source_line": line_number,
                        }
                    )

                if body == "<<< CAMPAIGN END >>>":
                    parsed.campaign_end_count += 1
                if body.startswith("[battle_count]"):
                    parsed.battle_count_markers += 1
                oil_match = OCR_OIL_RE.search(body)
                if oil_match:
                    parsed.oil_ocr_count += 1
                    last_context["oil"] = int(oil_match.group(1).replace(",", ""))
                if body.startswith("Campaign run:"):
                    match = CAMPAIGN_RUN_RE.search(body)
                    if match:
                        last_context["campaign_run"] = match.group(1)
                if CAMPAIGN_HEADING_RE.fullmatch(body):
                    last_context["campaign"] = body
                battle_match = BATTLE_RE.fullmatch(body)
                if battle_match:
                    last_context["battle_index"] = int(battle_match.group(1))

                if body.startswith("[EXPIRE "):
                    parsed.expire_ocr_count += 1

            elif current_snapshot is None or (current_snapshot.running_marker_seen and section is None):
                continue
            if current_snapshot is None:
                continue

            if body == "Daily commission":
                current_snapshot.daily_heading = True
                section = "daily_show"
                continue
            if body == "Urgent commission":
                current_snapshot.urgent_heading = True
                section = "urgent_show"
                continue
            if body.startswith("Daily commission:") or body.startswith("Urgent commission:"):
                section = None
                continue
            if body == "SHOWING COMMISSION":
                current_snapshot.showing_time = timestamp
                continue
            if _is_section_stop(body):
                if body.startswith("[Running]"):
                    current_snapshot.running_marker_seen = True
                section = None
                continue

            if body.startswith("[Commission]"):
                pending = _PendingCommission(
                    text=body,
                    source_line=line_number,
                    source_time=timestamp,
                    section=section,
                    snapshot=current_snapshot,
                )
                if ")" in body:
                    _finish_pending(parsed, pending)
                    pending = None

    _finish_pending(parsed, pending)
    finish_snapshot()
    return parsed


def expand_input_paths(inputs: Iterable[str]) -> list[Path]:
    paths: set[Path] = set()
    for value in inputs:
        path = Path(value)
        try:
            is_directory = path.is_dir()
        except OSError:
            is_directory = False
        if is_directory:
            paths.update(candidate for candidate in path.rglob("*.txt") if candidate.is_file())
            continue
        matches = glob.glob(value, recursive=True)
        if matches:
            paths.update(Path(match) for match in matches if Path(match).is_file())
        else:
            try:
                is_file = path.is_file()
            except OSError:
                is_file = False
            if is_file:
                paths.add(path)
    return sorted(paths)


def _expire_seconds(entry: CommissionEntry | dict[str, object]) -> int | None:
    if isinstance(entry, CommissionEntry):
        return parse_clock_seconds(entry.expire)
    value = entry.get("expire_seconds")
    return int(value) if isinstance(value, int) else parse_clock_seconds(entry.get("expire"))  # type: ignore[arg-type]


def _eq_compatible(current: CommissionEntry, previous: CommissionEntry) -> bool:
    if not current.valid or not previous.valid:
        return False
    if current.genre != previous.genre or current.status != previous.status:
        return False
    if current.repeat_count != previous.repeat_count:
        return False
    current_duration = current.duration_seconds
    previous_duration = previous.duration_seconds
    if current_duration is None or previous_duration is None:
        if current.duration != previous.duration:
            return False
    elif abs(current_duration - previous_duration) > 120:
        return False
    if _has_conflicting_tag(current, previous):
        return False
    current_expire = _expire_seconds(current)
    previous_expire = _expire_seconds(previous)
    if (current_expire is None) != (previous_expire is None):
        return False
    if current_expire is None or previous_expire is None:
        return True
    return abs(current_expire - previous_expire) <= 120


@dataclass
class _Observation:
    source_file: str
    scan_index: int
    scan_time: str | None
    entry: CommissionEntry
    group_order: int = 0
    observation_order: int = 0


@lru_cache(maxsize=2048)
def _parse_log_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        if len(value) == 23:
            return datetime.fromisoformat(value)
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S.%f")
    except ValueError:
        return None


@lru_cache(maxsize=2048)
def _expiry_at(scan_time, expire):
    """A board entry is compared, indexed and serialized using the same deadline."""
    when = _parse_log_time(scan_time)
    seconds = parse_clock_seconds(expire)
    if when is not None and seconds and seconds > 0:
        return when + timedelta(seconds=seconds)


def _has_conflicting_tag(current: CommissionEntry, previous: CommissionEntry) -> bool:
    for tag in ("NYB", "BIW"):
        if (tag in current.name.upper()) != (tag in previous.name.upper()):
            return True
    return False


def _row_match_score(
    current: CommissionEntry,
    previous: CommissionEntry,
    current_time: str | None,
    previous_time: str | None,
) -> float | None:
    """Prefer the nearest deadline among compatible rows with the same name."""
    if not current.valid or not previous.valid:
        return None
    if current.genre != previous.genre or current.status != previous.status:
        return None
    # The suffix hash is a crop of the last few glyphs. Different names can
    # share it, so only a normalized name match may bypass the conflict check.
    if not current.normalized_name or current.normalized_name != previous.normalized_name:
        return None
    if _has_conflicting_tag(current, previous):
        return None
    current_duration = current.duration_seconds
    previous_duration = previous.duration_seconds
    if (
        current_duration is not None
        and previous_duration is not None
        and abs(current_duration - previous_duration) > 120
    ):
        return None
    delta = _expire_at_delta_seconds(current, previous, current_time, previous_time)
    return delta if delta is not None and delta <= 120 else None


def _expire_reset(
    current: CommissionEntry,
    previous: CommissionEntry,
    previous_time: str | None,
    current_time: str | None,
) -> bool:
    current_expire = _expire_seconds(current)
    previous_expire = _expire_seconds(previous)
    if current_expire is None or previous_expire is None:
        return False
    current_dt = _parse_log_time(current_time)
    previous_dt = _parse_log_time(previous_time)
    if current_dt is None or previous_dt is None:
        return current_expire > previous_expire + 120
    elapsed = max(0, int((current_dt - previous_dt).total_seconds()))
    return current_expire > previous_expire - elapsed + 120


def _expire_at_delta_seconds(
    current: CommissionEntry,
    previous: CommissionEntry,
    current_time: str | None,
    previous_time: str | None,
) -> float | None:
    current_expire_at = current.expire_at(current_time)
    previous_expire_at = previous.expire_at(previous_time)
    if current_expire_at is None or previous_expire_at is None:
        return None
    return abs((current_expire_at - previous_expire_at).total_seconds())


class CandidateTracker:
    """Track only complete scans and preserve continuity across log files."""

    def __init__(self) -> None:
        self.previous_entries: list[CommissionEntry] | None = None
        self.previous_snapshot: ScanSnapshot | None = None
        self.latest: dict[tuple[str, ...], _Observation] = {}
        self.deadlines = {}
        self.observation_count = 0
        self.unknown_expiry: dict[tuple[str, ...], _Observation] = {}

    def reset_baseline(self) -> None:
        """Start a new controlled observation batch."""
        self.previous_entries = None
        self.previous_snapshot = None
        self.latest.clear()
        self.deadlines.clear()
        self.observation_count = 0
        self.unknown_expiry.clear()

    @staticmethod
    def _slot(entry, scan_time):
        deadline = entry.expire_at(scan_time)
        if deadline is not None:
            return (deadline - datetime.min) // timedelta(minutes=2)

    def _remember(self, obs):
        entry = obs.entry
        key = entry.stable_row_key
        previous = self.latest.get(key)
        # Equal score and scan time used to select the first group, then
        # its earliest observation. Deadline buckets have a different order.
        obs.group_order = previous.group_order if previous else len(self.latest)
        obs.observation_order = self.observation_count
        self.observation_count += 1
        if previous is None or ((_parse_log_time(obs.scan_time) or datetime.min)
                                > (_parse_log_time(previous.scan_time) or datetime.min)):
            self.latest[key] = obs
        slot = self._slot(entry, obs.scan_time)
        if slot is not None:
            names = self.deadlines.setdefault((entry.genre, entry.status, slot), {})
            names.setdefault(entry.normalized_name, []).append(obs)

    def _nearby(self, entry, scan_time, same_name):
        # Both existing tolerances (120s and 10s) fit in the current two-minute
        # slot and its neighbours. The exact checks below still decide matches.
        slot = self._slot(entry, scan_time)
        if slot is None:
            return
        name = entry.normalized_name
        for index in (slot - 1, slot, slot + 1):
            names = self.deadlines.get((entry.genre, entry.status, index), {})
            if same_name:
                yield from names.get(name, ())
            else:
                for other, observations in names.items():
                    if other != name:
                        yield from observations

    def _find_prior(self, entry, current_time):
        candidates = []
        for obs in self._nearby(entry, current_time, same_name=True):
            score = _row_match_score(entry, obs.entry, current_time, obs.scan_time)
            if score is not None:
                candidates.append((score, obs))
        if candidates:
            return self._nearest(candidates)
        # A much older namesake can still establish an expiry reset.
        return self.latest.get(entry.stable_row_key)

    def _find_uncertain_same_expire(self, entry, current_time):
        """Find a possible same-row OCR collision without treating names as equal."""
        candidates = []
        current_duration = entry.duration_seconds
        if current_duration is None:
            return None
        for obs in self._nearby(entry, current_time, same_name=False):
            duration = obs.entry.duration_seconds
            if duration is None or abs(current_duration - duration) > 120:
                continue
            if _has_conflicting_tag(entry, obs.entry):
                continue
            delta = _expire_at_delta_seconds(entry, obs.entry, current_time, obs.scan_time)
            if delta is not None and delta <= 10:
                candidates.append((delta, obs))
        return self._nearest(candidates) if candidates else None

    @staticmethod
    def _nearest(candidates: list[tuple[float, _Observation]]) -> _Observation:
        # Prefer the most recent scan for equal differences.
        nearest = min(delta for delta, _ in candidates)
        return max(
            (obs for delta, obs in candidates if delta == nearest),
            key=lambda obs: (obs.scan_time or "", -obs.group_order, -obs.observation_order),
        )

    def annotate(self, snapshot: ScanSnapshot) -> None:
        if not snapshot.scan_complete:
            snapshot.new_urgent_candidates = []
            return

        pending = [
            entry
            for entry in snapshot.urgent_all
            if entry.valid and entry.category_str == "urgent" and entry.status == "pending"
        ]
        current_entries = [entry for entry in pending if entry.has_usable_expire]
        candidates: list[dict[str, object]] = []
        if self.previous_entries is not None:
            matched_previous: set[int] = set()
            # A row can only match the same normalized title. Keep duplicate
            # positions distinct and retain the original order for ties.
            by_name = collections.defaultdict(list)
            for i, previous in enumerate(self.previous_entries):
                by_name[previous.normalized_name].append((i, previous))
            for entry in current_entries:
                matches = [
                    (
                        index,
                        _row_match_score(
                            entry,
                            previous,
                            snapshot.scan_time,
                            self.previous_snapshot.scan_time if self.previous_snapshot else None,
                        ),
                    )
                    for index, previous in by_name.get(entry.normalized_name, ())
                    if index not in matched_previous
                ]
                matches = [(index, score) for index, score in matches if score is not None]
                match_index = min(matches, key=lambda item: item[1])[0] if matches else None
                if match_index is not None:
                    matched_previous.add(match_index)
                    continue

                prior = self._find_prior(entry, snapshot.scan_time)
                same_instance = prior and _row_match_score(
                    entry, prior.entry, snapshot.scan_time, prior.scan_time
                ) is not None
                # Known same-instance evidence wins. Check ambiguity before
                # using a stale namesake as evidence of a timer reset.
                conflict = unknown = None
                if not same_instance:
                    conflict = self._find_uncertain_same_expire(entry, snapshot.scan_time)
                    unknown = self.unknown_expiry.get(entry.stable_row_key)
                    prior = conflict or unknown or prior
                prior_entry = prior.entry if prior else None
                reset = bool(
                    prior
                    and prior_entry
                    and _expire_reset(
                        entry,
                        prior_entry,
                        prior.scan_time,
                        snapshot.scan_time,
                    )
                )
                expire_at_delta = (
                    _expire_at_delta_seconds(
                        entry,
                        prior_entry,
                        snapshot.scan_time,
                        prior.scan_time,
                    )
                    if prior and prior_entry
                    else None
                )
                if same_instance:
                    reason = "reappeared_same_expire"
                elif conflict:
                    reason = "reappeared_same_expire_name_conflict"
                elif unknown:
                    reason = "reappeared_after_unknown_expire"
                elif not prior_entry:
                    reason = "first_seen_after_baseline"
                elif reset:
                    reason = "reappeared_with_expire_reset"
                else:
                    reason = "reappeared_without_clear_reset"
                candidates.append(
                    {
                        "commission": entry.to_dict(snapshot.scan_time),
                        "reason": reason,
                        "previous_scan_index": prior.scan_index if prior else None,
                        "previous_source_file": prior.source_file if prior else None,
                        "expire_reset": reset,
                        "expire_at_delta_seconds": expire_at_delta,
                        "counts_as_new": reason
                        in {"first_seen_after_baseline", "reappeared_with_expire_reset"},
                        "eq_compatible_with_previous": bool(
                            prior_entry and _eq_compatible(entry, prior_entry)
                        ),
                    }
                )

        snapshot.new_urgent_candidates = candidates
        self.previous_entries = current_entries
        self.previous_snapshot = snapshot
        # Keep unknowns for one complete board. They cannot establish a
        # deadline, but reading one on the next board does not prove a spawn.
        self.unknown_expiry = {
            e.stable_row_key: _Observation(
                snapshot.source_file, snapshot.scan_index, snapshot.scan_time, e
            )
            for e in pending if not e.has_usable_expire
        }
        for entry in current_entries:
            self._remember(_Observation(
                snapshot.source_file, snapshot.scan_index, snapshot.scan_time, entry
            ))


def add_new_candidate_annotations(parsed_logs: list[ParsedLog]) -> None:
    """Annotate scans with disappearance/reappearance candidates."""

    tracker = CandidateTracker()
    for parsed in parsed_logs:
        for snapshot in parsed.snapshots:
            tracker.annotate(snapshot)


def build_summary(parsed_logs: list[ParsedLog]) -> dict[str, object]:
    category_counts: collections.Counter[str] = collections.Counter()
    filtered_counts: collections.Counter[str] = collections.Counter()
    snapshots = [snapshot for parsed in parsed_logs for snapshot in parsed.snapshots]
    candidates = [
        candidate
        for snapshot in snapshots
        for candidate in snapshot.new_urgent_candidates
    ]
    reappeared_candidates = [
        candidate for candidate in candidates if candidate["previous_scan_index"] is not None
    ]
    new_candidates = [candidate for candidate in candidates if candidate["counts_as_new"]]
    same_expire_candidates = [
        candidate for candidate in candidates if candidate["reason"] == "reappeared_same_expire"
    ]
    uncertain_reappeared_candidates = [
        candidate
        for candidate in candidates
        if candidate["reason"]
        in {
            "reappeared_without_clear_reset",
            "reappeared_same_expire_name_conflict",
            "reappeared_after_unknown_expire",
        }
    ]
    uncertain_name_conflict_candidates = [
        candidate
        for candidate in candidates
        if candidate["reason"] == "reappeared_same_expire_name_conflict"
    ]
    candidate_reason_counts = collections.Counter(
        str(candidate["reason"]) for candidate in candidates
    )
    for snapshot in snapshots:
        for entry in snapshot.urgent_all:
            category_counts[entry.category_str] += 1
            if entry.category_str == "urgent":
                filtered_counts[entry.genre] += 1
    return {
        "record_type": "commission_log_summary",
        "source_files": [parsed.source_file for parsed in parsed_logs],
        "file_count": len(parsed_logs),
        "commission_scan_count": len(snapshots),
        "complete_scan_count": sum(1 for snapshot in snapshots if snapshot.scan_complete),
        "incomplete_scan_count": sum(1 for snapshot in snapshots if not snapshot.scan_complete),
        "showing_commission_count": sum(
            1 for snapshot in snapshots if snapshot.showing_time is not None
        ),
        "urgent_heading_count": sum(
            1 for snapshot in snapshots if snapshot.urgent_heading
        ),
        "empty_filtered_urgent_scans": sum(
            1
            for snapshot in snapshots
            if snapshot.scan_complete and not any(
                entry.category_str == "urgent" for entry in snapshot.urgent_all
            )
        ),
        "empty_urgent_board_scans": sum(
            1
            for snapshot in snapshots
            if snapshot.scan_complete and not snapshot.urgent_all
        ),
        "commission_entry_count": sum(parsed.commission_entry_count for parsed in parsed_logs),
        "urgent_show_entry_count": sum(parsed.urgent_show_entry_count for parsed in parsed_logs),
        "urgent_show_expire_count": sum(parsed.urgent_show_expire_count for parsed in parsed_logs),
        "urgent_show_invalid_count": sum(
            parsed.urgent_show_invalid_count for parsed in parsed_logs
        ),
        "pending_expire_missing_count": sum(
            parsed.pending_expire_missing_count for parsed in parsed_logs
        ),
        "invalid_entry_count": sum(parsed.invalid_entry_count for parsed in parsed_logs),
        "expire_field_count": sum(parsed.expire_field_count for parsed in parsed_logs),
        "expire_ocr_count": sum(parsed.expire_ocr_count for parsed in parsed_logs),
        "get_urgent_count": sum(len(parsed.get_urgent_events) for parsed in parsed_logs),
        "campaign_end_count": sum(parsed.campaign_end_count for parsed in parsed_logs),
        "battle_count_markers_all": sum(parsed.battle_count_markers for parsed in parsed_logs),
        "oil_ocr_count": sum(parsed.oil_ocr_count for parsed in parsed_logs),
        "anomaly_counts": dict(
            collections.Counter(
                {
                    name: sum(parsed.anomaly_counts.get(name, 0) for parsed in parsed_logs)
                    for name in ANOMALY_PATTERNS
                }
            )
        ),
        "anomaly_counts_scope": "matching log lines, not unique incidents",
        "urgent_category_counts": dict(category_counts),
        "filtered_urgent_genre_counts": dict(filtered_counts),
        "new_urgent_candidate_count": len(new_candidates),
        "reappeared_candidate_count": len(reappeared_candidates),
        "first_seen_after_baseline_count": len(candidates) - len(reappeared_candidates),
        "reappeared_same_expire_count": len(same_expire_candidates),
        "uncertain_reappeared_count": len(uncertain_reappeared_candidates),
        "uncertain_name_conflict_count": len(uncertain_name_conflict_candidates),
        "eq_compatible_candidate_count": sum(
            1 for candidate in candidates if candidate["eq_compatible_with_previous"]
        ),
        "candidate_reason_counts": dict(candidate_reason_counts),
    }


def merge_summaries(parts: Iterable[dict[str, object]]) -> dict[str, object]:
    summaries = list(parts)
    if not summaries:
        return {"record_type": "commission_log_summary", "file_count": 0}
    merged = dict(summaries[0])
    merged["source_files"] = []
    for summary in summaries:
        merged["source_files"] += summary.get("source_files", [])  # type: ignore[operator]
    merged["file_count"] = len(merged["source_files"])
    numeric_fields = (
        "commission_scan_count",
        "complete_scan_count",
        "incomplete_scan_count",
        "showing_commission_count",
        "urgent_heading_count",
        "empty_filtered_urgent_scans",
        "empty_urgent_board_scans",
        "commission_entry_count",
        "urgent_show_entry_count",
        "urgent_show_expire_count",
        "urgent_show_invalid_count",
        "pending_expire_missing_count",
        "invalid_entry_count",
        "expire_field_count",
        "expire_ocr_count",
        "get_urgent_count",
        "campaign_end_count",
        "battle_count_markers_all",
        "oil_ocr_count",
        "new_urgent_candidate_count",
        "reappeared_candidate_count",
        "first_seen_after_baseline_count",
        "reappeared_same_expire_count",
        "uncertain_reappeared_count",
        "uncertain_name_conflict_count",
        "eq_compatible_candidate_count",
    )
    for field_name in numeric_fields:
        merged[field_name] = sum(int(summary.get(field_name, 0)) for summary in summaries)
    for field_name in (
        "urgent_category_counts",
        "filtered_urgent_genre_counts",
        "anomaly_counts",
    ):
        counter: collections.Counter[str] = collections.Counter()
        for summary in summaries:
            counter.update(summary.get(field_name, {}))  # type: ignore[arg-type]
        merged[field_name] = dict(counter)
    reason_counter: collections.Counter[str] = collections.Counter()
    for summary in summaries:
        reason_counter.update(summary.get("candidate_reason_counts", {}))  # type: ignore[arg-type]
    merged["candidate_reason_counts"] = dict(reason_counter)
    return merged


def analyze_paths(paths: Iterable[Path]) -> tuple[list[ParsedLog], dict[str, object]]:
    parsed_logs = [parse_log_file(path) for path in paths]
    add_new_candidate_annotations(parsed_logs)
    return parsed_logs, build_summary(parsed_logs)


def write_jsonl(records: Iterable[dict[str, object]], stream: TextIO) -> None:
    for record in records:
        stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "inputs",
        nargs="+",
        help="Log files, directories, or recursive glob patterns",
    )
    parser.add_argument("--output", type=Path, help="JSONL output path")
    parser.add_argument("--summary", type=Path, help="JSON summary output path")
    parser.add_argument(
        "--reset-baseline-between-files",
        action="store_true",
        help="Start a new observation batch at each input file",
    )
    return parser


def _check_output_paths(inputs: list[Path], output: Path | None, summary: Path | None) -> None:
    """Reject aliases before either destination can truncate a file."""
    if output is None and summary is None:
        return
    protected = [path.resolve() for path in inputs]
    for option, path in (("--output", output), ("--summary", summary)):
        if path is None:
            continue
        # Windows Python 3.7 may leave a missing relative path unresolved.
        target = (Path.cwd() / path).resolve()
        # Resolved names also cover new outputs. Existing hard links need samefile().
        if target in protected or (
            target.exists() and any(p.exists() and target.samefile(p) for p in protected)
        ):
            raise ValueError(f"Path conflict for {option}: {path}. Use distinct input and output files.")
        protected.append(target)


def main(argv: list[str] | None = None) -> int:
    args = build_argument_parser().parse_args(argv)
    paths = expand_input_paths(args.inputs)
    if not paths:
        print("No log files matched the input", file=sys.stderr)
        return 2

    try:
        _check_output_paths(paths, args.output, args.summary)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Cannot use output paths: {exc}", file=sys.stderr)
        return 2

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        output_stream: TextIO = args.output.open("w", encoding="utf-8", newline="\n")
    else:
        output_stream = sys.stdout

    tracker = CandidateTracker()
    summary_parts: list[dict[str, object]] = []
    try:
        for path_index, path in enumerate(paths):
            if path_index and args.reset_baseline_between_files:
                tracker.reset_baseline()
            parsed = parse_log_file(path)
            for snapshot in parsed.snapshots:
                tracker.annotate(snapshot)
            summary_parts.append(build_summary([parsed]))
            records = [
                *[snapshot.to_dict() for snapshot in parsed.snapshots],
                *parsed.get_urgent_events,
            ]
            records.sort(
                key=lambda record: (
                    record.get("scan_time", record.get("timestamp", "")),
                    record.get("source_line", 0),
                )
            )
            write_jsonl(records, output_stream)
    finally:
        if args.output:
            output_stream.close()

    summary = merge_summaries(summary_parts)

    if args.summary:
        args.summary.parent.mkdir(parents=True, exist_ok=True)
        args.summary.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print(json.dumps(summary, ensure_ascii=False), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
