# Third-party notices

This repository’s original code (daemon, web UI, glass, docs) is **MIT**.
The following third-party works are included or used as documented below.
Their licenses apply to those works, not to Joe’s MIT code.

## Vendored (shipped in this tree)

### Eclipse Paho MQTT Python Client 2.1.0
- Path: `app/vendor/paho/`
- Copyright: Eclipse Foundation and contributors
- License: **EPL-2.0 OR EDL-1.0** (BSD-3-Clause style)
- Source: https://github.com/eclipse-paho/paho.mqtt.python
- License files: `app/vendor/paho/LICENSE.txt`, `epl-v20`, `edl-v10`

Eclipse and Paho are trademarks of the Eclipse Foundation.

## Runtime on the Luckfox panel (not vendored)

These are already on the panel image or installed next to the glass. We do
not redistribute their source here.

| Project | Use | License | Source |
|---|---|---|---|
| [CPython](https://www.python.org/) 3.11 | language / stdlib | PSF | https://docs.python.org/3/license.html |
| [aiohttp](https://github.com/aio-libs/aiohttp) | HTTP API + web page | Apache-2.0 | panel package |
| [pyserial](https://github.com/pyserial/pyserial) | RS-485 `/dev/ttyS4` | BSD-3-Clause | panel package |
| [Pillow](https://python-pillow.org/) | 720×720 glass framebuffer | HPND-style (PIL) | glass UI |

## Documented / interoperable (not shipped)

We do **not** copy these projects. Credit is for protocols, firmware, and hardware you pair with this controller.

| Project | Role | License | Source |
|---|---|---|---|
| [GravityMon](https://github.com/mp-se/gravitymon) (Magnus Persson) | iSpindel-compatible hydrometer firmware; HTTP POST `/ispindel` | GPL-3.0 (hobbyist) / commercial | https://mp-se.github.io/gravitymon/license.html |
| [iSpindel](https://github.com/universam1/iSpindel) | original hydrometer JSON | MIT | https://github.com/universam1/iSpindel |
| [ESPHome](https://esphome.io/) | optional `esphome/fermenter-sensors.yaml` (superseded by PTDNC04) | GPL-3.0 / Apache-2.0 components | https://github.com/esphome/esphome |
| [pymodbus](https://github.com/pymodbus-dev/pymodbus) | tests only | BSD-3-Clause | `test/test_modbus.py`, `test/test_module.py` |
| [amqtt](https://github.com/Yakifo/amqtt) | local test broker | MIT | `test/amqtt.yaml` |
| [socat](http://www.dest-unreach.org/socat/) | virtual serial pair in tests | GPL-2.0 | `test/test_module.py` |

## Hardware / SDKs (not open-source code in this repo)

Luckfox Pico 86 Panel, Clipsal Acti9 iTL, Eletechsup PTDNC04, Neutrik XLRs, and the Allwinner/Luckfox BSP are **vendor products**. Their datasheets and SDKs stay with those vendors; this repo only documents how we wire and pulse them.

The 3D enclosure (`enclosure/`) was modelled in [SolidCraft](https://solidcraft.io/). STLs and the `.sc` source are MIT with this repo; SolidCraft is a separate CAD product.

## Trademarks

Home Assistant, Luckfox, Clipsal, Schneider Electric, Neutrik, iSpindel, GravityMon, ESPHome, Eclipse Paho, and SolidCraft are marks of their owners. Use here is descriptive only.
