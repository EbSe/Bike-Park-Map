#!/usr/bin/env python3
"""Padel-Watcher: prüft Playtomic regelmäßig auf freie Padel-Plätze und schickt Push-Nachrichten.

Keine externen Abhängigkeiten (nur Python-Standardbibliothek, Python >= 3.11).

Befehle:
  run          Endlosschleife, prüft alle `interval_seconds` (Standard: 120 s)
  once         Genau ein Durchlauf (für cron / systemd-Timer)
  check        Zeigt aktuell passende freie Slots an, ohne Push und ohne State zu ändern
  club-info    Liest tenant_id und Plätze von der Club-Seite (URL oder Slug)
  test-notify  Schickt eine Test-Push-Nachricht
  health       Gesundheitsprüfung für Docker (Exit-Code 0 = ok)
"""
from __future__ import annotations

import sys

if sys.version_info < (3, 11):
    sys.exit(f"Padel-Watcher braucht Python >= 3.11 (gefunden: {sys.version.split()[0]}). "
             "Auf dem Mac z. B.: brew install python@3.12, dann python3.12 -m venv .venv")

import argparse
import json
import logging
import os
import random
import re
import signal
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from datetime import time as dtime
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

WEB_BASE = "https://playtomic.com"
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
USER_AGENT = "padel-watcher/1.0 (private, low-frequency availability check)"
WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
            "mo": 0, "di": 1, "mi": 2, "do": 3, "fr": 4, "sa": 5, "so": 6}
COURT_TYPES = {"indoor", "outdoor", "roofed outdoor"}
WEEKDAY_LABELS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]

log = logging.getLogger("padel-watcher")


# --------------------------------------------------------------------------- Modell

@dataclass(frozen=True)
class Club:
    tenant_id: str
    name: str
    url: str

    @staticmethod
    def default_url(tenant_id: str) -> str:
        return f"https://playtomic.com/tenant/{tenant_id}"


@dataclass(frozen=True)
class Slot:
    club_id: str
    club_name: str
    court_id: str
    court_name: str
    court_type: str | None
    start: datetime          # zeitzonenbewusst, lokale Club-Zeit
    duration: int            # Minuten
    price: str | None

    @property
    def key(self) -> str:
        return f"{self.club_id}|{self.court_id}|{self.start.isoformat()}|{self.duration}"

    def label(self) -> str:
        wd = WEEKDAY_LABELS[self.start.weekday()]
        parts = [f"{wd} {self.start:%d.%m.} {self.start:%H:%M}", f"{self.duration} min", self.court_name]
        if self.court_type:
            parts[-1] += f" ({self.court_type})"
        if self.price:
            parts.append(self.price)
        return " · ".join(parts)


def _parse_hhmm(value: str) -> dtime:
    return dtime.fromisoformat(value.strip())


def _weekday(token: str) -> int:
    t = token.strip().lower()
    for candidate in (t, t[:3], t[:2]):
        if candidate in WEEKDAYS:
            return WEEKDAYS[candidate]
    raise ValueError(f"Unbekannter Wochentag: {token!r}")


def _parse_weekdays(items: list[str]) -> set[int]:
    """Akzeptiert z. B. ["mon", "wed"], ["Mo-Fr"], ["sat-sun"]."""
    days: set[int] = set()
    for item in items:
        if "-" in item:
            a, b = (_weekday(x) for x in item.split("-", 1))
            days.update(range(a, b + 1) if a <= b else [*range(a, 7), *range(0, b + 1)])
        else:
            days.add(_weekday(item))
    return days


