#!/usr/bin/env python3
"""Fermenter chamber controller for the Luckfox Pico 86 Panel.

- Reads temperatures over RS-485 Modbus RTU (pure pyserial, no extra libs)
- Drives a plug-in RCM 240 V box via extra-low-voltage triggers. `relays.drive`
  is `pulse` (latching) or `hold` (triggered — gpio stays on while the socket is on).
  Onboard relays never switch 240 V. Optional **Shelly** HTTP backend
  (`relays.backend` gpio|shelly) drives LAN Shelly 1/Plus switches instead of GPIO.
- Fridge/heater interlock, compressor protection, air guard rails
- Desync detection (temperature trend) + auto-resync failsafe
- iSpindel via MQTT (ispindel/<name>/...) or HTTP POST /ispindel
- MQTT state + Home Assistant discovery
- Web config page + JSON API on :8080 (also used by the on-screen UI)

Run:   python3 fermenter.py [--config /userdata/fermenter/config.json] [--sim]
"""
import argparse
import asyncio
import base64
import copy
import csv
import glob
import hashlib
import json
import logging
import os
import re
import secrets
import signal
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "vendor"))

from aiohttp import web  # noqa: E402

try:
    import paho.mqtt.client as mqtt  # vendored
except Exception:  # pragma: no cover
    mqtt = None

VERSION = "0.2.35"
FACTORY_PIN = "1988"
PROJECT_URL = "https://github.com/EddieT76/mr-fermi"
log = logging.getLogger("fermenter")

DEFAULTS = {
    "batch_name": "",
    "mode": "off",              # off | beer | chamber | profile | manual | boil
    "app": "chamber",           # chamber | boil  (which UI / plant)
    "chamber_mode": "beer",     # last chamber mode when leaving the boiler
    "setpoint": 18.0,           # °C  (chamber / beer)
    "fg_target": 0.0,           # finishing SG (or °P); 0 = gravity alarm off
    "hysteresis": 0.3,          # start cooling > sp+h, heating < sp-h_heat
    "hysteresis_heat": 0.2,     # tighter heat start (heater cycles cheaply)
    "coast_s": 480,             # stop cool when wort is predicted at SP this far ahead
    "heat_coast_s": 150,        # same for heat (shorter — element is faster)
    "learn_s": 1200,            # after an outlet stops, watch wort this long to learn overshoot
    "air_band": 8.0,            # beer mode: chamber air kept within sp ± band
    "air_min": 0.5,             # absolute: never cool the air below this
    "air_max": 32.0,            # absolute: never heat the air above this
    "heat_runaway_c": 38.0,     # latch + MQTT if wort or air reaches this
    "heat_runaway_over_sp": 8.0,  # or wort > setpoint + this
    "comp_min_off_s": 300,      # compressor rest before restart
    "comp_min_on_s": 180,
    "heat_min_off_s": 60,
    "changeover_s": 600,        # wait between cooling->heating and vice versa
    "sensor_timeout_s": 30,
    "trend_check_s": 600,       # verify outlet really switched after this long
    "trend_min_delta": 0.3,     # °C the air must move in that time
    "auto_resync": True,        # toggle back if a runaway proves the state is wrong
    "dry_run": True,            # True = never touch the relays (log only)
    "modbus": {
        "port": "/dev/ttyS4", "baud": 9600, "poll_s": 5, "timeout_s": 0.5,
        # default = common 2/4-ch PT100->RS485 modules (Eletechsup PTA8C04/PTA8D08,
        # ComWinTop CWT-KWL-xPT): func 3, CH1 @ 0x0000, CH2 @ 0x0001, 0.1 °C
        "sensors": {
            "fermenter": {"label": "Fermenter", "addr": 1, "func": 3, "reg": 0, "scale": 0.1, "offset": 0.0},
            "chamber":   {"label": "Air", "addr": 1, "func": 3, "reg": 1, "scale": 0.1, "offset": 0.0},
            "extra1": {"enabled": True, "label": "outside", "addr": 1, "func": 3, "reg": 2, "scale": 0.1, "offset": 0.0},
            "extra2": {"enabled": False, "label": "aux", "addr": 1, "func": 3, "reg": 3, "scale": 0.1, "offset": 0.0},
        },
        "valid_min": -30.0,     # readings outside this range = probe open/short
        "valid_max": 110.0,
    },
    "relays": {
        "gpio_base": "/sys/class/gpio",
        "fridge_gpio": 32, "heater_gpio": 33,
        "active_high": True, "pulse_ms": 250, "gap_ms": 1000,
        "drive": "pulse",  # pulse = latching box; hold = triggered plug-in (gpio stays on)
        "backend": "gpio",  # gpio | shelly
        "shelly_model": "2pm",  # 1 | 2pm | 4pro
        "shelly_gen": "2",  # 1 = /relay/N?turn=  2 = /rpc/Switch.Set (Plus/Pro)
        "shelly_user": "",
        "shelly_password": "",
        "shelly_host": "",        # one box for 2PM / Pro 4PM (both outlets)
        "fridge_shelly": "",      # override host for a second single-channel Shelly
        "heater_shelly": "",
        "fridge_channel": 0,
        "heater_channel": 1,
    },
    "ispindel": {
        "name": "",                # empty = accept the first one seen
        "gravity_unit": "SG",      # SG | P
        "temp_backup": True,       # use iSpindel temp if the fermenter probe fails
        "temp_blend": False,       # beer/profile: average probe + iSpindel temp
        "temp_offset": 0.0,        # added to iSpindel temperature (°C)
        "max_age_s": 2700,
        "fg_stable_hours": 48, "fg_stable_delta": 0.002,
    },
    "mqtt": {
        "enabled": True, "host": "10.100.10.7", "port": 1883,
        "user": "mqtt-user", "password": "", "base": "fermenter",
        "discovery": True, "ispindel_topic": "ispindel/#",
    },
    "profile": {
        "start": None,
        "steps": [
            {"temp": 18.0, "hours": 96, "ramp_hours": 0, "hop": "", "hop_min": 0},
            {"temp": 21.0, "hours": 48, "ramp_hours": 24, "hop": "", "hop_min": 0},
            {"temp": 2.0, "hours": 72, "ramp_hours": 0, "hop": "", "hop_min": 0},
        ],
    },
    "boil": {
        "setpoint": 100.0,
        "hysteresis": 0.4,
        "max_c": 108.0,          # latch + kill element
        "pump_channel": 2,       # Shelly PM4 id 2 = faceplate channel 3
        "heater_channel": 3,     # id 3 = channel 4
        "pump": True,            # recirc pump
        "pump_with_heat": False, # if true, pump follows the element
        "duration_min": 60,      # staged timer length
        "hops": [],              # legacy; prefer stages
        "stages": [],            # [{at_min, temp, name, custom}] minutes remaining
        "sensor_label": "Kettle",
        "pump_label": "Pump",
        "element_label": "Element",
    },
    "web": {"port": 8080, "password": ""},
    "wifi": {
        "enabled": True,
        "ssid": "",
        "password": "",
        "interface": "wlan0",
        "conf_path": "/data/wpa_supplicant.conf",
    },
    "ethernet": {
        "iface": "eth0",
        "mode": "dhcp",          # dhcp | static
        "address": "10.100.10.128",
        "netmask": "255.255.255.0",
        "gateway": "10.100.10.1",
    },
    "data_dir": "/userdata/fermenter",
}
SECRET_KEYS = {("mqtt", "password"), ("web", "password"), ("wifi", "password"),
               ("relays", "shelly_password")}
CHAMBER_MODES = ("off", "beer", "chamber", "profile", "manual")
MODES = CHAMBER_MODES + ("boil",)


def deep_merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


class Config:
    def __init__(self, path):
        self.path = path
        data = {}
        if os.path.exists(path):
            with open(path) as f:
                data = json.load(f)
        self.c = deep_merge(DEFAULTS, data)

    def save(self):
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.c, f, indent=2)
        os.replace(tmp, self.path)

    def public(self):
        c = copy.deepcopy(self.c)
        for a, b in SECRET_KEYS:
            if not isinstance(c.get(a), dict):
                continue
            c[a][b] = "********" if c[a].get(b) else ""
        return c

    def update(self, patch):
        patch = copy.deepcopy(patch)
        for a, b in SECRET_KEYS:  # masked value = keep existing secret
            if patch.get(a, {}).get(b) == "********":
                patch[a].pop(b)
        new = deep_merge(self.c, patch)
        validate(new)
        self.c = new
        self.save()


def validate(c):
    if c["mode"] not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    backend = (c.get("relays") or {}).get("backend") or "gpio"
    if backend not in ("gpio", "shelly"):
        raise ValueError("relays.backend must be gpio or shelly")
    r = c.get("relays") or {}
    model = str(r.get("shelly_model") or "2pm").lower()
    if model not in ("1", "2pm", "4pro"):
        raise ValueError("relays.shelly_model must be 1, 2pm or 4pro")
    r["shelly_model"] = model
    if backend == "shelly" and model in ("2pm", "4pro"):
        r["shelly_gen"] = "2"
        max_ch = 1 if model == "2pm" else 3
        for key, default in (("fridge_channel", 0), ("heater_channel", 1)):
            try:
                ch = int(r.get(key) if r.get(key) is not None else default)
            except (TypeError, ValueError):
                ch = default
            if not 0 <= ch <= max_ch:
                raise ValueError(f"{key} must be 0..{max_ch} for {model}")
            r[key] = ch
        if r["fridge_channel"] == r["heater_channel"]:
            raise ValueError("fridge and heater must use different Shelly channels")
    c["relays"] = r
    for k in ("setpoint", "hysteresis", "air_band", "air_min", "air_max"):
        c[k] = float(c[k])
    if not -5 <= c["setpoint"] <= 40:
        raise ValueError("setpoint out of range (-5..40 °C)")
    if not 0.05 <= c["hysteresis"] <= 5:
        raise ValueError("hysteresis out of range (0.05..5)")
    if c["air_min"] >= c["air_max"]:
        raise ValueError("air_min must be below air_max")
    for k in ("comp_min_off_s", "comp_min_on_s", "heat_min_off_s", "changeover_s",
              "sensor_timeout_s", "trend_check_s"):
        c[k] = int(c[k])
        if c[k] < 0:
            raise ValueError(f"{k} must be >= 0")
    for s in c["profile"]["steps"]:
        s["temp"], s["hours"] = float(s["temp"]), float(s["hours"])
        s["ramp_hours"] = float(s.get("ramp_hours", 0))


# --------------------------------------------------------------------------- Modbus
def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


class ModbusRTU:
    """Minimal Modbus RTU master: function 3/4 register reads."""

    def __init__(self, port, baud, timeout):
        import serial  # pyserial (present on the panel)
        self.ser = serial.Serial(port, baud, bytesize=8, parity="N", stopbits=1,
                                 timeout=timeout)

    def read(self, addr, func, reg, count=1):
        req = struct.pack(">BBHH", addr, func, reg, count)
        req += struct.pack("<H", crc16(req))
        self.ser.reset_input_buffer()
        self.ser.write(req)
        self.ser.flush()
        hdr = self.ser.read(3)
        if len(hdr) < 3:
            raise TimeoutError(f"no reply from addr {addr}")
        if hdr[1] & 0x80:
            rest = self.ser.read(2)
            raise IOError(f"modbus exception {hdr[2]} from addr {addr}")
        rest = self.ser.read(hdr[2] + 2)
        frame = hdr + rest
        if len(frame) != 5 + 2 * count or struct.unpack("<H", frame[-2:])[0] != crc16(frame[:-2]):
            raise IOError(f"bad frame from addr {addr}: {frame.hex()}")
        return list(struct.unpack(f">{count}h", frame[3:-2]))


