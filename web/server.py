#!/usr/bin/env python3
"""The Hub: a virtual hub for browsers and tablets.

The Windows companion connects here exactly as it connects to the ESP32 board
(set `host` in its [hub] section to this machine). This server remembers the
latest message of each kind and relays everything to web pages at
`/?token=...`. Taps on the page (media, shortcuts, Steam, alerts, speed test)
go back to the companion.

Settings come from the environment:
    DESKHUB_TOKEN     required, the companion token (also used by the web page)
    DESKHUB_PORT      default 80
    DESKHUB_BIND      default 0.0.0.0
    DESKHUB_PIN       optional short code for the web page (4+ characters), so nobody types the token
    DESKHUB_CONTROLS  1 (default) lets the page send commands; 0 makes it view-only
    DESKHUB_FEEDS     path of a JSON file with read-only data feeds (default /etc/deskhub-feeds.json):
                      {"nas": {"host": "10.0.0.9", "conf_dir": "/etc/deskhub-snmp"},
                       "doors": {"url": "http://...", "token": "..."},
                       "calls": {"url": "...", "token": "..."},
                       "jarvis": {"url": "...", "token": "..."},
                       "traffic": {"url": "...", "token": "...", "link": "https://stats.example.com/"},
                       "visitors": {"url": "...", "token": "..."},
                       "ha": {"url": "http://10.0.0.7:8123", "token": "<long-lived access token>",
                              "toggle": ["light.porch"], "watch": ["binary_sensor.shed_door"],
                              "thermostats": {"climate.hallway": "Hallway"},
                              "names": {"light.porch": "Front porch"}}}
    DESKHUB_CHECKS    hosts to watch, e.g. "Proxmox=10.0.0.5:8006,NAS=10.0.0.9:5001" (shown as Lab status)
    DESKHUB_LAT, DESKHUB_LON, DESKHUB_UNIT   weather place for the page (unit: f or c)
    DESKHUB_KEYS      file for the signed-in screens (default deskhub-keys.json next to the feeds file)
    DESKHUB_UPDATES   folder where an update service leaves status.json and takes request.json (default: updates next to
                      the feeds file). The page shows its Update button only when that status is there.

"notify": "mobile_app_<phone>" in the "ha" feed lets the lock screen send a sign-in code to that phone.
"""
import array
import asyncio
import base64
import datetime
import hashlib
import hmac
import json
import logging
import os
import pathlib
import re
import secrets
import struct
import sys
import time
import unicodedata
import zlib

import aiohttp
from aiohttp import WSMsgType, web

log = logging.getLogger("deskhub-web")
HERE = pathlib.Path(__file__).resolve().parent
FROM_PAGE = {"media", "speedtest", "steam_launch", "shortcut", "alert_action"}
MAX_ART = 48
CODE_LIFE, CODE_TRIES, CODE_WAIT, CODES_PER_HOUR = 600, 5, 60, 5   # sign-in codes sent to the phone
MAX_SCREENS = 20
NO_STORE = {"Cache-Control": "no-store"}
VERSION = "web-1.0"

_R5 = [i * 255 // 31 for i in range(32)]
_G6 = [i * 255 // 63 for i in range(64)]


def png_from_565(w: int, h: int, pixels: bytes) -> bytes:
    """A PNG from little-endian RGB565 pixels."""
    px = array.array("H")
    px.frombytes(pixels[: w * h * 2])
    if sys.byteorder == "big":
        px.byteswap()
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        for v in px[y * w:(y + 1) * w]:
            raw += bytes((_R5[v >> 11], _G6[(v >> 5) & 63], _R5[v & 31]))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))


def art_message(frame: bytes) -> tuple[str, str] | None:
    """(replay key, JSON text) for a cover-art frame from the companion."""
    try:
        if frame[:4] == b"ART1":
            art_id, w, h = struct.unpack("<IHH", frame[4:12])
            msg = {"type": "_art", "kind": "media", "id": art_id}
            body = frame[12:]
            key = "media"
        elif frame[:4] == b"STM1":
            appid, w, h, kind, _ = struct.unpack("<IHHHH", frame[4:16])
            msg = {"type": "_art", "kind": "steam", "appid": appid, "k": kind}
            body = frame[16:]
            key = f"steam:{appid}:{kind}"
        else:
            return None
        if not (0 < w <= 1024 and 0 < h <= 1024) or len(body) < w * h * 2:
            return None
        msg["png"] = base64.b64encode(png_from_565(w, h, body)).decode()
        return key, json.dumps(msg, separators=(",", ":"))
    except (struct.error, ValueError):
        return None


SETUP_PS1 = r'''# Set up the companion on this PC and connect it to The Hub. Safe to run again.
$ErrorActionPreference = "Stop"
$dir = Join-Path $env:USERPROFILE "deskhub"
$comp = Join-Path $dir "companion"

# 1. uv (runs the companion and installs what it needs)
$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) {
    Write-Host "Installing uv..."
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
    $uv = Join-Path $env:USERPROFILE ".local\bin\uv.exe"
}

# 2. The companion code (public, no git needed). Your config.toml is kept.
Write-Host "Downloading the companion..."
$zip = Join-Path $env:TEMP "deskhub.zip"
$tmp = Join-Path $env:TEMP "deskhub-extract"
Invoke-WebRequest "https://github.com/myronblair/deskhub/archive/refs/heads/main.zip" -OutFile $zip
if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
Expand-Archive $zip -DestinationPath $tmp
New-Item -ItemType Directory -Force $dir | Out-Null
Copy-Item (Join-Path $tmp "deskhub-main\*") $dir -Recurse -Force
Remove-Item $tmp -Recurse -Force; Remove-Item $zip -Force

# 3. Settings: where The Hub is. Written once; edit config.toml later to add more.
$cfg = Join-Path $comp "config.toml"
if (-not (Test-Path $cfg)) {
    $text = @"
[hub]
host = "__HOST__"
token = "__TOKEN__"
# encrypted (wss://) when the hub is reached over https, so the PC also connects from outside the home network
tls = __TLS__

[calendar]
days = 7

[claude]
live_limits = false
alerts = true
idle_alert_seconds = 30
"@
    [IO.File]::WriteAllText($cfg, $text, (New-Object Text.UTF8Encoding $false))
    Write-Host "Wrote $cfg"
} else {
    Write-Host "Kept your existing $cfg (check its [hub] host and token)"
}

# 4. Install and start (hidden, with an icon in the notification area)
Write-Host "Installing the companion's parts (the first time takes a minute or two)..."
Push-Location $comp
& $uv sync
Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -like "*-m deskhub*" } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-Process -FilePath $uv -ArgumentList "run", "python", "-m", "deskhub", "--tray" -WorkingDirectory $comp -WindowStyle Hidden
Pop-Location
Write-Host "Started. The Hub should say PC connected in a few seconds."
'''


