"""Unit-Tests ohne Netzwerk: python -m unittest -v"""
import http.server
import json
import os
import tempfile
import threading
import urllib.parse
import unittest
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import padel_watcher as pw

TZ = ZoneInfo("Europe/Berlin")
CLUB_A = pw.Club("aaaa", "Club A", "https://example.test/a")
CLUB_B = pw.Club("bbbb", "Club B", "https://example.test/b")

TENANT_A = {
    "tenant_id": "aaaa",
    "address": {"timezone": "Europe/Berlin"},
    "resources": [
        {"resource_id": "c1", "name": "Court 1", "properties": {"resource_type": "indoor"}},
        {"resource_id": "c2", "name": "Court 2", "properties": {"resource_type": "outdoor"}},
    ],
}


def avail(day: str, *slots):
    """slots: (resource_id, utc_start, duration)"""
    out = {}
    for rid, start, dur in slots:
        out.setdefault(rid, {"resource_id": rid, "start_date": day, "slots": []})["slots"].append(
            {"start_time": start, "duration": dur, "price": "40 EUR"})
    return list(out.values())


class FakeClient:
    def __init__(self):
        self.data: dict[tuple[str, date], list] = {}
        self.fail: set[str] = set()
        self.calls: list[tuple[str, date]] = []

    def tenant(self, tenant_id):
        return TENANT_A if tenant_id == "aaaa" else {}

    def availability(self, tenant_id, day, sport_id="PADEL"):
        self.calls.append((tenant_id, day))
        if tenant_id in self.fail:
            raise RuntimeError("boom")
        return self.data.get((tenant_id, day), [])


def make_config(state_file: Path, **kw) -> pw.Config:
    rule = pw.WatchRule("Abend", weekdays=pw._parse_weekdays(["Mo-Fr"]),
                        start_from=pw._parse_hhmm("18:00"), start_to=pw._parse_hhmm("20:30"), durations={90})
    defaults = dict(clubs=[CLUB_A, CLUB_B], rules=[rule], notify={}, days_ahead=3,
                    timezone=TZ, state_file=state_file)
    defaults.update(kw)
    return pw.Config(**defaults)


class ParseTests(unittest.TestCase):
    def test_utc_conversion_and_court_names(self):
        raw = avail("2026-12-03", ("c1", "17:30:00", 90))  # 17:30 UTC = 18:30 MEZ
        slots = pw.parse_availability(raw, CLUB_A, pw.parse_courts(TENANT_A), TZ, True)
        self.assertEqual(len(slots), 1)
        s = slots[0]
        self.assertEqual(s.start, datetime(2026, 12, 3, 18, 30, tzinfo=TZ))
        self.assertEqual((s.court_name, s.court_type), ("Court 1", "indoor"))
        self.assertIn("Do 03.12. 18:30", s.label())

    def test_utc_conversion_crosses_midnight(self):
        raw = avail("2026-12-03", ("c1", "23:30:00", 60))
        s = pw.parse_availability(raw, CLUB_A, {}, TZ, True)[0]
        self.assertEqual(s.start, datetime(2026, 12, 4, 0, 30, tzinfo=TZ))

    def test_local_times(self):
        raw = avail("2026-12-03", ("c1", "18:30:00", 90))
        s = pw.parse_availability(raw, CLUB_A, {}, TZ, False)[0]
        self.assertEqual(s.start.hour, 18)

    def test_weekday_parsing(self):
        self.assertEqual(pw._parse_weekdays(["Mo-Fr"]), {0, 1, 2, 3, 4})
        self.assertEqual(pw._parse_weekdays(["sat", "Sonntag"]), {5, 6})
        self.assertEqual(pw._parse_weekdays(["fri-mon"]), {4, 5, 6, 0})