@dataclass
class WatchRule:
    name: str
    weekdays: set[int] = field(default_factory=lambda: set(range(7)))
    start_from: dtime = dtime(0, 0)
    start_to: dtime = dtime(23, 59)
    durations: set[int] = field(default_factory=set)      # leer = alle
    clubs: set[str] = field(default_factory=set)          # tenant_id oder Name; leer = alle
    court_types: set[str] = field(default_factory=set)    # z. B. {"indoor"}; leer = alle
    dates: set[date] = field(default_factory=set)         # leer = alle Tage im Horizont
    end_by: dtime | None = None                           # Spielende spätestens (lokale Zeit)

    @classmethod
    def from_config(cls, raw: dict[str, Any], idx: int) -> "WatchRule":
        weekdays = raw.get("weekdays")
        return cls(
            name=raw.get("name", f"Regel {idx + 1}"),
            weekdays=_parse_weekdays(weekdays) if weekdays else set(range(7)),
            start_from=_parse_hhmm(raw.get("from", "00:00")),
            start_to=_parse_hhmm(raw.get("to", "23:59")),
            durations={int(d) for d in raw.get("durations", [])},
            clubs={str(c).lower() for c in raw.get("clubs", [])},
            court_types={str(t).lower() for t in raw.get("court_types", [])},
            dates={date.fromisoformat(d) for d in raw.get("dates", [])},
            end_by=_parse_hhmm(raw["end_by"]) if raw.get("end_by") else None,
        )

    def could_match_day(self, day: date) -> bool:
        if self.dates:
            return day in self.dates
        return day.weekday() in self.weekdays

    def matches(self, slot: Slot) -> bool:
        local = slot.start
        if not self.could_match_day(local.date()):
            return False
        if not (self.start_from <= local.time().replace(tzinfo=None) <= self.start_to):
            return False
        if self.durations and slot.duration not in self.durations:
            return False
        if self.end_by is not None:
            end = local + timedelta(minutes=slot.duration)
            if end.date() != local.date() or end.time().replace(tzinfo=None) > self.end_by:
                return False
        if self.clubs and slot.club_id.lower() not in self.clubs and slot.club_name.lower() not in self.clubs:
            return False
        if self.court_types and (slot.court_type or "").lower() not in self.court_types:
            return False
        return True


# --------------------------------------------------------------------------- Konfiguration

def _resolve_env(value: Any) -> Any:
    """Werte der Form "env:NAME" werden aus Umgebungsvariablen gelesen (für Secrets)."""
    if isinstance(value, str) and value.startswith("env:"):
        return os.environ.get(value[4:], "")
    if isinstance(value, dict):
        return {k: _resolve_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_env(v) for v in value]
    return value


@dataclass
class Config:
    clubs: list[Club]
    rules: list[WatchRule]
    notify: dict[str, Any]
    interval_seconds: int = 120
    days_ahead: int = 7
    timezone: ZoneInfo = ZoneInfo("Europe/Berlin")
    sport_id: str = "PADEL"
    state_file: Path = Path("state.json")
    active_hours: tuple[dtime, dtime] | None = None
    api_times_are_utc: bool = True
    notify_on_first_run: bool = True
    min_lead_minutes: int = 0
    alert_after_failures: int = 5
    source: str = "auto"
    browser: dict[str, Any] = field(default_factory=dict)
    web_base: str = WEB_BASE

    @classmethod
    def load(cls, path: Path) -> "Config":
        with path.open("rb") as fh:
            raw = _resolve_env(tomllib.load(fh))
        general = raw.get("general", {})
        clubs = [Club(tenant_id=c["tenant_id"], name=c.get("name", c["tenant_id"]),
                      url=c.get("url") or Club.default_url(c["tenant_id"]))
                 for c in raw.get("clubs", [])]
        rules = [WatchRule.from_config(r, i) for i, r in enumerate(raw.get("watch", []))]
        if not clubs:
            raise ValueError("Keine [[clubs]] konfiguriert.")
        if not rules:
            raise ValueError("Keine [[watch]]-Regeln konfiguriert.")
        active = general.get("active_hours")
        active_hours = None
        if active:
            a, b = active.split("-")
            active_hours = (_parse_hhmm(a), _parse_hhmm(b))
        state_file = Path(general.get("state_file", "state.json"))
        if not state_file.is_absolute():
            state_file = path.parent / state_file
        return cls(
            clubs=clubs,
            rules=rules,
            notify=raw.get("notify", {}),
            interval_seconds=int(general.get("interval_seconds", 120)),
            days_ahead=int(general.get("days_ahead", 7)),
            timezone=ZoneInfo(general.get("timezone", "Europe/Berlin")),
            sport_id=general.get("sport_id", "PADEL"),
            state_file=state_file,
            active_hours=active_hours,
            api_times_are_utc=bool(general.get("api_times_are_utc", True)),
            notify_on_first_run=bool(general.get("notify_on_first_run", True)),
            min_lead_minutes=int(general.get("min_lead_minutes", 0)),
            alert_after_failures=int(general.get("alert_after_failures", 5)),
            source=general.get("source", "auto"),
            browser={k: v for k, v in raw.get("browser", {}).items()
                     if k in ("headless", "channel", "executable_path", "refresh_minutes")},
            web_base=general.get("web_base", WEB_BASE),
        )