# ---------------------------------------------------------------- read-only feeds
SNMP_ROOTS = ["1.3.6.1.4.1.6574", "1.3.6.1.4.1.2021.11", "1.3.6.1.4.1.2021.4", "1.3.6.1.2.1.25.2.3.1",
              "1.3.6.1.2.1.25.1.1"]
DISK_STATUS = {1: "ok", 2: "warn", 3: "warn", 4: "bad", 5: "bad"}
RAID_STATUS = {1: "ok", 2: "repairing", 3: "migrating", 4: "expanding", 5: "deleting", 6: "creating",
               7: "syncing", 8: "parity check", 9: "assembling", 10: "canceling", 11: "degraded",
               12: "crashed", 13: "scrubbing"}


def parse_snmp(text: str) -> dict[str, str]:
    """{numeric oid: value} from `snmpwalk -Oqnt` output."""
    out = {}
    for line in text.splitlines():
        m = re.match(r"^\.?(\d[\d.]*)\s+(.*)$", line.strip())
        if m:
            out[m.group(1)] = m.group(2).strip().strip('"')
    return out


def _int(v, default=None):
    try:
        return int(float(str(v).split()[0]))
    except (ValueError, TypeError, IndexError):
        return default


def nas_message(v: dict[str, str]) -> dict:
    """A Synology's SNMP values as the page's NAS card."""
    def col(prefix: str) -> dict[str, str]:
        n = len(prefix) + 1
        return {k[n:]: val for k, val in v.items() if k.startswith(prefix + ".")}

    syn = "1.3.6.1.4.1.6574"
    cpu = (_int(v.get("1.3.6.1.4.1.2021.11.9.0"), 0) or 0) + (_int(v.get("1.3.6.1.4.1.2021.11.10.0"), 0) or 0)
    total = _int(v.get("1.3.6.1.4.1.2021.4.5.0"), 0) or 0
    free = sum(_int(v.get(f"1.3.6.1.4.1.2021.4.{i}.0"), 0) or 0 for i in (6, 14, 15))
    names, units, sizes, used = (col(f"1.3.6.1.2.1.25.2.3.1.{i}") for i in (3, 4, 5, 6))
    vols = []
    for i, name in names.items():
        if name.startswith("/volume"):
            unit, size, use = _int(units.get(i), 0) or 0, _int(sizes.get(i), 0) or 0, _int(used.get(i), 0) or 0
            if size > 0:
                vols.append({"name": name.lstrip("/"), "pct": round(use / size * 100, 1),
                             "size_gb": round(size * unit / 1e9), "used_gb": round(use * unit / 1e9)})
    dn, dm, ds, dt = (col(f"{syn}.2.1.1.{i}") for i in (2, 3, 5, 6))
    disks = [{"name": dn[i][:24], "model": dm.get(i, "")[:30], "state": DISK_STATUS.get(_int(ds.get(i), 1), "ok"),
              "temp": _int(dt.get(i))} for i in sorted(dn, key=lambda x: _int(x, 0))]
    rn, rs = col(f"{syn}.3.1.1.2"), col(f"{syn}.3.1.1.3")
    raids = [{"name": rn[i][:24], "state": RAID_STATUS.get(_int(rs.get(i), 1), "unknown")}
             for i in sorted(rn, key=lambda x: _int(x, 0))]
    up = _int(v.get("1.3.6.1.2.1.25.1.1.0"))
    return {"type": "_nas", "ok": _int(v.get(f"{syn}.1.1.0"), 1) == 1, "temp": _int(v.get(f"{syn}.1.2.0")),
            "cpu": min(100, cpu), "mem": round((1 - free / total) * 100, 1) if total else None,
            "uptime": up // 100 if up is not None else None, "volumes": vols, "disks": disks, "raids": raids}


def site_version() -> str:
    """The installed version, written by the update service next to the program's folder. '' when there is none."""
    try:
        with open(HERE.parent.parent / "version.txt", encoding="ascii") as f:
            v = f.read(20).strip()
    except (OSError, ValueError):
        return ""
    return v if re.fullmatch(r"\d{1,4}\.\d{1,6}", v, re.ASCII) else ""


def _s(v, n):
    return str(v if v is not None else "")[:n]


def clean_feed(kind: str, data: dict) -> dict:
    """The page's message for a doors, calls or jarvis feed. Only the expected fields are kept."""
    rows = data.get({"doors": "events", "calls": "calls", "jarvis": "alerts"}[kind]) or []
    out = []
    for r in rows[:10] if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        t = _int(r.get("t"), 0)
        if kind == "doors":
            res = r.get("result") if r.get("result") in ("granted", "denied") else "other"
            out.append({"t": t, "door": _s(r.get("door"), 40), "who": _s(r.get("who"), 60), "result": res})
        elif kind == "calls":
            d = r.get("dir") if r.get("dir") in ("in", "out", "missed") else "in"
            out.append({"t": t, "dir": d, "from": _s(r.get("from"), 40), "to": _s(r.get("to"), 40),
                        "name": _s(r.get("name"), 60), "secs": _int(r.get("secs"), 0)})
        else:
            lv = r.get("level") if r.get("level") in ("info", "warn", "crit") else "info"
            out.append({"t": t, "level": lv, "title": _s(r.get("title"), 90), "detail": _s(r.get("detail"), 160),
                        "resolved": bool(r.get("resolved"))})
    return {"type": "_" + kind, "items": out}


def _plain(v, n: int) -> str:
    """One line of text a stranger may have written (page titles, places): no control or direction characters, cut to n."""
    t = "".join(" " if c.isspace() else c for c in _s(v, 1000) if c.isspace() or unicodedata.category(c)[0] != "C")
    t = " ".join(t.split())
    return t if len(t) <= n else t[:n - 3].rstrip() + "..."


def _age(v, now: float) -> int | None:
    """Seconds since a time given as an epoch number or an ISO date."""
    if isinstance(v, str):
        try:
            d = datetime.datetime.fromisoformat(v)
            v = (d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)).timestamp()
        except (ValueError, OverflowError):
            return None
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 < v < 1e11:
        return None
    return max(0, int(now - v))