class RuleTests(unittest.TestCase):
    def slot(self, **kw):
        base = dict(club_id="aaaa", club_name="Club A", court_id="c1", court_name="Court 1",
                    court_type="indoor", start=datetime(2026, 12, 3, 19, 0, tzinfo=TZ), duration=90, price=None)
        base.update(kw)
        return pw.Slot(**base)

    def test_matching(self):
        r = pw.WatchRule.from_config({"weekdays": ["thu"], "from": "18:00", "to": "20:30",
                                      "durations": [90], "court_types": ["indoor"], "clubs": ["club a"]}, 0)
        self.assertTrue(r.matches(self.slot()))
        self.assertFalse(r.matches(self.slot(duration=60)))
        self.assertFalse(r.matches(self.slot(court_type="outdoor")))
        self.assertFalse(r.matches(self.slot(start=datetime(2026, 12, 3, 21, 0, tzinfo=TZ))))
        self.assertFalse(r.matches(self.slot(start=datetime(2026, 12, 4, 19, 0, tzinfo=TZ))))
        self.assertFalse(r.matches(self.slot(club_id="bbbb", club_name="Club B")))

    def test_end_by(self):
        r = pw.WatchRule.from_config({"from": "15:30", "to": "19:00", "end_by": "19:00", "durations": [90]}, 0)
        at = lambda h, m: self.slot(start=datetime(2026, 12, 3, h, m, tzinfo=TZ))
        self.assertTrue(r.matches(at(15, 30)))
        self.assertTrue(r.matches(at(17, 30)))     # endet 19:00
        self.assertFalse(r.matches(at(18, 0)))     # endet 19:30
        self.assertFalse(r.matches(at(15, 0)))

    def test_user_config_rules(self):
        import os
        os.environ.setdefault("NTFY_TOPIC", "x")
        cfg = pw.Config.load(Path(__file__).parent / "config.example.toml")
        ok = lambda d, h, m: any(r.matches(self.slot(start=datetime(2026, 12, d, h, m, tzinfo=TZ))) for r in cfg.rules)
        self.assertTrue(ok(3, 15, 30))    # Do 15:30
        self.assertTrue(ok(3, 19, 0))     # Do 19:00 (Start)
        self.assertFalse(ok(3, 19, 30))   # Do 19:30
        self.assertFalse(ok(3, 15, 0))    # Do 15:00
        self.assertTrue(ok(5, 9, 0))      # Sa 09:00
        self.assertTrue(ok(6, 19, 0))     # So 19:00
        self.assertFalse(ok(6, 8, 30))    # So 08:30
        outdoor = self.slot(start=datetime(2026, 12, 3, 17, 0, tzinfo=TZ), court_type="roofed outdoor")
        self.assertFalse(any(r.matches(outdoor) for r in cfg.rules))   # Kalthalle ausgeschlossen

    def test_specific_dates(self):
        r = pw.WatchRule.from_config({"dates": ["2026-12-03"]}, 0)
        self.assertTrue(r.could_match_day(date(2026, 12, 3)))
        self.assertFalse(r.could_match_day(date(2026, 12, 4)))


