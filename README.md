# Mr. Fermi — Temperature Fermentation Chamber Controller

Independent open-source fermentation chamber controller. **Not affiliated with
Luckfox** or any other hardware vendor.

It runs on a Luckfox Pico 86 Panel (720×720) as one supported host, with no
Home Assistant required: if MQTT is down, temperature control keeps going.

Relays **hold or pulse** extra-low-voltage triggers on a **plug-in RCM 240 V
box** (factory AU plug and sockets). They never switch 240 V. Two PT100s
are read over RS-485 (Eletechsup **PTDNC04**) through **3-pin XLRs**. Gravity
comes from an **iSpindel / GravityMon** HTTP push. Parts: [`docs/parts.md`](docs/parts.md).

**Version:** 0.2.16 · **License:** MIT  
**Repo:** [github.com/EddieT76/mr-fermi](https://github.com/EddieT76/mr-fermi)

## Screenshots

Panel glass (720×720) and the config page on `:8080`:

![Panel UI](docs/screenshots/panel-ui.png)

![Web GUI](docs/screenshots/web-gui.png)

## Hardware

| Piece | Role |
|---|---|
| Luckfox Pico 86 Panel 1408 | UI + controller. Relays gpio32 / gpio33. RS-485 `/dev/ttyS4`. |
| Own 12 V plug-pack (RCM) | Panel PWR **and** PTDNC04 VIN. Not from the mains relays. |
| 2× AU 10 A sockets in a **plug-in RCM box** (factory 3-pin plug + 12 V/dry triggers) | Fridge + heater. You never terminate 240 V. Set Relays → Drive → **Hold**. |
| PTDNC04 PT100 A | Modbus RTU 9600 8N1 addr 1, func 3, reg 0 fermenter, reg 1 chamber, ×0.1 |
| Class A PT100 3-wire | CH1 / CH2 via **Neutrik NC3FD 3-pin XLR** (pin 1 P+, 2 P−, 3 GND) |
| GravityMon / iSpindel | Wi-Fi only. HTTP POST `http://<panel>:8080/ispindel` |

**Australia:** 240 V / 50 Hz. Do **not** put mains on the panel COM/NO. The
panel only closes extra-low-voltage **triggers**. 240 V stays inside a
plug-in RCM box you never open.

Wiring (basic): [`docs/schematic.html`](docs/schematic.html) · [`docs/schematic.pdf`](docs/schematic.pdf)  
Enclosure: [`enclosure/PRINT.md`](enclosure/PRINT.md) · [`enclosure/shell.stl`](enclosure/shell.stl) · [`enclosure/service-lid.stl`](enclosure/service-lid.stl)

## Layout

```
app/fermenter.py      daemon (Modbus, pulse outlets, control, MQTT/HA, :8080)
app/web/index.html    config page
app/sim.py            simulated chamber (--sim)
app/vendor/paho/      paho-mqtt 2.1.0 (Eclipse Public License)
app/S98fermenter      BusyBox init (auto-restart)
app/S27wlan-dhcp      persist DHCP on wlan0 after S26wifi
glass/fermenter_glass.py   720×720 touch UI (screensaver, Wi-Fi/ETH icons)
enclosure/            140×220×50 mm FDM box (shell + lid STLs, SolidCraft .sc)
docs/                 schematic + pin schedule + parts list
esphome/              optional ESP32+MAX31865 (superseded by PTDNC04)
test/                 simulator e2e + module tests
```

## Control (not PID)

Bang-bang around the setpoint, plus **history coasting** (still not PID):

- start cool when beer > setpoint + hysteresis; start heat when beer < setpoint − heat hysteresis
- **Coast:** if wort is already falling, stop cool when a 8-minute look-ahead hits the setpoint (heat look-ahead is 2.5 min)
- **Learn:** after each fridge/heater stop, watch the wort for `learn_s` (20 min). Median extra drop/rise from the last cycles is used to stop earlier next time. Seeded from `log-*.csv` on boot.
- never cool and heat together
- fridge min-off 5 min / min-on 3 min, 10 min heat↔cool changeover
- air guard: beer mode keeps chamber air within setpoint ± `air_band` (and 0.5–32 °C)
- skip a new cool/heat start if the chamber air is already doing the job
- sensor loss → both off (iSpindel temp is backup if the fermenter probe fails)

Mode **off** does not run a profile even if `profile.running` is true.

## Safety

- Dry run **on** until both PT100s show real °C. Relays log intent but do not pulse.
- Resync marks the real outlet/LED state in software — it does **not** pulse.
- SIGTERM / service stop pulses outlets **off** (software state).
- Leave the fridge’s own thermostat in circuit at its warmest setting.
- Use a low-watt heater with a thermal cutout.

## Deploy (Luckfox)

Config lives in `/userdata/fermenter/config.json` and is **not** overwritten
by a code deploy. MQTT / Wi-Fi passwords are entered **on the web page**, never
committed.

```sh
scp -r app/* root@PANEL:/root/fermenter/
scp app/S98fermenter root@PANEL:/etc/init.d/S98fermenter
scp app/S27wlan-dhcp root@PANEL:/etc/init.d/S27wlan-dhcp
ssh root@PANEL 'chmod +x /etc/init.d/S98fermenter /etc/init.d/S27wlan-dhcp
  mkdir -p /userdata/fermenter
  [ -f /userdata/fermenter/config.json ] || echo "{\"dry_run\":true,\"mode\":\"off\"}" > /userdata/fermenter/config.json
  /etc/init.d/S98fermenter restart'
```

Glass (optional): copy `glass/fermenter_glass.py` over the panel’s
`/root/qsys-panel/qsys_panel.py` and restart the LVGL init script.

Open `http://PANEL:8080`.

Wi-Fi is 2.4 GHz only. Save SSID/PSK on the web page. Keep Ethernet up until
wlan0 has a lease. `S27wlan-dhcp` brings DHCP back after reboot.

## GravityMon

1. Calibrate gyro **flat**.
2. Push HTTP Post URL: `http://<panel>:8080/ispindel`
3. Tilt→SG formula is built from **floating** points (~25–40° in water), not
   from the ~90° config pose. A temperature-correction polynomial is **not**
   a gravity formula.
4. Use force-config while calibrating so the device stays awake.

## API

| method | path | notes |
|---|---|---|
| GET | `/api/status` | temps, outlets, iSpindel, alarms, wifi, ethernet, hold |
| GET | `/api/history?hours=24` | 2-min points |
| GET/POST | `/api/config` | secrets masked as `********` |
| POST | `/api/control` | `{"setpoint":18.5}` `{"mode":"beer"}` `{"profile":"start"}` |
| POST | `/api/manual` | `{"outlet":"fridge","on":true}` |
| POST | `/api/resync` | mark real outlet state, no pulse |
| POST | `/api/alarms/clear` | |
| POST | `/ispindel` | iSpindel / GravityMon JSON |

MQTT base `fermenter`: `fermenter/state` (retained), `fermenter/availability`,
commands `fermenter/set/setpoint`, `fermenter/set/mode`. Home Assistant
discovery creates a Fermenter device.

## Tests

```sh
python -m venv .venv && .venv/bin/pip install aiohttp pyserial pymodbus amqtt
.venv/bin/amqtt -c test/amqtt.yaml &
(cd app && SIM_SPEED=30 ../.venv/bin/python fermenter.py --sim --config ../test/config.json --port 18080 &)
.venv/bin/python test/test_sim.py
```

`test/test_module.py` needs `socat` + `pymodbus` (PT100 open-probe −49 °C).

## Credits and licenses

This project is **MIT** (see [`LICENSE`](LICENSE)). Third-party code and
firmware we vendor or talk to are listed with their licenses in
[`THIRD_PARTY.md`](THIRD_PARTY.md).

**Shipped here**

- [Eclipse Paho MQTT Python Client 2.1.0](https://github.com/eclipse-paho/paho.mqtt.python) — **EPL-2.0 OR EDL-1.0**, in `app/vendor/paho/` (license texts included)

**On the panel (not copied into git)**

- CPython 3.11 (PSF)
- [aiohttp](https://github.com/aio-libs/aiohttp) (Apache-2.0)
- [pyserial](https://github.com/pyserial/pyserial) (BSD-3-Clause)
- [Pillow](https://python-pillow.org/) (HPND) — glass UI

**Paired devices / tests (not shipped)**

- [GravityMon](https://github.com/mp-se/gravitymon) by Magnus Persson — GPL-3.0 / commercial; we only speak its iSpindel HTTP JSON
- [iSpindel](https://github.com/universam1/iSpindel) (MIT) — JSON shape
- [ESPHome](https://esphome.io/) — optional YAML in `esphome/`
- pymodbus (BSD), amqtt (MIT), socat (GPL-2.0) — tests

Hardware brands (Luckfox, Clipsal/Schneider, Eletechsup, Neutrik) remain their vendors’.
