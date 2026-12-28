"""Outage tests for scripts/fetch_data.py. No network: a fake server answers in the format of the real pages.

Run:  python -m unittest discover tests
"""
import contextlib, datetime as dt, io, json, re, sys, tempfile, unittest, urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
with mock.patch.object(sys, "stdout", io.TextIOWrapper(io.BytesIO())):
    import fetch_data as F

REAL_DATE = dt.date
EPOCH = dt.datetime(1800, 1, 1)
TNP, ARCHIVE, FEED, RIVERS = "tnp.si", "/webmet/archive/", "_history.xml", "/vode/podatki/"
SOURCES = (TNP, ARCHIVE, FEED, RIVERS)


def temp(t):  # one value per hour, so an hourly mean over any samples of that hour is known
    return t.day + t.hour / 10


class Server:
    """The four sources as seen at local time `now`; `down` holds URL fragments that answer 502."""

    def __init__(self, now, down=(), body=None):
        self.now, self.down, self.body, self.asked = now, down, body or {}, []
        self.archive_until = dt.datetime.combine(now.date(), dt.time())  # exclusive; CET
        self.unpublished = set()                                        # days the TNP chart still shows as 0
        self.sample = temp

    def __call__(self, request, timeout=None):
        url = request.full_url
        self.asked.append(url)
        if any(d in url for d in self.down):
            raise urllib.error.HTTPError(url, 502, "Bad Gateway", None, None)
        for part, text in self.body.items():
            if part in url:
                return io.BytesIO(text.encode())
        return io.BytesIO(self.page(url).encode())

    def page(self, url):
        if ARCHIVE in url:
            return self.archive(url)
        if FEED in url:
            return self.feed()
        if RIVERS in url:
            return self.river()
        if "podrobnosti" in url:
            return self.counter()
        return "".join(f'<a href="/sl/obisk-parka/aktualno/spremljanje-obiska/podrobnosti/{c}/stevec-{c}.html">x</a>' for c in F.COUNTERS)

    def counter(self):
        days = [self.now.date() - dt.timedelta(days=i) for i in range(59, -1, -1)]
        vals = ["0" if d in self.unpublished else str(100 + d.day) for d in days]
        return "labels: [" + ",".join(f'"{d:%d.%m.%Y}"' for d in days) + "], datasets: [{data: [" + ",".join(vals) + "]}]"

    def archive(self, url):
        d1, d2 = (dt.datetime.fromisoformat(re.search(k + r"=([\d-]+)", url).group(1)) for k in ("d1", "d2"))
        out, t = [], d1
        while t < min(d2 + dt.timedelta(days=1), self.archive_until):
            if "vars=15,26" in url:
                row = f'p0:"{self.sample(t):.1f}"' + (',p1:"0.5"' if t.minute % 30 == 0 else "")
            else:
                row = 'p0:"2.0",p1:"90"'
            out.append(f"_{int((t - EPOCH).total_seconds() // 60)}:{{{row}}}")
            t += dt.timedelta(minutes=10)
        return ",".join(out)

    def feed(self):
        out, t = [], self.now - dt.timedelta(hours=48)
        while t <= self.now:
            out.append(f"<metData><validEnd>{t - dt.timedelta(hours=1):%d.%m.%Y %H:%M} UTC</validEnd><tavg>{temp(t):.1f}</tavg>"
                       "<rr_val>0.1</rr_val><ffavg_val>2.0</ffavg_val><ddavg_val>90</ddavg_val></metData>")
            t += dt.timedelta(minutes=10)
        return "".join(out)

    def river(self):
        t0 = self.now.replace(minute=0)
        hours = [t0 - dt.timedelta(hours=i) for i in range(30 * 24)]
        return "".join(f"<tr><td>{t:%d.%m.%Y %H:%M}</td><td>50</td><td>{temp(t):.2f}</td></tr>" for t in hours)