class WatcherTests(unittest.TestCase):
    NOW = datetime(2026, 12, 2, 12, 0, tzinfo=TZ)  # Mittwoch

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "state.json"
        self.client = FakeClient()
        self.pushes = []
        self.watcher = pw.Watcher(make_config(self.state), self.client,
                                  lambda cfg, t, m, c=None: self.pushes.append((t, m, c)))

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_relevant_days_queried(self):
        self.watcher.cfg.rules[0].weekdays = {3}  # nur Donnerstag
        self.watcher.run_once(self.NOW)
        self.assertEqual({d for _, d in self.client.calls}, {date(2026, 12, 3)})

    def test_new_slot_notifies_once_and_again_after_reappearing(self):
        key = ("aaaa", date(2026, 12, 3))
        self.client.data[key] = avail("2026-12-03", ("c1", "17:30:00", 90), ("c2", "17:30:00", 60))
        new = self.watcher.run_once(self.NOW)
        self.assertEqual(len(new), 1)                       # 60-min-Slot passt nicht
        self.assertEqual(len(self.pushes), 1)
        self.assertEqual(self.pushes[0][2], "https://example.test/a")
        self.assertIn("Court 1", self.pushes[0][1])

        self.watcher.run_once(self.NOW)                      # unverändert -> keine Push
        self.assertEqual(len(self.pushes), 1)

        self.client.data[key] = []                           # Slot gebucht
        self.watcher.run_once(self.NOW)
        self.client.data[key] = avail("2026-12-03", ("c1", "17:30:00", 90))  # Storno -> wieder frei
        self.watcher.run_once(self.NOW)
        self.assertEqual(len(self.pushes), 2)

    def test_failed_club_does_not_cause_false_alarm(self):
        key = ("aaaa", date(2026, 12, 3))
        self.client.data[key] = avail("2026-12-03", ("c1", "17:30:00", 90))
        self.watcher.run_once(self.NOW)
        self.client.fail.add("aaaa")
        self.watcher.run_once(self.NOW)
        self.client.fail.clear()
        self.watcher.run_once(self.NOW)
        self.assertEqual(len(self.pushes), 1)

    def test_first_run_silent_option(self):
        self.watcher.cfg.notify_on_first_run = False
        self.client.data[("aaaa", date(2026, 12, 3))] = avail("2026-12-03", ("c1", "17:30:00", 90))
        self.watcher.run_once(self.NOW)
        self.assertEqual(self.pushes, [])
        self.assertTrue(self.state.exists())

    def test_ignore_rules_shows_all_slots(self):
        self.client.data[("aaaa", date(2026, 12, 3))] = avail("2026-12-03", ("c1", "17:30:00", 90), ("c2", "08:00:00", 60))
        self.watcher.ignore_rules = True
        slots = self.watcher.run_once(self.NOW, dry_run=True)
        self.assertEqual(len(slots), 2)
        self.assertFalse(self.state.exists())

    def test_failure_alert_and_recovery(self):
        self.watcher.cfg.alert_after_failures = 3
        self.client.fail.update({"aaaa", "bbbb"})
        for _ in range(5):
            self.watcher.run_once(self.NOW)
        alerts = [p for p in self.pushes if "gestört" in p[0]]
        self.assertEqual(len(alerts), 1)                       # genau eine Warnung, kein Spam
        ok, msg = pw.check_health(self.watcher.cfg)
        self.assertFalse(ok)
        self.client.fail.clear()
        self.watcher.run_once(self.NOW)
        self.assertIn("wieder", self.pushes[-1][0])
        self.assertEqual(pw.load_state(self.state)["health"], {})

    def test_health_heartbeat(self):
        self.assertFalse(pw.check_health(self.watcher.cfg)[0])  # noch kein Heartbeat
        pw.heartbeat_path(self.watcher.cfg).write_text("x")
        self.assertTrue(pw.check_health(self.watcher.cfg)[0])
        self.assertFalse(pw.check_health(self.watcher.cfg, now=__import__("time").time() + 3600)[0])

    def test_active_hours(self):
        self.watcher.cfg.active_hours = (pw._parse_hhmm("07:00"), pw._parse_hhmm("10:00"))
        self.watcher.run_once(self.NOW)
        self.assertEqual(self.client.calls, [])

    def test_past_and_short_notice_slots_ignored(self):
        self.watcher.cfg.min_lead_minutes = 60
        self.watcher.cfg.rules[0].start_from = pw._parse_hhmm("00:00")
        # 11:30 UTC = 12:30 lokal, NOW = 12:00 -> nur 30 min Vorlauf
        self.client.data[("aaaa", date(2026, 12, 2))] = avail("2026-12-02", ("c1", "11:30:00", 90))
        self.assertEqual(self.watcher.run_once(self.NOW), [])


CLUB_PAGE = (
    '<html><script>self.__next_f.push([1,"a:[\\"$\\",\\"$L3c\\",null,{\\"tenant\\":{\\"tenant_id\\":\\"aaaa\\",'
    '\\"tenant_name\\":\\"halle11\\",\\"slug\\":\\"tennishalle-berg\\",\\"address\\":{\\"timezone\\":\\"Europe/Berlin\\"},'
    '\\"resources\\":[{\\"resourceId\\":\\"c1\\",\\"name\\":\\"Padel 5 \\",\\"sport\\":\\"PADEL\\",'
    '\\"features\\":[\\"Indoor\\",\\"Double\\"]},{\\"resourceId\\":\\"c7\\",\\"name\\":\\"Kalthalle\\",'
    '\\"features\\":[\\"Roofed outdoor\\",\\"Double\\"]}]},\\"isPrivate\\":false}]"])</script></html>'
)