# --------------------------------------------------------------------------- HTTP

def http_request(url: str, *, method: str = "GET", data: bytes | None = None,
                 headers: dict[str, str] | None = None, timeout: int = 20, retries: int = 3) -> Any:
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    hdrs.update(headers or {})
    last_err: Exception | None = None
    for attempt in range(retries):
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
                ctype = resp.headers.get("Content-Type", "")
                return json.loads(body) if body and "json" in ctype else body.decode("utf-8", "replace")
        except urllib.error.HTTPError as err:
            last_err = err
            if err.code not in (429, 500, 502, 503, 504):
                detail = err.read()[:2000].decode("utf-8", "replace")
                if detail.lstrip().startswith("<"):
                    blocked = "Request blocked" in detail or "could not be satisfied" in detail
                    detail = "von der Web-Firewall (CloudFront) blockiert" if blocked else "HTML-Fehlerseite"
                raise RuntimeError(f"HTTP {err.code} für {url}: {detail}") from err
        except (urllib.error.URLError, TimeoutError) as err:
            last_err = err
        time.sleep(2 ** attempt + random.random())
    raise RuntimeError(f"Request fehlgeschlagen nach {retries} Versuchen: {url}: {last_err}")


BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36")
BROWSER_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "de-DE,de;q=0.9,en;q=0.8",
}

# Entspricht der Funktion im Website-Code, die die Verfügbarkeit lädt (same-origin fetch).
_FETCH_JS = """async ({tenantId, date, sportId}) => {
  const u = new URL('/api/clubs/availability', window.location.origin);
  u.searchParams.set('tenant_id', tenantId);
  u.searchParams.set('date', date);
  u.searchParams.set('sport_id', sportId);
  const r = await fetch(u, {headers: {accept: 'application/json'}, credentials: 'same-origin'});
  return {status: r.status, body: await r.text()};
}"""


class BrowserSession:
    """Echter Chromium-Browser (Playwright): öffnet die Club-Seite wie ein Besucher und lädt die
    Verfügbarkeit aus dem Seitenkontext heraus – mit den Cookies/Headern, die der Browser selbst hat."""

    def __init__(self, web_base: str = WEB_BASE, headless: bool = True, channel: str | None = None,
                 executable_path: str | None = None, refresh_minutes: int = 20):
        self.web_base = web_base.rstrip("/")
        self.headless = headless
        self.channel = channel or None
        self.executable_path = executable_path or None
        self.refresh_seconds = refresh_minutes * 60
        self._pw = self._browser = self._page = None
        self._loaded_at = 0.0

    def _start(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as err:
            raise RuntimeError("Playwright fehlt: pip install playwright && playwright install chromium") from err
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=self.headless, channel=self.channel,
                                                 executable_path=self.executable_path)
        ctx = self._browser.new_context(user_agent=BROWSER_UA, locale="de-DE", timezone_id="Europe/Berlin",
                                        viewport={"width": 1440, "height": 900})
        self._page = ctx.new_page()

    def _warm_up(self, tenant_id: str) -> None:
        if self._page is None:
            self._start()
        self._page.goto(f"{self.web_base}/tenant/{tenant_id}", wait_until="domcontentloaded", timeout=45000)
        self._page.wait_for_timeout(1500 + random.randint(0, 1500))
        self._loaded_at = time.monotonic()

    def availability(self, tenant_id: str, day: date, sport_id: str) -> list[dict]:
        if self._page is None or time.monotonic() - self._loaded_at > self.refresh_seconds:
            try:
                self._warm_up(tenant_id)
            except Exception:
                self.close()
                raise
        args = {"tenantId": tenant_id, "date": day.isoformat(), "sportId": sport_id}
        try:
            res = self._page.evaluate(_FETCH_JS, args)
            if res["status"] == 403:          # Sitzung ggf. abgelaufen: Seite einmal neu laden
                self._warm_up(tenant_id)
                res = self._page.evaluate(_FETCH_JS, args)
        except Exception:
            self.close()                      # Browser abgestürzt/hängt: beim nächsten Mal neu starten
            raise
        if res["status"] != 200:
            hint = " (Web-Firewall)" if res["status"] == 403 else ""
            raise RuntimeError(f"HTTP {res['status']}{hint} im Browser")
        return json.loads(res["body"]) if res["body"] else []

    def close(self) -> None:
        for closer in (lambda: self._browser and self._browser.close(), lambda: self._pw and self._pw.stop()):
            try:
                closer()
            except Exception:  # noqa: BLE001
                pass
        self._pw = self._browser = self._page = None


