"""Match urgent offers to logged combat ends within one selected ALAS profile."""
from bisect import bisect_left, bisect_right
from datetime import datetime
from operator import itemgetter

# Minutes: assignment duration -> initial offer lifetime. Calibrated on historical
# CN logs outside the October 2026 rerun. The two clocks are independent.
_SUPPLY = {30: 120, 60: 120, 80: 300, 100: 300, 120: 600, 150: 600}
_LIFETIMES = {
    "book": _SUPPLY,
    "part": _SUPPLY,
    "box": {60: 320, 180: 680, 360: 400},
    "cube": {90: 180, 105: 140, 135: 200, 180: 680, 240: 1040, 360: 1040},
    "drill": {60: 180, 70: 140, 90: 200, 120: 680, 160: 1040, 240: 1040},
    "gem": {120: 320, 240: 540, 480: 1080},
    "ship": {180: 360, 360: 720, 720: 1440},
}
LIFETIME = {(genre, duration * 60): minutes * 60
            for genre, values in _LIFETIMES.items() for duration, minutes in values.items()}
OFFSET_MS = 3000
WINDOW_MS = 3000
_EPOCH = datetime(2020, 1, 1)
_UNPAIRED = object()


def milliseconds(stamp):
    return round((datetime.fromisoformat(stamp) - _EPOCH).total_seconds() * 1000)


def estimate_end(card, readings):
    """Use the original EXPIRE OCR time, not the later list printout."""
    lifetime = LIFETIME.get((card["genre_str"], card["duration_seconds"]))
    remaining = card["expire_seconds"]
    read_at = readings.get(remaining)
    if not lifetime or read_at is None or not remaining or remaining > lifetime:
        return None
    return read_at + (remaining - lifetime) * 1000 + OFFSET_MS


class BattleTimeline:
    """Index each combat once, including competing maps, then assign in scan order."""

    def __init__(self):
        self.fights = []
        self.offers = []
        self.windows = []

    def observe(self, scan, readings, rows):
        if rows:
            self.windows.append((milliseconds(rows[0]["interval_start"]), milliseconds(scan.scan_time), rows))
            for row in rows:
                row["confirmed_new_count"] = row["backfilled"] = 0
        for candidate in scan.new_urgent_candidates:
            if candidate["counts_as_new"]:
                end = estimate_end(candidate["commission"], readings)
                self.offers.append((end, rows, milliseconds(scan.scan_time)))

    def index(self, combats, owners, scans):
        bounds = [milliseconds(s.scan_time) for s in scans if s.scan_complete and s.scan_time]
        for start, times in combats.items():
            # None is another task. A fight outside the file's scan pairs
            # cannot establish that the observing interval really had zero drops.
            owner = owners.get(start)
            for stamp in times:
                paired = bounds and bounds[0] < stamp < bounds[-1]
                self.fights.append((stamp, owner if paired else _UNPAIRED))

    def resolve(self):
        self.fights.sort(key=itemgetter(0))
        times = [stamp for stamp, _ in self.fights]
        self.windows.sort(key=itemgetter(0))
        starts = [start for start, _, _ in self.windows]
        claims = {}

        def reject(rows):
            for row in rows:
                if "time_unmatched" not in row["invalid_reasons"]:
                    row["invalid_reasons"].append("time_unmatched")
                    row.update(valid=False, resolved_oil=None, inferred_oil=None)

        for end, source, scan_time in self.offers:
            if end is None or end > scan_time + WINDOW_MS:
                reject(source)
                continue
            i = bisect_left(times, end - WINDOW_MS)
            j = bisect_right(times, end + WINDOW_MS)
            if j - i != 1:
                reject(source)
                # An unresolved late observation also affects its possible source.
                k = bisect_right(starts, end) - 1
                if k >= 0 and end < self.windows[k][1]:
                    reject(self.windows[k][2])
                for _, owner in self.fights[i:j]:
                    if owner and owner is not _UNPAIRED:
                        reject(owner[0])
                continue
            stamp, owner = self.fights[i]
            if owner is _UNPAIRED or stamp >= scan_time:
                reject(source)
                continue
            if i in claims:
                # Defer assignment until all claims are known. A conflict
                # must not give the first observer an extra commission.
                reject(source)
                reject(claims[i] or ())
                if owner:
                    reject(owner[0])
                claims[i] = None
            else:
                claims[i] = source

        for i, source in claims.items():
            if source is None:
                continue
            owner = self.fights[i][1]
            if owner is not None:
                rows, row = owner
                row["confirmed_new_count"] += 1
                row["backfilled"] += int(rows is not source)

        for _, _, rows in self.windows:
            for row in rows:
                n = row["confirmed_new_count"]
                row["observed_zero"] = not (n or row["uncertain_count"] or row["baseline_uncertain_count"]
                                            or "time_unmatched" in row["invalid_reasons"])
                row["efficiency"] = 10000 * n / row["oil_used_total"] if row["valid"] else None
                full = row["full_oil_used_total"]
                row["full_efficiency"] = 10000 * n / full if row["valid"] and full else None