class WebSourceTests(unittest.TestCase):
    def test_extract_tenant_and_courts_from_club_page(self):
        tenant = pw.extract_tenant_from_html(CLUB_PAGE)
        self.assertEqual(tenant["tenant_id"], "aaaa")
        courts = pw.parse_courts(tenant)
        self.assertEqual(courts["c1"].name, "Padel 5")
        self.assertEqual(courts["c1"].court_type, "indoor")
        self.assertEqual(courts["c7"].court_type, "roofed outdoor")

    def test_price_formats(self):
        self.assertEqual(pw.format_price("40 EUR"), "40 EUR")
        self.assertEqual(pw.format_price({"amount": 36, "currency": "EUR"}), "36 EUR")
        self.assertIsNone(pw.format_price(None))

    def test_auto_source_falls_back_to_browser(self):
        client = pw.PlaytomicClient("auto")
        client._availability_http = lambda *a: (_ for _ in ()).throw(RuntimeError("HTTP 403"))
        client._availability_browser = lambda *a: [{"resource_id": "c1", "start_date": "2026-12-03", "slots": []}]
        self.assertEqual(len(client.availability("aaaa", date(2026, 12, 3))), 1)

    def test_all_sources_failing_raises(self):
        client = pw.PlaytomicClient("auto")
        boom = lambda *a: (_ for _ in ()).throw(RuntimeError("HTTP 403"))
        client._availability_http = client._availability_browser = boom
        with self.assertRaises(RuntimeError):
            client.availability("aaaa", date(2026, 12, 3))


class _FakePlaytomic(http.server.BaseHTTPRequestHandler):
    """Simuliert playtomic.com: Club-Seite setzt per JS ein Cookie, der Verfügbarkeits-Endpunkt
    antwortet nur mit Cookie (wie eine Web-Firewall), sonst 403."""

    def log_message(self, *a):
        pass

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        if url.path.startswith("/tenant/"):
            body = b"<html><script>document.cookie='waf_token=ok; path=/'</script>Club</html>"
            self._send(200, "text/html", body)
        elif url.path == "/api/clubs/availability":
            if "waf_token=ok" not in self.headers.get("Cookie", ""):
                return self._send(403, "text/html", b"<HTML><TITLE>ERROR: The request could not be satisfied</TITLE>Request blocked.</HTML>")
            q = urllib.parse.parse_qs(url.query)
            data = [{"resource_id": "c1", "start_date": q["date"][0],
                     "slots": [{"start_time": "17:30:00", "duration": 90, "price": "40 EUR"}]}]
            self._send(200, "application/json", json.dumps(data).encode())
        else:
            self._send(404, "text/plain", b"nope")

    def _send(self, code, ctype, body):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _playwright_available():
    try:
        import playwright.sync_api  # noqa: F401
        return True
    except ImportError:
        return False


@unittest.skipUnless(_playwright_available(), "Playwright nicht installiert")
class BrowserSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakePlaytomic)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_http_blocked_browser_succeeds(self):
        client = pw.PlaytomicClient("auto", web_base=self.base)
        try:
            raw = client.availability("aaaa", date(2026, 12, 3))
            self.assertTrue(client._http_blocked)
            self.assertEqual(raw[0]["slots"][0]["duration"], 90)
            client.availability("aaaa", date(2026, 12, 4))   # zweite Abfrage nutzt dieselbe Browser-Sitzung
        finally:
            client.close()

    def test_http_only_reports_firewall(self):
        client = pw.PlaytomicClient("http", web_base=self.base)
        with self.assertRaisesRegex(RuntimeError, "Web-Firewall"):
            client.availability("aaaa", date(2026, 12, 3))


class ConfigTests(unittest.TestCase):
    def test_example_config_loads(self):
        import os
        os.environ["NTFY_TOPIC"] = "test-topic"
        cfg = pw.Config.load(Path(__file__).parent / "config.example.toml")
        self.assertEqual(cfg.notify["ntfy"]["topic"], "test-topic")
        self.assertEqual(len(cfg.clubs), 2)
        self.assertEqual(cfg.rules[0].weekdays, {0, 1, 2, 3, 4})
        self.assertEqual(cfg.rules[1].weekdays, {5, 6})
        self.assertEqual(cfg.interval_seconds, 120)


if __name__ == "__main__":
    unittest.main()
