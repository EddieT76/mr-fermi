#!/usr/bin/env python3
"""720x720 fermenter glass for Luckfox Pico 86-Panel (fb0 + GT911). Q-SYS removed."""
from __future__ import annotations

import json
import mmap
import os
import select
import struct
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 720, 720
STRIDE = 2880
FB_SIZE = H * STRIDE
EV_KEY, EV_ABS, EV_SYN = 1, 3, 0
ABS_X, ABS_Y, ABS_MT_X, ABS_MT_Y = 0, 1, 53, 54
BTN_TOUCH, BTN_LEFT = 330, 272
SYN_REPORT = 0
LONG_MS = 0.85

BG = (11, 14, 20)
CARD = (22, 30, 44)
CARD2 = (32, 44, 62)
ACCENT = (61, 139, 255)
TEXT = (236, 241, 248)
MUTED = (140, 152, 168)
RED = (220, 70, 70)
ORANGE = (232, 140, 48)
ICE = (120, 190, 230)
FERM_API = "http://127.0.0.1:8080"
HERE = Path(__file__).resolve().parent
IDLE_S = float(os.environ.get("FERM_SS_S", "180"))  # 0 = never blank


def font(size, bold=False):
    names = [
        HERE / ("NotoSans-Bold.ttf" if bold else "NotoSans-Regular.ttf"),
        Path("/usr/share/fonts/noto/NotoSans-Bold.ttf" if bold else "/usr/share/fonts/noto/NotoSans-Regular.ttf"),
    ]
    for n in names:
        if n.is_file():
            try:
                return ImageFont.truetype(str(n), size)
            except Exception:
                continue
    return ImageFont.load_default()


def fmt_temp(v):
    if v is None:
        return "--.-"
    try:
        return f"{float(v):.1f}"
    except (TypeError, ValueError):
        return "--.-"


def fmt_age(ts, max_age=2700):
    if ts is None:
        return "--", True
    try:
        age = max(0, time.time() - float(ts))
    except (TypeError, ValueError):
        return "--", True
    stale = age > max_age
    if age < 60:
        return f"{int(age)} s ago", stale
    if age < 3600:
        return f"{int(age // 60)} min ago", stale
    return f"{age / 3600:.1f} h ago", stale