# --------------------------------------------------------------------------- Relays
class GPIO:
    def __init__(self, base, num, active_high=True):
        self.path = f"{base}/gpio{num}"
        self.base, self.num, self.on_val = base, num, "1" if active_high else "0"
        self.off_val = "0" if active_high else "1"
        if not os.path.exists(self.path) and os.path.exists(f"{base}/export"):
            with open(f"{base}/export", "w") as f:
                f.write(str(num))
            time.sleep(0.1)
        if os.path.exists(f"{self.path}/direction"):
            with open(f"{self.path}/direction", "w") as f:
                f.write("out")
        self.write(False)

    def write(self, on):
        with open(f"{self.path}/value", "w") as f:
            f.write(self.on_val if on else self.off_val)


def _parse_digest_challenge(header):
    out = {}
    if not header:
        return out
    h = header.strip()
    if h.lower().startswith("digest"):
        h = h.split(" ", 1)[-1]
    for m in re.finditer(r'(\w+)\s*=\s*(?:"([^"]*)"|([^\s,]+))', h):
        out[m.group(1).lower()] = m.group(2) if m.group(2) is not None else m.group(3)
    return out


def _digest_challenge_from_error(err):
    hdr = ""
    try:
        hdr = err.headers.get("WWW-Authenticate") or ""
    except Exception:
        hdr = ""
    ch = _parse_digest_challenge(hdr)
    if ch.get("nonce"):
        return ch
    try:
        raw = err.read().decode("utf-8", "replace")
        data = json.loads(raw)
        msg = (data.get("error") or {}).get("message") if isinstance(data.get("error"), dict) else data.get("message")
        if isinstance(msg, str) and msg.lstrip().startswith("{"):
            inner = json.loads(msg)
            return {str(k).lower(): str(v) for k, v in inner.items()}
    except Exception:
        pass
    return ch


def _shelly_digest_header(user, password, method, uri, challenge, nc="00000001"):
    """RFC 7616 SHA-256 digest. Pro/Plus reject Basic (Unsupported auth type)."""
    realm = challenge.get("realm") or ""
    nonce = challenge.get("nonce") or ""
    qop = (challenge.get("qop") or "auth").split(",")[0].strip() or "auth"
    algo = (challenge.get("algorithm") or "SHA-256").upper().replace("SHA256", "SHA-256")
    cnonce = secrets.token_hex(8)
    if "SHA-256" in algo or "SHA256" in algo:
        digest = lambda s: hashlib.sha256(s.encode("utf-8")).hexdigest()
        algo_out = "SHA-256"
    else:
        digest = lambda s: hashlib.md5(s.encode("utf-8")).hexdigest()
        algo_out = "MD5"
    ha1 = digest(f"{user}:{realm}:{password}")
    ha2 = digest(f"{method}:{uri}")
    resp = digest(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}")
    return (
        f'Digest username="{user}", realm="{realm}", nonce="{nonce}", uri="{uri}", '
        f'algorithm={algo_out}, qop={qop}, nc={nc}, cnonce="{cnonce}", response="{resp}"'
    )


_SHELLY_AUTH = {}
_SHELLY_BACKOFF = 0.0


def _shelly_host_key(url):
    try:
        return (urllib.parse.urlparse(url).netloc or "").lower()
    except Exception:
        return url


def _shelly_request(url, user, pw, gen="2"):
    """GET url. Gen2 SHA-256 digest, cached so we do not 401+retry every call (429)."""
    global _SHELLY_BACKOFF
    now = time.time()
    if now < _SHELLY_BACKOFF:
        return 429, b""

    def _open(request):
        try:
            return urllib.request.urlopen(request, timeout=4)
        except urllib.error.HTTPError as e:
            return e

    def _status(resp):
        return getattr(resp, "status", None) or getattr(resp, "code", 0) or 0

    def _read_close(resp):
        try:
            body = resp.read(4096)
        except Exception:
            body = b""
        try:
            resp.close()
        except Exception:
            pass
        return body

    user = (user or "").strip()
    pw = pw or ""
    gen = str(gen)
    parsed = urllib.parse.urlparse(url)
    uri = parsed.path + (("?" + parsed.query) if parsed.query else "")
    who = user or "admin"
    key = _shelly_host_key(url)

    def send(digest_ch=None, nc="00000001"):
        req = urllib.request.Request(url, method="GET")
        if gen == "1" and (user or pw):
            token = base64.b64encode(f"{user}:{pw}".encode()).decode()
            req.add_header("Authorization", "Basic " + token)
        elif digest_ch and pw:
            req.add_header("Authorization", _shelly_digest_header(who, pw, "GET", uri, digest_ch, nc))
        return _open(req)

    resp = None
    status = 0
    cached = _SHELLY_AUTH.get(key) if gen != "1" and pw else None
    if cached and cached.get("ch"):
        cached["nc"] = int(cached.get("nc") or 0) + 1
        resp = send(cached["ch"], f"{cached['nc']:08x}")
        status = _status(resp)
        if status == 401:
            ch = _digest_challenge_from_error(resp)
            _read_close(resp)
            if ch.get("nonce"):
                _SHELLY_AUTH[key] = {"ch": ch, "nc": 1}
                resp = send(ch, "00000001")
                status = _status(resp)
            else:
                _SHELLY_AUTH.pop(key, None)
                return 401, b""
    else:
        resp = send()
        status = _status(resp)
        if status == 401 and gen != "1" and pw:
            ch = _digest_challenge_from_error(resp)
            _read_close(resp)
            if not ch.get("nonce"):
                return 401, b""
            _SHELLY_AUTH[key] = {"ch": ch, "nc": 1}
            resp = send(ch, "00000001")
            status = _status(resp)
    if status == 429:
        _SHELLY_BACKOFF = time.time() + 45
        _SHELLY_AUTH.pop(key, None)
    elif status == 401:
        _SHELLY_AUTH.pop(key, None)
    body = _read_close(resp) if resp is not None else b""
    return status, body


class ToggleOutlet:
    """Fridge/heater outlet. gpio pulse/hold, or Shelly HTTP on the LAN."""

    def __init__(self, name, gpio, ctrl):
        self.name, self.gpio, self.ctrl = name, gpio, ctrl
        self.on = False
        self.changed_at = 0.0
        self.off_since = 0.0
        self.pulses = 0

    def _relays(self):
        return self.ctrl.cfg.c.get("relays") or {}

    def _drive(self):
        return self._relays().get("drive") or "pulse"

    def _backend(self):
        if self.name in ("pump", "kettle"):
            return "shelly"
        return self._relays().get("backend") or "gpio"

    def _shelly_channel(self):
        if self.name in ("pump", "kettle"):
            b = self.ctrl.cfg.c.get("boil") or {}
            key = "pump_channel" if self.name == "pump" else "heater_channel"
            return int(b.get(key) if b.get(key) is not None else (2 if self.name == "pump" else 3))
        r = self._relays()
        return int(r.get(f"{self.name}_channel") or 0)

    def _shelly_http(self, want):
        r = self._relays()
        host = (r.get(f"{self.name}_shelly") or r.get("shelly_host") or "").strip()
        if not host:
            raise IOError(f"shelly {self.name}: no host")
        base = host if host.startswith(("http://", "https://")) else "http://" + host
        base = base.rstrip("/")
        ch = self._shelly_channel()
        model = (r.get("shelly_model") or "2pm").lower()
        gen = str(r.get("shelly_gen") or "2")
        if model in ("2pm", "4pro", "plus", "pro") or self.name in ("pump", "kettle"):
            gen = "2"
        if gen == "1":
            url = f"{base}/relay/{ch}?turn={'on' if want else 'off'}"
        else:
            url = f"{base}/rpc/Switch.Set?id={ch}&on={'true' if want else 'false'}"
        user = (r.get("shelly_user") or "").strip()
        pw = r.get("shelly_password") or ""
        status, _body = _shelly_request(url, user, pw, gen)
        if status >= 400:
            self.ctrl.note_shelly(False, f"HTTP {status}")
            raise IOError(f"shelly HTTP {status}")
        self.ctrl.note_shelly(True)

    async def shelly(self, want):
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(self.ctrl.pool, self._shelly_http, want)

    async def pulse(self):
        r = self.ctrl.cfg.c["relays"]
        async with self.ctrl.relay_lock:
            if self.ctrl.cfg.c["dry_run"]:
                log.info("[dry-run] would pulse %s", self.name)
            elif self.gpio is not None:
                self.gpio.write(True)
                await asyncio.sleep(r["pulse_ms"] / 1000)
                self.gpio.write(False)
            self.pulses += 1
            await asyncio.sleep(r["gap_ms"] / 1000)

    async def hold(self, want):
        async with self.ctrl.relay_lock:
            if self.ctrl.cfg.c["dry_run"]:
                log.info("[dry-run] would hold %s %s", self.name, "ON" if want else "OFF")
            elif self.gpio is not None:
                self.gpio.write(bool(want))
            self.pulses += 1

    async def set(self, want, reason=""):
        if want == self.on:
            return True
        log.info("%s -> %s (%s)", self.name, "ON" if want else "OFF", reason)
        if self._backend() == "shelly":
            async with self.ctrl.relay_lock:
                if self.ctrl.cfg.c["dry_run"]:
                    log.info("[dry-run] would shelly %s %s", self.name, "ON" if want else "OFF")
                else:
                    try:
                        await self.shelly(want)
                    except Exception as e:
                        log.warning("shelly %s: %s", self.name, e)
                        self.ctrl.note_shelly(False, str(e))
                        self.ctrl.event(f"shelly {self.name} failed")
                        return False
                self.pulses += 1
        elif self._drive() == "hold":
            await self.hold(want)
        else:
            await self.pulse()
        self.on = want
        self.changed_at = time.time()
        if not want:
            self.off_since = self.changed_at
        self.ctrl.on_outlet_change(self, want)
        self.ctrl.save_state()
        return True

    def mark(self, actual_on):
        """Resync: tell software what the outlet REALLY is (no pulse)."""
        self.on = bool(actual_on)
        self.changed_at = time.time()
        if not self.on:
            self.off_since = self.changed_at
        self.ctrl.save_state()