def _rows(v, n: int) -> list:
    return [r for r in v if isinstance(r, dict)][:n] if isinstance(v, list) else []


def _count(v) -> int:
    return max(0, int(v)) if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e12 else 0


def web_link(v) -> str:
    v = _s(v, 300)
    return v if re.fullmatch(r"https?://[^\s\"'<>]+", v) else ""


def traffic_message(d: dict, link: str = "") -> dict:
    """The page's Website traffic card: today's figures as the statistics server words them, and the sites that are down."""
    return {"type": "_traffic", "link": web_link(link) or web_link(d.get("link")),
            "numbers": [{"label": _plain(x.get("label"), 24), "value": _plain(x.get("value"), 14)} for x in _rows(d.get("numbers"), 3)],
            "down": [_plain(x.get("name"), 40) for x in _rows(d.get("sites"), 200) if x.get("up") is False][:20]}


def visitors_message(d: dict, now: float | None = None) -> dict:
    """The page's Live visitors card: online now for each site and who is looking at what. Only these fields are kept."""
    now = time.time() if now is None else now
    if not isinstance(d.get("sites"), list) or not isinstance(d.get("visitors"), list):
        raise ValueError("not a visitors list")
    raw = _rows(d.get("sites"), 100)
    names = {str(s.get("id")): _plain(s.get("name"), 40) or "Site" for s in raw}
    people = []
    for v in _rows(d.get("visitors"), 60):
        place = ", ".join(p for p in (_plain(v.get(k), 40) for k in ("city", "region", "country")) if p)
        people.append({"site": names.get(str(v.get("site")), "Site"), "page": _plain(v.get("title"), 80) or _plain(v.get("page"), 80) or "/",
                       "place": place or "Unknown", "device": v.get("device") if v.get("device") in ("phone", "tablet", "computer") else "",
                       "secs": _age(v.get("since"), now)})
    return {"type": "_visitors", "online": _count(d.get("online")), "today": sum(_count(s.get("today")) for s in raw),
            "views": sum(_count(s.get("views_today")) for s in raw),
            "sites": [{"name": names[str(s.get("id"))], "online": _count(s.get("online"))} for s in raw],
            "people": people, "more": _count(d.get("more"))}


HA_TOGGLE_DOMAINS = {"light", "switch", "fan", "input_boolean", "valve"}   # never locks, covers, alarms or buttons
VALVE_CALL = {"open": "valve/open_valve", "close": "valve/close_valve"}   # said outright: a toggle on an old state could turn water on


THERMO_NUDGES = (3, 9, 20, 25)   # waits, in seconds, before asking for a fresh reading after a change: some makers' clouds answer
                                 # with the old values, and Home Assistant would not look again for minutes
THERMO_MODES = ("heat", "cool", "heat_cool", "off")   # the modes the page offers, when the thermostat has them


def _num(v):
    """A real, finite number, or None (true and false are not temperatures)."""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1000 else None


def thermostat(eid: str, name: str, x: dict) -> dict:
    """What the page needs from one Home Assistant climate entity."""
    a = x.get("attributes") or {}
    return {"id": eid, "name": _s(name or a.get("friendly_name") or eid, 40), "state": _s(x.get("state"), 20),
            "action": _s(a.get("hvac_action"), 20), "cur": _num(a.get("current_temperature")), "hum": _num(a.get("current_humidity")),
            "temp": _num(a.get("temperature")), "lo": _num(a.get("target_temp_low")), "hi": _num(a.get("target_temp_high")),
            "min": _num(a.get("min_temp")), "max": _num(a.get("max_temp")), "step": _num(a.get("target_temp_step")) or 1,
            "modes": [m for m in THERMO_MODES if m in (a.get("hvac_modes") or [])],
            "fan": _s(a.get("fan_mode"), 20), "fans": [_s(f, 20) for f in (a.get("fan_modes") or [])[:6]]}


def climate_call(t: dict, cmd: dict) -> tuple | None:
    """The one Home Assistant service call a page command means for thermostat t, or None if it is not allowed.
    Temperatures stay inside the thermostat's own limits; modes and fan settings must be ones it reports."""
    if t["state"] in ("unavailable", "unknown", ""):
        return None
    who = {"entity_id": t["id"]}
    if "mode" in cmd:
        return ("climate/set_hvac_mode", {**who, "hvac_mode": cmd["mode"]}) if cmd["mode"] in t["modes"] else None
    if "fan" in cmd:
        return ("climate/set_fan_mode", {**who, "fan_mode": cmd["fan"]}) if cmd["fan"] in t["fans"] else None

    def ok(v):
        return _num(v) is not None and None not in (t["min"], t["max"]) and t["min"] <= v <= t["max"]
    if "temp" in cmd:   # one target: only while the thermostat has one
        return ("climate/set_temperature", {**who, "temperature": cmd["temp"]}) if t["temp"] is not None and ok(cmd["temp"]) else None
    lo, hi = cmd.get("lo"), cmd.get("hi")
    if None not in (t["lo"], t["hi"]) and ok(lo) and ok(hi) and lo < hi:
        return "climate/set_temperature", {**who, "target_temp_low": lo, "target_temp_high": hi}
    return None


