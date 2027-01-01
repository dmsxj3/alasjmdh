"""Offline, per-file commission intervals and sortie oil measurements.

One continuous account per invocation. Candidate matching can continue across
files, but map attribution needs two complete boards in the same raw log.
Rates include one 10-oil entry per sortie. Individual battle deltas are raw.
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from bisect import bisect_left, bisect_right
from dataclasses import asdict, dataclass, field
from datetime import datetime
from itertools import groupby
from operator import itemgetter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deploy.atomic import atomic_write
from dev_tools.commission_log_analyzer import (
    ANOMALY_PATTERNS, BATTLE_RE, CandidateTracker, CommissionEntry, ScanSnapshot, _check_output_paths,
    expand_input_paths, parse_clock_seconds, parse_log_file, write_jsonl,
)
from dev_tools.commission_timing import BattleTimeline, milliseconds

RUN = re.compile(r'^Campaign run:\s*(?:event="?([^",\s]+)"?,\s*)?name="?([^",\s]+)"?\s*$')
LEGACY_EVENT = re.compile(r"Stage name (\S+) is from event (\S+)")
RUN_COUNT = re.compile(r"Count(?: remain)?: \d+")
FARMING_MAP = re.compile(r"1[2-6]-[1-4]|event_[^/]+/[abt][1-9]\d*", re.I)
EXPIRE = re.compile(r"^\[EXPIRE [^]]+\]\s*(\d+:\d\d:\d\d)$")
PRE_ENTRY_STOPS = {"Emotion control", "Delay current task to prevent emotion control in the future",
                   "<<< FINDING FLAGSHIP >>>", "<<< FINDING VANGUARD >>>"}
OIL = re.compile(r'^\[OCR_OIL\s+[^]]+\]\s*(\d+|\d{1,3}(?:,\d{3})+)$')
ENTRY_OIL = 10
END = "<<< CAMPAIGN END >>>"
STARTS = ("[BattleUI]", "Auto Search combat execute", "Combat execute",
          "Auto search combat loading", "is_combat_executing", "Combat preparation.")
RESTART = ("Task call: Restart", "App stop:", "App start:", "Game restart")
EXTERNAL = re.compile(
    r'^(?:<<< (?:REWARD RECEIVE|MAIL|SUPPLY PACK|BUY OIL) >>>|'
    r'Buy oil\b|Oil maxed, buy food|(?:Receive|Claim) (?:mail|commission reward|supply pack)\b|'
    r'Scheduler: Start task .(?:Commission|Reward|Freebies|Mail|Shop|BuyOil))', re.I
)


def elapsed(t1, t2):
    if t1 and t2:
        return (datetime.fromisoformat(t2) - datetime.fromisoformat(t1)).total_seconds()
    return None


def normalize_map_name(name, event=None):
    if not name or name.lower() in ("unknown", "none", "null", "?"):
        return None
    # Identical stage labels in two different events are distinct maps.
    if event and event.lower() != "campaign_main":
        return event + "/" + name
    m = re.fullmatch(r"(?:campaign_(?:main_)?)?(\d+)[_-](\d+)", name, re.I)
    return f"{m[1]}-{m[2]}" if m else name


@dataclass
class BattleRecord:
    battle_index: int
    header_line: int
    header_time: str
    started_line: int = None
    combat_end_line: int = None
    combat_end_time: str = None
    first_oil: int = None
    post_combat_oil: int = None
    oil_used: int = None

    @property
    def completed(self):
        return self.combat_end_line is not None


@dataclass
class SortieRecord:
    source_file: str
    start_line: int
    start_time: str
    map_name: str
    event: str
    end_line: int = None
    end_time: str = None
    enter_line: int = None
    battles: list = field(default_factory=list)
    readings: list = field(default_factory=list)
    anomaly_flags: list = field(default_factory=list)
    oil_reasons: list = field(default_factory=list)
    oil_before: int = None
    oil_before_line: int = None
    oil_before_rule: str = None
    oil_after: int = None
    oil_after_line: int = None
    oil_used: int = None
    entry_before: int = None
    entry_before_line: int = None
    entry_oil_used: int = None
    full_oil_used: int = None
    settlement_header: bool = False
    continued: bool = False

    @property
    def complete(self):
        return self.end_line is not None

    @property
    def oil_valid(self):
        return self.oil_used is not None and not self.oil_reasons

    @property
    def duration_seconds(self):
        return elapsed(self.start_time, self.end_time)

    @property
    def last_oil(self):
        return next((r["value"] for r in reversed(self.readings) if r["value"]), None)

    @property
    def missing_final_oil(self):
        """A finished map may return straight to the menu after the final fight."""
        if not self.complete or self.oil_before is None or self.oil_after is not None:
            return False
        if set(self.oil_reasons) - {"missing_oil_after", "oil_unknown", "battle_boundary_unclear"}:
            return False
        fights = self.battles[:-1] if self.settlement_header else self.battles
        return bool(fights and (fights[-1].started_line or fights[-1].completed)
                    and all(b.completed for b in fights[:-1])
                    and all(b.battle_index == i for i, b in enumerate(fights)))

    def to_dict(self):
        return dict(
            asdict(self), record_type="sortie", complete=self.complete,
            sortie_start=self.start_time, sortie_end=self.end_time,
            duration_seconds=self.duration_seconds, map_source="campaign_run",
            battle_headers=len(self.battles), battle_markers=[b.battle_index for b in self.battles],
            combat_end_count=sum(b.completed for b in self.battles),
            oil_valid=self.oil_valid, oil_status="valid" if self.oil_valid else "invalid",
        )

    def read_oil(self, line, timestamp, body):
        m = OIL.fullmatch(body)
        value = int(m[1].replace(",", "")) if m else None
        if not value:
            self.oil_reasons.append("oil_unknown")
        elif self.readings:
            last = self.readings[-1]["value"]
            if last and value > last:
                self.oil_reasons.append("oil_external_change_suspected")
        self.readings.append(dict(line=line, time=timestamp, value=value))

    def measure(self):
        """Finalize exactly once, after seeing the whole sortie."""
        reasons = self.oil_reasons
        if not self.complete:
            reasons.append("sortie_incomplete")
        if self.anomaly_flags:
            reasons.append("sortie_anomaly")
        if self.duration_seconds is not None and self.duration_seconds < 0:
            reasons.append("time_reversed")

        fights = self.battles[:]
        # ALAS logs a new BATTLE header while moving, before it knows
        # whether there will be a fight. A menu return can end that loop.
        if (self.complete and len(fights) >= 2 and fights[-2].completed
                and not fights[-1].started_line and not fights[-1].completed):
            self.settlement_header = True
            fights.pop()
        if (not fights or any(not b.completed for b in fights)
                or any(b.battle_index != i for i, b in enumerate(self.battles))):
            reasons.append("battle_boundary_unclear")

        if fights:
            # Each OCR belongs to the open gap between the preceding
            # Combat end and the next actual combat start, or the final END.
            for i, battle in enumerate(fights):
                lower = fights[i-1].combat_end_line if i else self.start_line
                upper = battle.started_line or battle.combat_end_line
                if not lower or not upper:
                    continue
                gap = [o for o in self.readings if lower < o["line"] < upper and o["value"]]
                if i == 0 and self.enter_line:
                    pre = [o for o in gap if o["line"] < self.enter_line]
                    if pre:
                        self.entry_before, self.entry_before_line = pre[-1]["value"], pre[-1]["line"]
                    # A pre-entry check cannot replace a missing in-map
                    # reading if the log explicitly shows a separate entry.
                    gap = [o for o in gap if o["line"] > self.enter_line]
                if not gap:
                    reasons.append("missing_oil_before" if i == 0 else "missing_intermediate_oil")
                    continue
                sample = gap[-1]
                battle.first_oil = sample["value"]
                if i:
                    fights[i-1].post_combat_oil = sample["value"]
                else:
                    self.oil_before = sample["value"]
                    self.oil_before_line = sample["line"]
                    self.oil_before_rule = ("after_first_header" if sample["line"] > battle.header_line
                                            else "before_first_header")
            if fights[-1].completed and self.complete:
                tail = [o for o in self.readings
                        if fights[-1].combat_end_line < o["line"] < self.end_line and o["value"]]
                if tail:
                    self.oil_after, self.oil_after_line = tail[-1]["value"], tail[-1]["line"]
                    fights[-1].post_combat_oil = self.oil_after

        if self.oil_before is None or self.oil_after is None:
            reasons.append("oil_unknown")
            if self.oil_after is None:
                reasons.append("missing_oil_after")
        elif self.oil_before <= self.oil_after:
            reasons.append("nonpositive_oil_delta")
        for battle in fights:
            if (battle.completed and battle.first_oil and battle.post_combat_oil
                    and battle.first_oil >= battle.post_combat_oil):
                battle.oil_used = battle.first_oil - battle.post_combat_oil
        self.anomaly_flags = sorted(set(self.anomaly_flags))
        self.oil_reasons = sorted(set(reasons))
        if not self.oil_reasons:
            self.oil_used = self.oil_before - self.oil_after
            if self.entry_before is not None:
                self.entry_oil_used = self.entry_before - self.oil_before
                self.full_oil_used = self.entry_before - self.oil_after


@dataclass
class CampaignLog:
    sorties: list = field(default_factory=list)
    ends: list = field(default_factory=list)
    orphan_ends: list = field(default_factory=list)
    anomalies: list = field(default_factory=list)
    invalid_cards: dict = field(default_factory=dict)
    opsi_after_scan: set = field(default_factory=set)
    other_starts: list = field(default_factory=list)
    combats: dict = field(default_factory=dict)
    expiry_reads: dict = field(default_factory=dict)


def _read_log(path, compact):
    """Parse scans and sorties once. Compact summaries are for the farming dashboard."""
    data = CampaignLog()
    active = None
    showing = urgent = False
    board = None
    in_opsi = farming = False
    previous_time = None
    follows_end = False
    previous_line = event_stage = None
    preparation_stopped = False

    def finish():
        nonlocal active, preparation_stopped
        if active:
            # ALAS announces a run before checking morale or changing ships.
            started = active.enter_line or active.battles or active.complete
            if started or not preparation_stopped or active.oil_reasons:
                if compact and not (farming and FARMING_MAP.fullmatch(active.map_name or "")):
                    # Only the identity and completeness of competing runs matter.
                    finished = bool(active.complete and active.enter_line and active.start_line in data.combats)
                    data.other_starts.append([active.start_line, finished])
                else:
                    active.measure()
                    data.sorties.append(active)
            active = None
            preparation_stopped = False

    def consume(line, raw, parsed):
        nonlocal active, showing, urgent, board, previous_time, follows_end
        nonlocal previous_line, event_stage, preparation_stopped, in_opsi, farming
        previous, previous_line = previous_line, parsed
        if parsed:
            stamp, body = parsed
        else:
            stamp, body = None, raw.strip()

        if stamp and body.startswith(("Scheduler: Start task", "Scheduler: End task")):
            finish()
            in_opsi = body.startswith("Scheduler: Start task `Opsi")
            farming = body == "Scheduler: Start task `GemsFarming`"
            follows_end = False
            event_stage = None
            return
        elif body == "Combat end." and stamp:
            if compact:
                owner = active.start_line if active is not None else 0
                data.combats.setdefault(owner, []).append(milliseconds(stamp))
            if in_opsi and board:
                data.opsi_after_scan.add(board)
        elif body.startswith("Stage name "):
            event_stage = LEGACY_EVENT.fullmatch(body)

        # Older logs put the stage heading immediately before Count. Event
        # headings such as B3 need the matching folder from this task.
        run = None
        if body.startswith("Campaign run:") and stamp:
            event_stage = None
            m = RUN.fullmatch(body)
            run = m.groups() if m else (None, None)
        elif previous and stamp and body.startswith("Count") and RUN_COUNT.fullmatch(body):
            title = previous[1]
            if re.fullmatch(r"CAMPAIGN_\d+_\d+", title):
                run = "campaign_main", title.lower()
            elif event_stage and title == event_stage[1].upper():
                run = event_stage[2], title.lower()
            elif re.fullmatch(r"[A-Z]+\d+|SP|EX", title):
                # An unidentified event still interrupts a different stage.
                run = None, None
            if run:
                line, stamp = line - 1, previous[0]
        if run:
            finish()
            event, name = run
            active = SortieRecord(str(path), line, stamp, normalize_map_name(name, event), event)
            active.continued = bool(follows_end and (not compact or follows_end == active.map_name))
            follows_end = False
            previous_time = stamp
            return
        if stamp and body == "COMMISSION SCAN":
            finish()
            in_opsi = farming = False
            event_stage = None
            follows_end = False
            board, showing, urgent = line, False, False
            return
        if board and stamp and showing is not None:
            if compact and not showing and body.startswith("[EXPIRE "):
                match = EXPIRE.fullmatch(body)
                seconds = parse_clock_seconds(match[1]) if match else None
                if seconds:
                    reads = data.expiry_reads.setdefault(board, {})
                    now = milliseconds(stamp)
                    first = reads.setdefault(seconds, now)
                    if first is not None and now - first > 4000:
                        reads[seconds] = None
            if body == "SHOWING COMMISSION":
                showing = True
            if showing and body == "Urgent commission":
                urgent = True
            if body.startswith("[Running]") or body == "COMMISSION RUN":
                showing, urgent = None, False
            if urgent and body.startswith("[Commission]") and body.endswith("(Invalid)"):
                data.invalid_cards.setdefault(board, []).append(line)
        # A traceback can span non-timestamped lines. Do not carry an
        # unrelated failure forward into the next sortie.
        lower = body.lower()
        if ("error" in lower or "timeout" in lower
                or "timed out" in lower or "Game stuck" in body
                or "logged out" in body or body.startswith(RESTART)):
            flags = [name for name, rx in ANOMALY_PATTERNS.items() if rx.search(body)]
            if body.startswith(RESTART):
                flags.append("restart")
            if body.startswith("Get oil timeout"):
                flags.append("oil_timeout")
            if flags:
                data.anomalies.append(dict(line=line, time=stamp, flags=flags))
                if active:
                    active.anomaly_flags.extend(flags)
        if not stamp:
            return
        if active:
            if stamp < previous_time:
                active.oil_reasons.append("time_reversed")
            previous_time = stamp
        if body == END:
            data.ends.append(line)
            if active:
                active.end_line, active.end_time = line, stamp
                follows_end = active.map_name if compact else True
                finish()
            else:
                data.orphan_ends.append(line)
            return
        if active is None:
            if follows_end and (body.startswith(("Scheduler:", "Task call:", "<<< ", "[OCR_OIL "))
                                or EXTERNAL.search(body)):
                follows_end = False
            return
        if body == "<<< ENTER MAP >>>":
            if active.enter_line:
                active.oil_reasons.append("battle_boundary_unclear")
            active.enter_line = line
        elif body in PRE_ENTRY_STOPS:
            preparation_stopped = True
        elif body.startswith("[OCR_OIL "):
            active.read_oil(line, stamp, body)
        elif EXTERNAL.search(body):
            active.oil_reasons.append("oil_external_change_suspected")
        elif BATTLE_RE.fullmatch(body):
            active.battles.append(BattleRecord(int(body[7:]), line, stamp))
        elif body.startswith(STARTS) or body == "Combat end.":
            if not active.battles or active.battles[-1].completed:
                active.oil_reasons.append("battle_boundary_unclear")
            elif body == "Combat end.":
                active.battles[-1].combat_end_line = line
                active.battles[-1].combat_end_time = stamp
            elif not active.battles[-1].started_line:
                active.battles[-1].started_line = line

    parsed = parse_log_file(path, track_anomalies=not compact, on_line=consume, boards_only=compact)
    finish()
    return parsed.snapshots, data


# Only the dashboard uses the cache. CLI evidence still includes every battle and reading.
# Bump the format when changing the extracted facts, not for display changes.
_CACHE_VERSION = 5
_Run = collections.namedtuple("_Run", (
    "start_line start_time end_line end_time map_name complete duration_seconds anomaly_flags "
    "oil_reasons oil_valid oil_used full_oil_used missing_final_oil continued "
    "enter_line entry_before oil_before last_oil"
))


def _signature(path):
    info = path.stat()
    return [_CACHE_VERSION, info.st_size, info.st_mtime_ns]


def _pack_log(snapshots, data):
    # Cache local evidence only. Attribution depends on the selected files.
    boards = [
        [s.scan_index, s.scan_time, s.source_line, s.scan_complete,
         [[e.name, e.suffix_hash, e.genre, e.status, e.duration, e.expire, e.repeat_count,
           e.source_line, e.source_time, e.valid]
          for e in s.urgent_all if e.category_str == "urgent" and e.status == "pending"],
         list(data.expiry_reads.get(s.source_line, {}).items())]
        for s in snapshots
    ]
    runs = [[getattr(s, k) for k in _Run._fields] for s in data.sorties]
    return [boards, runs, data.ends, data.orphan_ends, data.anomalies,
            list(data.invalid_cards.items()), sorted(data.opsi_after_scan), data.other_starts,
            list(data.combats.items())]


def _unpack_log(path, facts):
    boards, runs, ends, orphans, anomalies, invalid, opsi, other_starts, combats = facts
    snapshots = [
        ScanSnapshot(str(path), index, timestamp, line, scan_complete=complete,
                     urgent_all=[CommissionEntry(*item) for item in entries])
        for index, timestamp, line, complete, entries, _ in boards
    ]
    return snapshots, CampaignLog([_Run(*r) for r in runs], ends, orphans, anomalies,
                                  dict(invalid), set(opsi), other_starts, dict(combats),
                                  {b[2]: dict(b[-1]) for b in boards if b[-1]})


def _cached_log(path):
    """One replaceable sidecar per source. Rebuild only changed or unreadable entries."""
    key = _signature(path)
    cache = path.parent / ".cache" / "commission" / (path.name + ".json")
    try:
        saved, facts = json.loads(cache.read_bytes())
        if saved == key:
            return _unpack_log(path, facts)
    except (OSError, ValueError, KeyError, TypeError):
        pass

    snapshots, data = _read_log(path, compact=True)
    try:
        payload = json.dumps([key, _pack_log(snapshots, data)], ensure_ascii=False, separators=(",", ":"))
        atomic_write(str(cache), payload.encode("utf-8"))
    except OSError:
        # A read-only log directory must still work.
        pass
    return snapshots, data


def parse_sorties(path):
    return _read_log(path, compact=False)[1].sorties


def _uncertain(scan, data):
    return (sum(not c["counts_as_new"] and c["reason"] != "reappeared_same_expire"
                for c in scan.new_urgent_candidates)
            + sum(e.category_str == "urgent" and e.status == "pending" and not e.has_usable_expire
                  for e in scan.urgent_all)
            + len(data.invalid_cards.get(scan.source_line, [])))


def _inferred_costs(trips):
    """Recover missing final readings within one uninterrupted, single-map interval."""
    costs = {}
    for trip, following in zip(trips, trips[1:]):
        if not trip.missing_final_oil or not following.continued or not following.enter_line:
            continue
        if following.start_time < trip.end_time or following.oil_before is None:
            continue
        # The next pre-entry value is the previous ending balance. If only the
        # next in-map value is visible, undo that next entry fee first.
        after = following.entry_before
        if after is None:
            after = following.oil_before + ENTRY_OIL
        if after <= trip.last_oil and after < trip.oil_before:
            costs[trip.start_line] = trip.oil_before - after + ENTRY_OIL
    return costs


def _interval(a, b, data, aborted, selected=None, interrupted=False):
    def inside(line):
        return a.source_line < line < b.source_line

    trips = selected if selected is not None else [s for s in data.sorties if inside(s.start_line)]
    ends = ([s.end_line for s in trips if s.end_line and inside(s.end_line)]
            if selected is not None else [ln for ln in data.ends if inside(ln)])
    orphans = [ln for ln in data.orphan_ends if inside(ln)]
    anomalies = [x for x in data.anomalies if inside(x["line"])]
    maps = list(dict.fromkeys(s.map_name for s in trips if s.map_name))
    complete = sum(s.complete for s in trips)
    reasons = []
    if len(maps) > 1:
        status = "map_changed"
        reasons.append("map_changed_between_scans")
    elif not maps or not complete or orphans or any(not s.map_name for s in trips):
        status = "unknown"
        reasons.append("interval_unknown_map")
    else:
        status = "single_map"

    if not complete:
        reasons.append("no_complete_sortie")
    if len(trips) != complete or interrupted:
        reasons.append("sortie_incomplete")
    if orphans:
        reasons.append("orphan_campaign_end")
    if anomalies:
        reasons.append("interval_anomaly")
    if aborted:
        reasons.append("incomplete_scan")
    if not a.scan_time or not b.scan_time or a.scan_time > b.scan_time or any(
        s.start_time < a.scan_time or (s.end_time and s.end_time > b.scan_time) for s in trips
    ):
        reasons.append("interval_time_reversed")
    # SortieRecord.oil_used remains the raw in-map delta. Count one entry per
    # sortie, never per battle. full_total is a separate pre-entry OCR cross-check.
    entry_total = complete * ENTRY_OIL
    oil_total = full_total = None
    if not trips or orphans or len(ends) != len(trips) or any(not s.oil_valid for s in trips):
        reasons.append("oil_denominator_unknown")
    else:
        oil_total = sum(s.oil_used for s in trips) + entry_total
        if all(s.full_oil_used is not None for s in trips):
            full_total = sum(s.full_oil_used for s in trips)

    confirmed = sum(c["counts_as_new"] for c in b.new_urgent_candidates)
    uncertain = _uncertain(b, data)
    if uncertain:
        reasons.append("commission_uncertain")
    # Both ends must be interpretable. Do not count the same issue twice.
    if _uncertain(a, data):
        reasons.append("baseline_uncertain")
    valid = not reasons
    inferred = {}
    resolved_oil = oil_total if valid else None
    if reasons == ["oil_denominator_unknown"] and all(s.oil_valid or s.missing_final_oil for s in trips):
        inferred = _inferred_costs(trips)
        resolved_oil = sum(s.oil_used + ENTRY_OIL for s in trips if s.oil_valid) + sum(inferred.values())
    missing = sum(not s.oil_valid for s in trips) - len(inferred)
    return dict(
        record_type="commission_interval", source_file=a.source_file,
        scan_start_line=a.source_line, scan_end_line=b.source_line,
        interval_start=a.scan_time, interval_end=b.scan_time,
        interval_seconds=elapsed(a.scan_time, b.scan_time),
        map_status=status, map_names_seen=maps,
        map_name=maps[0] if status == "single_map" else "unknown" if status == "unknown" else None,
        campaign_run_count=len(trips), campaign_end_count=len(ends),
        campaign_end_lines=ends, orphan_end_lines=orphans,
        sortie_count=len(trips), complete_sortie_count=complete,
        sortie_start_lines=[s.start_line for s in trips],
        invalid_oil_lines=[s.start_line for s in trips if not s.oil_valid],
        incomplete_scan_lines=aborted, anomalies=anomalies,
        confirmed_new_count=confirmed, uncertain_count=uncertain,
        baseline_uncertain_count=_uncertain(a, data),
        observed_zero=(confirmed == 0 and not uncertain and not _uncertain(a, data)),
        valid=valid, invalid_reasons=reasons, oil_used_total=oil_total,
        entry_oil_total=entry_total, inferred_costs=inferred, inferred_sorties=len(inferred),
        resolved_oil=resolved_oil, inferred_oil=resolved_oil if not missing else None,
        full_oil_used_total=full_total,
        efficiency=10000 * confirmed / oil_total if valid else None,
        full_efficiency=10000 * confirmed / full_total if valid and full_total else None,
    )


def _farming_rows(a, b, data, aborted, owners, starts):
    groups = collections.defaultdict(list)
    trips = data.sorties[bisect_right(starts, a.source_line):bisect_left(starts, b.source_line)]
    for s in trips:
        groups[s.map_name].append(s)
    if not groups:
        return []
    left = bisect_left(data.other_starts, [a.source_line + 1])
    right = bisect_left(data.other_starts, [b.source_line])
    others = data.other_starts[left:right]
    mixed = bool(others) or len(groups) > 1
    interrupted = mixed and (not all(ok for _, ok in others) or any(
        not (s.complete and s.enter_line and s.start_line in data.combats)
        for s in trips))
    rows = []
    for stage_runs in groups.values():
        row = _interval(a, b, data, aborted, stage_runs, interrupted)
        row["mixed"] = mixed
        if a.source_line in data.opsi_after_scan:
            row["opsi_combat"] = True
        rows.append(row)
        for s in stage_runs:
            owners[s.start_line] = rows, row
    return rows


def _records(path, tracker, compact=False, timeline=None):
    if compact:
        snapshots, data = _cached_log(path)
        starts = [s.start_line for s in data.sorties]
    else:
        snapshots, data = _read_log(path, compact=False)
    previous = None
    aborted = []
    owners = {}
    for scan in snapshots:
        tracker.annotate(scan)
        row = (dict(record_type="commission_scan", scan_complete=scan.scan_complete,
                    new_urgent_candidates=scan.new_urgent_candidates) if compact else scan.to_dict())
        # Campaign evidence is drawn independently from the lines between
        # scans. The last UI context is never used to attribute a drop.
        row["invalid_urgent_lines"] = data.invalid_cards.get(scan.source_line, [])
        row["uncertain_count"] = _uncertain(scan, data)
        row["baseline_only"] = scan.scan_complete and previous is None
        yield row
        if not scan.scan_complete:
            aborted.append(scan.source_line)
            continue
        if compact:
            rows = _farming_rows(previous, scan, data, aborted, owners, starts) if previous else []
            timeline.observe(scan, data.expiry_reads.get(scan.source_line, {}), rows)
            yield from rows
        elif previous:
            yield _interval(previous, scan, data, aborted)
        previous, aborted = scan, []
    if compact:
        timeline.index(data.combats, owners, snapshots)
    for s in data.sorties:
        if compact:
            yield dict(record_type="sortie", source_file=str(path), start_line=s.start_line,
                       map_name=s.map_name, complete=s.complete, duration_seconds=s.duration_seconds,
                       anomaly_flags=s.anomaly_flags, oil_reasons=s.oil_reasons, oil_valid=s.oil_valid,
                       oil_used=s.oil_used)
        else:
            yield s.to_dict()


def _times(values):
    if not values:
        return {"count": 0}
    values = sorted(values)

    def quantile(p):
        pos = (len(values)-1)*p
        i = int(pos)
        return round(values[i] + (pos-i)*(values[min(i+1, len(values)-1)]-values[i]), 3)

    return dict(count=len(values), median=quantile(.5), mean=round(sum(values)/len(values), 3),
                p10=quantile(.1), p90=quantile(.9), maximum=values[-1])


_window_key = itemgetter("source_file", "scan_start_line")


def _interval_count(rows):
    # Multiple farming maps can share one pair of scans.
    return len({_window_key(r) for r in rows})


def _totals(rows):
    oil = sum(r["oil_used_total"] for r in rows)
    entries = sum(r["entry_oil_total"] for r in rows)
    n = sum(r["confirmed_new_count"] for r in rows)
    full = [r for r in rows if r["full_oil_used_total"]]
    full_oil = sum(r["full_oil_used_total"] for r in full)
    full_n = sum(r["confirmed_new_count"] for r in full)
    return dict(valid_interval_count=_interval_count(rows), confirmed_new_total=n, oil_used_total=oil,
                measured_sortie_count=sum(r["sortie_count"] for r in rows),
                entry_oil_total=entries, combat_oil_used_total=oil-entries,
                valid_interval_efficiency=10000*n/oil if oil else None,
                full_interval_count=_interval_count(full), full_oil_used_total=full_oil,
                full_confirmed_new_total=full_n,
                full_efficiency=10000*full_n/full_oil if full_oil else None)


def _measured_totals(valid):
    by_map = collections.defaultdict(list)
    for row in valid:
        by_map[row["map_name"]].append(row)
    return dict(_totals(valid), by_map={m: _totals(rs) for m, rs in sorted(by_map.items())})


def analyze_files(paths, reset_between_files=False, stream=None, *, compact=False, progress=None):
    """Keep CLI evidence by default. The UI can discard raw board and battle details."""
    records = []
    summary = collections.Counter()
    reasons = collections.Counter()
    times = collections.defaultdict(list)
    valid = []
    pending = []
    tracker = CandidateTracker()
    timeline = None
    profile = None

    def add_interval(parts):
        status = parts[0]["map_status"] if len(parts) == 1 else "map_changed"
        flags = dict.fromkeys(reason for part in parts for reason in part["invalid_reasons"])
        summary["interval_count"] += 1
        summary[status + "_interval_count"] += 1
        summary["interval_confirmed_total"] += sum(r["confirmed_new_count"] for r in parts)
        summary["uncertain_total"] += parts[0]["uncertain_count"]
        summary["oil_invalid_interval_count"] += "oil_denominator_unknown" in flags
        summary["invalid_sortie_oil_interval_count"] += any(r["invalid_oil_lines"] for r in parts)
        reasons.update(flags.keys())
        valid.extend(r for r in parts if r["valid"])

    paths = sorted(map(Path, paths), key=lambda p: (p.name, str(p)))
    for index, path in enumerate(paths, 1):
        if progress:
            progress(index, len(paths))
        name = re.fullmatch(r"\d{4}-\d\d-\d\d_(.+)\.txt", path.name)
        account = name[1] if name else None
        if compact:
            account = (path.parent, account)
        if reset_between_files or account != profile:
            tracker.reset_baseline()
            if compact:
                if timeline is not None:
                    timeline.resolve()
                timeline = BattleTimeline()
        profile = account
        summary["file_count"] += 1
        interrupted = set()
        for row in _records(path, tracker, compact=compact, timeline=timeline):
            if stream is not None:
                if not compact or row["record_type"] != "commission_interval":
                    write_jsonl((row,), stream)
            elif not compact or row["record_type"] != "commission_scan":
                records.append(row)
            if row["record_type"] == "commission_scan":
                summary["scan_count"] += 1
                summary["complete_scan_count"] += row["scan_complete"]
                summary["observed_new_total"] += sum(c["counts_as_new"] for c in row["new_urgent_candidates"])
                summary["observed_uncertain_total"] += row["uncertain_count"]
            elif row["record_type"] == "sortie":
                summary["sortie_count"] += 1
                summary["oil_valid_sortie_count"] += row["oil_valid"]
                if (row["complete"] and row["duration_seconds"] >= 0
                        and not row["anomaly_flags"] and row["start_line"] not in interrupted
                        and "battle_boundary_unclear" not in row["oil_reasons"]
                        and "time_reversed" not in row["oil_reasons"]):
                    times[row["map_name"] or "unknown"].append(row["duration_seconds"])
            else:
                if row["incomplete_scan_lines"]:
                    interrupted.update(row["sortie_start_lines"])
                if compact:
                    pending.append(row)
                else:
                    add_interval([row])
    if compact:
        if timeline is not None:
            timeline.resolve()
        for _, parts in groupby(pending, _window_key):
            add_interval(list(parts))
        if stream is not None:
            write_jsonl(pending, stream)
    result = {key: summary[key] for key in (
        "file_count", "scan_count", "complete_scan_count", "observed_new_total", "observed_uncertain_total",
        "sortie_count", "oil_valid_sortie_count", "interval_count", "single_map_interval_count",
        "map_changed_interval_count", "unknown_interval_count", "interval_confirmed_total",
        "uncertain_total", "oil_invalid_interval_count", "invalid_sortie_oil_interval_count"
    )}
    if compact:
        # All scans still feed deduplication, but the UI reports only scoped intervals.
        result["observed_new_total"] = summary["interval_confirmed_total"]
        result["observed_uncertain_total"] = summary["uncertain_total"]
    result.update(_measured_totals(valid))
    result["unknown_map_interval_count"] = result.pop("unknown_interval_count")
    result["invalid_interval_count"] = result["interval_count"] - result["valid_interval_count"]
    result["invalid_reason_counts"] = dict(reasons)
    result["duration_seconds"] = {m: _times(ts) for m, ts in sorted(times.items())}
    return records, result


def _reference_totals(rows, field="reference_oil"):
    included = [r for r in rows if r[field] is not None]
    oil = sum(r[field] for r in included)
    new = sum(r["confirmed_new_count"] for r in included)
    runs = sum(r["sortie_count"] for r in included)
    inferred = sum(r["inferred_sorties"] for r in included)
    estimated = sum(r["estimated_sorties"] for r in included)
    return dict(intervals=_interval_count(included), runs=runs, measured=runs-inferred-estimated, inferred=inferred,
                estimated=estimated, oil=oil, new=new, efficiency=10000 * new / oil if oil else None)


_last_report = (None, None)


def _dashboard_data(paths, progress):
    """Single-sortie oil samples are independent of commission attribution."""
    records, measured = analyze_files(paths, compact=True, progress=progress)
    samples = collections.defaultdict(list)
    intervals = []
    for row in records:
        if row["record_type"] == "commission_interval":
            intervals.append(row)
        elif row["map_name"] and row["oil_valid"]:
            samples[row["map_name"]].append(row["oil_used"] + ENTRY_OIL)

    averages = {name: sum(values) / len(values) for name, values in samples.items()}
    mixed = []
    for index, row in enumerate(intervals):
        opsi = row.pop("opsi_combat", False)
        name = row["map_name"]
        row["reference_oil"] = row["inferred_oil"]
        row["estimated_sorties"] = 0
        if row["map_status"] != "single_map":
            continue
        # Only the unresolved sorties need the mean. It already includes entry.
        if row["resolved_oil"] is not None and row["inferred_oil"] is None and name in averages:
            row["estimated_sorties"] = len(row["invalid_oil_lines"]) - row["inferred_sorties"]
            row["reference_oil"] = row["resolved_oil"] + row["estimated_sorties"] * averages[name]
        if opsi and row["reference_oil"] is not None:
            mixed.append(index)
    return measured, intervals, averages, {k: len(v) for k, v in samples.items()}, mixed


def analyze_dashboard(paths, progress=None, *, exclude_opsi=True):
    """Reuse the last date range when toggling the Operation Siren filter."""
    global _last_report
    paths = sorted(Path(p).resolve() for p in paths)
    signature = [(p, _signature(p)) for p in paths]
    previous, data = _last_report
    if signature != previous:
        data = _dashboard_data(paths, progress)
        _last_report = signature, data
    measured, intervals, averages, sample_counts, mixed = data

    if exclude_opsi and mixed:
        # Preserve observations and the original report for the unfiltered view.
        intervals = intervals.copy()
        for index in mixed:
            row = intervals[index]
            intervals[index] = dict(row, valid=False, invalid_reasons=row["invalid_reasons"] + ["opsi_combat"],
                                    inferred_oil=None, reference_oil=None, efficiency=None, full_efficiency=None)
        valid = [r for r in intervals if r["valid"]]
        measured = dict(measured, **_measured_totals(valid))
        measured["invalid_interval_count"] = measured["interval_count"] - measured["valid_interval_count"]
        excluded = _interval_count(intervals[i] for i in mixed)
        measured["invalid_reason_counts"] = dict(measured["invalid_reason_counts"], opsi_combat=excluded)

    by_map = collections.defaultdict(list)
    for row in intervals:
        if row["map_status"] == "single_map":
            by_map[row["map_name"]].append(row)
    reference = _reference_totals(intervals)
    included = [r for r in intervals if r["reference_oil"] is not None]
    reference["mixed_runs"] = sum(r["sortie_count"] for r in included if r["mixed"])
    reference["backfilled"] = sum(r["backfilled"] for r in included)
    reference["by_map"] = {name: _reference_totals(rows) for name, rows in sorted(by_map.items())}
    reference["with_inference"] = _reference_totals(intervals, "inferred_oil")
    for name, rows in by_map.items():
        reference["by_map"][name]["with_inference"] = _reference_totals(rows, "inferred_oil")
    reference["averages"] = averages
    reference["sample_counts"] = sample_counts
    return measured, reference, intervals


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", help="One account's raw log files or glob")
    parser.add_argument("--output", type=Path, help="JSONL with scans, sorties and intervals")
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--reset-baseline-between-files", action="store_true")
    args = parser.parse_args(argv)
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
        with args.output.open("w", encoding="utf-8", newline="\n") as stream:
            _, summary = analyze_files(paths, args.reset_baseline_between_files, stream)
    else:
        _, summary = analyze_files(paths, args.reset_baseline_between_files, sys.stdout)
    if args.summary:
        args.summary.parent.mkdir(parents=True, exist_ok=True)
        args.summary.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
