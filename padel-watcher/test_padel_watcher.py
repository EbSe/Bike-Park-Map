"""Unit-Tests ohne Netzwerk: python -m unittest -v"""
import tempfile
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

    def test_auto_source_falls_back_to_api(self):
        client = pw.PlaytomicClient("auto")
        client._availability_web = lambda *a: (_ for _ in ()).throw(RuntimeError("HTTP 403"))
        client._availability_api = lambda *a: [{"resource_id": "c1", "start_date": "2026-12-03", "slots": []}]
        self.assertEqual(len(client.availability("aaaa", date(2026, 12, 3))), 1)

    def test_all_sources_failing_raises(self):
        client = pw.PlaytomicClient("auto")
        boom = lambda *a: (_ for _ in ()).throw(RuntimeError("HTTP 403"))
        client._availability_web = client._availability_api = boom
        with self.assertRaises(RuntimeError):
            client.availability("aaaa", date(2026, 12, 3))


class ConfigTests(unittest.TestCase):
    def test_example_config_loads(self):
        import os
        os.environ["NTFY_TOPIC"] = "test-topic"
        cfg = pw.Config.load(Path(__file__).parent / "config.example.toml")
        self.assertEqual(cfg.notify["ntfy"]["topic"], "test-topic")
        self.assertEqual(len(cfg.clubs), 2)
        self.assertEqual(cfg.rules[0].weekdays, {0, 1, 2, 3})
        self.assertEqual(cfg.interval_seconds, 120)


if __name__ == "__main__":
    unittest.main()