class PlaytomicClient:
    """Liest Verfügbarkeiten über den Endpunkt, den die Playtomic-Website selbst nutzt
    (playtomic.com/api/clubs/availability). Format: [{resource_id, start_date, slots: [...]}], Zeiten UTC.

    Quellen (``source``):
      http     – direkter HTTP-Abruf mit Browser-Headern (leichtgewichtig)
      browser  – echter Chromium über Playwright (robuster, braucht `pip install playwright`)
      auto     – erst http, bei Fehler browser (Standard)
    """

    def __init__(self, source: str = "auto", web_base: str = WEB_BASE, browser: dict | None = None):
        source = {"web": "http"}.get(source, source)
        if source not in ("auto", "http", "browser"):
            raise ValueError(f"Unbekannte Quelle: {source!r}")
        self.source = source
        self.web_base = web_base.rstrip("/")
        self.browser_opts = browser or {}
        self._browser: BrowserSession | None = None
        self._http_blocked = False

    def _availability_http(self, tenant_id: str, day: date, sport_id: str) -> list[dict]:
        query = urllib.parse.urlencode({"tenant_id": tenant_id, "date": day.isoformat(), "sport_id": sport_id})
        headers = dict(BROWSER_HEADERS, Referer=f"{self.web_base}/tenant/{tenant_id}")
        return http_request(f"{self.web_base}/api/clubs/availability?{query}", headers=headers) or []

    def _availability_browser(self, tenant_id: str, day: date, sport_id: str) -> list[dict]:
        if self._browser is None:
            self._browser = BrowserSession(self.web_base, **self.browser_opts)
        return self._browser.availability(tenant_id, day, sport_id)

    def availability(self, tenant_id: str, day: date, sport_id: str = "PADEL") -> list[dict]:
        order = {"auto": ("http", "browser"), "http": ("http",), "browser": ("browser",)}[self.source]
        if self.source == "auto" and self._http_blocked:
            order = ("browser",)       # http wurde in dieser Sitzung schon geblockt -> direkt Browser
        errors = []
        for src in order:
            try:
                fn = self._availability_http if src == "http" else self._availability_browser
                result = fn(tenant_id, day, sport_id)
                if not isinstance(result, list):
                    raise RuntimeError(f"Unerwartete Antwort ({type(result).__name__})")
                return result
            except Exception as err:  # noqa: BLE001
                if src == "http" and "HTTP 403" in str(err):
                    if not self._http_blocked:
                        log.info("HTTP-Abruf wird blockiert – wechsle auf Browser.")
                    self._http_blocked = True
                errors.append(f"{src}: {err}")
        raise RuntimeError(" | ".join(errors))

    def club_page(self, slug_or_tenant_id: str) -> dict:
        """Liest Club-Details (Name, Adresse, Zeitzone, Plätze) aus der öffentlichen Club-Seite."""
        ref = slug_or_tenant_id.strip().rstrip("/").split("/")[-1]
        path = f"/tenant/{ref}" if UUID_RE.fullmatch(ref) else f"/clubs/{ref}"
        page = http_request(f"{self.web_base}{path}", headers=dict(BROWSER_HEADERS, Accept="text/html"))
        return extract_tenant_from_html(page if isinstance(page, str) else json.dumps(page))

    def tenant(self, tenant_id: str) -> dict:
        return self.club_page(tenant_id)

    def close(self) -> None:
        if self._browser:
            self._browser.close()
            self._browser = None


