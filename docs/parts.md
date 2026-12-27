# Parts list (Australia)

12 V / RS-485 / PT100 live in the printed box. **240 V lives in a separate
DIN enclosure**, fitted by a licensed electrician to **AS/NZS 3000**, with an
**RCM**-marked switching device. Do not put mains on the Luckfox COM/NO.

## Printed enclosure

| Qty | Part |
|---|---|
| 1 | `shell.stl` |
| 1 | `service-lid.stl` |

## In the box (SELV)

| Qty | Part | Notes |
|---|---|---|
| 1 | Luckfox Pico **86 Panel 1408** | gpio32 fridge pulse, gpio33 heater pulse |
| 1 | Eletechsup **PTDNC04-A** (bare 72 × 46 mm) | holes 69 × 42 mm |
| 1 | 12 V DC plug-pack, ≥ 1.5 A, **RCM** | feeds panel **and** PTDNC04. Not from the mains relays |
| 1 | Jaycar **PS0522** 5.5×2.1 mm DC bulkhead (M8×0.75). Backup **PS0516**. Not PS0524 | wall **DC** |
| 2 | Neutrik **NC3FD** (or NC3FD-LX) **3-pin** female D-series XLR | **CH1** fermenter, **CH2** air. Hole size is not critical |
| 1 | Neutrik **NC4FD** (or NC4FD-LX) **4-pin** female D-series XLR | **RLY** — two dry pairs to the DIN coils |
| 1 | PT100 3-wire, long, Class A | CH1 |
| 1 | PT100 3-wire, short, Class A | CH2 |
| 1 | GravityMon / iSpindel | Wi-Fi only |

### CH1 / CH2 3-pin XLR (probe)

| Pin | Function | PTDNC04 |
|---|---|---|
| 1 | P+ (red / odd) | CH P+ |
| 2 | P− (pair 1) | CH P− |
| 3 | GND / compensate (pair 2) | CH GND |

### RLY 4-pin XLR (panel dry contacts → DIN coils)

| Pin | Function |
|---|---|
| 1 | Fridge COM (gpio32) |
| 2 | Fridge NO |
| 3 | Heater COM (gpio33) |
| 4 | Heater NO |

## Mains switching (replaces Crestron STI-PC)

Use a **Clipsal / Schneider Acti9** device sold in Australia with **RCM**.
Latching (impulse) keeps the current **250 ms pulse** software. Triggered
(held coil) would need a firmware change to hold gpio.

**Specified (latching, matches the daemon today):**

| Qty | Part | Why |
|---|---|---|
| 2 | Clipsal **A9C30111** — Acti9 **iTL**, 1P, 1 NO, **16 A**, coil **12 V DC** / 24 V AC, DIN rail | One fridge, one heater. Pulse the 12 V coil from the panel relays. 16 A 250 V AC, EN 60669-2-2 |
| 1 | DIN enclosure + DIN rail, IP-rated, **RCM** | 240 V only in here |
| 1 | RCD / MCB as required by AS/NZS 3000 | electrician sizes for fridge **motor inrush** (16 A is AC-21/22; derate for compressor) |

Coil wiring (SELV): 12 V+ → XLR pin 1 (or 3) → panel COM → NO → iTL **A1**; iTL **A2** → 12 V−. Never 240 V on A1/A2.

**Alternative (triggered / held):** Acti9 **iCT** modular contactor, 12 V DC coil, RCM, one per load. Daemon would have to **hold** gpio32/33, not pulse. Do not mix with iTL on the same firmware.

Crestron STI-PC is **withdrawn** from this build (AV kit, 6 A combined, not the right compliance path for a household fridge/heater).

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

Installation of the DIN / 240 V side is **not DIY** unless you are licensed.