class Panel:
    def __init__(self):
        self.f_title = font(32, True)
        self.f_h = font(22, True)
        self.f_btn = font(26, True)
        self.f_sm = font(20, False)
        self.f_vol = font(32, True)
        self.f_huge = font(72, True)
        self.ferm = {}
        self.ferm_hist = []
        self.ferm_ok = False
        self.ferm_err = ""
        self.toast = ""
        self.toast_until = 0.0
        self.last_ferm = 0.0
        self.last_hist = 0.0
        self.dirty = True
        self._snap = None
        self.tx = self.ty = 0
        self.down = False
        self.press_t = 0.0
        self.press_name = ""
        self.confirm = None
        self.rects = {}
        self.img = Image.new("RGB", (W, H), BG)
        self.draw = ImageDraw.Draw(self.img)
        self.fb = None
        self.fb_fd = None
        self.ev_fd = None
        self.last_input = time.time()
        self.saver_on = False
        self.bl_path = None
        self.bl_on = 100
        self.layout()

    def open_hw(self):
        self.fb_fd = os.open("/dev/fb0", os.O_RDWR)
        self.fb = mmap.mmap(self.fb_fd, FB_SIZE, mmap.MAP_SHARED, mmap.PROT_WRITE | mmap.PROT_READ)
        self.ev_fd = os.open("/dev/input/event0", os.O_RDONLY | os.O_NONBLOCK)
        self._init_bl()

    def _init_bl(self):
        root = Path("/sys/class/backlight")
        if not root.is_dir():
            return
        for p in sorted(root.glob("*/brightness")):
            self.bl_path = p
            try:
                mx = int((p.parent / "max_brightness").read_text().strip() or "100")
            except Exception:
                mx = 100
            try:
                cur = int(p.read_text().strip() or "0")
            except Exception:
                cur = 0
            self.bl_on = cur if cur > 0 else mx
            print("backlight", p, "on=", self.bl_on, flush=True)
            return

    def _set_bl(self, on):
        if self.bl_path is None:
            return
        try:
            self.bl_path.write_text(str(self.bl_on if on else 0))
        except Exception:
            pass
        bp = self.bl_path.parent / "bl_power"
        if bp.is_file():
            try:
                bp.write_text("0" if on else "4")
            except Exception:
                pass

    def sleep_screen(self):
        if self.saver_on:
            return
        self.saver_on = True
        if self.fb is not None:
            self.fb[:FB_SIZE] = b"\x00" * FB_SIZE
        self._set_bl(False)

    def wake_screen(self):
        self.last_input = time.time()
        if not self.saver_on:
            return
        self.saver_on = False
        self._set_bl(True)
        self.dirty = True

    def blit(self):
        if self.fb is not None:
            self.fb[:FB_SIZE] = self.img.tobytes("raw", "BGRX")

    def rrect(self, xy, fill, radius=16):
        self.draw.rounded_rectangle(xy, radius=radius, fill=fill)

    def text_c(self, box, text, fnt, fill=TEXT):
        x0, y0, x1, y1 = box
        bb = self.draw.textbbox((0, 0), text, font=fnt)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        self.draw.text((x0 + (x1 - x0 - tw) / 2, y0 + (y1 - y0 - th) / 2 - bb[1]), text, font=fnt, fill=fill)

    def layout(self):
        self.rects["alarm"] = (24, 88, 696, 136)
        self.rects["prof_start"] = (480, 16, 580, 76)
        self.rects["prof_stop"] = (592, 16, 696, 76)
        self.rects["minus"] = (24, 392, 140, 476)
        self.rects["plus"] = (580, 392, 696, 476)
        self.rects["sp"] = (156, 392, 564, 476)
        self.rects["cool"] = (24, 492, 348, 560)
        self.rects["heat"] = (372, 492, 696, 560)
        mw = (720 - 48 - 3 * 12) / 4
        for i, name in enumerate(("off", "beer", "chamber", "manual")):
            x0 = 24 + i * (mw + 12)
            self.rects[f"mode_{name}"] = (x0, 636, x0 + mw, 704)
        self.rects["c_on"] = (80, 340, 340, 430)
        self.rects["c_off"] = (380, 340, 640, 430)
        self.rects["c_cancel"] = (180, 450, 540, 530)

    def hit(self, name, x, y):
        box = self.rects.get(name)
        if not box:
            return False
        x0, y0, x1, y1 = box
        return x0 <= x <= x1 and y0 <= y <= y1

    def show_toast(self, msg):
        self.toast = str(msg or "")[:80]
        self.toast_until = time.time() + 3
        self.dirty = True

    def http(self, method, path, body=None):
        data = None
        headers = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(FERM_API + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=0.7) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            try:
                err = json.loads(e.read().decode("utf-8")).get("error") or str(e)
            except Exception:
                err = str(e)
            self.show_toast(err)
            return None
        except Exception as e:
            if self.ferm_ok or self.ferm_err != str(e):
                self.dirty = True
            self.ferm_ok = False
            self.ferm_err = str(e)
            return None

    def poll(self, force=False):
        now = time.time()
        if force or now - self.last_ferm > 1.0:
            self.last_ferm = now
            st = self.http("GET", "/api/status")
            if st is not None:
                self.ferm = st
                self.ferm_ok = True
                self.ferm_err = ""
                isp = st.get("ispindel") or {}
                snap = (
                    st.get("version"),
                    st.get("mode"),
                    st.get("status"),
                    st.get("batch_name"),
                    st.get("dry_run"),
                    st.get("setpoint"),
                    st.get("effective_setpoint"),
                    st.get("fermenter_temp"),
                    st.get("control_temp"),
                    st.get("control_source"),
                    st.get("chamber_temp"),
                    st.get("cooling"),
                    st.get("heating"),
                    tuple(sorted((st.get("alarms") or {}).items())),
                    bool((st.get("profile") or {}).get("running")),
                    isp.get("name"),
                    isp.get("gravity"),
                    isp.get("temperature"),
                    isp.get("battery"),
                    None if isp.get("ts") is None else int(float(isp.get("ts")) // 60),
                    (st.get("wifi") or {}).get("associated"),
                    (st.get("wifi") or {}).get("ip"),
                    (st.get("ethernet") or {}).get("up"),
                    (st.get("ethernet") or {}).get("ip"),
                    (st.get("hold") or {}).get("reason"),
                    int((st.get("hold") or {}).get("remaining_s") or 0) // 60,
                    tuple(
                        (e.get("id"), e.get("label"), e.get("enabled"), e.get("temp"))
                        for e in (st.get("extras") or [])
                    ),
                )
                if snap != self._snap:
                    prev_al = None if self._snap is None else self._snap[13]
                    self._snap = snap
                    self.dirty = True
                    if self.saver_on and snap[13] and snap[13] != prev_al:
                        self.wake_screen()
        if force or now - self.last_hist > 8:
            self.last_hist = now
            hist = self.http("GET", "/api/history?hours=24")
            if isinstance(hist, list) and hist != self.ferm_hist:
                self.ferm_hist = hist
                self.dirty = True

    def draw_wifi(self, x, y, on):
        col = ACCENT if on else MUTED
        d = self.draw
        cx, cy = x + 16, y + 28
        d.ellipse((cx - 3, cy - 3, cx + 3, cy + 3), fill=col)
        for r in (9, 15, 21):
            d.arc((cx - r, cy - r, cx + r, cy + r), 220, 320, fill=col, width=2)

    def draw_eth(self, x, y, on):
        col = ACCENT if on else MUTED
        d = self.draw
        d.rounded_rectangle((x + 4, y + 6, x + 28, y + 20), radius=3, outline=col, width=2)
        d.rectangle((x + 10, y + 20, x + 22, y + 26), fill=col)
        for px in (x + 12, x + 16, x + 20):
            d.line((px, y + 26, px, y + 32), fill=col, width=2)

    def paint(self):
        d = self.draw
        st = self.ferm or {}
        d.rectangle((0, 0, W, H), fill=BG)
        name = (st.get("batch_name") or "FERMENTER")[:16]
        d.text((24, 18), name, font=self.f_title, fill=TEXT)
        wifi = st.get("wifi") or {}
        eth = st.get("ethernet") or {}
        self.draw_wifi(368, 12, bool(wifi.get("associated") or wifi.get("ip")))
        self.draw_eth(412, 12, bool(eth.get("up") or eth.get("ip")))
        running = bool((st.get("profile") or {}).get("running"))
        self.rrect(self.rects["prof_start"], ACCENT if running else CARD, radius=14)
        self.rrect(self.rects["prof_stop"], CARD2, radius=14)
        self.text_c(self.rects["prof_start"], "START", self.f_sm)
        self.text_c(self.rects["prof_stop"], "STOP", self.f_sm)
        if st.get("dry_run"):
            self.rrect((24, 56, 170, 84), ORANGE, radius=10)
            self.text_c((24, 56, 170, 84), "DRY RUN", self.f_sm)
            d.text((186, 58), st.get("status") or "off", font=self.f_sm, fill=MUTED)
        else:
            d.text((24, 58), st.get("status") or "off", font=self.f_sm, fill=MUTED)
        hold = st.get("hold") or {}
        if hold.get("reason") and not (st.get("alarms") or {}):
            rs = int(hold.get("remaining_s") or 0)
            ht = str(hold.get("reason"))[:32]
            if rs > 0:
                ht = f"{ht}  {max(1, (rs + 59) // 60)} min"
            self.rrect(self.rects["alarm"], CARD2, radius=12)
            self.text_c(self.rects["alarm"], ht, self.f_sm)

        alarms = st.get("alarms") or {}
        if alarms:
            msg = next(iter(alarms.values()))
            self.rrect(self.rects["alarm"], RED, radius=12)
            self.text_c(self.rects["alarm"], str(msg)[:40], self.f_sm)

        meas = st.get("control_temp") if st.get("control_source") in ("average", "ispindel") else st.get("fermenter_temp")
        self.text_c((24, 128, 696, 248), fmt_temp(meas) + "°", self.f_huge)
        src = st.get("control_source") or "probe"
        tag = "AVG °C" if src == "average" else "ISP °C" if src == "ispindel" else "FERM °C"
        d.text((24, 250), tag, font=self.f_h, fill=MUTED)
        air = fmt_temp(st.get("chamber_temp"))
        isp = st.get("ispindel") or {}
        g = isp.get("gravity")
        gtxt = "--" if g is None else f"{float(g):.3f}"
        d.text((24, 292), f"AIR  {air}°", font=self.f_btn, fill=ICE)
        d.text((380, 292), f"SG  {gtxt}", font=self.f_btn, fill=TEXT)
        it = isp.get("temperature")
        itxt = "--.-" if it is None else fmt_temp(it)
        try:
            bat = None if isp.get("battery") is None else float(isp.get("battery"))
        except (TypeError, ValueError):
            bat = None
        btxt = "--" if bat is None else f"{bat:.2f} V"
        bfill = ORANGE if (bat is not None and bat < 3.6) else MUTED
        max_age = 2700
        try:
            max_age = int((st.get("ispindel_max_age_s") or max_age))
        except (TypeError, ValueError):
            pass
        age_txt, stale = fmt_age(isp.get("ts"), max_age)
        extras = [e for e in (st.get("extras") or []) if e.get("enabled")]
        if extras:
            bits = []
            for e in extras[:2]:
                bits.append(f"{str(e.get('label') or e.get('id'))[:8]} {fmt_temp(e.get('temp'))}°")
            d.text((24, 318), "   ".join(bits), font=self.f_sm, fill=MUTED)
            isp_y = 354
        else:
            isp_y = 338
        d.text((24, isp_y), f"iSpindel  {itxt}°", font=self.f_sm, fill=TEXT)
        d.text((300, isp_y), btxt, font=self.f_sm, fill=bfill)
        d.text((470, isp_y), age_txt, font=self.f_sm, fill=MUTED if stale else TEXT)

        self.rrect(self.rects["minus"], CARD, radius=16)
        self.rrect(self.rects["plus"], CARD, radius=16)
        self.rrect(self.rects["sp"], CARD2, radius=16)
        self.text_c(self.rects["minus"], "−", self.f_vol)
        self.text_c(self.rects["plus"], "+", self.f_vol)
        sp = fmt_temp(st.get("effective_setpoint") or st.get("setpoint"))
        self.text_c(self.rects["sp"], f"TARGET  {sp}°", self.f_btn)

        cool = bool(st.get("cooling"))
        heat = bool(st.get("heating"))
        self.rrect(self.rects["cool"], ICE if cool else CARD, radius=16)
        self.rrect(self.rects["heat"], ORANGE if heat else CARD, radius=16)
        self.text_c(self.rects["cool"], "COOL", self.f_btn, TEXT if cool else MUTED)
        self.text_c(self.rects["heat"], "HEAT", self.f_btn, TEXT if heat else MUTED)

        self.rrect((24, 572, 696, 624), CARD, radius=10)
        nums = []
        for p in self.ferm_hist:
            if isinstance(p, dict) and p.get("ferm") is not None:
                try:
                    nums.append(float(p["ferm"]))
                except (TypeError, ValueError):
                    pass
        if len(nums) >= 2:
            lo, hi = min(nums), max(nums)
            if hi - lo < 0.4:
                hi = lo + 0.4
            path = []
            n = len(nums)
            for i, v in enumerate(nums):
                x = 32 + 656 * i / (n - 1)
                y = 620 - 40 * ((v - lo) / (hi - lo))
                path.append((x, y))
            d.line(path, fill=ACCENT, width=3)

        mode = st.get("mode") or "off"
        for name in ("off", "beer", "chamber", "manual"):
            box = self.rects[f"mode_{name}"]
            self.rrect(box, ACCENT if mode == name else CARD, radius=14)
            self.text_c(box, name.upper(), self.f_sm)

        if not self.ferm_ok:
            d.text((24, 100), self.ferm_err or "API offline", font=self.f_sm, fill=RED)

        if self.confirm:
            d.rectangle((0, 0, W, H), fill=(8, 10, 14))
            outlet = self.confirm["outlet"]
            d.text((80, 220), f"RESYNC {outlet.upper()}", font=self.f_title, fill=TEXT)
            d.text((80, 270), "Mark the real outlet state. No pulse.", font=self.f_sm, fill=MUTED)
            self.rrect(self.rects["c_on"], ICE if outlet == "fridge" else ORANGE, radius=16)
            self.rrect(self.rects["c_off"], CARD, radius=16)
            self.rrect(self.rects["c_cancel"], CARD2, radius=16)
            self.text_c(self.rects["c_on"], "MARK ON", self.f_btn)
            self.text_c(self.rects["c_off"], "MARK OFF", self.f_btn)
            self.text_c(self.rects["c_cancel"], "CANCEL", self.f_sm)

        if self.toast and time.time() < self.toast_until:
            self.rrect((40, 640, 680, 704), RED, radius=14)
            self.text_c((40, 640, 680, 704), self.toast[:42], self.f_sm)

        self.blit()
        self.dirty = False

    def on_tap(self, x, y):
        if self.confirm:
            outlet = self.confirm["outlet"]
            if self.hit("c_on", x, y):
                self.http("POST", "/api/resync", {"outlet": outlet, "on": True})
                self.confirm = None
                self.poll(force=True)
                return
            if self.hit("c_off", x, y):
                self.http("POST", "/api/resync", {"outlet": outlet, "on": False})
                self.confirm = None
                self.poll(force=True)
                return
            if self.hit("c_cancel", x, y):
                self.confirm = None
                self.dirty = True
            return
        st = self.ferm or {}
        if self.hit("alarm", x, y) and (st.get("alarms") or {}):
            self.http("POST", "/api/alarms/clear", {})
            self.poll(force=True)
            return
        if self.hit("prof_start", x, y):
            self.http("POST", "/api/control", {"profile": "start"})
            self.poll(force=True)
            return
        if self.hit("prof_stop", x, y):
            self.http("POST", "/api/control", {"profile": "stop"})
            self.poll(force=True)
            return
        if self.hit("minus", x, y) or self.hit("plus", x, y):
            try:
                sp = float(st.get("setpoint") or 18)
            except (TypeError, ValueError):
                sp = 18.0
            delta = 0.5 if self.hit("plus", x, y) else -0.5
            self.http("POST", "/api/control", {"setpoint": round(sp + delta, 1)})
            self.poll(force=True)
            return
        for name in ("off", "beer", "chamber", "manual"):
            if self.hit(f"mode_{name}", x, y):
                self.http("POST", "/api/control", {"mode": name})
                self.poll(force=True)
                return

    def handle_touch(self, data):
        n = len(data) // 16
        ax, ay = self.tx, self.ty
        press = None
        for i in range(n):
            _s, _us, etype, code, value = struct.unpack_from("llHHi", data, i * 16)
            if etype == EV_ABS:
                if code in (ABS_X, ABS_MT_X):
                    ax = value
                elif code in (ABS_Y, ABS_MT_Y):
                    ay = value
            elif etype == EV_KEY and code in (BTN_TOUCH, BTN_LEFT):
                press = value != 0
            elif etype == EV_SYN and code == SYN_REPORT:
                self.tx, self.ty = ax, ay
                if press is True:
                    if self.saver_on:
                        self.wake_screen()
                        self.down = False
                        self.press_name = ""
                        continue
                    self.last_input = time.time()
                    self.down = True
                    self.press_t = time.time()
                    if self.hit("cool", ax, ay):
                        self.press_name = "cool"
                    elif self.hit("heat", ax, ay):
                        self.press_name = "heat"
                    else:
                        self.press_name = ""
                        self.on_tap(ax, ay)
                elif press is False:
                    held = time.time() - self.press_t
                    name = self.press_name
                    self.down = False
                    self.press_name = ""
                    if name and held >= LONG_MS and not self.confirm:
                        self.confirm = {"outlet": "fridge" if name == "cool" else "heater"}
                        self.dirty = True

    def loop(self):
        self.poll(force=True)
        self.paint()
        last = time.time()
        while True:
            r, _, _ = select.select([self.ev_fd], [], [], 0.05)
            if self.ev_fd in r:
                try:
                    blob = os.read(self.ev_fd, 4096)
                    if blob:
                        self.handle_touch(blob)
                except BlockingIOError:
                    pass
            now = time.time()
            if now - last > 0.5:
                last = now
                self.poll()
                if self.toast and now > self.toast_until:
                    self.toast = ""
                    self.dirty = True
                if self.confirm:
                    self.last_input = now
                elif IDLE_S > 0 and not self.saver_on and (now - self.last_input) >= IDLE_S:
                    self.sleep_screen()
            if self.dirty and not self.saver_on:
                self.paint()


def main():
    print("fermenter-glass start idle_s=", IDLE_S, flush=True)
    p = Panel()
    p.open_hw()
    p.loop()


if __name__ == "__main__":
    main()