def extract_tenant_from_html(page: str) -> dict:
    """Die Club-Seite (Next.js) bettet die Club-Daten als JSON in self.__next_f.push(...) ein."""
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', page, re.S)
    payload = "".join(json.loads(f'"{c}"') for c in chunks) if chunks else page
    idx = payload.find('{"tenant_id"')
    if idx < 0:
        raise RuntimeError("Keine Club-Daten in der Seite gefunden")
    tenant, _ = json.JSONDecoder().raw_decode(payload, idx)
    return tenant


# --------------------------------------------------------------------------- Parsing

@dataclass
class CourtInfo:
    name: str
    court_type: str | None


def parse_courts(tenant: dict) -> dict[str, CourtInfo]:
    courts: dict[str, CourtInfo] = {}
    """Unterstützt das API-Format (resource_id/properties) und das Format der Club-Seite (resourceId/features)."""
    for res in tenant.get("resources", []) or []:
        rid = res.get("resource_id") or res.get("resourceId")
        if not rid:
            continue
        ctype = (res.get("properties") or {}).get("resource_type")
        if not ctype:
            ctype = next((f for f in res.get("features", []) if f.lower() in COURT_TYPES), None)
        courts[rid] = CourtInfo(name=(res.get("name") or rid[:8]).strip(),
                                court_type=ctype.lower() if ctype else None)
    return courts


def format_price(price: Any) -> str | None:
    if price is None or isinstance(price, str):
        return price
    if isinstance(price, dict):
        amount, cur = price.get("amount"), price.get("currency", "")
        return f"{amount} {cur}".strip() if amount is not None else None
    return str(price)


def parse_availability(raw: Iterable[dict], club: Club, courts: dict[str, CourtInfo],
                       tz: ZoneInfo, api_times_are_utc: bool) -> list[Slot]:
    slots: list[Slot] = []
    for entry in raw:
        rid = entry.get("resource_id", "")
        start_date = entry.get("start_date")
        if not start_date:
            continue
        court = courts.get(rid, CourtInfo(name=f"Court {rid[:6]}", court_type=None))
        for s in entry.get("slots", []) or []:
            try:
                naive = datetime.combine(date.fromisoformat(start_date[:10]), dtime.fromisoformat(s["start_time"]))
                start = (naive.replace(tzinfo=timezone.utc).astimezone(tz) if api_times_are_utc
                         else naive.replace(tzinfo=tz))
                slots.append(Slot(club_id=club.tenant_id, club_name=club.name, court_id=rid,
                                  court_name=court.name, court_type=court.court_type, start=start,
                                  duration=int(s.get("duration", 0)), price=format_price(s.get("price"))))
            except (KeyError, ValueError) as err:
                log.debug("Slot übersprungen (%s): %s", err, s)
    return slots


# --------------------------------------------------------------------------- Benachrichtigung

def notify(cfg: dict[str, Any], title: str, message: str, click_url: str | None = None) -> None:
    providers = cfg.get("providers") or ([cfg["provider"]] if cfg.get("provider") else [])
    if not providers:
        log.warning("Kein Push-Provider konfiguriert – Nachricht nur im Log:\n%s\n%s", title, message)
        return
    for provider in providers:
        try:
            {"ntfy": _notify_ntfy, "pushover": _notify_pushover, "telegram": _notify_telegram}[provider](
                cfg.get(provider, {}), title, message, click_url)
            log.info("Push über %s gesendet.", provider)
        except Exception as err:  # noqa: BLE001 – ein Provider-Fehler soll andere nicht blockieren
            log.error("Push über %s fehlgeschlagen: %s", provider, err)


def _notify_ntfy(c: dict, title: str, message: str, click: str | None) -> None:
    payload = {"topic": c["topic"], "title": title, "message": message,
               "tags": ["tennis"], "priority": int(c.get("priority", 4))}
    if click:
        payload["click"] = click
    headers = {"Content-Type": "application/json"}
    if c.get("token"):
        headers["Authorization"] = f"Bearer {c['token']}"
    http_request(c.get("server", "https://ntfy.sh").rstrip("/"), method="POST",
                 data=json.dumps(payload).encode(), headers=headers)


