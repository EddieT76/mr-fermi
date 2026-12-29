# Parts list (Australia)

12 V / RS-485 / PT100 live in the printed box. **240 V is a separate
plug-in appliance** — you never terminate mains. Look for the **RCM** mark
on the complete box (not on a bare PCB).

## Printed enclosure

| Qty | Part |
|---|---|
| 1 | [`enclosure/shell.stl`](../enclosure/shell.stl) — 140 × 220 × 50 mm |
| 1 | [`enclosure/service-lid.stl`](../enclosure/service-lid.stl) |

## In the box (SELV only)

| Qty | Part | Notes |
|---|---|---|
| 1 | Luckfox Pico **86 Panel 1408** | gpio32 fridge trigger, gpio33 heater trigger |
| 1 | Eletechsup **PTDNC04-A** (bare 72 × 46 mm) | holes 69 × 42 mm |
| 1 | 12 V DC plug-pack, ≥ 1.5 A, **RCM** | panel + PTDNC04 only |
| 1 | Jaycar **PS0522** 5.5×2.1 mm DC bulkhead (backup **PS0516**, not PS0524) | wall **DC** |
| 2 | Neutrik **NC3FD** 3-pin female D-series XLR | **CH1** fermenter, **CH2** air. Hole size is not critical |
| 1 | Neutrik **NC4FD** 4-pin female D-series XLR | **RLY** — two extra-low-voltage trigger pairs |
| 1 | PT100 3-wire, long, Class A | CH1 |
| 1 | PT100 3-wire, short, Class A | CH2 |
| 1 | GravityMon / iSpindel | Wi-Fi only |

### CH1 / CH2 3-pin XLR (probe)

| Pin | Function | PTDNC04 |
|---|---|---|
| 1 | P+ (red / odd) | CH P+ |
| 2 | P− (pair 1) | CH P− |
| 3 | GND / compensate | CH GND |

### RLY 4-pin XLR (triggers only)

| Pin | Function |
|---|---|
| 1–2 | Fridge trigger (gpio32 dry contact) |
| 3–4 | Heater trigger (gpio33 dry contact) |

## 240 V plug-in box (no electrical knowledge)

**Buy a finished appliance.** It must already have:

- Australian **3-pin plug** on a flex (factory)
- **Two** Australian **3-pin sockets** (fridge / heater), 10 A
- **Two extra-low-voltage trigger inputs** on the outside (dry contact **or** 12 V), labelled fridge / heater
- **RCM** on the **whole box**
- 240 V already terminated inside — you never open it

**How you use it:** wall → box plug. Fridge into socket 1. Heater into socket 2. RLY XLR → the two trigger terminals. Nothing else.

These boxes are almost always **triggered** (socket ON while the trigger is closed). On the fermenter page set **Relays → Drive → Hold**. Do not use Pulse or the socket will only click for 0.25 s.

**Do not buy:** bare relay PCBs, Jaycar “mains relay boards”, imported **120 V** “IoT Power Relay” / PowerSwitch Tail, or anything you have to put 240 V screws into.

**Where to get one:** ask an Australian switchboard / control-panel shop for a **portable dual 10 A GPO with 12 V (or dry-contact) inputs, 1.8 m 10 A plug, RCM as an appliance**. Pool/pump “plug-in controller” boxes are the same idea.

Crestron STI-PC and Acti9 DIN iTL are **withdrawn** for this build.

## Fasteners

| Qty | Part | Use |
|---|---|---|
| 4 | M3×10 | 86 panel cubes |
| 2 | M4×16 | Luckfox 60 mm holes |
| 4 | M3×10 | service lid |
| 4 | M3 | PTDNC04 |
| 12 | M3 | 4 per XLR flange × 3 |
| 1 | DC barrel nut | PS0522 |

Optional: 20 mm fridge magnets on the back.
