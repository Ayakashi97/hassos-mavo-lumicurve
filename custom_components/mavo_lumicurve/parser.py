"""Parse the Mavo Lumicurve (Lefu CK850) debug log into brews. Pure Python, no Home Assistant imports.

The log is chronological: it starts at the oldest line still in the scale's ring buffer and ends with the Bluetooth connection of the sync itself.
A brew ends at `[MP] weight num N time T` (T = seconds); its yield is the last settled `[SW] lock=A-B-C` before it (B = 0.1 g, C=1 means negative).

The scale has no real clock: after every cold boot (`[SYS] reboot reason`) it restarts at 2022-02-02 02:30. So `ts` is only that internal clock.
Inside one run (between two cold boots) the clock is continuous, also while the scale sleeps, so distances are exact. Every brew gets a `real_ts` and a `ts_src`:
- `exact`: the LAST run. The final log line is the sync's own connection, so real = synced_at - (last clock - brew clock).
- `latest`: an earlier run. The scale was off for an unknown time between two runs, so the real time is only an upper bound: the real start of the next run minus the clock distance.
Without `synced_at` (offline tools) `real_ts` stays None.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

DEFAULT_RULES = {
    "pourover_min_s": 90,  # a brew of at least this many seconds counts as filter/pour-over
    "min_time_s": 8,  # shorter brews are tare/noise events
    "min_yield_g": 5,  # lighter brews are tare/noise events
    "dose_g": [10, 20],  # a settled weight in this range before the brew is taken as the dose
}

LINE = re.compile(r"^\[\s*(\d+):\s*(\d+):\s*(\d+)\][IDE] \[(\w+)\] (.*)$")
LOCK = re.compile(r"lock=(\d+)-(\d+)-(\d)")
DATE = re.compile(r"Date:(\d+)-(\d+)-(\d+)")
NUM = re.compile(r"weight num (\d+) time (\d+)")
RESTART = re.compile(r"restart=(\d+),")


def curve(samples, end, secs, final):
    """[[t_s, grams], ...] from the weight lines logged during the shot.

    The scale only logs when the weight settles, so espresso shots usually have 1-5 points near the end; slow pours have many.
    """
    start, pts = end - secs, {}
    for tod, g in samples:
        t = (tod - start + 43200) % 86400 - 43200  # signed, survives midnight
        if 0 <= t <= secs and g <= final + 1:
            pts[t] = g
    out, top = [[0, 0.0]], 0.0
    for t in sorted(pts):
        top = max(top, pts[t])  # weight never falls during a shot (cup lifts are dropped)
        if t > out[-1][0]:
            out.append([t, top])
    if out[-1][0] < secs:
        out.append([secs, final])
    return out


_EPOCH = datetime(2000, 1, 1)


def _secs(dt: datetime) -> float:
    return (dt - _EPOCH).total_seconds()


def _pos(run: dict, sdt: datetime | None, ela: int) -> float:
    """Position of a line on the run's clock in seconds. Lines before the run's first date line are placed relative to that line."""
    if sdt:
        return _secs(sdt)
    a = run.get("anchor")
    return a[0] - (a[1] - ela) if a else ela


def parse(text: str, synced_at: datetime | None = None, rules: dict | None = None) -> list[dict]:
    """Return the brews of one log, oldest first (one-off use; a running sync uses parse_sync with the clock context)."""
    return parse_sync(text, synced_at, rules)[0]


FMT = "%Y-%m-%d %H:%M:%S"
TAIL_MAX = 200_000  # chars of unfinished log kept for the next read; more means no brew ended for a very long time


def parse_sync(text: str, synced_at: datetime | None = None, rules: dict | None = None, ctx: dict | None = None) -> tuple[list[dict], dict]:
    """Parse one read of the log and return (brews, new context).

    `synced_at` is the real time of the connection (the log's last line), in the frame the caller wants back (the integration uses naive UTC).
    `ctx` comes from the previous read and makes the result independent of when the scale is read:
      - `scale_dt`: the scale clock (date + time) at the first line of `text`. Only wake-ups write a date line, so without it lines before
        the first wake-up of a read have no date and a scale that was off for days would lose whole days.
      - `offset_s`: real time minus scale clock, measured at the previous read. It still holds for that part of the log after a cold boot.
      - `tail`: the part of the previous read after its last finished brew; the caller puts it in front of `text`, so a brew (or its dose)
        that was split by a read is parsed whole.
    The new context holds the same keys for the next read.
    """
    r = {**DEFAULT_RULES, **(rules or {})}
    ctx = ctx or {}
    brews, run, base, day_off, prev_tod = [], 0, None, 0, 0
    if ctx.get("scale_dt"):
        c = datetime.strptime(ctx["scale_dt"], FMT)
        base, prev_tod = datetime(c.year, c.month, c.day), c.hour * 3600 + c.minute * 60 + c.second
    locks, last_lock, samples = [], None, []  # samples: (time of day in s, grams) of every weight line
    runs = [{}]  # per run: first/last line as (sdt, ela) and the first dated line as anchor
    lines = text.splitlines(keepends=True)
    cut, cut_dt, last_dt = 0, None, None  # the tail starts at line `cut` (after the last finished brew or at the last wake-up)
    for idx, raw in enumerate(lines):
        m = LINE.match(raw.rstrip("\r\n"))
        if not m:
            continue
        h, mi, s, tag, msg = int(m[1]), int(m[2]), int(m[3]), m[4], m[5]
        tod = h * 3600 + mi * 60 + s
        if tag == "SYS" and "reboot reason" in msg:
            run, base, day_off = run + 1, None, 0
            runs.append({})
        d = DATE.search(msg) if tag == "SYS" else None
        pre = day_off * 86400 + tod  # clock before a date line resets the day counter
        if d:
            base, day_off = datetime(2000 + int(d[1]), int(d[2]), int(d[3])), 0
        elif tod + 43200 < prev_tod:  # clock passed midnight inside a session (the scale writes a date line at every wake-up)
            day_off += 1
        prev_tod = tod
        sdt = base + timedelta(days=day_off, seconds=tod) if base else None
        last_dt = sdt
        ela = day_off * 86400 + tod  # seconds on the scale's clock within this run (works without a date)
        R = runs[-1]
        if d:
            R.setdefault("anchor", (_secs(sdt), pre))
        R.setdefault("first", (sdt, ela))
        R["last"] = (sdt, ela)
        if tag == "SYS":
            if "wakeup" in msg or "reboot reason" in msg:
                locks, last_lock, samples = [], None, []
                cut, cut_dt = idx, sdt
            continue
        if tag == "SW":
            k = LOCK.search(msg)
            if k:
                b, neg = int(k[2]), k[3] == "1"
                last_lock = None if neg else b
                if not neg:
                    locks.append(b)
                    samples.append((tod, b / 10))
            rs = RESTART.search(msg)
            if rs:  # raw units of 0.05 g
                samples.append((tod, int(rs[1]) / 20))
        elif tag == "MP":
            n = NUM.search(msg)
            if n:
                cut, cut_dt = idx + 1, None  # everything up to here is finished
            if n and last_lock is not None:
                secs = int(n[2])
                lo, hi = r["dose_g"]
                dose = next((b for b in reversed(locks[:-1]) if lo * 10 <= b <= hi * 10), None)
                brews.append({
                    "seq": len(brews),  # file order = chronological order
                    "run": run,
                    "ts": sdt.strftime(FMT) if sdt else f"? {h:02d}:{mi:02d}:{s:02d}",
                    "_sdt": sdt,
                    "_ela": day_off * 86400 + tod,
                    "real_ts": None,
                    "ts_src": None,
                    "mode": "pourover" if secs >= r["pourover_min_s"] else "espresso",
                    "valid": secs >= r["min_time_s"] and last_lock >= r["min_yield_g"] * 10,
                    "yield_g": last_lock / 10,
                    "time_s": secs,
                    "flow_gs": round(last_lock / 10 / secs, 2),  # average flow, g/s (~ml/s)
                    "dose_g": dose / 10 if dose else None,
                    "ratio": round(last_lock / dose, 2) if dose else None,
                    "curve": curve(samples, tod, secs, last_lock / 10),
                })
                locks, last_lock, samples = [], None, []
    offset = None
    if synced_at:  # walk the runs backwards: `limit` = real time of the first line of the following run (the sync itself for the last run)
        last = len(runs) - 1
        if runs[last] and runs[last]["last"][0]:
            offset = (synced_at - runs[last]["last"][0]).total_seconds()
        limit = synced_at
        for k in range(last, -1, -1):
            R = runs[k]
            if not R:
                continue
            end, first = _pos(R, *R["last"]), _pos(R, *R["first"])
            known = ctx.get("offset_s") if k == 0 and k != last else None  # the run of the previous read: its offset was measured then
            for b in brews:
                if b["run"] != k:
                    continue
                if k == last and offset is not None and b["_sdt"]:
                    b["real_ts"], b["ts_src"] = (b["_sdt"] + timedelta(seconds=offset)).strftime(FMT), "exact"
                elif known is not None and b["_sdt"]:
                    b["real_ts"], b["ts_src"] = (b["_sdt"] + timedelta(seconds=known)).strftime(FMT), "exact"
                else:
                    b["real_ts"] = (limit - timedelta(seconds=end - _pos(R, b["_sdt"], b["_ela"]))).strftime(FMT)
                    b["ts_src"] = "exact" if k == last else "latest"
            limit -= timedelta(seconds=end - first)
    for b in brews:
        del b["_sdt"], b["_ela"]
    tail = "".join(lines[cut:])
    if len(tail) > TAIL_MAX:
        tail, cut_dt = "", last_dt
    elif not tail:
        cut_dt = last_dt
    elif cut_dt is None:  # the tail starts right after a brew: its first dated line gives the date
        cut_dt = _first_dt(lines[cut:], last_dt)
    new_ctx = {"scale_dt": cut_dt.strftime(FMT) if cut_dt else None, "offset_s": offset if offset is not None else ctx.get("offset_s"), "tail": tail,
               "end_dt": last_dt.strftime(FMT) if last_dt else None}  # scale clock at the read (diagnostics)
    return brews, new_ctx


def _first_dt(lines: list[str], last_dt: datetime | None) -> datetime | None:
    """Scale clock at the first parsable line of the tail: count back from the last line (same session, so at most one midnight)."""
    for raw in lines:
        m = LINE.match(raw.rstrip("\r\n"))
        if m and last_dt:
            tod = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
            d = datetime(last_dt.year, last_dt.month, last_dt.day) + timedelta(seconds=tod)
            return d if d <= last_dt else d - timedelta(days=1)
    return last_dt