class Outages(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "archive.json"

    def run_at(self, server):
        """One run of the script; returns (exit code, printed text)."""
        class Today(REAL_DATE):
            @classmethod
            def today(cls):
                return REAL_DATE(server.now.year, server.now.month, server.now.day)
        text = io.StringIO()
        with mock.patch.object(F.urllib.request, "urlopen", server), mock.patch.object(F.time, "sleep"), \
                mock.patch.object(F.dt, "date", Today), mock.patch.object(sys, "argv", ["fetch_data.py", str(self.path)]), \
                contextlib.redirect_stdout(text):
            code = F.main()
        return code or 0, text.getvalue()

    def archive(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def series(self, A=None):
        """{(source, station, quantity): {day or hour: value}}, known values only."""
        A = A or self.archive()
        t0 = dt.datetime.fromisoformat(A["start"])
        key = lambda i, step: (t0 + i * step).strftime("%Y-%m-%dT%H")
        S = {("counters", k, ""): (v, dt.timedelta(days=1)) for k, v in A["counters"].items()}
        S.update({("meteo", k, q): (v, dt.timedelta(hours=1)) for k, m in A["meteo"].items() for q, v in m.items()})
        S.update({("hydro", k, ""): (v, dt.timedelta(hours=1)) for k, v in A["hydro"].items()})
        return {n: {key(i, step): x for i, x in enumerate(v) if x is not None} for n, (v, step) in S.items()}

    def assertKept(self, before, after):
        for name, row in before.items():
            self.assertEqual(row, {k: after[name].get(k) for k in row}, name)

    DAY1, DAY2, DAY3 = (dt.datetime(2026, 12, d, 7, 0) for d in (24, 28, 29))

    def test_weather_archive_502_still_saves_visits_and_flows(self):
        self.run_at(Server(self.DAY1))
        code, _ = self.run_at(Server(self.DAY2, down=[ARCHIVE]))
        S = self.series()
        self.assertEqual(code, 0)
        self.assertEqual(self.archive()["end"], "2026-12-27")
        self.assertEqual(S["counters", "7", ""]["2026-12-27T00"], 127)
        self.assertEqual(S["hydro", "8060", ""]["2026-12-27T23"], 29.3)
        self.assertEqual(S["meteo", "KANIN", "t"]["2026-12-27T12"], 28.2)   # from the 48-hour feed
        self.assertNotIn("2026-12-25T12", S["meteo", "KANIN", "t"])         # unknown stays unknown

    def test_outage_of_one_source_leaves_old_data_and_other_sources_alone(self):
        self.run_at(Server(self.DAY1))
        start = self.path.read_bytes()
        before = self.series()
        self.run_at(Server(self.DAY2))
        healthy = self.series()
        part = {TNP: "counters", ARCHIVE: "meteo", FEED: "meteo", RIVERS: "hydro"}
        for down in SOURCES:
            with self.subTest(down=down):
                self.path.write_bytes(start)
                code, _ = self.run_at(Server(self.DAY2, down=[down]))
                after = self.series()
                self.assertEqual(code, 0)
                self.assertKept(before, after)
                for name in healthy:
                    if name[0] != part[down]:
                        self.assertEqual(after[name], healthy[name], name)

    def test_next_run_fills_what_an_outage_left_out(self):
        self.run_at(Server(self.DAY1))
        start = self.path.read_bytes()
        self.run_at(Server(self.DAY3))
        never_failed = self.series()
        for down in SOURCES:
            with self.subTest(down=down):
                self.path.write_bytes(start)
                self.run_at(Server(self.DAY2, down=[down]))
                self.run_at(Server(self.DAY3))
                self.assertEqual(self.series(), never_failed)

    def test_one_failing_station_does_not_affect_the_others(self):
        self.run_at(Server(self.DAY1))
        self.run_at(Server(self.DAY2, down=["H3200_", "podrobnosti/61/", "id=2641&"]))
        S = self.series()
        for name, last in ((("hydro", "3260", ""), "2026-12-27T23"), (("counters", "37", ""), "2026-12-27T00"), (("meteo", "VRSIC", "t"), "2026-12-25T12")):
            self.assertIn(last, S[name])
        for name in (("hydro", "3200", ""), ("counters", "61", "")):
            self.assertEqual(max(S[name])[:10], "2026-12-23")

    def test_unreadable_page_counts_as_an_outage(self):
        self.run_at(Server(self.DAY1))
        before = self.series()
        code, _ = self.run_at(Server(self.DAY2, body={"podrobnosti/61/": 'labels: ["danes"], data: [3]', "H3200_": "<html>Napaka</html>"}))
        S = self.series()
        self.assertEqual(code, 0)
        self.assertKept(before, S)
        self.assertEqual(S["counters", "37", ""]["2026-12-27T00"], 127)

    def test_half_an_hour_of_samples_does_not_replace_a_complete_hour(self):
        self.run_at(Server(self.DAY1))
        later = Server(self.DAY1 + dt.timedelta(hours=5), down=[FEED])
        later.archive_until = dt.datetime(2026, 12, 23, 14, 20)              # archive stops inside the hour ...
        later.sample = lambda t: temp(t) + (5 if t.hour == 14 and t.day == 23 else 0)  # ... whose samples so far are not typical
        self.run_at(later)
        S = self.series()
        self.assertEqual(S["meteo", "KANIN", "t"]["2026-12-23T14"], 24.4)
        self.assertEqual(S["meteo", "KANIN", "rr"]["2026-12-23T14"], 1.0)

    def test_incomplete_hour_is_completed_by_the_next_run(self):
        first = Server(self.DAY1, down=[FEED])
        first.archive_until = dt.datetime(2026, 12, 23, 14, 20)
        self.run_at(first)
        self.assertEqual(self.series()["meteo", "KANIN", "rr"]["2026-12-23T14"], 0.5)
        self.run_at(Server(self.DAY2, down=[FEED]))                          # even if the feed is still missing
        self.assertEqual(self.series()["meteo", "KANIN", "rr"]["2026-12-23T14"], 1.0)

    def test_everything_down_leaves_the_file_untouched_and_reports_failure(self):
        self.run_at(Server(self.DAY1))
        before = self.path.read_bytes()
        code, _ = self.run_at(Server(self.DAY2, down=SOURCES))
        self.assertEqual(code, 1)
        self.assertEqual(self.path.read_bytes(), before)

    def test_archive_never_gets_shorter(self):
        self.run_at(Server(self.DAY1))
        before = self.series()
        again = Server(self.DAY1 + dt.timedelta(hours=5))
        again.unpublished = {REAL_DATE(2026, 12, 23)}
        self.run_at(again)
        self.assertEqual(self.archive()["end"], "2026-12-23")
        self.assertKept(before, self.series())

    def test_source_that_is_down_is_not_asked_for_every_station(self):
        server = Server(self.DAY2, down=[ARCHIVE])
        self.run_at(server)
        self.assertLess(sum(ARCHIVE in u for u in server.asked), 30)         # 126 requests x 3 tries otherwise

    def test_short_hiccup_is_retried(self):
        server = Server(self.DAY1)
        down = iter([[RIVERS], [RIVERS]])
        real = server.__call__
        def flaky(request, timeout=None):
            server.down = next(down, []) if RIVERS in request.full_url else []
            return real(request, timeout)
        flaky.now = server.now
        self.run_at(flaky)
        self.assertIn("2026-12-23T23", self.series()["hydro", F.HYDRO[0], ""])

    def test_source_without_any_data_is_named_in_the_summary(self):
        _, text = self.run_at(Server(self.DAY1))
        self.assertNotIn("OUTAGE", text)
        _, text = self.run_at(Server(self.DAY2, down=[RIVERS, "id=2641&"]))
        self.assertEqual(re.findall(r"^OUTAGE (.+?):", text, re.M), ["ARSO river gauges"])
        self.assertIn("KANIN", text.split("INCOMPLETE", 1)[1])

    def test_interrupted_write_keeps_the_old_file(self):
        self.run_at(Server(self.DAY1))
        before = self.path.read_bytes()
        def half(path, text, **kw):
            path.write_bytes(text[:100].encode())
            raise OSError("disk full")
        with mock.patch.object(Path, "write_text", half), self.assertRaises(OSError):
            self.run_at(Server(self.DAY2))
        self.assertEqual(self.path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