def ha_message(states: list, toggle: list, watch: list, thermostats: dict | None = None, names: dict | None = None) -> dict:
    """The page's Home card from Home Assistant's /api/states, limited to the configured entities."""
    by_id = {x.get("entity_id"): x for x in states if isinstance(x, dict)}
    items = []
    for kind, ids in (("toggle", toggle), ("sensor", watch)):
        for eid in ids:
            x = by_id.get(eid)
            if not x:
                continue
            attrs = x.get("attributes") or {}
            items.append({"id": eid, "kind": kind, "name": _s((names or {}).get(eid) or attrs.get("friendly_name") or eid, 60),
                          "state": _s(x.get("state"), 20), "dc": _s(attrs.get("device_class"), 20),
                          "unit": _s(attrs.get("unit_of_measurement"), 8)})
    # Doorbells: every Home Assistant event entity named *_ding (Front Door Ding, Back Door Ding ...). Its state is the time of
    # the last press, so the page pops up when it changes.
    rings = [{"id": e, "name": _s(re.sub(r" Ding$", "", (x.get("attributes") or {}).get("friendly_name") or e), 40), "state": _s(x.get("state"), 40)}
             for e, x in by_id.items() if isinstance(e, str) and e.startswith("event.") and e.endswith("_ding")]
    climate = [thermostat(e, n, by_id[e]) for e, n in (thermostats or {}).items() if e.startswith("climate.") and e in by_id]
    return {"type": "_ha", "items": items, "rings": rings, "climate": climate}