# --------------------------------------------------------------------------- Controller
class Controller:
    def __init__(self, cfg: Config, sim=None):
        self.cfg = cfg
        self.sim = sim
        self.relay_lock = asyncio.Lock()
        self.pool = ThreadPoolExecutor(1)
        self.readings = {}      # name -> {"t": °C, "ts": epoch}
        self.sensor_err = {}
        self.ispindel = {}      # latest iSpindel values
        self.gravity_hist = deque(maxlen=2000)   # (ts, gravity)
        self.history = deque(maxlen=7 * 24 * 30)  # 2-min points for 7 days
        self.ctl_trace = deque(maxlen=120)  # (ts, °C) for coasting
        self.cool_overshoots = deque(maxlen=12)
        self.heat_overshoots = deque(maxlen=12)
        self.learn_watch = None
        self.alarms = {}
        self.events = deque(maxlen=50)
        self.trend = {}         # outlet -> (t0, air0)
        self.runaway_armed = {"fridge": True, "heater": True}
        self.status = "starting"
        self.hold = None
        self.last_hold_event = 0.0
        self.mqtt = None
        self.bus = None
        self.started = time.time()
        os.makedirs(self.data_dir, exist_ok=True)
        r = cfg.c["relays"]
        backend = r.get("backend") or "gpio"
        if sim:
            self.fridge = ToggleOutlet("fridge", sim.button("fridge"), self)
            self.heater = ToggleOutlet("heater", sim.button("heater"), self)
        elif backend == "shelly":
            self.fridge = ToggleOutlet("fridge", None, self)
            self.heater = ToggleOutlet("heater", None, self)
        else:
            self.fridge = ToggleOutlet("fridge", GPIO(r["gpio_base"], r["fridge_gpio"], r["active_high"]), self)
            self.heater = ToggleOutlet("heater", GPIO(r["gpio_base"], r["heater_gpio"], r["active_high"]), self)
        self.pump = ToggleOutlet("pump", None, self)
        self.kettle = ToggleOutlet("kettle", None, self)
        self.shelly_link = {"ok": False, "reachable": False, "host": "", "model": "", "error": "not probed", "ts": 0}
        self.hop_fired = set()
        self.boil_clock_start = None
        self.load_state()

    # ---- persistence: the STI-PC keeps its state if only the panel reboots
    @property
    def data_dir(self):
        return self.cfg.c["data_dir"]

    def save_state(self):
        st = {o.name: {"on": o.on, "changed_at": o.changed_at, "off_since": o.off_since}
              for o in (self.fridge, self.heater, self.pump, self.kettle)}
        st["cool_overshoots"] = list(self.cool_overshoots)
        st["heat_overshoots"] = list(self.heat_overshoots)
        st["hop_fired"] = sorted(self.hop_fired)
        st["boil_clock_start"] = self.boil_clock_start
        tmp = os.path.join(self.data_dir, "state.json.tmp")
        with open(tmp, "w") as f:
            json.dump(st, f)
        os.replace(tmp, os.path.join(self.data_dir, "state.json"))

    def load_state(self):
        p = os.path.join(self.data_dir, "state.json")
        if os.path.exists(p):
            try:
                st = json.load(open(p))
                for o in (self.fridge, self.heater, self.pump, self.kettle):
                    s = st.get(o.name, {})
                    o.on = bool(s.get("on", False))
                    o.changed_at = s.get("changed_at", 0)
                    o.off_since = s.get("off_since", 0)
                log.info("restored outlet state fridge=%s heater=%s", self.fridge.on, self.heater.on)
                for key, dest in (("cool_overshoots", self.cool_overshoots), ("heat_overshoots", self.heat_overshoots)):
                    dest.clear()
                    for v in st.get(key) or []:
                        try:
                            dest.append(float(v))
                        except (TypeError, ValueError):
                            pass
                self.hop_fired = set(str(x) for x in (st.get("hop_fired") or []))
                try:
                    self.boil_clock_start = float(st["boil_clock_start"]) if st.get("boil_clock_start") else None
                except (TypeError, ValueError):
                    self.boil_clock_start = None
            except Exception as e:
                log.warning("state restore failed: %s", e)
        self.seed_learn_from_csv()

    def event(self, msg):
        log.info(msg)
        self.events.appendleft({"ts": time.time(), "msg": msg})

    def note_shelly(self, ok, error="", model="", reachable=None):
        r = self.cfg.c.get("relays") or {}
        host = (r.get("shelly_host") or "").strip()
        err = "" if ok else (error or "offline")
        low = err.lower()
        if "password" in low or "authorization" in low:
            err = "login failed"
        elif "429" in err:
            err = "rate limited — backing off"
        prev = getattr(self, "shelly_link", None) or {}
        if reachable is None:
            reachable = bool(ok) or bool(prev.get("reachable"))
        self.shelly_link = {
            "ok": bool(ok),
            "reachable": bool(reachable),
            "host": host,
            "model": model or prev.get("model") or "",
            "error": err[:80],
            "ts": time.time(),
        }

    def probe_shelly(self):
        """GetDeviceInfo has no auth — proves the Pro is on the LAN. Never logs the password."""
        r = self.cfg.c.get("relays") or {}
        host = (r.get("shelly_host") or "").strip()
        if not host:
            self.note_shelly(False, "no host", reachable=False)
            return
        base = host if host.startswith(("http://", "https://")) else "http://" + host
        url = base.rstrip("/") + "/rpc/Shelly.GetDeviceInfo"
        try:
            status, body = _shelly_request(url, "", "", "2")
        except Exception as e:
            self.note_shelly(False, str(e), reachable=False)
            return
        if status == 429:
            prev_ok = bool((getattr(self, "shelly_link", None) or {}).get("ok"))
            self.note_shelly(prev_ok, "HTTP 429", reachable=True)
            return
        if status >= 400 or not body:
            self.note_shelly(False, f"HTTP {status}" if status else "no reply", reachable=False)
            return
        model = ""
        try:
            info = json.loads(body.decode("utf-8", "replace"))
            model = str(info.get("model") or info.get("id") or "")[:32]
        except Exception:
            model = ""
        prev_ok = bool((getattr(self, "shelly_link", None) or {}).get("ok"))
        err = "" if prev_ok else "on LAN — waiting for a switch (digest login)"
        self.note_shelly(prev_ok, err, model=model, reachable=True)

    def alarm(self, key, msg=None):
        if msg is None:
            if self.alarms.pop(key, None):
                self.event(f"cleared: {key}")
        elif key not in self.alarms:
            self.alarms[key] = msg
            self.event(f"ALARM {key}: {msg}")

    # ---- sensors
    def _poll_blocking(self):
        m = self.cfg.c["modbus"]
        if self.sim:
            return self.sim.read_temps()
        if self.bus is None:
            self.bus = ModbusRTU(m["port"], m["baud"], m["timeout_s"])
        out = {}
        for name, s in m["sensors"].items():
            if name not in ("fermenter", "chamber") and not s.get("enabled", True):
                continue
            try:
                raw = self.bus.read(int(s["addr"]), int(s.get("func", 3)), int(s["reg"]))[0]
                if raw in (0x7FFF, -32768):
                    raise IOError("sensor reports fault/invalid")
                t = raw * float(s.get("scale", 0.1))
                # modules report open/shorted probes as e.g. -5000 (-500.0) or 8500+
                if not m.get("valid_min", -30) <= t <= m.get("valid_max", 110):
                    raise IOError(f"implausible reading {t:.1f}°C (probe open/short?)")
                out[name] = t + float(s.get("offset", 0))
            except Exception as e:
                out[name] = e
        return out

    async def poll(self):
        loop = asyncio.get_running_loop()
        try:
            res = await loop.run_in_executor(self.pool, self._poll_blocking)
        except Exception as e:
            self.bus = None
            res = {k: e for k in self.cfg.c["modbus"]["sensors"]}
        now = time.time()
        for name, v in res.items():
            if isinstance(v, Exception):
                self.sensor_err[name] = str(v)
            else:
                self.readings[name] = {"t": round(v, 2), "ts": now}
                self.sensor_err.pop(name, None)

    def temp(self, name):
        r = self.readings.get(name)
        if r and time.time() - r["ts"] <= self.cfg.c["sensor_timeout_s"]:
            return r["t"]
        return None

    def ispindel_temp(self):
        i, c = self.ispindel, self.cfg.c["ispindel"]
        if "temperature" not in i or time.time() - i.get("ts", 0) > c["max_age_s"]:
            return None
        try:
            return round(float(i["temperature"]) + float(c.get("temp_offset") or 0), 2)
        except (TypeError, ValueError):
            return None

    def _ispindel_public(self):
        d = {k: self.ispindel.get(k) for k in
             ("name", "gravity", "temperature", "battery", "angle", "tilt", "RSSI", "ts")}
        raw = d.get("temperature")
        if raw is not None:
            try:
                d["temperature"] = round(
                    float(raw) + float(self.cfg.c["ispindel"].get("temp_offset") or 0), 2
                )
            except (TypeError, ValueError):
                pass
        return d

    def control_temp(self):
        """Beer/profile measuring temperature. Returns (value_or_None, source)."""
        if (self.cfg.c.get("app") or "") == "boil" or self.cfg.c.get("mode") == "boil":
            ferm = self.temp("fermenter")
            return ferm, "probe" if ferm is not None else "none"
        ferm, isp = self.temp("fermenter"), self.ispindel_temp()
        ic = self.cfg.c["ispindel"]
        if ic.get("temp_blend"):
            if ferm is not None and isp is not None:
                return round((ferm + isp) / 2.0, 2), "average"
            if ferm is not None:
                return ferm, "probe"
            if isp is not None:
                return isp, "ispindel"
            return None, "none"
        if ferm is not None:
            return ferm, "probe"
        if ic.get("temp_backup") and isp is not None:
            return isp, "ispindel"
        return None, "none"

    # ---- iSpindel
    def on_ispindel(self, name, values):
        want = self.cfg.c["ispindel"]["name"]
        if want and name != want:
            return
        now = time.time()
        for k, v in values.items():
            try:
                self.ispindel[k] = float(v)
            except (TypeError, ValueError):
                pass
        self.ispindel["name"], self.ispindel["ts"] = name, now
        g = values.get("gravity")
        if g is not None:
            try:
                g = float(g)
                if not self.gravity_hist or now - self.gravity_hist[-1][0] > 60:
                    self.gravity_hist.append((now, g))
            except ValueError:
                pass

    def fermentation_stable(self):
        c = self.cfg.c["ispindel"]
        span = c["fg_stable_hours"] * 3600
        now = time.time()
        pts = [g for ts, g in self.gravity_hist if now - ts <= span]
        if len(pts) < 6 or now - self.gravity_hist[0][0] < span:
            return False
        delta = c["fg_stable_delta"] * (250 if c["gravity_unit"] == "P" else 1)
        return max(pts) - min(pts) <= delta

    def check_fg_target(self):
        """Latch when live gravity has fallen to the finishing SG (Control)."""
        tgt = float(self.cfg.c.get("fg_target") or (self.cfg.c.get("profile") or {}).get("fg_target") or 0)
        if tgt <= 0:
            return
        g = self.ispindel.get("gravity")
        if g is None:
            return
        try:
            g = float(g)
        except (TypeError, ValueError):
            return
        if g <= tgt:
            unit = self.cfg.c["ispindel"].get("gravity_unit") or "SG"
            nows = f"{g:.3f}" if unit == "SG" else f"{g:.1f}°P"
            tgts = f"{tgt:.3f}" if unit == "SG" else f"{tgt:.1f}°P"
            self.alarm("gravity_target", f"Gravity at target {tgts} — now {nows}")

    def _fire_hop(self, key, name, extra="", temp=None, pump=None):
        if key in self.hop_fired:
            return
        self.hop_fired.add(key)
        try:
            t = float(temp) if temp not in (None, "", 0, 0.0) else 0.0
        except (TypeError, ValueError):
            t = 0.0
        if t:
            self.cfg.update({"boil": {"setpoint": t}})
            extra = (extra + f" → {t:.1f}°C").strip()
        if pump is not None:
            self.cfg.update({"boil": {"pump": bool(pump)}})
            extra = (extra + (" pump on" if pump else " pump off")).strip()
        msg = f"Stage: {name}" + (f" {extra}" if extra else "")
        self.alarm("hop_addition", msg)
        self.event(f"stage: {name}" + (f" {t:.1f}°C" if t else ""))
        self.save_state()

    def stage_name(self, h, i):
        custom = h.get("custom")
        name = (h.get("name") or h.get("label") or "").strip()
        if custom is False:
            return f"Stage {i + 1}"
        if name:
            return name
        return f"Stage {i + 1}"

    def stage_minutes(self, h):
        try:
            if h.get("minutes") is not None and h.get("minutes") != "":
                return max(0.0, float(h.get("minutes") or 0))
            return max(0.0, float(h.get("at_min") or 0))
        except (TypeError, ValueError):
            return 0.0

    def stages_total_min(self):
        b = self.cfg.c.get("boil") or {}
        hops = b.get("stages") or b.get("hops") or []
        tot = sum(self.stage_minutes(h) for h in hops)
        return tot if tot > 0 else float(b.get("duration_min") or 0)

    def current_stage(self):
        if not self.boil_clock_start:
            return None
        b = self.cfg.c.get("boil") or {}
        hops = b.get("stages") or b.get("hops") or []
        elapsed = (time.time() - self.boil_clock_start) / 60.0
        t0 = 0.0
        for i, h in enumerate(hops):
            dur = self.stage_minutes(h)
            if dur <= 0:
                continue
            if elapsed < t0 + dur:
                return h, i
            t0 += dur
        return None

    def check_hop_additions(self):
        """Latch hop-addition alarms from the profile clock or the boil timer."""
        mode = self.cfg.c.get("mode")
        app = self.cfg.c.get("app") or ("boil" if mode == "boil" else "chamber")
        if mode == "profile" and app != "boil":
            p = self.cfg.c.get("profile") or {}
            if not p.get("start"):
                return
            el = (time.time() - p["start"]) / 3600
            prev = None
            for i, s in enumerate(p.get("steps") or []):
                ramp = s.get("ramp_hours", 0) if prev is not None else 0
                if el < ramp:
                    return
                el -= ramp
                if el < float(s.get("hours") or 0):
                    hop = (s.get("hop") or "").strip()
                    if hop and el * 60.0 >= float(s.get("hop_min") or 0):
                        self._fire_hop(f"p{i}", hop)
                    return
                el -= float(s.get("hours") or 0)
                prev = s.get("temp")
            return
        if app != "boil":
            if self.boil_clock_start is not None:
                self.boil_clock_start = None
                self.save_state()
            return
        b = self.cfg.c.get("boil") or {}
        hops = b.get("stages") or b.get("hops") or []
        if not hops:
            return
        kettle = self.temp("fermenter")
        sp = float(b.get("setpoint") or 100)
        if self.boil_clock_start is None:
            if kettle is not None and kettle >= sp - 0.5:
                self.boil_clock_start = time.time()
                self.hop_fired = {k for k in self.hop_fired if not str(k).startswith("b")}
                self.event("staged timer started")
                self.save_state()
            return
        elapsed = (time.time() - self.boil_clock_start) / 60.0
        t0 = 0.0
        for i, h in enumerate(hops):
            dur = self.stage_minutes(h)
            if dur <= 0:
                continue
            if elapsed < t0 + dur:
                self._fire_hop(f"b{i}", self.stage_name(h, i), f"({int(dur)} min)",
                               h.get("temp"), h.get("pump"))
                return
            t0 += dur

    def next_hop(self):
        mode = self.cfg.c.get("mode")
        app = self.cfg.c.get("app") or ("boil" if mode == "boil" else "chamber")
        if mode == "profile" and app != "boil":
            p = self.cfg.c.get("profile") or {}
            if not p.get("start"):
                return None
            el = (time.time() - p["start"]) / 3600
            prev = None
            for i, s in enumerate(p.get("steps") or []):
                ramp = s.get("ramp_hours", 0) if prev is not None else 0
                hold = float(s.get("hours") or 0)
                hop = (s.get("hop") or "").strip()
                at_h = float(s.get("hop_min") or 0) / 60.0
                if el < ramp + hold:
                    into = max(0.0, el - ramp)
                    if hop and f"p{i}" not in self.hop_fired and into < at_h:
                        return {"name": hop, "in_min": round((at_h - into) * 60, 1)}
                    if hop and f"p{i}" not in self.hop_fired:
                        return {"name": hop, "in_min": 0}
                    return None
                el -= ramp + hold
                prev = s.get("temp")
            return None
        if app == "boil" and self.boil_clock_start:
            b = self.cfg.c.get("boil") or {}
            hops = b.get("stages") or b.get("hops") or []
            elapsed = (time.time() - self.boil_clock_start) / 60.0
            t0 = 0.0
            for i, h in enumerate(hops):
                dur = self.stage_minutes(h)
                if dur <= 0:
                    continue
                if elapsed < t0 + dur:
                    try:
                        temp = float(h.get("temp") or 0) or None
                    except (TypeError, ValueError):
                        temp = None
                    return {"name": self.stage_name(h, i), "in_min": round(t0 + dur - elapsed, 1),
                            "temp": temp, "stage": i}
                t0 += dur
            return None
        return None

    # ---- profile
    def profile_target(self):
        p = self.cfg.c["profile"]
        if not p.get("start") or not p["steps"]:
            return None, None
        el = (time.time() - p["start"]) / 3600
        prev = None
        for i, s in enumerate(p["steps"]):
            ramp = s.get("ramp_hours", 0) if prev is not None else 0
            if el < ramp:
                return prev + (s["temp"] - prev) * el / ramp, i
            el -= ramp
            if el < s["hours"]:
                return s["temp"], i
            el -= s["hours"]
            prev = s["temp"]
        return p["steps"][-1]["temp"], len(p["steps"]) - 1  # hold last step

    # ---- control
    def effective_setpoint(self):
        c = self.cfg.c
        if c["mode"] == "profile":
            t, _ = self.profile_target()
            return round(t, 2) if t is not None else c["setpoint"]
        if c.get("app") == "boil" or c["mode"] == "boil":
            return float((c.get("boil") or {}).get("setpoint") or 100)
        return c["setpoint"]

    def outlet_change_hook(self):
        pass

    def on_outlet_change(self, outlet, on):
        if outlet.name not in ("fridge", "heater"):
            return
        air = self.temp("chamber")
        if on and air is not None:
            self.trend[outlet.name] = (time.time(), air)
        else:
            self.trend.pop(outlet.name, None)
        kind = "fridge" if outlet.name == "fridge" else "heater"
        if on:
            if self.learn_watch and self.learn_watch.get("kind") == kind:
                self.learn_watch = None
        else:
            ctl = self.temp("fermenter")
            if ctl is None:
                ctl = self.temp("chamber")
            if ctl is not None:
                self.learn_watch = {"kind": kind, "t0": time.time(), "t_stop": float(ctl), "extreme": float(ctl)}

    async def check_trends(self, air):
        """After switching ON, the air must move the right way."""
        c, now = self.cfg.c, time.time()
        for name, (t0, a0) in list(self.trend.items()):
            if now - t0 < c["trend_check_s"] or air is None:
                continue
            moved = (a0 - air) if name == "fridge" else (air - a0)
            if moved < c["trend_min_delta"]:
                self.alarm(f"{name}_no_effect",
                           f"{name} marked ON for {int(now - t0)}s but air moved {moved:+.2f}°C "
                           f"- possible missed pulse; check the STI-PC LED and use Resync")
            else:
                self.alarm(f"{name}_no_effect")
            del self.trend[name]

    async def runaway_guard(self, air):
        """If the air runs away while software thinks the outlet is OFF, the
        software state must be wrong (missed pulse) -> toggle to resync."""
        c = self.cfg.c
        if air is None:
            return
        # act once, then stay disarmed until the air is back inside limits:
        # a second toggle would undo the resync
        armed = self.runaway_armed
        if air >= c["air_min"]:
            armed["fridge"] = True
        if air <= c["air_max"]:
            armed["heater"] = True
        if air < c["air_min"] - 1.0 and not self.fridge.on and armed["fridge"]:
            armed["fridge"] = False
            self.alarm("fridge_stuck_on", f"air {air:.1f}°C below limit with fridge marked OFF")
            if c["auto_resync"]:
                self.fridge.mark(True)
                await self.fridge.set(False, "auto-resync: runaway cold")
        elif air > c["air_max"] + 1.0 and not self.heater.on and armed["heater"]:
            armed["heater"] = False
            self.alarm("heater_stuck_on", f"air {air:.1f}°C above limit with heater marked OFF")
            if c["auto_resync"]:
                self.heater.mark(True)
                await self.heater.set(False, "auto-resync: runaway hot")
        # stuck-on alarms are latched: cleared by the user (Clear alarms / resync)

    async def heat_runaway_guard(self, air, wort):
        """Hard thermal-runaway for heat: latch, kill heater, MQTT/HA alarm."""
        c = self.cfg.c
        if c.get("app") == "boil" or c.get("mode") == "boil":
            return
        if "heat_runaway" in self.alarms:
            if self.heater.on:
                await self.heater.set(False, "heat runaway lock")
            return
        lim = float(c.get("heat_runaway_c") or 38)
        over = float(c.get("heat_runaway_over_sp") or 8)
        sp = self.effective_setpoint()
        hits = []
        if air is not None and air >= lim:
            hits.append(f"air {air:.1f}")
        if wort is not None and wort >= lim:
            hits.append(f"wort {wort:.1f}")
        if wort is not None and wort >= sp + over:
            hits.append(f"wort {wort:.1f} > sp+{over:.0f}")
        if not hits:
            return
        msg = "HEAT RUNAWAY " + ", ".join(hits) + f" (limit {lim:.0f}°C)"
        self.alarm("heat_runaway", msg)
        if self.heater.on:
            await self.heater.set(False, "heat runaway")
        else:
            self.heater.mark(True)
            await self.heater.set(False, "heat runaway: force off")

    def temp_rate(self):
        """Recent control-temp slope in °C/s. 0 if not enough data."""
        tr = self.ctl_trace
        if len(tr) < 4:
            return 0.0
        now = tr[-1][0]
        window = [p for p in tr if now - p[0] <= 900]
        if len(window) < 4:
            return 0.0
        t0, v0 = window[0]
        t1, v1 = window[-1]
        dt = t1 - t0
        if dt < 90:
            return 0.0
        rate = (v1 - v0) / dt
        return max(-0.008, min(0.008, rate))

    def _median(self, xs):
        xs = sorted(xs)
        if not xs:
            return 0.0
        n = len(xs)
        mid = n // 2
        return xs[mid] if n % 2 else (xs[mid - 1] + xs[mid]) / 2.0

    def learned_overshoot(self):
        """Median extra °C wort moved after the outlet stopped (from past cycles)."""
        cool = self._median(self.cool_overshoots) if len(self.cool_overshoots) >= 2 else 0.0
        heat = self._median(self.heat_overshoots) if len(self.heat_overshoots) >= 2 else 0.0
        return cool, heat

    def learn_tick(self, ctl):
        w = self.learn_watch
        if not w or ctl is None:
            return
        try:
            ctl = float(ctl)
        except (TypeError, ValueError):
            return
        if w["kind"] == "fridge":
            w["extreme"] = min(w["extreme"], ctl)
        else:
            w["extreme"] = max(w["extreme"], ctl)
        if time.time() - w["t0"] < float(self.cfg.c.get("learn_s") or 1200):
            return
        if w["kind"] == "fridge":
            over = w["t_stop"] - w["extreme"]
            dest, label = self.cool_overshoots, "cool"
        else:
            over = w["extreme"] - w["t_stop"]
            dest, label = self.heat_overshoots, "heat"
        self.learn_watch = None
        if 0.05 <= over <= 3.0:
            dest.append(round(over, 3))
            self.event(f"learned {label} overshoot {over:.2f}°C (n={len(dest)})")
            self.save_state()

    def seed_learn_from_csv(self):
        """Walk recent CSV logs and fill overshoot deques if they are still empty."""
        if self.cool_overshoots or self.heat_overshoots:
            return
        learn_s = float(self.cfg.c.get("learn_s") or 1200)
        files = sorted(glob.glob(os.path.join(self.data_dir, "log-*.csv")))[-5:]
        rows = []
        for fn in files:
            try:
                with open(fn, newline="") as f:
                    rows.extend(csv.DictReader(f))
            except OSError:
                continue
        def num(row, k):
            try:
                v = row.get(k)
                return None if v in (None, "") else float(v)
            except (TypeError, ValueError):
                return None
        prev_c = prev_h = 0
        i = 0
        while i < len(rows):
            row = rows[i]
            cool = int(num(row, "cool") or 0)
            heat = int(num(row, "heat") or 0)
            ts = num(row, "ts")
            ferm = num(row, "ferm")
            if ts is None or ferm is None:
                i += 1
                continue
            if prev_c == 1 and cool == 0:
                stop, extreme, t0 = ferm, ferm, ts
                j = i + 1
                while j < len(rows):
                    t2, f2 = num(rows[j], "ts"), num(rows[j], "ferm")
                    if t2 is None or f2 is None or t2 - t0 > learn_s:
                        break
                    extreme = min(extreme, f2)
                    if int(num(rows[j], "cool") or 0):
                        break
                    j += 1
                over = stop - extreme
                if 0.05 <= over <= 3.0:
                    self.cool_overshoots.append(round(over, 3))
            if prev_h == 1 and heat == 0:
                stop, extreme, t0 = ferm, ferm, ts
                j = i + 1
                while j < len(rows):
                    t2, f2 = num(rows[j], "ts"), num(rows[j], "ferm")
                    if t2 is None or f2 is None or t2 - t0 > learn_s:
                        break
                    extreme = max(extreme, f2)
                    if int(num(rows[j], "heat") or 0):
                        break
                    j += 1
                over = extreme - stop
                if 0.05 <= over <= 3.0:
                    self.heat_overshoots.append(round(over, 3))
            prev_c, prev_h = cool, heat
            i += 1
        if self.cool_overshoots or self.heat_overshoots:
            log.info("seeded learn from CSV cool_n=%s heat_n=%s",
                     len(self.cool_overshoots), len(self.heat_overshoots))

    def decide(self, ctl_temp, air, sp):
        """Return (want_cool, want_heat, reason) ignoring timing constraints.

        Bang-bang with hysteresis, plus coasting: stop (or skip start) when the
        wort is predicted to hit SP given the recent slope. Not PID.
        """
        c = self.cfg.c
        h = float(c["hysteresis"])
        h_heat = float(c.get("hysteresis_heat") or h)
        cool, heat = self.fridge.on, self.heater.on
        if ctl_temp is None:
            return False, False, "no control temperature"
        rate = self.temp_rate()
        cool_coast = float(c.get("coast_s") or 0)
        heat_coast = float(c.get("heat_coast_s") or 0)
        pred_c = ctl_temp + rate * cool_coast
        pred_h = ctl_temp + rate * heat_coast
        os_c, os_h = self.learned_overshoot()
        stop_cool = sp + 0.8 * os_c
        stop_heat = sp - 0.8 * os_h
        reason = "control"
        if cool:
            if cool_coast > 0:
                cool = pred_c > sp and ctl_temp > stop_cool
                if not cool:
                    reason = f"coast cool pred {pred_c:.2f}" + (f" learn {os_c:.2f}" if os_c else "")
            else:
                cool = ctl_temp > stop_cool
        elif ctl_temp > sp + h:
            if cool_coast > 0 and rate < 0 and pred_c <= sp + h:
                reason = f"coast skip cool pred {pred_c:.2f}"
            else:
                cool = True
        if heat:
            if heat_coast > 0:
                heat = pred_h < sp and ctl_temp < stop_heat
                if not heat and reason == "control":
                    reason = f"coast heat pred {pred_h:.2f}" + (f" learn {os_h:.2f}" if os_h else "")
            else:
                heat = ctl_temp < stop_heat
        elif ctl_temp < sp - h_heat:
            if heat_coast > 0 and rate > 0 and pred_h >= sp - h_heat:
                if reason == "control":
                    reason = f"coast skip heat pred {pred_h:.2f}"
            else:
                heat = True
        if air is not None:
            lo, hi = c["air_min"], c["air_max"]
            if c["mode"] in ("beer", "profile"):
                lo, hi = max(lo, sp - c["air_band"]), min(hi, sp + c["air_band"])
            if cool and air <= lo:
                cool, reason = False, f"air guard {air:.1f}<= {lo:.1f}"
            if heat and air >= hi:
                heat, reason = False, f"air guard {air:.1f}>= {hi:.1f}"
            # don't start an outlet if the chamber is already doing the work
            if not self.fridge.on and cool and air < sp and rate <= 0 and ctl_temp <= sp + 2 * h:
                cool, reason = False, f"air already cold {air:.1f}"
            if not self.heater.on and heat and air > sp and rate >= 0 and ctl_temp >= sp - 2 * h_heat:
                heat, reason = False, f"air already warm {air:.1f}"
        if cool and heat:
            heat = False
        if "heat_runaway" in self.alarms:
            heat, reason = False, "heat runaway lock"
        return cool, heat, reason

    async def apply(self, want_cool, want_heat, reason, force=False):
        c, now = self.cfg.c, time.time()
        f, h = self.fridge, self.heater
        # turning things OFF first (always allowed except comp min-on, unless forced)
        if f.on and not want_cool:
            if force or now - f.changed_at >= c["comp_min_on_s"]:
                await f.set(False, reason)
        if h.on and not want_heat:
            await h.set(False, reason)
        # turning ON with interlock + delays
        if want_cool and not f.on and not h.on:
            if now - f.off_since >= c["comp_min_off_s"] and now - h.off_since >= c["changeover_s"]:
                await f.set(True, reason)
        if want_heat and not h.on and not f.on:
            if now - h.off_since >= c["heat_min_off_s"] and now - f.off_since >= c["changeover_s"]:
                await h.set(True, reason)

    def wait_info(self, want_cool, want_heat, decide_reason):
        """Why cool/heat is not running yet. remaining_s is 0 for non-timer holds."""
        c, now = self.cfg.c, time.time()
        f, h = self.fridge, self.heater
        items = []
        if c.get("dry_run") and (want_cool or want_heat):
            items.append(("dry run — not pulsing", 0))
        if want_cool and not f.on:
            if h.on:
                items.append(("heater on (interlock)", 0))
            rest = c["comp_min_off_s"] - (now - (f.off_since or 0))
            chg = c["changeover_s"] - (now - (h.off_since or 0))
            if rest > 1:
                items.append(("fridge rest after last off", int(rest)))
            if chg > 1:
                items.append(("heat → cool wait", int(chg)))
        if want_heat and not h.on:
            if f.on:
                items.append(("fridge on (interlock)", 0))
            rest = c["heat_min_off_s"] - (now - (h.off_since or 0))
            chg = c["changeover_s"] - (now - (f.off_since or 0))
            if rest > 1:
                items.append(("heater rest after last off", int(rest)))
            if chg > 1:
                items.append(("cool → heat wait", int(chg)))
        if f.on and not want_cool:
            rest = c["comp_min_on_s"] - (now - (f.changed_at or 0))
            if rest > 1:
                items.append(("fridge min-on before stop", int(rest)))
        if decide_reason and (
            str(decide_reason).startswith("air guard")
            or str(decide_reason).startswith("coast")
            or str(decide_reason).startswith("air already")
        ):
            items.append((str(decide_reason), 0))
        if not items:
            return None
        items.sort(key=lambda x: -x[1])
        return {"reason": items[0][0], "remaining_s": max(0, items[0][1])}

    async def tick(self):
        c = self.cfg.c
        await self.poll()
        air = self.temp("chamber")
        for n, s in c["modbus"]["sensors"].items():
            if n not in ("fermenter", "chamber") and not s.get("enabled", True):
                self.alarm(f"sensor_{n}")
                continue
            label = s.get("label") or n
            self.alarm(
                f"sensor_{n}",
                (f"{label} sensor: {self.sensor_err.get(n, 'stale')}") if self.temp(n) is None else None,
            )
        await self.runaway_guard(air)
        await self.heat_runaway_guard(air, self.temp("fermenter"))
        await self.check_trends(air)

        mode, sp = c["mode"], self.effective_setpoint()
        self.hold = None
        app = c.get("app") or ("boil" if mode == "boil" else "chamber")
        if app == "boil":
            if mode == "off":
                self.status = "off"
                await self.apply(False, False, "mode off", force=True)
                await self.pump.set(False, "mode off")
                await self.kettle.set(False, "mode off")
            else:
                await self.boil_tick()
        elif mode == "off":
            self.status = "off"
            await self.apply(False, False, "mode off", force=True)
            await self.pump.set(False, "mode off")
            await self.kettle.set(False, "mode off")
        elif mode == "manual":
            self.status = "manual"
            await self.pump.set(False, "not boil")
            await self.kettle.set(False, "not boil")
        else:
            await self.pump.set(False, "chamber mode")
            await self.kettle.set(False, "chamber mode")
            if mode == "chamber":
                ctl = air
                src = "air"
            else:
                ctl, src = self.control_temp()
                if src == "ispindel":
                    self.alarm("using_ispindel_temp", "fermenter probe down - controlling on iSpindel temperature")
                else:
                    self.alarm("using_ispindel_temp")
                if src == "average":
                    self.alarm("temp_blend_partial")
                elif c["ispindel"].get("temp_blend") and src == "probe":
                    self.alarm("temp_blend_partial", "iSpindel temp stale - using probe only")
                else:
                    self.alarm("temp_blend_partial")
            if ctl is not None:
                self.ctl_trace.append((time.time(), float(ctl)))
                self.learn_tick(ctl)
            cool, heat, reason = self.decide(ctl, air, sp)
            if ctl is None:
                self.status = "fault: no sensor"
                await self.apply(False, False, "sensor fault", force=True)
            else:
                await self.apply(cool, heat, reason)
                self.hold = self.wait_info(cool, heat, reason)
                if self.hold:
                    now = time.time()
                    if self.last_hold_event == 0.0 or now - self.last_hold_event >= 60:
                        rs = int(self.hold.get("remaining_s") or 0)
                        if rs > 0:
                            mins = max(1, (rs + 59) // 60)
                            self.event(f"waiting: {self.hold['reason']} — {mins} min left")
                        else:
                            self.event(f"waiting: {self.hold['reason']}")
                        self.last_hold_event = now
                else:
                    self.last_hold_event = 0.0
                if self.fridge.on:
                    self.status = "cooling"
                elif self.heater.on:
                    self.status = "heating"
                elif self.hold and self.hold.get("remaining_s"):
                    self.status = "waiting"
                else:
                    self.status = "idle"
        if self.ispindel and app != "boil":
            self.alarm("fermentation_complete",
                       "gravity stable - fermentation looks complete" if self.fermentation_stable() else None)
            self.check_fg_target()
        elif app == "boil":
            self.alarm("fermentation_complete")
            self.alarm("gravity_target")
            self.alarm("using_ispindel_temp")
            self.alarm("temp_blend_partial")
        self.check_hop_additions()

    async def boil_tick(self):
        """Wort boiler: CH1 kettle temp, Shelly PM4 ch 3 pump / ch 4 element."""
        await self.fridge.set(False, "boil: chamber off")
        await self.heater.set(False, "boil: chamber off")
        kettle = self.temp("fermenter")
        b = self.cfg.c.get("boil") or {}
        stg = self.current_stage()
        sp = float(b.get("setpoint") or 100)
        if stg is not None:
            try:
                t = float(stg[0].get("temp") or 0)
            except (TypeError, ValueError):
                t = 0.0
            if t:
                sp = t
        h = float(b.get("hysteresis") or 0.4)
        mx = float(b.get("max_c") or 108)
        if kettle is None:
            self.alarm("boil_sensor", "CH1 kettle probe down — element off")
            await self.kettle.set(False, "no CH1")
            await self.pump.set(False, "no CH1")
            self.status = "boil: no CH1"
            return
        self.alarm("boil_sensor")
        if kettle >= mx:
            self.alarm("boil_runaway", f"KETTLE {kettle:.1f} ≥ {mx:.0f}°C — element off")
        if "boil_runaway" in self.alarms:
            await self.kettle.set(False, "boil runaway")
            await self.pump.set(False, "boil runaway")
            self.status = "boil: runaway"
            return
        if self.kettle.on:
            want = kettle < sp
        else:
            want = kettle < sp - h
        await self.kettle.set(want, "boil")
        stg = self.current_stage()
        if stg is not None:
            pump_want = bool(stg[0].get("pump"))
        elif b.get("pump_with_heat"):
            pump_want = want
        else:
            pump_want = bool(b.get("pump"))
        await self.pump.set(pump_want, "boil pump")
        self.status = "boiling" if want else ("pump" if pump_want else "boil idle")

    async def run_loop(self):
        nxt_hist = 0
        nxt_shelly = 0
        while True:
            t0 = time.time()
            try:
                await self.tick()
            except Exception:
                log.exception("tick failed")
            if t0 >= nxt_hist:
                self.record()
                nxt_hist = t0 + 120
            if t0 >= nxt_shelly:
                try:
                    await asyncio.get_event_loop().run_in_executor(self.pool, self.probe_shelly)
                except Exception:
                    pass
                nxt_shelly = t0 + 60
            if self.mqtt:
                self.mqtt.publish_state()
            await asyncio.sleep(max(0.2, self.cfg.c["modbus"]["poll_s"] - (time.time() - t0)))

    def iface_addrs(self, iface):
        """All IPv4 addresses on iface, including 169.254 link-local."""
        addrs = []
        try:
            raw = subprocess.check_output(
                ["ip", "-4", "addr", "show", iface], timeout=2, stderr=subprocess.DEVNULL
            ).decode("utf-8", "replace")
        except Exception:
            return addrs
        for line in raw.splitlines():
            line = line.strip()
            if not line.startswith("inet "):
                continue
            cidr = line.split()[1]
            ip, _, pfx = cidr.partition("/")
            addrs.append({
                "ip": ip,
                "prefix": pfx or "",
                "link_local": ip.startswith("169.254."),
            })
        return addrs

    def iface_ipv4(self, iface):
        addrs = self.iface_addrs(iface)
        for a in addrs:
            if not a["link_local"]:
                return a["ip"]
        return addrs[0]["ip"] if addrs else None

    def ethernet_status(self):
        e = self.cfg.c.get("ethernet") or {}
        iface = e.get("iface") or "eth0"
        addrs = self.iface_addrs(iface)
        routable = next((a["ip"] for a in addrs if not a["link_local"]), None)
        link = next((a["ip"] for a in addrs if a["link_local"]), None)
        out = {
            "up": False,
            "ip": routable or link,
            "ips": [a["ip"] for a in addrs],
            "link_local": link,
            "iface": iface,
            "mode": e.get("mode") or "dhcp",
            "address": e.get("address") or "",
            "netmask": e.get("netmask") or "",
            "gateway": e.get("gateway") or "",
        }
        try:
            raw = subprocess.check_output(
                ["ip", "link", "show", iface], timeout=2, stderr=subprocess.DEVNULL
            ).decode("utf-8", "replace")
            if "state UP" in raw or "LOWER_UP" in raw or ",UP," in raw.replace(" ", ","):
                out["up"] = True
        except Exception:
            pass
        if out["ip"]:
            out["up"] = True
        return out

    def wifi_status(self):
        w = self.cfg.c.get("wifi") or {}
        iface = w.get("interface") or "wlan0"
        addrs = self.iface_addrs(iface)
        routable = next((a["ip"] for a in addrs if not a["link_local"]), None)
        link = next((a["ip"] for a in addrs if a["link_local"]), None)
        out = {
            "enabled": bool(w.get("enabled")),
            "ssid": w.get("ssid") or "",
            "associated": False,
            "ip": routable or link,
            "ips": [a["ip"] for a in addrs],
            "link_local": link,
            "state": "off",
        }
        if not out["enabled"]:
            return out
        try:
            linktxt = subprocess.check_output(
                ["iw", "dev", iface, "link"], timeout=2, stderr=subprocess.DEVNULL
            ).decode("utf-8", "replace")
        except Exception:
            linktxt = ""
        if "Not connected" in linktxt or not linktxt.strip():
            out["state"] = "disconnected"
        else:
            out["associated"] = True
            out["state"] = "associated"
            for line in linktxt.splitlines():
                if "SSID:" in line:
                    out["ssid"] = line.split("SSID:", 1)[1].strip() or out["ssid"]
        return out

    def apply_wifi(self):
        """Write wpa_supplicant.conf from config (Joe typed SSID/PSK on the web page)."""
        w = self.cfg.c.get("wifi") or {}
        ssid = (w.get("ssid") or "").strip()
        psk = w.get("password") or ""
        path = w.get("conf_path") or "/data/wpa_supplicant.conf"
        iface = w.get("interface") or "wlan0"
        if not w.get("enabled") or not ssid or not psk or psk == "********":
            return
        esc_s = ssid.replace("\\", "\\\\").replace('"', '\\"')
        esc_p = psk.replace("\\", "\\\\").replace('"', '\\"')
        body = (
            "ctrl_interface=/var/run/wpa_supplicant\n"
            "update_config=1\n"
            "network={\n"
            f'    ssid="{esc_s}"\n'
            f'    psk="{esc_p}"\n'
            "    key_mgmt=WPA-PSK\n"
            "}\n"
        )
        written = []
        for p in (path, "/userdata/wpa_supplicant.conf", "/etc/wpa_supplicant.conf"):
            try:
                d = os.path.dirname(p)
                if d:
                    os.makedirs(d, exist_ok=True)
                tmp = p + ".tmp"
                with open(tmp, "w") as f:
                    f.write(body)
                os.replace(tmp, p)
                written.append(p)
            except OSError as e:
                log.warning("wifi conf %s: %s", p, e)
        if not written:
            log.warning("wifi: could not write wpa_supplicant.conf")
            return
        log.info("wifi: wrote %s", written)
        r = subprocess.run(
            ["wpa_cli", "-i", iface, "reconfigure"],
            timeout=5, capture_output=True, text=True
        )
        if r.returncode != 0:
            for cmd in (
                ["/etc/init.d/S26wifi", "restart"],
                ["killall", "wpa_supplicant"],
            ):
                try:
                    subprocess.run(cmd, timeout=8, capture_output=True)
                except Exception:
                    pass
            try:
                subprocess.Popen(
                    ["wpa_supplicant", "-B", "-i", iface, "-c", written[0]],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except Exception as e:
                log.warning("wifi start: %s", e)
        pid = "/var/run/udhcpc.wlan0.pid"
        try:
            subprocess.Popen(
                ["udhcpc", "-i", iface, "-b", "-S", "-p", pid],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except Exception as e:
            log.warning("wifi dhcp: %s", e)

    def _netmask_prefix(self, mask):
        try:
            parts = [int(x) for x in str(mask).split(".")]
            if len(parts) == 4:
                return "".join(f"{x:08b}" for x in parts).count("1")
        except (TypeError, ValueError):
            pass
        return 24

    def apply_ethernet(self):
        """Apply DHCP or static IPv4 on eth0. Never takes the link down."""
        e = self.cfg.c.get("ethernet") or {}
        iface = e.get("iface") or "eth0"
        mode = (e.get("mode") or "dhcp").lower()
        env = os.path.join(self.data_dir, "ethernet.env")
        try:
            os.makedirs(self.data_dir, exist_ok=True)
            with open(env + ".tmp", "w") as f:
                f.write(f"MODE={mode}\n")
                f.write(f"ADDRESS={e.get('address') or ''}\n")
                f.write(f"NETMASK={e.get('netmask') or '255.255.255.0'}\n")
                f.write(f"GATEWAY={e.get('gateway') or ''}\n")
            os.replace(env + ".tmp", env)
        except OSError as err:
            log.warning("ethernet.env: %s", err)
        pid = "/var/run/udhcpc.eth0.pid"
        if mode != "static":
            try:
                subprocess.Popen(
                    ["udhcpc", "-i", iface, "-b", "-S", "-p", pid],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            except Exception as err:
                log.warning("eth dhcp: %s", err)
            log.info("ethernet: dhcp on %s", iface)
            return
        addr = (e.get("address") or "").strip()
        if not addr:
            log.warning("ethernet: static requested but no address")
            return
        pfx = self._netmask_prefix(e.get("netmask") or "255.255.255.0")
        gw = (e.get("gateway") or "").strip()
        try:
            if os.path.exists(pid):
                try:
                    os.kill(int(open(pid).read().strip()), 15)
                except (OSError, ValueError):
                    pass
            subprocess.run(["ip", "addr", "flush", "dev", iface], timeout=3, capture_output=True)
            subprocess.run(["ip", "addr", "add", f"{addr}/{pfx}", "dev", iface], timeout=3, capture_output=True)
            subprocess.run(["ip", "link", "set", iface, "up"], timeout=3, capture_output=True)
            if gw:
                subprocess.run(["ip", "route", "replace", "default", "via", gw, "dev", iface],
                               timeout=3, capture_output=True)
            log.info("ethernet: static %s/%s on %s", addr, pfx, iface)
        except Exception as err:
            log.warning("ethernet static: %s", err)

    def snapshot(self):
        c = self.cfg.c
        t, step = self.profile_target()
        extras = self.extras_public()
        snap = {
            "version": VERSION, "ts": time.time(), "uptime_s": int(time.time() - self.started),
            "batch_name": c["batch_name"], "mode": c["mode"], "status": self.status,
            "app": c.get("app") or "chamber", "chamber_mode": c.get("chamber_mode") or "beer",
            "setpoint": c["setpoint"], "effective_setpoint": self.effective_setpoint(),
            "fermenter_temp": self.temp("fermenter"), "chamber_temp": self.temp("chamber"),
            "control_temp": self.control_temp()[0], "control_source": self.control_temp()[1],
            "cooling": self.fridge.on, "heating": self.heater.on,
            "pump": self.pump.on, "kettle": self.kettle.on,
            "fridge_changed_at": self.fridge.changed_at, "heater_changed_at": self.heater.changed_at,
            "pump_changed_at": self.pump.changed_at, "kettle_changed_at": self.kettle.changed_at,
            "dry_run": c["dry_run"],
            "ispindel": self._ispindel_public(),
            "gravity_unit": c["ispindel"]["gravity_unit"],
            "profile": {"running": bool(c["profile"].get("start")), "step": step,
                        "target": round(t, 2) if t is not None else None,
                        "start": c["profile"].get("start")},
            "alarms": self.alarms, "events": list(self.events)[:20],
            "mqtt_connected": bool(self.mqtt and self.mqtt.connected),
            "shelly": dict(getattr(self, "shelly_link", {}) or {}),
            "wifi": self.wifi_status(),
            "ethernet": self.ethernet_status(),
            "hold": self.hold,
            "extras": extras,
            "project": {
                "name": "Mr. Fermi",
                "title": "Temperature Fermentation Chamber Controller",
                "url": PROJECT_URL,
                "version": VERSION,
            },
            "learned": {
                "cool_overshoot": round(self.learned_overshoot()[0], 3),
                "heat_overshoot": round(self.learned_overshoot()[1], 3),
                "cool_n": len(self.cool_overshoots),
                "heat_n": len(self.heat_overshoots),
            },
            "heat_runaway": "heat_runaway" in self.alarms,
            "gravity_target": "gravity_target" in self.alarms,
            "fg_target": float(c.get("fg_target") or (c.get("profile") or {}).get("fg_target") or 0),
            "boil": {
                "setpoint": float((c.get("boil") or {}).get("setpoint") or 100),
                "hysteresis": float((c.get("boil") or {}).get("hysteresis") or 0.4),
                "max_c": float((c.get("boil") or {}).get("max_c") or 108),
                "pump_channel": int((c.get("boil") or {}).get("pump_channel") or 2),
                "heater_channel": int((c.get("boil") or {}).get("heater_channel") or 3),
                "pump": bool((c.get("boil") or {}).get("pump")),
                "sensor_label": (c.get("boil") or {}).get("sensor_label") or "Kettle",
                "pump_label": (c.get("boil") or {}).get("pump_label") or "Pump",
                "element_label": (c.get("boil") or {}).get("element_label") or "Element",
            },
            "fermenter_label": ((c.get("modbus") or {}).get("sensors") or {}).get("fermenter", {}).get("label") or "Fermenter",
            "boil_runaway": "boil_runaway" in self.alarms,
            "hop_addition": "hop_addition" in self.alarms,
            "next_hop": self.next_hop(),
            "boil_remaining_min": (
                None if self.boil_clock_start is None else
                round(self.stages_total_min() - (time.time() - self.boil_clock_start) / 60.0, 1)
            ),
        }
        for e in extras:
            snap[f"{e['id']}_temp"] = e["temp"] if e.get("enabled") else None
        return snap

    def extras_public(self):
        out = []
        for n, s in (self.cfg.c["modbus"].get("sensors") or {}).items():
            if n in ("fermenter", "chamber"):
                continue
            enabled = bool(s.get("enabled", True))
            out.append({
                "id": n,
                "label": s.get("label") or n,
                "enabled": enabled,
                "temp": self.temp(n) if enabled else None,
            })
        return out

    def record(self):
        s = self.snapshot()
        pt = {"ts": int(s["ts"]), "ferm": s["fermenter_temp"], "air": s["chamber_temp"],
              "sp": s["effective_setpoint"], "cool": int(s["cooling"]), "heat": int(s["heating"]),
              "sg": s["ispindel"]["gravity"]}
        for e in s.get("extras") or []:
            if e.get("enabled"):
                pt[e["id"]] = e.get("temp")
        self.history.append(pt)
        try:
            fn = os.path.join(self.data_dir, time.strftime("log-%Y%m%d.csv"))
            new = not os.path.exists(fn)
            with open(fn, "a", newline="") as f:
                w = csv.DictWriter(f, fieldnames=list(pt))
                if new:
                    w.writeheader()
                w.writerow(pt)
        except OSError as e:
            log.warning("csv log failed: %s", e)

    async def shutdown(self):
        self.event("shutdown: switching outlets off")
        for o in (self.fridge, self.heater, self.pump, self.kettle):
            if o.on:
                await o.set(False, "shutdown")


# --------------------------------------------------------------------------- MQTT
class MQTTBridge:
    def __init__(self, ctrl: Controller, loop):
        self.ctrl, self.loop = ctrl, loop
        self.connected = False
        self.last_pub = 0
        self.last_payload = None
        m = ctrl.cfg.c["mqtt"]
        self.base = m["base"]
        self.cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"{self.base}-luckfox")
        if m["user"]:
            self.cli.username_pw_set(m["user"], m["password"] or None)
        self.cli.will_set(f"{self.base}/availability", "offline", retain=True)
        self.cli.on_connect = self.on_connect
        self.cli.on_disconnect = self.on_disconnect
        self.cli.on_message = self.on_message
        self.cli.reconnect_delay_set(2, 60)
        self.cli.connect_async(m["host"], int(m["port"]), keepalive=30)
        self.cli.loop_start()

    def stop(self):
        try:
            self.cli.publish(f"{self.base}/availability", "offline", retain=True)
            self.cli.disconnect()
            self.cli.loop_stop()
        except Exception:
            pass

    def on_connect(self, cli, ud, flags, rc, props=None):
        self.connected = not rc.is_failure if hasattr(rc, "is_failure") else rc == 0
        log.info("mqtt connect: %s", rc)
        if not self.connected:
            return
        cli.publish(f"{self.base}/availability", "online", retain=True)
        cli.subscribe(f"{self.base}/set/#")
        cli.subscribe(self.ctrl.cfg.c["mqtt"]["ispindel_topic"])
        if self.ctrl.cfg.c["mqtt"]["discovery"]:
            self.discovery()

    def on_disconnect(self, *a, **k):
        self.connected = False

    def on_message(self, cli, ud, msg):
        payload = msg.payload.decode(errors="replace").strip()
        self.loop.call_soon_threadsafe(self.handle, msg.topic, payload)

    def handle(self, topic, payload):
        ctrl = self.ctrl
        try:
            if topic.startswith("ispindel/"):
                parts = topic.split("/")
                if len(parts) == 3:
                    ctrl.on_ispindel(parts[1], {parts[2]: payload})
                elif len(parts) == 2:  # some firmwares send JSON on ispindel/<name>
                    ctrl.on_ispindel(parts[1], json.loads(payload))
            elif topic == f"{self.base}/set/setpoint":
                ctrl.cfg.update({"setpoint": float(payload)})
                ctrl.event(f"setpoint {payload} via MQTT")
            elif topic == f"{self.base}/set/boil_setpoint":
                ctrl.cfg.update({"boil": {"setpoint": float(payload)}})
                ctrl.event(f"boil setpoint {payload} via MQTT")
            elif topic == f"{self.base}/set/mode":
                set_mode(ctrl, payload)
                ctrl.event(f"mode {payload} via MQTT")
            self.publish_state(force=True)
        except Exception as e:
            log.warning("mqtt message %s=%r rejected: %s", topic, payload, e)

    def publish_state(self, force=False):
        if not self.connected:
            return
        s = self.ctrl.snapshot()
        s.pop("events", None)
        p = json.dumps(s, sort_keys=True, default=str)
        core = json.dumps({k: s[k] for k in s if k not in ("ts", "uptime_s")}, sort_keys=True, default=str)
        if force or core != self.last_payload or time.time() - self.last_pub > 60:
            self.cli.publish(f"{self.base}/state", p, retain=True)
            hr = "ON" if "heat_runaway" in (s.get("alarms") or {}) else "OFF"
            self.cli.publish(f"{self.base}/alarm/heat_runaway", hr, retain=True)
            gt = "ON" if "gravity_target" in (s.get("alarms") or {}) else "OFF"
            self.cli.publish(f"{self.base}/alarm/gravity_target", gt, retain=True)
            br = "ON" if "boil_runaway" in (s.get("alarms") or {}) else "OFF"
            self.cli.publish(f"{self.base}/alarm/boil_runaway", br, retain=True)
            hp = "ON" if "hop_addition" in (s.get("alarms") or {}) else "OFF"
            self.cli.publish(f"{self.base}/alarm/hop_addition", hp, retain=True)
            self.last_payload, self.last_pub = core, time.time()

    def discovery(self):
        b = self.base
        dev = {"identifiers": [f"{b}_luckfox"], "name": "Fermenter", "manufacturer": "DIY",
               "model": "Mr. Fermi fermenter", "sw_version": VERSION}
        common = {"availability_topic": f"{b}/availability", "state_topic": f"{b}/state", "device": dev}
        ents = [
            ("sensor", "fermenter_temp", {"name": "Fermenter temperature", "device_class": "temperature",
             "unit_of_measurement": "°C", "state_class": "measurement",
             "value_template": "{{ value_json.fermenter_temp }}"}),
            ("sensor", "control_temp", {"name": "Measuring temperature", "device_class": "temperature",
             "unit_of_measurement": "°C", "state_class": "measurement",
             "value_template": "{{ value_json.control_temp }}"}),
            ("sensor", "chamber_temp", {"name": "Chamber air temperature", "device_class": "temperature",
             "unit_of_measurement": "°C", "state_class": "measurement",
             "value_template": "{{ value_json.chamber_temp }}"}),
            ("sensor", "target_temp", {"name": "Target temperature", "device_class": "temperature",
             "unit_of_measurement": "°C", "value_template": "{{ value_json.effective_setpoint }}"}),
            ("sensor", "status", {"name": "Status", "icon": "mdi:beer", "value_template": "{{ value_json.status }}"}),
            ("sensor", "gravity", {"name": "Gravity", "icon": "mdi:water-percent", "state_class": "measurement",
             "value_template": "{{ value_json.ispindel.gravity }}"}),
            ("sensor", "alarms", {"name": "Alarms", "icon": "mdi:alert",
             "value_template": "{{ value_json.alarms | length }}",
             "json_attributes_topic": f"{b}/state", "json_attributes_template": "{{ value_json.alarms | tojson }}"}),
            ("binary_sensor", "cooling", {"name": "Cooling", "icon": "mdi:snowflake",
             "value_template": "{{ 'ON' if value_json.cooling else 'OFF' }}"}),
            ("binary_sensor", "heating", {"name": "Heating", "icon": "mdi:fire",
             "value_template": "{{ 'ON' if value_json.heating else 'OFF' }}"}),
            ("binary_sensor", "complete", {"name": "Fermentation complete",
             "value_template": "{{ 'ON' if 'fermentation_complete' in value_json.alarms else 'OFF' }}"}),
            ("binary_sensor", "heat_runaway", {"name": "Heat thermal runaway", "device_class": "problem",
             "icon": "mdi:fire-alert",
             "state_topic": f"{b}/alarm/heat_runaway",
             "payload_on": "ON", "payload_off": "OFF"}),
            ("binary_sensor", "gravity_target", {"name": "Gravity at target", "device_class": "problem",
             "icon": "mdi:water-check",
             "state_topic": f"{b}/alarm/gravity_target",
             "payload_on": "ON", "payload_off": "OFF"}),
            ("number", "setpoint", {"name": "Setpoint", "min": -2, "max": 35, "step": 0.1, "mode": "box",
             "unit_of_measurement": "°C", "command_topic": f"{b}/set/setpoint",
             "value_template": "{{ value_json.setpoint }}"}),
            ("select", "mode", {"name": "Mode", "options": list(MODES), "command_topic": f"{b}/set/mode",
             "value_template": "{{ value_json.mode }}"}),
            ("binary_sensor", "pump", {"name": "Wort pump",
             "value_template": "{{ 'ON' if value_json.pump else 'OFF' }}"}),
            ("binary_sensor", "kettle", {"name": "Wort element",
             "value_template": "{{ 'ON' if value_json.kettle else 'OFF' }}"}),
            ("number", "boil_setpoint", {"name": "Boil setpoint", "min": 20, "max": 110, "step": 0.5, "mode": "box",
             "unit_of_measurement": "°C", "command_topic": f"{b}/set/boil_setpoint",
             "value_template": "{{ value_json.boil.setpoint }}"}),
            ("binary_sensor", "boil_runaway", {"name": "Boil thermal runaway", "device_class": "problem",
             "icon": "mdi:fire-alert",
             "state_topic": f"{b}/alarm/boil_runaway",
             "payload_on": "ON", "payload_off": "OFF"}),
            ("binary_sensor", "hop_addition", {"name": "Staged timer", "device_class": "problem",
             "icon": "mdi:timer",
             "state_topic": f"{b}/alarm/hop_addition",
             "payload_on": "ON", "payload_off": "OFF"}),
        ]
        for e in self.ctrl.extras_public():
            if not e.get("enabled"):
                continue
            oid = e["id"]
            ents.append(("sensor", oid, {
                "name": f"{e['label']} temperature", "device_class": "temperature",
                "unit_of_measurement": "°C", "state_class": "measurement",
                "value_template": "{{ value_json." + oid + "_temp }}",
            }))
        for comp, oid, cfg in ents:
            payload = dict(common, unique_id=f"{b}_{oid}", object_id=f"{b}_{oid}", **cfg)
            self.cli.publish(f"homeassistant/{comp}/{b}/{oid}/config", json.dumps(payload), retain=True)


def set_mode(ctrl, mode):
    mode = mode.strip().lower()
    patch = {"mode": mode}
    if mode in CHAMBER_MODES:
        patch["app"] = "chamber"
        patch["chamber_mode"] = mode
    elif mode == "boil":
        patch["app"] = "boil"
    if mode == "profile" and not ctrl.cfg.c["profile"].get("start"):
        patch["profile"] = {"start": time.time()}
        ctrl.hop_fired = {k for k in ctrl.hop_fired if not str(k).startswith("p")}
    if mode != "boil" and (ctrl.cfg.c.get("app") or "chamber") != "boil" and ctrl.boil_clock_start is not None:
        ctrl.boil_clock_start = None
        ctrl.save_state()
    ctrl.cfg.update(patch)


async def isolate_plant(ctrl, app):
    """Mutually exclusive: chamber fridge/heater XOR boiler pump/element."""
    if app == "boil":
        await ctrl.fridge.set(False, "mutex: chamber off")
        await ctrl.heater.set(False, "mutex: chamber off")
    else:
        await ctrl.pump.set(False, "mutex: boiler off")
        await ctrl.kettle.set(False, "mutex: boiler off")
        if ctrl.boil_clock_start is not None:
            ctrl.boil_clock_start = None
            ctrl.save_state()


def set_app(ctrl, app):
    app = "boil" if str(app).strip().lower() == "boil" else "chamber"
    if app == "boil":
        ctrl.cfg.update({"app": "boil", "mode": "boil"})
    else:
        prev = ctrl.cfg.c.get("chamber_mode") or "beer"
        if prev not in CHAMBER_MODES:
            prev = "beer"
        ctrl.cfg.update({"app": "chamber", "mode": prev})
        if ctrl.boil_clock_start is not None:
            ctrl.boil_clock_start = None
            ctrl.save_state()


# --------------------------------------------------------------------------- Web
def make_app(ctrl: Controller):
    @web.middleware
    async def auth(request, handler):
        pw = ctrl.cfg.c["web"]["password"]
        local = request.remote in ("127.0.0.1", "::1")
        if pw and not local and request.path != "/ispindel":
            import base64
            hdr = request.headers.get("Authorization", "")
            ok = False
            if hdr.startswith("Basic "):
                try:
                    ok = base64.b64decode(hdr[6:]).decode().split(":", 1)[1] == pw
                except Exception:
                    ok = False
            if not ok:
                return web.Response(status=401, headers={"WWW-Authenticate": 'Basic realm="fermenter"'})
        return await handler(request)

    async def index(request):
        return web.FileResponse(os.path.join(HERE, "web", "index.html"))

    async def status(request):
        return web.json_response(ctrl.snapshot())

    async def history(request):
        hours = float(request.query.get("hours", 24))
        cut = time.time() - hours * 3600
        return web.json_response([p for p in ctrl.history if p["ts"] >= cut])

    async def get_config(request):
        return web.json_response(ctrl.cfg.public())

    async def post_config(request):
        try:
            patch = await request.json()
            for k in ("dry_run",):
                if k in patch and patch[k] != ctrl.cfg.c[k]:
                    ctrl.event(f"{k} -> {patch[k]}")
            ctrl.cfg.update(patch)
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)
        if any(k in patch for k in ("mqtt",)):
            restart_mqtt(ctrl)
        if "wifi" in patch:
            try:
                ctrl.apply_wifi()
            except Exception:
                log.exception("wifi apply failed")
        if "ethernet" in patch:
            try:
                ctrl.apply_ethernet()
            except Exception:
                log.exception("ethernet apply failed")
        if "relays" in patch:
            try:
                await asyncio.get_event_loop().run_in_executor(ctrl.pool, ctrl.probe_shelly)
            except Exception:
                pass
        return web.json_response(ctrl.cfg.public())

    async def post_control(request):
        """{"setpoint":18.5} {"mode":"beer"} {"profile":"start"|"stop"}"""
        try:
            d = await request.json()
            if d.get("shelly_ping"):
                await asyncio.get_event_loop().run_in_executor(ctrl.pool, ctrl.probe_shelly)
                return web.json_response(ctrl.snapshot())
            if "setpoint" in d:
                ctrl.cfg.update({"setpoint": float(d["setpoint"])})
            if "fg_target" in d:
                ctrl.cfg.update({"fg_target": float(d["fg_target"])})
            if "mode" in d:
                set_mode(ctrl, d["mode"])
            if "app" in d:
                set_app(ctrl, d["app"])
            plant = ctrl.cfg.c.get("app") or "chamber"
            if "app" in d or "mode" in d:
                await isolate_plant(ctrl, plant)
            if plant != "boil" and d.get("pump"):
                return web.json_response({"error": "wort boiler is locked while the fermentation chamber is on"}, status=400)
            if plant == "boil" and d.get("profile") == "start":
                return web.json_response({"error": "chamber is locked while the wort boiler is on"}, status=400)
            if "boil_setpoint" in d:
                ctrl.cfg.update({"boil": {"setpoint": float(d["boil_setpoint"])}})
            if "pump" in d:
                ctrl.cfg.update({"boil": {"pump": bool(d["pump"])}})
                if plant == "boil":
                    await ctrl.pump.set(bool(d["pump"]), "manual pump")
            if d.get("profile") == "start":
                set_app(ctrl, "chamber")
                await isolate_plant(ctrl, "chamber")
                ctrl.hop_fired = {k for k in ctrl.hop_fired if not str(k).startswith("p")}
                ctrl.cfg.update({"profile": {"start": time.time()}, "mode": "profile", "app": "chamber", "chamber_mode": "profile"})
            elif d.get("profile") == "stop":
                ctrl.cfg.update({"profile": {"start": None}})
            if d.get("boil_timer") == "start":
                if plant != "boil":
                    return web.json_response({"error": "wort boiler is locked while the fermentation chamber is on"}, status=400)
                ctrl.boil_clock_start = time.time()
                ctrl.hop_fired = {k for k in ctrl.hop_fired if not str(k).startswith("b")}
                ctrl.save_state()
            elif d.get("boil_timer") == "stop":
                ctrl.boil_clock_start = None
                ctrl.save_state()
            ctrl.event(f"control: {d}")
        except Exception as e:
            return web.json_response({"error": str(e)}, status=400)
        if ctrl.mqtt:
            ctrl.mqtt.publish_state(force=True)
        return web.json_response(ctrl.snapshot())

    async def post_manual(request):
        """Manual mode only: {"outlet":"fridge","on":true}"""
        d = await request.json()
        if (ctrl.cfg.c.get("app") or "chamber") == "boil":
            return web.json_response({"error": "chamber is locked while the wort boiler is on"}, status=400)
        if ctrl.cfg.c["mode"] != "manual":
            return web.json_response({"error": "switch to manual mode first"}, status=400)
        o = ctrl.fridge if d.get("outlet") == "fridge" else ctrl.heater
        other = ctrl.heater if o is ctrl.fridge else ctrl.fridge
        if d.get("on") and other.on:
            return web.json_response({"error": f"interlock: {other.name} is on"}, status=400)
        if o is ctrl.fridge and d.get("on"):
            wait = ctrl.cfg.c["comp_min_off_s"] - (time.time() - o.off_since)
            if wait > 0:
                return web.json_response({"error": f"compressor rest: wait {int(wait)}s"}, status=400)
        ok = await o.set(bool(d.get("on")), "manual")
        if not ok:
            err = (getattr(ctrl, "shelly_link", None) or {}).get("error") or "Shelly did not switch"
            return web.json_response({"error": err}, status=502)
        return web.json_response(ctrl.snapshot())

    async def post_resync(request):
        """Tell software the REAL outlet state (look at the STI-PC LEDs)."""
        d = await request.json()
        o = ctrl.fridge if d.get("outlet") == "fridge" else ctrl.heater
        o.mark(bool(d.get("on")))
        ctrl.alarm(f"{o.name}_no_effect")
        ctrl.event(f"resync: {o.name} is actually {'ON' if o.on else 'OFF'}")
        return web.json_response(ctrl.snapshot())

    async def post_clear(request):
        for k in list(ctrl.alarms):
            if k.endswith("_stuck_on") or k.endswith("_no_effect") or k in ("heat_runaway", "gravity_target", "boil_runaway", "hop_addition"):
                ctrl.alarm(k)
        return web.json_response(ctrl.snapshot())

    async def post_ispindel(request):
        try:
            d = await request.json()
        except Exception:
            d = dict(await request.post())
        ctrl.on_ispindel(str(d.get("name", "iSpindel")), d)
        return web.json_response({"ok": True})

    async def post_restart(request):
        ctrl.event("software reset requested")

        async def _go():
            await asyncio.sleep(0.4)
            try:
                await ctrl.shutdown()
            except Exception:
                pass
            os._exit(0)

        asyncio.create_task(_go())
        return web.json_response({"ok": True, "restarting": True})

    async def post_factory(request):
        try:
            d = await request.json()
        except Exception:
            d = {}
        pin = str(d.get("pin") or "")
        if pin != FACTORY_PIN:
            return web.json_response({"error": "wrong passcode"}, status=403)
        ctrl.event("factory reset")
        try:
            await ctrl.shutdown()
        except Exception:
            pass
        try:
            os.remove(os.path.join(ctrl.data_dir, "state.json"))
        except OSError:
            pass
        ctrl.cfg.c = copy.deepcopy(DEFAULTS)
        ctrl.cfg.c["data_dir"] = ctrl.data_dir
        ctrl.cfg.save()

        async def _go():
            await asyncio.sleep(0.4)
            os._exit(0)

        asyncio.create_task(_go())
        return web.json_response({"ok": True, "factory_reset": True, "restarting": True})

    async def download_log(request):
        files = sorted(f for f in os.listdir(ctrl.data_dir) if f.startswith("log-"))
        return web.json_response(files)

    app = web.Application(middlewares=[auth])
    app.add_routes([
        web.get("/", index), web.get("/api/status", status), web.get("/api/history", history),
        web.get("/api/config", get_config), web.post("/api/config", post_config),
        web.post("/api/control", post_control), web.post("/api/manual", post_manual),
        web.post("/api/resync", post_resync), web.post("/api/alarms/clear", post_clear), web.post("/ispindel", post_ispindel),
        web.post("/api/restart", post_restart), web.post("/api/factory_reset", post_factory),
        web.get("/api/logs", download_log),
    ])
    app.router.add_static("/logs/", ctrl.data_dir, show_index=False)

    if ctrl.sim:  # test hooks, simulator only
        async def sim_hook(request):
            d = await request.json()
            if "miss" in d:
                ctrl.sim.miss_next(d["miss"])
            if "fail" in d:
                ctrl.sim.fail = set(d["fail"])
            if "outlet" in d:  # simulate someone pressing the STI-PC button by hand
                ctrl.sim.outlet[d["outlet"]] = not ctrl.sim.outlet[d["outlet"]]
            return web.json_response({"real": ctrl.sim.outlet, "air": ctrl.sim.air, "beer": ctrl.sim.beer})
        app.router.add_post("/api/sim", sim_hook)
    return app


def restart_mqtt(ctrl):
    if ctrl.mqtt:
        ctrl.mqtt.stop()
        ctrl.mqtt = None
    if ctrl.cfg.c["mqtt"]["enabled"] and mqtt is not None:
        ctrl.mqtt = MQTTBridge(ctrl, asyncio.get_running_loop())


# --------------------------------------------------------------------------- main
async def amain(args):
    cfg = Config(args.config)
    if args.data_dir:
        cfg.c["data_dir"] = args.data_dir
    validate(cfg.c)
    sim = None
    if args.sim:
        from sim import Simulator
        sim = Simulator(cfg)
    ctrl = Controller(cfg, sim)
    if sim:
        sim.attach(ctrl)
    restart_mqtt(ctrl)
    app = make_app(ctrl)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", args.port or cfg.c["web"]["port"]).start()
    ctrl.event(f"started v{VERSION} dry_run={cfg.c['dry_run']} mode={cfg.c['mode']}")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for s in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(s, stop.set)
    task = asyncio.create_task(ctrl.run_loop())
    await stop.wait()
    task.cancel()
    await ctrl.shutdown()
    if ctrl.mqtt:
        ctrl.mqtt.stop()
    await runner.cleanup()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="/userdata/fermenter/config.json")
    ap.add_argument("--data-dir")
    ap.add_argument("--port", type=int)
    ap.add_argument("--sim", action="store_true", help="simulated chamber + STI-PC (no hardware)")
    ap.add_argument("-v", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.v else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(amain(args))


if __name__ == "__main__":
    main()
