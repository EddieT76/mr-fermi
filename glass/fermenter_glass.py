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
FERM_API = os.environ.get("FERM_API", "http://127.0.0.1:8080")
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
        self.page = "main"          # main | info | wifi | eth | kbd | pin | sure
        self.view = "chamber"       # look at chamber | boil without switching plant
        self.sure_kind = ""         # restart | factory
        self.pin_buf = ""
        self.kbd_target = ""
        self.wifi_ssid_edit = ""
        self.wifi_psk_edit = ""
        self.eth_ip_edit = ""
        self.eth_mask_edit = ""
        self.eth_gw_edit = ""
        self.eth_mode_edit = "dhcp"
        self.fg_edit = "0"
        self.mqtt_host_edit = ""
        self.mqtt_user_edit = ""
        self.mqtt_psk_edit = ""
        self.mqtt_on_edit = True
        self.web_psk_edit = ""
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
        self.rects["fg"] = (360, 276, 696, 368)
        self.rects["cool"] = (24, 492, 348, 548)
        self.rects["heat"] = (372, 492, 696, 548)
        mw = (720 - 48 - 3 * 12) / 4
        for i, name in enumerate(("off", "beer", "chamber", "manual")):
            x0 = 24 + i * (mw + 12)
            self.rects[f"mode_{name}"] = (x0, 564, x0 + mw, 624)
        self.rects["app_ferm"] = (24, 636, 348, 704)
        self.rects["app_boil"] = (372, 636, 696, 704)
        self.rects["c_on"] = (80, 340, 340, 430)
        self.rects["c_off"] = (380, 340, 640, 430)
        self.rects["c_cancel"] = (180, 450, 540, 530)
        self.rects["info"] = (300, 16, 360, 76)
        self.rects["helpbtn"] = (244, 16, 292, 76)
        self.rects["back"] = (24, 16, 160, 76)
        self.rects["btn_wifi"] = (24, 400, 348, 468)
        self.rects["btn_eth"] = (372, 400, 696, 468)
        self.rects["btn_mqtt"] = (24, 480, 348, 548)
        self.rects["btn_web"] = (372, 480, 696, 548)
        self.rects["btn_restart"] = (24, 560, 348, 628)
        self.rects["btn_factory"] = (372, 560, 696, 628)
        self.rects["sure_yes"] = (80, 360, 340, 460)
        self.rects["sure_no"] = (380, 360, 640, 460)
        self.rects["wifi_ssid"] = (24, 120, 696, 188)
        self.rects["wifi_psk"] = (24, 210, 696, 278)
        self.rects["wifi_save"] = (24, 300, 348, 378)
        self.rects["eth_dhcp"] = (24, 200, 348, 270)
        self.rects["eth_static"] = (372, 200, 696, 270)
        self.rects["eth_ip"] = (24, 290, 696, 348)
        self.rects["eth_mask"] = (24, 360, 696, 418)
        self.rects["eth_gw"] = (24, 430, 696, 488)
        self.rects["eth_save"] = (24, 510, 348, 588)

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
                    st.get("fg_target"),
                    bool(st.get("gravity_target")),
                    bool(st.get("pump")),
                    bool(st.get("kettle")),
                    (st.get("boil") or {}).get("setpoint"),
                    (st.get("boil") or {}).get("sensor_label"),
                    (st.get("boil") or {}).get("pump_label"),
                    (st.get("boil") or {}).get("element_label"),
                    st.get("app"),
                    getattr(self, "view", None),
                    bool((st.get("shelly") or {}).get("ok")),
                    (st.get("shelly") or {}).get("error"),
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
        if self.page != "main":
            self.paint_info()
            if self.toast and time.time() < self.toast_until:
                self.rrect((40, 640, 680, 704), RED, radius=14)
                self.text_c((40, 640, 680, 704), self.toast[:42], self.f_sm)
            self.blit()
            self.dirty = False
            return
        d.rectangle((0, 0, W, H), fill=BG)
        app_boil = (st.get("app") or st.get("mode") or "") == "boil"
        boil = (self.view or "chamber") == "boil"
        name = ("WORT BOILER" if boil else (st.get("batch_name") or "FERMENTER"))[:16]
        d.text((24, 18), name, font=self.f_title, fill=ORANGE if boil else TEXT)
        wifi = st.get("wifi") or {}
        eth = st.get("ethernet") or {}
        self.draw_wifi(368, 12, bool(wifi.get("associated") or wifi.get("ip")))
        self.draw_eth(412, 12, bool(eth.get("up") or eth.get("ip")))
        self.rrect(self.rects["helpbtn"], CARD2, radius=14)
        self.text_c(self.rects["helpbtn"], "?", self.f_h)
        self.rrect(self.rects["info"], CARD2, radius=14)
        self.text_c(self.rects["info"], "i", self.f_h)
        need_en = boil != app_boil
        if need_en:
            self.rrect(self.rects["prof_start"], ORANGE if boil else ACCENT, radius=14)
            self.rrect(self.rects["prof_stop"], CARD, radius=14)
            self.text_c(self.rects["prof_start"], "ENABLE", self.f_sm)
            self.text_c(self.rects["prof_stop"], "", self.f_sm)
        else:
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
            note = "looking" if need_en else (st.get("status") or "off")
            d.text((24, 58), note, font=self.f_sm, fill=ORANGE if need_en else MUTED)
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

        meas = st.get("fermenter_temp") if boil else (
            st.get("control_temp") if st.get("control_source") in ("average", "ispindel") else st.get("fermenter_temp")
        )
        self.text_c((24, 128, 696, 248), fmt_temp(meas) + "°", self.f_huge)
        src = st.get("control_source") or "probe"
        if boil:
            kl = str((st.get("boil") or {}).get("sensor_label") or "Kettle")
            d.text((24, 250), kl.upper()[:28], font=self.f_h, fill=ORANGE)
            nh = st.get("next_hop") or {}
            left = st.get("boil_remaining_min")
            hop_l = "staged timer: heat to setpoint" if left is None else (
                f"{nh.get('name')} {nh.get('in_min')}m left" if nh.get("name") else "stages done"
            )
            d.text((24, 292), str(hop_l)[:42], font=self.f_sm, fill=TEXT)
            sh = st.get("shelly") or {}
            if sh.get("ok"):
                d.text((24, 318), ("SHELLY  " + str(sh.get("model") or sh.get("host") or "ok"))[:42],
                       font=self.f_sm, fill=ACCENT)
            else:
                d.text((24, 318), ("SHELLY  " + str(sh.get("error") or "offline"))[:42],
                       font=self.f_sm, fill=MUTED)
        else:
            tag = "AVG °C" if src == "average" else "ISP °C" if src == "ispindel" else "FERM °C"
            d.text((24, 250), tag, font=self.f_h, fill=MUTED)
            air = fmt_temp(st.get("chamber_temp"))
            isp = st.get("ispindel") or {}
            g = isp.get("gravity")
            gtxt = "--" if g is None else f"{float(g):.3f}"
            d.text((24, 292), f"AIR  {air}°", font=self.f_btn, fill=ICE)
            d.text((380, 292), f"SG  {gtxt}", font=self.f_btn, fill=TEXT)
        if not boil:
            try:
                fgt = float(st.get("fg_target") or 0)
            except (TypeError, ValueError):
                fgt = 0.0
            fg_on = bool(st.get("gravity_target"))
            fgtxt = "off" if fgt <= 0 else f"{fgt:.3f}"
            d.text((380, 328), f"FG  {fgtxt}", font=self.f_h, fill=ORANGE if fg_on else (ACCENT if fgt > 0 else MUTED))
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
        self.text_c(self.rects["sp"],
                    ("BOIL  " if boil else "TARGET  ") + sp + "°",
                    self.f_btn)

        cool = bool(st.get("cooling"))
        heat = bool(st.get("heating"))
        if boil:
            cool, heat = bool(st.get("pump")), bool(st.get("kettle"))
            self.rrect(self.rects["cool"], ICE if cool else CARD, radius=16)
            self.rrect(self.rects["heat"], ORANGE if heat else CARD, radius=16)
            pl = str((st.get("boil") or {}).get("pump_label") or "PUMP")[:8].upper()
            el = str((st.get("boil") or {}).get("element_label") or "ELEM")[:8].upper()
            self.text_c(self.rects["cool"], pl, self.f_btn, TEXT if cool else MUTED)
            self.text_c(self.rects["heat"], el, self.f_btn, TEXT if heat else MUTED)
        else:
            self.rrect(self.rects["cool"], ICE if cool else CARD, radius=16)
            self.rrect(self.rects["heat"], ORANGE if heat else CARD, radius=16)
            self.text_c(self.rects["cool"], "COOL", self.f_btn, TEXT if cool else MUTED)
            self.text_c(self.rects["heat"], "HEAT", self.f_btn, TEXT if heat else MUTED)

        if not boil:
            mode = st.get("mode") or "off"
            for name in ("off", "beer", "chamber", "manual"):
                box = self.rects[f"mode_{name}"]
                self.rrect(box, ACCENT if mode == name else CARD, radius=14)
                self.text_c(box, name.upper(), self.f_sm)

        self.rrect(self.rects["app_ferm"], ACCENT if not boil else CARD, radius=16)
        self.rrect(self.rects["app_boil"], ORANGE if boil else CARD, radius=16)
        self.text_c(self.rects["app_ferm"], "CHAMBER", self.f_btn, TEXT if not boil else MUTED)
        self.text_c(self.rects["app_boil"], "BOILER", self.f_btn, TEXT if boil else MUTED)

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
        if self.page != "main":
            self.on_info_tap(x, y)
            return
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
        app_boil = (st.get("app") or st.get("mode") or "") == "boil"
        view_boil = (self.view or "chamber") == "boil"
        if self.hit("helpbtn", x, y):
            self.page = "help"
            self.dirty = True
            return
        if self.hit("info", x, y):
            self.open_info()
            return
        if self.hit("alarm", x, y) and (st.get("alarms") or {}):
            self.http("POST", "/api/alarms/clear", {})
            self.poll(force=True)
            return
        if self.hit("prof_start", x, y):
            if view_boil != app_boil:
                self.http("POST", "/api/control", {"app": "boil" if view_boil else "chamber"})
            else:
                self.http("POST", "/api/control", {"profile": "start"})
            self.poll(force=True)
            return
        if self.hit("prof_stop", x, y):
            if view_boil != app_boil:
                return
            self.http("POST", "/api/control", {"profile": "stop"})
            self.poll(force=True)
            return
        if self.hit("fg", x, y) and (st.get("app") or st.get("mode")) != "boil":
            try:
                self.fg_edit = f"{float(st.get('fg_target') or 0):.3f}"
            except (TypeError, ValueError):
                self.fg_edit = "0"
            if self.fg_edit.endswith("000"):
                self.fg_edit = self.fg_edit[:-4] if "." in self.fg_edit else "0"
            self.kbd_target = "fg"
            self.page = "kbd"
            self.dirty = True
            return
        if self.hit("minus", x, y) or self.hit("plus", x, y):
            boil = view_boil
            try:
                if boil:
                    sp = float((st.get("boil") or {}).get("setpoint") or 100)
                else:
                    sp = float(st.get("setpoint") or 18)
            except (TypeError, ValueError):
                sp = 100.0 if boil else 18.0
            delta = 0.5 if self.hit("plus", x, y) else -0.5
            if boil:
                self.http("POST", "/api/control", {"boil_setpoint": round(sp + delta, 1)})
            else:
                self.http("POST", "/api/control", {"setpoint": round(sp + delta, 1)})
            self.poll(force=True)
            return
        if self.hit("cool", x, y) and view_boil:
            if not app_boil:
                self.show_toast("enable boiler first")
                return
            self.http("POST", "/api/control", {"pump": not bool(st.get("pump") or (st.get("boil") or {}).get("pump"))})
            self.poll(force=True)
            return
        if self.hit("app_ferm", x, y):
            self.view = "chamber"
            self.dirty = True
            return
        if self.hit("app_boil", x, y):
            self.view = "boil"
            self.dirty = True
            return
        for name in ("off", "beer", "chamber", "manual"):
            if self.hit(f"mode_{name}", x, y) and (st.get("app") or "") != "boil":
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
                    elif name and held < LONG_MS:
                        st = self.ferm or {}
                        view_boil = (getattr(self, "view", None) or "chamber") == "boil"
                        if view_boil:
                            if name == "cool":
                                if (st.get("app") or "") != "boil":
                                    self.show_toast("enable boiler first")
                                else:
                                    want = not bool(st.get("pump") or (st.get("boil") or {}).get("pump"))
                                    self.http("POST", "/api/control", {"pump": want})
                                    self.show_toast("PUMP " + ("ON" if want else "off"))
                                    self.poll(force=True)
                        elif (st.get("mode") or "") != "manual":
                            self.show_toast("set mode Manual")
                        else:
                            outlet = "fridge" if name == "cool" else "heater"
                            on = not bool(st.get("cooling") if outlet == "fridge" else st.get("heating"))
                            self.http("POST", "/api/manual", {"outlet": outlet, "on": on})
                            self.show_toast(("FRIDGE" if outlet == "fridge" else "HEATER") + (" ON" if on else " off"))
                            self.poll(force=True)

    def open_info(self):
        st = self.ferm or {}
        w, e = st.get("wifi") or {}, st.get("ethernet") or {}
        self.wifi_ssid_edit = w.get("ssid") or ""
        self.wifi_psk_edit = ""
        self.eth_mode_edit = e.get("mode") or "dhcp"
        self.eth_ip_edit = e.get("address") or e.get("ip") or ""
        self.eth_mask_edit = e.get("netmask") or "255.255.255.0"
        self.eth_gw_edit = e.get("gateway") or ""
        cfg = self.http("GET", "/api/config") or {}
        m = cfg.get("mqtt") or {}
        self.mqtt_host_edit = m.get("host") or ""
        self.mqtt_user_edit = m.get("user") or ""
        self.mqtt_psk_edit = ""
        self.mqtt_on_edit = bool(m.get("enabled", True))
        self.web_psk_edit = ""
        self.page = "info"
        self.dirty = True

    def _ip_line(self, label, blk):
        blk = blk or {}
        ip = blk.get("ip") or "—"
        ll = blk.get("link_local")
        extra = f"  ll {ll}" if ll and ll != ip else ""
        ips = blk.get("ips") or []
        more = "  ".join(x for x in ips if x not in (ip, ll))
        return f"{label}  {ip}{extra}" + (f"  {more}" if more else "")

    def paint_info(self):
        d, st = self.draw, self.ferm or {}
        d.rectangle((0, 0, W, H), fill=BG)
        if self.page == "sure":
            self.rrect(self.rects["back"], CARD, radius=14)
            self.text_c(self.rects["back"], "BACK", self.f_sm)
            kind = "FACTORY RESET" if self.sure_kind == "factory" else "SOFTWARE RESET"
            d.text((24, 120), kind, font=self.f_title, fill=TEXT)
            d.text((24, 180), "Are you sure?", font=self.f_h, fill=ORANGE)
            d.text((24, 230), "This cannot be undone from here.", font=self.f_sm, fill=MUTED)
            self.rrect(self.rects["sure_yes"], RED, radius=16)
            self.rrect(self.rects["sure_no"], CARD, radius=16)
            self.text_c(self.rects["sure_yes"], "YES", self.f_btn)
            self.text_c(self.rects["sure_no"], "NO", self.f_btn)
            return
        if self.page == "pin":
            self.rrect(self.rects["back"], CARD, radius=14)
            self.text_c(self.rects["back"], "BACK", self.f_sm)
            d.text((24, 100), "Factory passcode", font=self.f_title, fill=TEXT)
            dots = "●" * len(self.pin_buf) + "○" * max(0, 4 - len(self.pin_buf))
            d.text((24, 160), dots, font=self.f_h, fill=ACCENT)
            self._paint_numpad()
            return
        if self.page == "help":
            self.rrect(self.rects["back"], CARD, radius=14)
            self.text_c(self.rects["back"], "BACK", self.f_sm)
            d.text((180, 28), "HELP", font=self.f_title, fill=TEXT)
            y = 100
            for para in (
                "Two plants: CHAMBER (fridge + heater) or BOILER (kettle CH1, pump, element). They never run together.",
                "Chamber: beer holds wort, chamber holds air, profile walks a schedule. SG/FG/iSpindel are chamber-only.",
                "Boiler: no hydrometer. Staged timer sets kettle temp. Tap i for Wi-Fi, Ethernet, reset.",
                "Not PID: hysteresis + rest + coast. Full setting help is on the web page ? buttons.",
            ):
                line, words = "", para.split()
                for w in words:
                    t = (line + " " + w).strip()
                    bb = d.textbbox((0, 0), t, font=self.f_sm)
                    if bb[2] - bb[0] > 660 and line:
                        d.text((24, y), line, font=self.f_sm, fill=TEXT)
                        y += 28
                        line = w
                    else:
                        line = t
                if line:
                    d.text((24, y), line, font=self.f_sm, fill=TEXT)
                    y += 40
            return
        if self.page == "kbd":
            self.rrect(self.rects["back"], CARD, radius=14)
            self.text_c(self.rects["back"], "DONE", self.f_sm)
            val = self._kbd_value()
            shown = val if self.kbd_target not in ("psk", "mqtt_psk", "web_psk") else ("*" * len(val))
            d.text((24, 100), (self.kbd_target or "type")[:18], font=self.f_sm, fill=MUTED)
            d.text((24, 140), (shown or "_")[-28:], font=self.f_h, fill=TEXT)
            self._paint_keyboard(numeric=self.kbd_target in ("ip", "mask", "gw", "fg"))
            return
        self.rrect(self.rects["back"], CARD, radius=14)
        self.text_c(self.rects["back"], "BACK", self.f_sm)
        d.text((180, 28), "INFO / CONFIG", font=self.f_title, fill=TEXT)
        if self.page == "wifi":
            d.text((24, 90), "Wi-Fi  2.4 GHz", font=self.f_h, fill=TEXT)
            self.rrect(self.rects["wifi_ssid"], CARD2, radius=12)
            d.text((40, 140), "SSID  " + (self.wifi_ssid_edit or "tap to type"), font=self.f_sm, fill=TEXT)
            self.rrect(self.rects["wifi_psk"], CARD2, radius=12)
            pk = "*" * len(self.wifi_psk_edit) if self.wifi_psk_edit else "tap to type"
            d.text((40, 230), "Password  " + pk, font=self.f_sm, fill=TEXT)
            self.rrect(self.rects["wifi_save"], ACCENT, radius=14)
            self.text_c(self.rects["wifi_save"], "SAVE", self.f_btn)
            return
        if self.page == "eth":
            d.text((24, 90), "Ethernet", font=self.f_h, fill=TEXT)
            self.rrect(self.rects["eth_dhcp"], ACCENT if self.eth_mode_edit == "dhcp" else CARD, radius=14)
            self.rrect(self.rects["eth_static"], ACCENT if self.eth_mode_edit == "static" else CARD, radius=14)
            self.text_c(self.rects["eth_dhcp"], "DHCP", self.f_btn)
            self.text_c(self.rects["eth_static"], "STATIC", self.f_btn)
            if self.eth_mode_edit == "static":
                self.rrect(self.rects["eth_ip"], CARD2, radius=12)
                d.text((40, 308), "IP  " + (self.eth_ip_edit or "tap"), font=self.f_sm, fill=TEXT)
                self.rrect(self.rects["eth_mask"], CARD2, radius=12)
                d.text((40, 378), "MASK  " + (self.eth_mask_edit or "tap"), font=self.f_sm, fill=TEXT)
                self.rrect(self.rects["eth_gw"], CARD2, radius=12)
                d.text((40, 448), "GW  " + (self.eth_gw_edit or "tap"), font=self.f_sm, fill=TEXT)
            self.rrect(self.rects["eth_save"], ACCENT, radius=14)
            self.text_c(self.rects["eth_save"], "SAVE", self.f_btn)
            return
        if self.page == "mqtt":
            d.text((24, 90), "MQTT", font=self.f_h, fill=TEXT)
            self.rrect(self.rects["eth_dhcp"], ACCENT if self.mqtt_on_edit else CARD, radius=14)
            self.rrect(self.rects["eth_static"], CARD if self.mqtt_on_edit else CARD2, radius=14)
            self.text_c(self.rects["eth_dhcp"], "ON", self.f_btn)
            self.text_c(self.rects["eth_static"], "OFF", self.f_btn)
            self.rrect(self.rects["wifi_ssid"], CARD2, radius=12)
            d.text((40, 140), "Host  " + (self.mqtt_host_edit or "tap"), font=self.f_sm, fill=TEXT)
            self.rrect(self.rects["eth_ip"], CARD2, radius=12)
            d.text((40, 308), "User  " + (self.mqtt_user_edit or "tap"), font=self.f_sm, fill=TEXT)
            self.rrect(self.rects["eth_mask"], CARD2, radius=12)
            pk = "*" * len(self.mqtt_psk_edit) if self.mqtt_psk_edit else "tap to type"
            d.text((40, 378), "Password  " + pk, font=self.f_sm, fill=TEXT)
            self.rrect(self.rects["eth_save"], ACCENT, radius=14)
            self.text_c(self.rects["eth_save"], "SAVE", self.f_btn)
            return
        if self.page == "webpw":
            d.text((24, 90), "Web password", font=self.f_h, fill=TEXT)
            d.text((24, 140), "Blank keeps the current password.", font=self.f_sm, fill=MUTED)
            self.rrect(self.rects["wifi_psk"], CARD2, radius=12)
            pk = "*" * len(self.web_psk_edit) if self.web_psk_edit else "tap to type"
            d.text((40, 230), "Password  " + pk, font=self.f_sm, fill=TEXT)
            self.rrect(self.rects["wifi_save"], ACCENT, radius=14)
            self.text_c(self.rects["wifi_save"], "SAVE", self.f_btn)
            return
        # info home
        proj = st.get("project") or {}
        d.text((24, 100), proj.get("name") or "Mr. Fermi", font=self.f_title, fill=TEXT)
        d.text((24, 148), "Temperature Fermentation Chamber", font=self.f_sm, fill=MUTED)
        d.text((24, 180), "v" + str(st.get("version") or proj.get("version") or ""), font=self.f_h, fill=ACCENT)
        d.text((24, 220), "not affiliated with Luckfox", font=self.f_sm, fill=MUTED)
        eth, wifi = st.get("ethernet") or {}, st.get("wifi") or {}
        d.text((24, 270), self._ip_line("ETH", eth)[:42], font=self.f_sm, fill=TEXT if eth.get("ip") else MUTED)
        d.text((24, 304), f"mode {(eth.get('mode') or 'dhcp')}", font=self.f_sm, fill=MUTED)
        d.text((24, 344), self._ip_line("WIFI", wifi)[:42], font=self.f_sm, fill=TEXT if wifi.get("ip") else MUTED)
        d.text((24, 378), (wifi.get("ssid") or "not joined")[:28], font=self.f_sm, fill=MUTED)
        self.rrect(self.rects["btn_wifi"], CARD, radius=14)
        self.rrect(self.rects["btn_eth"], CARD, radius=14)
        self.rrect(self.rects["btn_restart"], CARD2, radius=14)
        self.rrect(self.rects["btn_factory"], CARD2, radius=14)
        self.text_c(self.rects["btn_wifi"], "WI-FI", self.f_sm)
        self.text_c(self.rects["btn_eth"], "ETHERNET", self.f_sm)
        self.rrect(self.rects["btn_mqtt"], CARD, radius=14)
        self.rrect(self.rects["btn_web"], CARD, radius=14)
        self.text_c(self.rects["btn_mqtt"], "MQTT", self.f_sm)
        self.text_c(self.rects["btn_web"], "WEB", self.f_sm)
        self.text_c(self.rects["btn_restart"], "SW RESET", self.f_sm)
        self.text_c(self.rects["btn_factory"], "FACTORY", self.f_sm)

    def _kbd_rows(self, numeric):
        if numeric:
            return ["123", "456", "789", ".0<"]
        return ["QWERTYUIOP", "ASDFGHJKL", "ZXCVBNM-_.", " 0<"]

    def _kbd_boxes(self, numeric):
        rows = self._kbd_rows(numeric)
        boxes = []
        y0 = 220
        for r, row in enumerate(rows):
            n = max(len(row), 1)
            w = min(68, int((720 - 32) / n) - 4)
            x0 = (720 - n * (w + 4)) // 2
            for i, ch in enumerate(row):
                x = x0 + i * (w + 4)
                y = y0 + r * 76
                boxes.append((ch, x, y, x + w, y + 68))
        return boxes

    def _paint_keyboard(self, numeric=False):
        for ch, x0, y0, x1, y1 in self._kbd_boxes(numeric):
            lab = "BK" if ch == "<" else ("SPC" if ch == " " else ch)
            self.rrect((x0, y0, x1, y1), CARD2, radius=10)
            self.text_c((x0, y0, x1, y1), lab, self.f_sm)

    def _paint_numpad(self):
        keys = "123456789.0<"
        for i, ch in enumerate(keys):
            col, row = i % 3, i // 3
            x0, y0 = 80 + col * 190, 230 + row * 110
            self.rrect((x0, y0, x0 + 170, y0 + 96), CARD2, radius=14)
            lab = "BK" if ch == "<" else ch
            self.text_c((x0, y0, x0 + 170, y0 + 96), lab, self.f_btn)

    def _kbd_value(self):
        t = self.kbd_target
        return {
            "ssid": self.wifi_ssid_edit, "psk": self.wifi_psk_edit,
            "ip": self.eth_ip_edit, "mask": self.eth_mask_edit, "gw": self.eth_gw_edit,
            "fg": self.fg_edit,
            "mqtt_host": self.mqtt_host_edit, "mqtt_user": self.mqtt_user_edit,
            "mqtt_psk": self.mqtt_psk_edit, "web_psk": self.web_psk_edit,
        }.get(t, "")

    def _kbd_set(self, val):
        t = self.kbd_target
        if t == "ssid":
            self.wifi_ssid_edit = val
        elif t == "psk":
            self.wifi_psk_edit = val
        elif t == "ip":
            self.eth_ip_edit = val
        elif t == "mask":
            self.eth_mask_edit = val
        elif t == "gw":
            self.eth_gw_edit = val
        elif t == "fg":
            self.fg_edit = val
        elif t == "mqtt_host":
            self.mqtt_host_edit = val
        elif t == "mqtt_user":
            self.mqtt_user_edit = val
        elif t == "mqtt_psk":
            self.mqtt_psk_edit = val
        elif t == "web_psk":
            self.web_psk_edit = val

    def on_info_tap(self, x, y):
        if self.page == "sure":
            if self.hit("sure_no", x, y) or self.hit("back", x, y):
                self.page = "info"
                self.dirty = True
                return
            if self.hit("sure_yes", x, y):
                if self.sure_kind == "factory":
                    self.http("POST", "/api/factory_reset", {"pin": self.pin_buf})
                    self.show_toast("factory reset…")
                else:
                    self.http("POST", "/api/restart", {})
                    self.show_toast("restarting…")
                self.page = "info"
                self.dirty = True
            return
        if self.page == "pin":
            if self.hit("back", x, y):
                self.page = "info"
                self.pin_buf = ""
                self.dirty = True
                return
            keys = "123456789.0<"
            for i, ch in enumerate(keys):
                col, row = i % 3, i // 3
                x0, y0 = 80 + col * 190, 230 + row * 110
                if x0 <= x <= x0 + 170 and y0 <= y <= y0 + 96:
                    if ch == "<":
                        self.pin_buf = self.pin_buf[:-1]
                    elif ch != "." and len(self.pin_buf) < 8:
                        self.pin_buf += ch
                    if len(self.pin_buf) >= 4:
                        if self.pin_buf == "1988":
                            self.sure_kind = "factory"
                            self.page = "sure"
                        else:
                            self.show_toast("wrong passcode")
                            self.pin_buf = ""
                    self.dirty = True
                    return
            return
        if self.page == "kbd":
            if self.hit("back", x, y):
                if self.kbd_target == "fg":
                    try:
                        self.http("POST", "/api/control", {"fg_target": float(self.fg_edit or 0)})
                    except (TypeError, ValueError):
                        self.show_toast("bad gravity")
                    self.page = "main"
                    self.poll(force=True)
                    self.dirty = True
                    return
                self.page = "wifi" if self.kbd_target in ("ssid", "psk") else "eth"
                self.dirty = True
                return
            numeric = self.kbd_target in ("ip", "mask", "gw", "fg")
            for ch, x0, y0, x1, y1 in self._kbd_boxes(numeric):
                if x0 <= x <= x1 and y0 <= y <= y1:
                    val = self._kbd_value()
                    if ch == "<":
                        val = val[:-1]
                    else:
                        val = (val + ch)[:64]
                    self._kbd_set(val)
                    self.dirty = True
                    return
            return
        if self.hit("back", x, y):
            self.page = "main" if self.page in ("info", "help") else "info"
            self.dirty = True
            return
        if self.page == "wifi":
            if self.hit("wifi_ssid", x, y):
                self.kbd_target = "ssid"
                self.page = "kbd"
                self.dirty = True
                return
            if self.hit("wifi_psk", x, y):
                self.kbd_target = "psk"
                self.page = "kbd"
                self.dirty = True
                return
            if self.hit("wifi_save", x, y):
                body = {"wifi": {"enabled": True, "ssid": self.wifi_ssid_edit}}
                if self.wifi_psk_edit:
                    body["wifi"]["password"] = self.wifi_psk_edit
                self.http("POST", "/api/config", body)
                self.show_toast("Wi-Fi saved")
                self.page = "info"
                self.dirty = True
            return
        if self.page == "eth":
            if self.hit("eth_dhcp", x, y):
                self.eth_mode_edit = "dhcp"
                self.dirty = True
                return
            if self.hit("eth_static", x, y):
                self.eth_mode_edit = "static"
                self.dirty = True
                return
            if self.eth_mode_edit == "static":
                for name, tgt in (("eth_ip", "ip"), ("eth_mask", "mask"), ("eth_gw", "gw")):
                    if self.hit(name, x, y):
                        self.kbd_target = tgt
                        self.page = "kbd"
                        self.dirty = True
                        return
            if self.hit("eth_save", x, y):
                body = {"ethernet": {"mode": self.eth_mode_edit, "address": self.eth_ip_edit,
                                     "netmask": self.eth_mask_edit, "gateway": self.eth_gw_edit}}
                self.http("POST", "/api/config", body)
                self.show_toast("Ethernet saved")
                self.page = "info"
                self.dirty = True
            return
        if self.page == "mqtt":
            if self.hit("eth_dhcp", x, y):
                self.mqtt_on_edit = True
                self.dirty = True
                return
            if self.hit("eth_static", x, y):
                self.mqtt_on_edit = False
                self.dirty = True
                return
            if self.hit("wifi_ssid", x, y):
                self.kbd_target = "mqtt_host"
                self.page = "kbd"
                self.dirty = True
                return
            if self.hit("eth_ip", x, y):
                self.kbd_target = "mqtt_user"
                self.page = "kbd"
                self.dirty = True
                return
            if self.hit("eth_mask", x, y):
                self.kbd_target = "mqtt_psk"
                self.page = "kbd"
                self.dirty = True
                return
            if self.hit("eth_save", x, y):
                body = {"mqtt": {"enabled": self.mqtt_on_edit, "host": self.mqtt_host_edit,
                                 "user": self.mqtt_user_edit}}
                if self.mqtt_psk_edit:
                    body["mqtt"]["password"] = self.mqtt_psk_edit
                self.http("POST", "/api/config", body)
                self.show_toast("MQTT saved")
                self.page = "info"
                self.dirty = True
            return
        if self.page == "webpw":
            if self.hit("wifi_psk", x, y):
                self.kbd_target = "web_psk"
                self.page = "kbd"
                self.dirty = True
                return
            if self.hit("wifi_save", x, y):
                body = {"web": {}}
                if self.web_psk_edit:
                    body["web"]["password"] = self.web_psk_edit
                self.http("POST", "/api/config", body)
                self.show_toast("Web saved")
                self.page = "info"
                self.dirty = True
            return
        if self.hit("btn_wifi", x, y):
            self.page = "wifi"
            self.dirty = True
        elif self.hit("btn_eth", x, y):
            self.page = "eth"
            self.dirty = True
        elif self.hit("btn_mqtt", x, y):
            self.page = "mqtt"
            self.dirty = True
        elif self.hit("btn_web", x, y):
            self.page = "webpw"
            self.dirty = True
        elif self.hit("btn_restart", x, y):
            self.sure_kind = "restart"
            self.page = "sure"
            self.dirty = True
        elif self.hit("btn_factory", x, y):
            self.pin_buf = ""
            self.page = "pin"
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
                if self.page != "main" or self.confirm:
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