class Board:
    def __init__(self, token: str, controls: bool, pin: str = "", place: dict | None = None,
                 checks: list | None = None):
        self.checks = checks or []          # [(name, host, port)]
        self.extra: dict[str, str] = {}      # latest feed messages (lab checks, NAS, doors...)
        self.feeds: dict = {}
        self.climate: dict[str, dict] = {}   # the configured thermostats as last read
        self.nudges: dict[str, asyncio.Task] = {}   # per thermostat: the fresh readings still to ask for after a change
        self.token = token
        self.pin = pin
        self.controls = controls
        self.place = place or {}
        self.latest: dict[str, str] = {}
        self.art: dict[str, str] = {}
        self.viewers: set[web.WebSocketResponse] = set()
        self.companion: web.WebSocketResponse | None = None
        self.keys_file = pathlib.Path("deskhub-keys.json")
        self.updates = pathlib.Path("updates")
        self.keys: dict[str, int] = {}      # sha256 of a screen's key -> when it signed in
        self.code = ("", 0.0, 0)            # code sent to the phone, when, wrong tries
        self.sent: list[float] = []

    def ok(self, given: str) -> bool:
        return hmac.compare_digest(given.encode(), self.token.encode())

    def ok_view(self, given: str) -> bool:
        return (self.ok(given) or bool(self.pin and hmac.compare_digest(given.encode(), self.pin.encode()))
                or hashlib.sha256(given.encode()).hexdigest() in self.keys)

    def status(self) -> str:
        return json.dumps({"type": "_status", "companion": self.companion is not None,
                           "controls": self.controls, **self.place})

    async def broadcast(self, text: str):
        for v in list(self.viewers):
            try:
                await v.send_str(text)
            except (ConnectionError, RuntimeError):
                self.viewers.discard(v)

    async def companion_ws(self, request: web.Request):
        ws = web.WebSocketResponse(heartbeat=10, max_msg_size=2**21)
        await ws.prepare(request)
        try:
            first = await asyncio.wait_for(ws.receive(), 10)
            hello = json.loads(first.data) if first.type == WSMsgType.TEXT else {}
        except (asyncio.TimeoutError, ValueError):
            hello = {}
        if hello.get("type") != "hello" or not self.ok(str(hello.get("token", ""))):
            await ws.close(code=4001, message=b"bad token")
            return ws
        if self.companion is not None:
            await self.companion.close()
        self.companion = ws
        # A new session resends everything, so drop what the last one left.
        self.latest.clear()
        self.art.clear()
        await ws.send_str(json.dumps({"type": "hello_ok", "version": VERSION}))
        log.info("companion connected from %s", request.remote)
        await self.broadcast(self.status())
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        kind = json.loads(msg.data).get("type")
                    except ValueError:
                        continue
                    if isinstance(kind, str):
                        self.latest[kind] = msg.data
                        await self.broadcast(msg.data)
                elif msg.type == WSMsgType.BINARY:
                    made = art_message(msg.data)
                    if made:
                        key, text = made
                        if key not in self.art and len(self.art) >= MAX_ART:
                            self.art.pop(next(iter(self.art)))
                        self.art[key] = text
                        await self.broadcast(text)
        finally:
            if self.companion is ws:
                self.companion = None
                log.info("companion disconnected")
                await self.broadcast(self.status())
        return ws

    async def viewer_ws(self, request: web.Request):
        if not self.ok_view(request.query.get("token", "")):
            raise web.HTTPUnauthorized(text="bad token")
        ws = web.WebSocketResponse(heartbeat=15, max_msg_size=2**16)
        await ws.prepare(request)
        self.viewers.add(ws)
        try:
            await ws.send_str(self.status())
            for text in list(self.extra.values()) + list(self.latest.values()) + list(self.art.values()):
                await ws.send_str(text)
            async for msg in ws:
                if msg.type != WSMsgType.TEXT or not self.controls:
                    continue
                try:
                    cmd = json.loads(msg.data)
                except ValueError:
                    continue
                if not isinstance(cmd, dict):
                    continue
                if cmd.get("type") == "ha_toggle":
                    await self.ha_toggle(str(cmd.get("id", "")), str(cmd.get("to", "")))
                elif cmd.get("type") == "ha_climate":
                    await self.ha_climate(cmd)
                elif cmd.get("type") in FROM_PAGE and self.companion is not None:
                    await self.companion.send_str(json.dumps(cmd, separators=(",", ":")))
        finally:
            self.viewers.discard(ws)
        return ws

    async def probe(self, name: str, host: str, port: int) -> dict:
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        try:
            _, w = await asyncio.wait_for(asyncio.open_connection(host, port), 2.5)
            w.close()
            return {"name": name, "up": True, "ms": round((loop.time() - t0) * 1000)}
        except (OSError, asyncio.TimeoutError):
            return {"name": name, "up": False}

    async def check_loop(self):
        while True:
            results = await asyncio.gather(*(self.probe(*c) for c in self.checks))
            await self.publish({"type": "_checks", "items": results})
            await asyncio.sleep(30)

    async def publish(self, msg: dict):
        text = json.dumps(msg, separators=(",", ":"))
        self.extra[msg["type"]] = text
        await self.broadcast(text)

    async def snmp_walk(self, conf_dir: str, host: str, root: str) -> str:
        env = {**os.environ, "SNMPCONFPATH": conf_dir, "MIBS": ""}
        # GETBULK (50 values a request): the Synology tree is ~1,200 values, which a plain walk fetches one round trip at
        # a time (88 s over the 60 ms VPN to core, past the timeout); bulk takes ~5 s there and the same on the LAN
        proc = await asyncio.create_subprocess_exec("snmpbulkwalk", "-Cr50", "-Oqnt", "-t", "3", "-r", "1", host, root,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 30)
        except asyncio.TimeoutError:
            proc.kill()
            raise RuntimeError(f"SNMP walk of {root} timed out")
        return out.decode("utf-8", "replace")

    async def nas_loop(self, cfg: dict):
        host, conf = str(cfg["host"]), str(cfg.get("conf_dir", "/etc/deskhub-snmp"))
        while True:
            try:
                vals: dict[str, str] = {}
                for root in SNMP_ROOTS:
                    vals.update(parse_snmp(await self.snmp_walk(conf, host, root)))
                if not vals:
                    raise RuntimeError("no SNMP answer")
                await self.publish(nas_message(vals))
            except (OSError, RuntimeError, asyncio.TimeoutError) as e:
                log.warning("NAS feed: %s", e or type(e).__name__)
                await self.publish({"type": "_nas", "offline": True})
            await asyncio.sleep(30)

    async def http_feed_loop(self, kind: str, cfg: dict):
        headers = {"Authorization": "Bearer " + str(cfg.get("token", ""))}
        if cfg.get("host"):   # a server reached by its address that answers only to its name
            headers["Host"] = str(cfg["host"])
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as sess:
            while True:
                ok = True
                try:
                    async with sess.get(str(cfg["url"]), headers=headers) as r:
                        r.raise_for_status()
                        data = await r.json(content_type=None)
                    if not isinstance(data, dict):
                        raise ValueError("not a JSON object")
                    await self.publish(traffic_message(data, cfg.get("link", "")) if kind == "traffic" else
                                       visitors_message(data) if kind == "visitors" else clean_feed(kind, data))
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError) as e:
                    log.warning("%s feed: %s", kind, e)
                    ok = False
                    await self.publish({"type": "_" + kind, "offline": True, **({"link": web_link(cfg.get("link"))} if kind == "traffic" else {})})
                await asyncio.sleep({"visitors": 5, "traffic": 60}.get(kind, 10) if ok else 10)

    async def ha_fetch(self, sess, cfg: dict) -> dict:
        async with sess.get(cfg["url"].rstrip("/") + "/api/states", headers=self.ha_headers) as r:
            r.raise_for_status()
            msg = ha_message(await r.json(content_type=None), cfg.get("toggle", []), cfg.get("watch", []),
                             cfg.get("thermostats"), cfg.get("names"))
        self.climate = {t["id"]: t for t in msg["climate"]}
        return msg

    async def ha_service(self, service: str, data: dict, timeout: int = 10):
        async with self.ha_sess.post(self.feeds["ha"]["url"].rstrip("/") + "/api/services/" + service, headers=self.ha_headers, json=data,
                                     timeout=aiohttp.ClientTimeout(total=timeout)) as r:
            r.raise_for_status()

    async def ha_toggle(self, entity: str, to: str = ""):
        """Toggle one Home Assistant entity, but only if it is on the configured list and a safe kind. A water valve needs to=open or close."""
        cfg = self.feeds.get("ha") or {}
        domain = entity.split(".", 1)[0]
        service = VALVE_CALL.get(to) if domain == "valve" else domain + "/toggle"
        if entity not in cfg.get("toggle", []) or domain not in HA_TOGGLE_DOMAINS or not service:
            log.warning("ha_toggle refused: %r", entity[:60])
            return
        await self.ha_change(service, {"entity_id": entity})

    async def ha_climate(self, cmd: dict):
        """Change one configured thermostat's mode, fan or target temperature."""
        t = self.climate.get(str(cmd.get("id", "")))
        call = climate_call(t, cmd) if t else None
        if not call:
            log.warning("ha_climate refused: %r", str(cmd)[:120])
            return
        log.info("thermostat: %s %s", call[0], {k: v for k, v in call[1].items() if k != "entity_id"})
        if old := self.nudges.pop(t["id"], None):
            old.cancel()
        if await self.ha_change(*call, timeout=30):
            self.nudges[t["id"]] = asyncio.create_task(self.ha_nudge(t["id"]))
        else:
            await self.broadcast(json.dumps({"type": "_ha_failed", "id": t["id"]}))

    async def ha_nudge(self, entity: str):
        """Have Home Assistant read a thermostat again a few times after a change; the normal poll then shows it."""
        for wait in THERMO_NUDGES:
            await asyncio.sleep(wait)
            try:
                await self.ha_service("homeassistant/update_entity", {"entity_id": entity}, 30)
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                log.warning("ha fresh reading failed: %s", e or type(e).__name__)

    async def ha_change(self, service: str, data: dict, timeout: int = 10) -> bool:
        """Call a service, then show the new state without waiting for the next poll. False if Home Assistant did not take it."""
        try:
            await self.ha_service(service, data, timeout)
        except (aiohttp.ClientError, asyncio.TimeoutError) as e:
            log.warning("ha %s failed: %s", service, e or type(e).__name__)
            return False
        try:
            await asyncio.sleep(0.6)
            await self.publish(await self.ha_fetch(self.ha_sess, self.feeds["ha"]))
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            log.warning("ha feed: %s", e or type(e).__name__)
        return True

    async def ha_loop(self, cfg: dict):
        self.ha_headers = {"Authorization": "Bearer " + str(cfg.get("token", ""))}
        self.ha_sess = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        try:
            while True:
                try:
                    await self.publish(await self.ha_fetch(self.ha_sess, cfg))
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError) as e:
                    log.warning("ha feed: %s", e)
                    await self.publish({"type": "_ha", "offline": True})
                await asyncio.sleep(5)
        finally:
            await self.ha_sess.close()

    async def start_checks(self, app):
        tasks = []
        if self.checks:
            tasks.append(asyncio.create_task(self.check_loop()))
        if self.feeds.get("nas"):
            tasks.append(asyncio.create_task(self.nas_loop(self.feeds["nas"])))
        if self.feeds.get("ha"):
            tasks.append(asyncio.create_task(self.ha_loop(self.feeds["ha"])))
        for kind in ("doors", "calls", "jarvis", "traffic", "visitors"):
            if self.feeds.get(kind):
                tasks.append(asyncio.create_task(self.http_feed_loop(kind, self.feeds[kind])))
        app["feed_tasks"] = tasks

    async def stop_checks(self, app):
        for t in app.get("feed_tasks", []):
            t.cancel()

    async def setup_script(self, request: web.Request):
        """A PowerShell script that sets up the companion on a PC, with this hub's address and token."""
        if not self.ok_view(request.query.get("code", "")):
            raise web.HTTPUnauthorized(text="bad code")
        # tls only when this hub was reached over https (directly, or through a proxy that says so): a plain-HTTP hub on
        # the LAN has no TLS, and a companion set to wss:// would never connect to it
        https = request.secure or request.headers.get("X-Forwarded-Proto", "").lower() == "https"
        text = (SETUP_PS1.replace("__HOST__", request.host.split(":")[0] if request.host else "")
                .replace("__TOKEN__", self.token).replace("__TLS__", "true" if https else "false"))
        return web.Response(text=text, content_type="text/plain", headers=NO_STORE)

    async def page(self, request: web.Request):
        v = site_version()
        text = (HERE / "index.html").read_text(encoding="utf-8").replace("<!--version-->", f'<div id="ver">Version {v}</div>' if v else "", 1)
        return web.Response(text=text, content_type="text/html", headers={"Cache-Control": "no-cache"})

    async def ring_snap(self, request: web.Request):
        """A doorbell's current picture from Home Assistant, for the doorbell notice. ?id=event.front_door_ding gives
        camera.front_door_live_view. Same access rule as the summary: the local proxy (nginx, signed in) or the view code."""
        if request.remote not in ("127.0.0.1", "::1") and not self.ok_view(
                request.query.get("code", "") or request.headers.get("X-Hub-Code", "")):
            return web.Response(status=403, text="forbidden")
        m = re.fullmatch(r"event\.([a-z0-9_]+)_ding", request.query.get("id", ""))
        cfg = self.feeds.get("ha") or {}
        if not m or not cfg.get("url"):
            return web.Response(status=404, text="not found")
        cam = f"camera.{m.group(1)}_live_view"
        try:
            async with self.ha_sess.get(cfg["url"].rstrip("/") + "/api/camera_proxy/" + cam, headers=self.ha_headers) as r:
                if r.status != 200:
                    return web.Response(status=404, text="no picture")
                body = await r.read()
                ctype = r.headers.get("Content-Type", "image/jpeg")
        except (aiohttp.ClientError, asyncio.TimeoutError, AttributeError):
            return web.Response(status=502, text="Home Assistant not answering")
        if not ctype.startswith("image/") or len(body) > 5_000_000:
            return web.Response(status=502, text="bad picture")
        return web.Response(body=body, content_type=ctype, headers=NO_STORE)

    async def ring_live(self, request: web.Request):
        """Live view of a doorbell for the doorbell notice: the page posts its WebRTC offer, Home Assistant (camera/webrtc/offer
        over its websocket) gets the doorbell to answer, and the answer goes back. The HA websocket stays open for the length
        of the notice, because Home Assistant ends the session when it closes. Same access rule as the picture."""
        if request.remote not in ("127.0.0.1", "::1") and not self.ok_view(
                request.query.get("code", "") or request.headers.get("X-Hub-Code", "")):
            return web.Response(status=403, text="forbidden")
        try:
            body = await request.json()
        except ValueError:
            return web.Response(status=400, text="bad request")
        m = re.fullmatch(r"event\.([a-z0-9_]+)_ding", str(body.get("id", "")))
        offer = body.get("offer")
        cfg = self.feeds.get("ha") or {}
        if not m or not isinstance(offer, str) or not 20 < len(offer) < 40000 or not cfg.get("url"):
            return web.Response(status=400, text="bad request")
        cam = f"camera.{m.group(1)}_live_view"
        url = cfg["url"].rstrip("/").replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/api/websocket"
        sess = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=None))
        ws = None
        try:
            ws = await sess.ws_connect(url, heartbeat=20)
            await ws.receive_json(timeout=10)                                   # auth_required
            await ws.send_json({"type": "auth", "access_token": str(cfg.get("token", ""))})
            if (await ws.receive_json(timeout=10)).get("type") != "auth_ok":
                raise ValueError("auth")
            await ws.send_json({"id": 1, "type": "camera/webrtc/offer", "entity_id": cam, "offer": offer})
            answer = None
            end = asyncio.get_event_loop().time() + 25
            while answer is None:
                left = end - asyncio.get_event_loop().time()
                if left <= 0:
                    raise asyncio.TimeoutError()
                msg = await ws.receive_json(timeout=left)
                if msg.get("id") != 1:
                    continue
                if msg.get("type") == "result" and not msg.get("success"):
                    raise ValueError("refused")
                ev = msg.get("event") or {}
                if ev.get("type") == "answer":
                    answer = ev.get("answer")
                elif ev.get("type") == "error":
                    raise ValueError("doorbell error")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, OSError) as e:
            log.warning("ring live: %s", e)
            if ws is not None:
                await ws.close()
            await sess.close()
            return web.Response(status=502, text="no live view")

        async def keep():
            try:
                end = asyncio.get_event_loop().time() + 60
                while (left := end - asyncio.get_event_loop().time()) > 0:
                    await ws.receive(timeout=left)          # drains Home Assistant's candidate events
            except (asyncio.TimeoutError, aiohttp.ClientError, ValueError):
                pass
            finally:
                await ws.close()
                await sess.close()
        log.info("ring live: %s answered", cam)
        asyncio.create_task(keep())
        return web.json_response({"answer": answer}, headers=NO_STORE)

    async def tomtom_summary(self, request: web.Request):
        """The Hub's card on the TomTom start page (phone.tomtomenterprises.com): what needs a look plus three numbers,
        from the feeds the board already has. Same shape as every site card; read-only. Reachable only behind the TomTom
        sign-in (nginx on core), and the browser may read it only from the start page (CORS)."""
        # its own check too, for hubs that listen on the network: through the local proxy (nginx, signed in) or with the
        # view code / token; never to anyone who can just reach the port
        if request.remote not in ("127.0.0.1", "::1") and not self.ok_view(
                request.query.get("code", "") or request.headers.get("X-Hub-Code", "")):
            raise web.HTTPUnauthorized(text="sign in")
        def feed(kind):
            try:
                return json.loads(self.extra.get(kind) or "{}")
            except ValueError:
                return {}
        link = "https://thehub.tomtomenterprises.com/"
        att = []
        nas = feed("_nas")
        if nas.get("offline"):
            att.append({"label": "NAS not answering", "count": 1, "note": "", "link": link})
        elif nas:
            bad = [r["name"] for r in nas.get("raids", []) if r.get("state") not in ("normal", "ok")]
            bad += [d["name"] for d in nas.get("disks", []) if d.get("state") not in ("ok", "normal")]
            full = [f'{v["name"]} {v["pct"]:.0f}%' for v in nas.get("volumes", []) if v.get("pct", 0) >= 90]
            if not nas.get("ok", True) or bad:
                att.append({"label": "NAS needs a look", "count": max(1, len(bad)), "note": ", ".join(bad[:3]), "link": link})
            if full:
                att.append({"label": "NAS volume nearly full", "count": len(full), "note": ", ".join(full), "link": link})
        ha = feed("_ha").get("items", [])
        for dc, label in (("moisture", "water leak"), ("door", "door open"), ("window", "window open"), ("garage_door", "door open")):
            hit = [re.sub(r" (Door|Window|Moisture)$", "", i["name"]) for i in ha if i.get("kind") == "sensor" and i.get("dc") == dc and i.get("state") == "on"]
            if hit:
                att.append({"label": label, "count": len(hit), "note": ", ".join(hit[:3]), "link": link})
        checks = feed("_checks").get("items", [])
        down = [c["name"] for c in checks if not c.get("up")]
        if down:
            att.append({"label": "lab host(s) down", "count": len(down), "note": ", ".join(down[:3]), "link": link})
        lights = [i for i in ha if i.get("kind") == "toggle"]
        body = {"ok": True, "name": "The Hub", "link": link, "attention": att, "numbers": [
            {"label": "lights on", "value": f'{sum(i.get("state") == "on" for i in lights)}/{len(lights)}'},
            {"label": "lab up", "value": f'{len(checks) - len(down)}/{len(checks)}' if checks else "-"},
            {"label": "PC", "value": "online" if self.companion is not None else "offline"},
        ]}
        return web.json_response(body, headers={
            "Cache-Control": "no-store", "Vary": "Origin",
            "Access-Control-Allow-Origin": "https://phone.tomtomenterprises.com",
            "Access-Control-Allow-Credentials": "true"})

    # ---- sign-in with a code sent to the phone ----
    def notify(self) -> str:
        ha = self.feeds.get("ha") or {}
        name = str(ha.get("notify", ""))
        return name if ha.get("url") and re.fullmatch(r"mobile_app_[a-z0-9_]+", name) else ""

    @staticmethod
    def own_page(request: web.Request):
        """Only this page's own script can send this header; a form or picture on another site can't."""
        if request.headers.get("X-Hub") != "1":
            raise web.HTTPForbidden(text="forbidden")

    async def phone_code(self, request: web.Request):
        return web.json_response({"on": bool(self.notify())}, headers=NO_STORE)

    async def phone_send(self, request: web.Request):
        self.own_page(request)
        name, now = self.notify(), time.time()
        if not name:
            return web.json_response({"error": "No phone is set up for codes."}, status=404)
        self.sent = [t for t in self.sent if t > now - 3600]
        if self.sent and now - self.sent[-1] < CODE_WAIT:
            return web.json_response({"error": "A code was just sent. Wait a minute before asking for another."}, status=429)
        if len(self.sent) >= CODES_PER_HOUR:
            return web.json_response({"error": "Too many codes were sent. Try again in an hour."}, status=429)
        self.sent.append(now)
        code = f"{secrets.randbelow(10 ** 6):06d}"
        try:
            await self.ha_service("notify/" + name, {"title": "The Hub", "message": f"Sign-in code: {code}. It works once, for 10 minutes.",
                                                     "data": {"tag": "hub-code"}})
        except (aiohttp.ClientError, asyncio.TimeoutError, AttributeError) as e:
            log.warning("sign-in code not sent: %s", type(e).__name__)
            return web.json_response({"error": "The code could not be sent. Home Assistant is not answering."}, status=502)
        self.code = (code, now, 0)
        log.info("sign-in code sent to the phone")
        return web.json_response({"ok": True})

    async def phone_login(self, request: web.Request):
        """The code from the phone for this screen's own key, which stays good until it is removed from the keys file."""
        self.own_page(request)
        try:
            given = str((await request.json()).get("code", ""))
        except (ValueError, AttributeError):
            return web.json_response({"error": "bad request"}, status=400)
        if self.ok_view(given):         # the page code can have six digits too
            return web.json_response({"key": given}, headers=NO_STORE)
        code, at, tries = self.code
        if not code or time.time() - at > CODE_LIFE or tries >= CODE_TRIES:
            return web.json_response({"error": "That code has expired. Send a new one."}, status=403)
        if not hmac.compare_digest(given.encode(), code.encode()):
            self.code = (code, at, tries + 1)
            return web.json_response({"error": "That code didn't work. Try again."}, status=403)
        self.code = ("", 0.0, 0)
        key = secrets.token_urlsafe(32)
        self.keys[hashlib.sha256(key.encode()).hexdigest()] = int(time.time())
        self.keys = dict(sorted(self.keys.items(), key=lambda k: k[1])[-MAX_SCREENS:])
        try:
            self.write_private(self.keys_file, json.dumps(self.keys))
        except OSError as e:
            log.warning("signed-in screens not saved: %s", e)     # good until the next restart
        return web.json_response({"key": key}, headers=NO_STORE)

    @staticmethod
    def write_private(path: pathlib.Path, text: str):
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
        try:
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    # ---- updates: an update service on the server does the work ----
    async def update_status(self, request: web.Request):
        if not self.ok_view(request.headers.get("X-Hub-Code", "")):
            raise web.HTTPForbidden(text="forbidden")
        try:
            s = json.loads((self.updates / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            s = None
        if not self.controls or not isinstance(s, dict):
            return web.json_response({"on": False}, headers=NO_STORE)
        return web.json_response({
            "on": True, "busy": s.get("state") == "running" or (self.updates / "request.json").exists(),
            "state": _s(s.get("state"), 10), "message": _s(s.get("message"), 500), "finished": _int(s.get("finished"), 0),
            "installed": _s((s.get("installed") or {}).get("commit"), 10), "waiting_n": _int(s.get("waiting_n"), 0),
            "waiting": [_s(w.get("title"), 200) for w in (s.get("waiting") or [])[:10] if isinstance(w, dict)],
        }, headers=NO_STORE)

    async def update_ask(self, request: web.Request):
        if not self.controls or not self.ok_view(request.headers.get("X-Hub-Code", "")):
            raise web.HTTPForbidden(text="forbidden")
        try:
            action = (await request.json()).get("action")
        except (ValueError, AttributeError):
            action = None
        if action not in ("check", "update"):
            return web.json_response({"error": "bad request"}, status=400)
        if (self.updates / "request.json").exists():
            return web.json_response({"error": "Something was already asked for. Wait until it is finished."}, status=409)
        try:
            self.write_private(self.updates / "request.json", json.dumps({"action": action, "by": "The Hub screen", "at": int(time.time())}))
        except OSError:
            return web.json_response({"error": "The update service is not set up here."}, status=503)
        return web.json_response({"ok": True})

    async def health(self, request: web.Request):
        return web.json_response({"ok": True, "companion": self.companion is not None,
                                  "viewers": len(self.viewers)})


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = os.environ.get("DESKHUB_TOKEN", "")
    if len(token) < 8:
        sys.exit("Set DESKHUB_TOKEN (at least 8 characters).")
    pin = os.environ.get("DESKHUB_PIN", "")
    if pin and len(pin) < 4:
        sys.exit("DESKHUB_PIN must be at least 4 characters.")
    place = {}
    if os.environ.get("DESKHUB_LAT") and os.environ.get("DESKHUB_LON"):
        try:
            place = {"lat": float(os.environ["DESKHUB_LAT"]), "lon": float(os.environ["DESKHUB_LON"]),
                     "unit": "c" if os.environ.get("DESKHUB_UNIT", "f").lower() == "c" else "f"}
        except ValueError:
            sys.exit("DESKHUB_LAT and DESKHUB_LON must be numbers.")
    checks = []
    for item in filter(None, (c.strip() for c in os.environ.get("DESKHUB_CHECKS", "").split(","))):
        try:
            name, addr = item.split("=", 1)
            host, port = addr.rsplit(":", 1)
            checks.append((name.strip(), host.strip(), int(port)))
        except ValueError:
            sys.exit(f"DESKHUB_CHECKS: '{item}' should look like Name=host:port")
    board = Board(token, os.environ.get("DESKHUB_CONTROLS", "1") != "0", pin, place, checks)
    feeds_path = pathlib.Path(os.environ.get("DESKHUB_FEEDS", "/etc/deskhub-feeds.json"))
    if feeds_path.is_file():
        try:
            board.feeds = json.loads(feeds_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            sys.exit(f"{feeds_path}: {e}")
    board.keys_file = pathlib.Path(os.environ.get("DESKHUB_KEYS") or feeds_path.with_name("deskhub-keys.json"))
    board.updates = pathlib.Path(os.environ.get("DESKHUB_UPDATES") or feeds_path.with_name("updates"))
    try:
        board.keys = {str(k): int(v) for k, v in json.loads(board.keys_file.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    app = web.Application()
    app.on_startup.append(board.start_checks)
    app.on_cleanup.append(board.stop_checks)
    app.add_routes([web.get("/", board.page), web.get("/ws", board.companion_ws),
                    web.get("/view", board.viewer_ws), web.get("/healthz", board.health),
                    web.get("/tomtom-summary", board.tomtom_summary), web.get("/ring-snap", board.ring_snap), web.post("/ring-live", board.ring_live),
                    web.get("/setup.ps1", board.setup_script),
                    web.get("/phone-code", board.phone_code), web.post("/phone-code", board.phone_send), web.post("/phone-login", board.phone_login),
                    web.get("/update", board.update_status), web.post("/update", board.update_ask),
                    # the arcade's games (static, no secrets; the page loads it before its own script)
                    web.get("/games.js", lambda r: web.FileResponse(HERE / "games.js", headers={"Cache-Control": "no-cache"}))])
    web.run_app(app, host=os.environ.get("DESKHUB_BIND", "0.0.0.0"),
                port=int(os.environ.get("DESKHUB_PORT", "80")), print=None, access_log=None)   # its lines would hold the sign-in keys


if __name__ == "__main__":
    main()
