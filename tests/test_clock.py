"""Clock model: brew times must not depend on when or how often the scale is read."""
import os, re, sys, unittest
from datetime import datetime, timedelta
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
from parse import load

parser = load("parser")
HERE = os.path.dirname(__file__)
REAL = os.path.join(HERE, "..", "data", "scale_log_20261119_161634.txt")


def replay(chunks, synced, ctx=None):
    """Feed reads one after another the way the coordinator does: tail of the previous read + new text."""
    out, ctx = [], ctx or {}
    for text, at in zip(chunks, synced):
        b, ctx = parser.parse_sync(ctx.get("tail", "") + text, at, None, ctx)
        out += b
    return out, ctx


class T(unittest.TestCase):
    def test_days_off_between_brew_and_read(self):
        # read 1 at wake-up on 1 Dec (scale clock 5 Feb 2022 21:00), brew 5 min later, scale off for two days, read 2 at the next wake-up
        r1 = "[20:59:58]D [SYS] wakeup reason:1\n[20:59:58]D [SYS] Date:22-2-5\n[21:00: 0]D [BLE] Connected Master MAC: 58:D8:12:2E:2A:C9\n"
        r2 = ("[21:01: 0]D [SW] lock=4000-180-0,1-1-0\n[21:04: 0]D [SW] lock=4000-3001-0,1-1-0\n[21:04:10]I [MP] weight num 5 time 200\n"
              "[21:10: 0]D [SYS] power off\n[13: 0: 0]D [SYS] wakeup reason:1\n[13: 0: 0]D [SYS] Date:22-2-7\n[13: 0: 5]D [BLE] Connected Master MAC: 58:D8:12:2E:2A:C9\n")
        off = datetime(2026, 12, 1, 5, 21, 0) - datetime(2022, 2, 5, 21, 0, 0)
        b, _ = replay([r1, r2], [datetime(2026, 12, 1, 5, 21, 0), datetime(2022, 2, 7, 13, 0, 5) + off])
        self.assertEqual((b[0]["real_ts"], b[0]["ts_src"]), ("2026-12-01 05:25:10", "exact"))
        self.assertEqual(b[0]["dose_g"], 18.0)

    def test_brew_split_by_a_read(self):  # dose and start of the pour in read 1, the end in read 2
        r1 = ("[ 8: 0: 0]D [SYS] wakeup reason:1\n[ 8: 0: 0]D [SYS] Date:22-2-5\n[ 8: 0:10]D [SW] lock=4000-185-0,1-1-0\n"
              "[ 8: 1: 0]D [SW] lock=4000-900-0,1-1-0\n[ 8: 1: 5]D [BLE] Connected Master MAC: 58:D8:12:2E:2A:C9\n")
        r2 = "[ 8: 3: 0]D [SW] lock=4000-3000-0,1-1-0\n[ 8: 3: 5]I [MP] weight num 5 time 170\n[ 8: 3:30]D [BLE] Connected Master MAC: 58:D8:12:2E:2A:C9\n"
        b, ctx = replay([r1, r2], [datetime(2026, 12, 9, 8, 1, 5), datetime(2026, 12, 9, 8, 3, 30)])
        self.assertEqual(len(b), 1)
        self.assertEqual((b[0]["yield_g"], b[0]["dose_g"], b[0]["real_ts"]), (300.0, 18.5, "2026-12-09 08:03:05"))
        self.assertTrue(len(b[0]["curve"]) >= 3)
        self.assertFalse(re.search("weight num", ctx["tail"]))

    def test_cold_boot_keeps_exact_time_from_previous_read(self):
        r1 = "[ 9: 0: 0]D [SYS] wakeup reason:1\n[ 9: 0: 0]D [SYS] Date:22-3-1\n[ 9: 0: 5]D [BLE] Connected Master MAC: 58:D8:12:2E:2A:C9\n"
        r2 = ("[ 9: 1: 0]D [SW] lock=4000-360-0,1-1-0\n[ 9: 1:20]I [MP] weight num 5 time 20\n[ 9: 5: 0]D [SYS] power off\n"
              "[ 2:30: 0]D [SYS] reboot reason = 0\n[ 2:30: 1]D [SYS] Date:22-2-2\n[ 2:40: 0]D [BLE] Connected Master MAC: 58:D8:12:2E:2A:C9\n")
        b, _ = replay([r1, r2], [datetime(2026, 12, 9, 8, 0, 5), datetime(2026, 12, 12, 10, 0, 0)])
        self.assertEqual((b[0]["real_ts"], b[0]["ts_src"]), ("2026-12-09 08:01:20", "exact"))

    @unittest.skipUnless(os.path.exists(REAL), "needs a real log in data/")
    def test_real_log_cut_anywhere_gives_the_same_brews(self):
        with open(REAL, errors="replace") as f:
            lines = f.read().splitlines(keepends=True)
        start = next(i for i, l in enumerate(lines) if "Date:" in l) - 1  # from the first wake-up with a date
        text = "".join(lines[start:])
        full = parser.parse(text)  # no sync time: compare the scale clock only
        key = lambda b: (b["ts"], b["yield_g"], b["time_s"], b["dose_g"], b["curve"])
        body = lines[start:]
        for step in (37, 113, 401, 1500):
            chunks = ["".join(body[i:i + step]) for i in range(0, len(body), step)]
            got, _ = replay(chunks, [None] * len(chunks))
            self.assertEqual([key(b) for b in got], [key(b) for b in full], f"cut every {step} lines")

    @unittest.skipUnless(os.path.exists(REAL), "needs a real log in data/")
    def test_real_log_times_follow_the_scale_clock(self):  # read every 97 lines: every brew of the last run gets scale clock + offset, exact
        with open(REAL, errors="replace") as f:
            lines = f.read().splitlines(keepends=True)
        boot = max(i for i, l in enumerate(lines) if "reboot reason" in l)
        body, off = lines[boot:], timedelta(days=1731, hours=8, minutes=26, seconds=3)
        chunks = ["".join(body[i:i + 97]) for i in range(0, len(body), 97)]
        ends, ctx = [], {}
        for c in chunks:  # first pass: the scale clock at the end of each read
            _, ctx = parser.parse_sync(ctx.get("tail", "") + c, None, None, ctx)
            ends.append(datetime.strptime(ctx["end_dt"], parser.FMT) + off)
        got, _ = replay(chunks, ends)
        self.assertGreater(len(got), 20)
        for b in got:
            self.assertEqual(b["ts_src"], "exact")
            self.assertEqual(b["real_ts"], (datetime.strptime(b["ts"], parser.FMT) + off).strftime(parser.FMT))


if __name__ == "__main__":
    unittest.main()