def _notify_pushover(c: dict, title: str, message: str, click: str | None) -> None:
    form = {"token": c["app_token"], "user": c["user_key"], "title": title, "message": message,
            "priority": str(c.get("priority", 0))}
    if click:
        form["url"] = click
    http_request("https://api.pushover.net/1/messages.json", method="POST",
                 data=urllib.parse.urlencode(form).encode(),
                 headers={"Content-Type": "application/x-www-form-urlencoded"})


def _notify_telegram(c: dict, title: str, message: str, click: str | None) -> None:
    text = f"{title}\n\n{message}" + (f"\n\n{click}" if click else "")
    http_request(f"https://api.telegram.org/bot{c['bot_token']}/sendMessage", method="POST",
                 data=json.dumps({"chat_id": c["chat_id"], "text": text,
                                  "disable_web_page_preview": True}).encode(),
                 headers={"Content-Type": "application/json"})


def format_message(slots: list[Slot], clubs: dict[str, Club], max_lines: int = 15) -> tuple[str, str, str | None]:
    slots = sorted(slots, key=lambda s: (s.club_name, s.start, s.court_name))
    n = len(slots)
    title = f"🎾 {n} {'neuer freier Padel-Platz' if n == 1 else 'neue freie Padel-Plätze'}"
    lines: list[str] = []
    current = None
    for s in slots[:max_lines]:
        if s.club_name != current:
            current = s.club_name
            lines.append(f"📍 {current}")
        lines.append(f"  {s.label()}")
    if n > max_lines:
        lines.append(f"… und {n - max_lines} weitere")
    club_ids = {s.club_id for s in slots}
    click = clubs[next(iter(club_ids))].url if len(club_ids) == 1 and next(iter(club_ids)) in clubs else None
    return title, "\n".join(lines), click


# --------------------------------------------------------------------------- State

def load_state(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as err:
        log.warning("State-Datei unlesbar (%s) – starte neu.", err)
        return None


def save_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
    tmp.replace(path)


# --------------------------------------------------------------------------- Kernlogik

class Watcher:
    def __init__(self, config: Config, client: PlaytomicClient | None = None, notifier=notify):
        self.cfg = config
        self.client = client or PlaytomicClient(config.source, config.web_base, config.browser)
        self.notifier = notifier
        self._courts: dict[str, dict[str, CourtInfo]] = {}
        self._club_tz: dict[str, ZoneInfo] = {}
        self.ignore_rules = False   # check --all: alle freien Slots, Regeln ignorieren
        self._raw_logged = False

    def is_active(self, now: datetime) -> bool:
        if not self.cfg.active_hours:
            return True
        a, b = self.cfg.active_hours
        t = now.time().replace(tzinfo=None)
        return a <= t <= b if a <= b else (t >= a or t <= b)

    def _club_meta(self, club: Club) -> tuple[dict[str, CourtInfo], ZoneInfo]:
        if club.tenant_id not in self._courts:
            try:
                tenant = self.client.tenant(club.tenant_id)
                self._courts[club.tenant_id] = parse_courts(tenant)
                tz_name = (tenant.get("address") or {}).get("timezone")
                self._club_tz[club.tenant_id] = ZoneInfo(tz_name) if tz_name else self.cfg.timezone
            except Exception as err:  # noqa: BLE001
                log.warning("Club-Details für %s nicht ladbar (%s) – nutze Fallbacks.", club.name, err)
                return {}, self.cfg.timezone
        return self._courts[club.tenant_id], self._club_tz[club.tenant_id]

    def days_to_check(self, today: date) -> list[date]:
        days = [today + timedelta(days=i) for i in range(self.cfg.days_ahead)]
        if self.ignore_rules:
            return days
        return [d for d in days if any(r.could_match_day(d) for r in self.cfg.rules)]

    def collect(self, now: datetime) -> tuple[dict[str, Slot], set[str]]:
        """Liefert alle passenden freien Slots (key -> Slot) sowie die IDs fehlerhaft abgefragter Clubs."""
        matching: dict[str, Slot] = {}
        failed: set[str] = set()
        earliest = now + timedelta(minutes=self.cfg.min_lead_minutes)
        for club in self.cfg.clubs:
            courts, tz = self._club_meta(club)
            for day in self.days_to_check(now.astimezone(tz).date()):
                try:
                    raw = self.client.availability(club.tenant_id, day, self.cfg.sport_id)
                except Exception as err:  # noqa: BLE001
                    log.error("Abfrage %s am %s fehlgeschlagen: %s", club.name, day, err)
                    failed.add(club.tenant_id)
                    break  # restliche Tage dieses Clubs in diesem Durchlauf überspringen
                if not self._raw_logged:
                    log.debug("Beispiel-Rohantwort (%s, %s): %s", club.name, day, json.dumps(raw)[:600])
                    self._raw_logged = True
                slots = parse_availability(raw, club, courts, tz, self.cfg.api_times_are_utc)
                hits = 0
                for slot in slots:
                    if slot.start >= earliest and (self.ignore_rules or any(r.matches(slot) for r in self.cfg.rules)):
                        matching[slot.key] = slot
                        hits += 1
                log.debug("%s %s: %d Plätze in Antwort, %d freie Slots, %d passend.",
                          club.name, day, len(raw), len(slots), hits)
        return matching, failed

    def run_once(self, now: datetime | None = None, dry_run: bool = False) -> list[Slot]:
        now = now or datetime.now(self.cfg.timezone)
        if not dry_run and not self.is_active(now):
            log.debug("Außerhalb der aktiven Zeiten – übersprungen.")
            return []
        matching, failed = self.collect(now)
        if dry_run:
            return sorted(matching.values(), key=lambda s: (s.club_name, s.start))

        state = load_state(self.cfg.state_file)
        first_run = state is None
        previous: dict[str, str] = (state or {}).get("seen", {})
        new_slots = [s for k, s in matching.items() if k not in previous]

        # Bei fehlgeschlagenen Clubs bisherigen Stand behalten, damit kein Fehlalarm beim nächsten Erfolg entsteht.
        seen = {k: s.start.isoformat() for k, s in matching.items()}
        for k, iso in previous.items():
            if k.split("|", 1)[0] in failed and datetime.fromisoformat(iso) > now:
                seen[k] = iso
        health = self._update_health((state or {}).get("health", {}), failed, now)
        save_state(self.cfg.state_file, {"seen": seen, "updated": now.isoformat(), "health": health})

        log.info("%d passende freie Slots, davon %d neu%s.", len(matching), len(new_slots),
                 f", {len(failed)} Club(s) mit Fehler" if failed else "")
        if new_slots and (not first_run or self.cfg.notify_on_first_run):
            title, message, click = format_message(new_slots, {c.tenant_id: c for c in self.cfg.clubs})
            self.notifier(self.cfg.notify, title, message, click)
        return new_slots

    def _update_health(self, health: dict, failed: set[str], now: datetime) -> dict:
        """Warn-Push, wenn mehrere Durchläufe in Folge fehlschlagen; Entwarnung, sobald es wieder geht."""
        health = dict(health)
        if failed:
            health["consecutive_failures"] = health.get("consecutive_failures", 0) + 1
            health.setdefault("failing_since", now.isoformat())
            if (health["consecutive_failures"] >= self.cfg.alert_after_failures > 0
                    and not health.get("alerted")):
                names = ", ".join(c.name for c in self.cfg.clubs if c.tenant_id in failed)
                self.notifier(self.cfg.notify, "⚠️ Padel-Watcher gestört",
                              f"Seit {health['consecutive_failures']} Durchläufen schlagen Abfragen fehl "
                              f"({names}). Bitte Log prüfen – evtl. blockiert Playtomic die Abrufe.")
                health["alerted"] = True
        else:
            if health.get("alerted"):
                self.notifier(self.cfg.notify, "✅ Padel-Watcher läuft wieder",
                              "Die Abfragen funktionieren wieder.")
            health = {}
        return health

    def close(self) -> None:
        closer = getattr(self.client, "close", None)
        if closer:
            closer()

    def run_forever(self) -> None:
        log.info("Starte Watcher: %d Club(s), %d Regel(n), Intervall %ss.",
                 len(self.cfg.clubs), len(self.cfg.rules), self.cfg.interval_seconds)
        while True:
            started = time.monotonic()
            try:
                self.run_once()
            except Exception:  # noqa: BLE001 – Schleife soll nie sterben
                log.exception("Unerwarteter Fehler im Durchlauf.")
            try:
                heartbeat_path(self.cfg).write_text(datetime.now(self.cfg.timezone).isoformat())
            except OSError as err:
                log.warning("Heartbeat nicht schreibbar: %s", err)
            elapsed = time.monotonic() - started
            time.sleep(max(5.0, self.cfg.interval_seconds - elapsed + random.uniform(-5, 5)))


# --------------------------------------------------------------------------- CLI

def heartbeat_path(cfg: Config) -> Path:
    return cfg.state_file.with_name(cfg.state_file.name + ".heartbeat")


def check_health(cfg: Config, now: float | None = None) -> tuple[bool, str]:
    """Für Docker-HEALTHCHECK: Schleife lebt (Heartbeat frisch) und Abfragen nicht dauerhaft gestört."""
    now = now or time.time()
    hb = heartbeat_path(cfg)
    try:
        age = now - hb.stat().st_mtime
    except FileNotFoundError:
        return False, "kein Heartbeat"
    if age > 3 * cfg.interval_seconds + 120:
        return False, f"Heartbeat {int(age)} s alt"
    failures = ((load_state(cfg.state_file) or {}).get("health") or {}).get("consecutive_failures", 0)
    if cfg.alert_after_failures and failures >= cfg.alert_after_failures:
        return False, f"{failures} fehlgeschlagene Durchläufe in Folge"
    return True, "ok"


def _cmd_club_info(args: argparse.Namespace) -> int:
    t = PlaytomicClient().club_page(args.club)
    addr = t.get("address") or {}
    print(f'[[clubs]]\nname = "{t.get("tenant_name")}"\ntenant_id = "{t.get("tenant_id")}"\n'
          f'url = "{WEB_BASE}/clubs/{t.get("slug")}"')
    print(f'# {addr.get("street", "").strip()}, {addr.get("postal_code", "")} {addr.get("city", "")} '
          f'({addr.get("timezone", "?")})')
    for rid, court in parse_courts(t).items():
        print(f"#   {court.name:<22} {court.court_type or '-':<15} {rid}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Playtomic Padel-Platz-Watcher")
    parser.add_argument("-c", "--config", default=os.environ.get("PADEL_WATCHER_CONFIG", "config.toml"))
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("run", help="Endlosschleife (Standard)")
    sub.add_parser("once", help="Ein Durchlauf")
    ck = sub.add_parser("check", help="Passende freie Slots anzeigen (ohne Push, ohne State)")
    ck.add_argument("--all", action="store_true", help="Alle freien Slots zeigen, Regeln ignorieren")
    sub.add_parser("test-notify", help="Test-Push senden")
    sub.add_parser("health", help="Gesundheitsprüfung (Exit-Code 0 = ok), für Docker-HEALTHCHECK")
    ci = sub.add_parser("club-info", help="Club-ID und Plätze aus Playtomic-URL oder Slug ermitteln")
    ci.add_argument("club", help="z. B. https://playtomic.com/clubs/padelmotion oder padelmotion")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("asyncio").setLevel(logging.WARNING)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    if args.cmd == "club-info":
        return _cmd_club_info(args)

    config = Config.load(Path(args.config))
    if args.cmd == "health":
        ok, msg = check_health(config)
        print(msg)
        return 0 if ok else 1
    watcher = Watcher(config)
    if args.cmd == "test-notify":
        notify(config.notify, "🎾 Padel-Watcher Test", "Push-Benachrichtigung funktioniert.")
        return 0
    watcher.ignore_rules = bool(getattr(args, "all", False))
    try:
        return _run_command(args.cmd, watcher)
    finally:
        watcher.close()


def _run_command(cmd: str | None, watcher: "Watcher") -> int:
    if cmd == "check":
        slots = watcher.run_once(dry_run=True)
        current = None
        for s in slots:
            if s.club_name != current:
                current = s.club_name
                print(f"\n📍 {current}")
            print(f"  {s.label()}")
        print(f"\n{len(slots)} {'freie' if watcher.ignore_rules else 'passende freie'} Slots.")
    elif cmd == "once":
        watcher.run_once()
    else:
        try:
            watcher.run_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
