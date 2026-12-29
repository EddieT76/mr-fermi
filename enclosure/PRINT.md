# Fermenter controller enclosure — print note

2-piece FDM box for Luckfox Pico 86 Panel 1408 + Eletechsup PTDNC04-A (bare board). No separate bezel — the 86 plate sits in the shell.
**12 V / RS-485 / PT100 only. 240 V is a separate plug-in RCM box — not in this print.**

Designed in [SolidCraft](https://solidcraft.io/). Print `shell.stl` and `service-lid.stl` separately.

## Files

| File | What |
|------|------|
| `fermenter-enclosure.sc` | SolidCraft source |
| `fermenter-enclosure.3mf` | Shell + service lid |
| `shell.stl` | Case (86 rebate + ADC bay) |
| `service-lid.stl` | Lower hatch over the ADC |

## Overall size

**140 × 220 × 50 mm** (W × H × D).

- Upper **140 × 100** front: **86.8 × 86.8 × 2.2** rebate centred, **78 × 78** well, M3 corner cubes, M4 60 mm tabs. Extra width is solid frame, not side gutters.
- Lower **140 × 120**: ADC bay — room for Neutrik D **~28 mm tails + 10 mm gap** to the PTDNC04 (72 × 46) and the same on the RLY side
- PCB standoffs still **69 × 42 mm** C-C, shifted toward the ADC end and slightly −X so tails clear
- Not sent to the printer — Joe will choose filament

## How it mounts

**Luckfox 86 panel (sits in the shell — no bezel)**
- **86.8 × 86.8 × 2.2 mm rebate** in the shell, inner lip + **corner cubes** (as in Joe’s snip). Drop in from the front.
- Body through a **78 × 78 mm** well.
- Screw the 86 plate down: **4× M3** into the corner cubes (Ø2.5 mm pilots) and/or **2× M4** through the **60 mm** 86-box holes into the side tabs (Ø3.0 mm pilots).
- **USB-C / BOOT / RESET**: 22 × 10 mm slot in the top wall.
- Service lid → shell: 4× **M3×10** into corner bosses on the ADC-bay rim.
- PTDNC04 standoffs: **Ø2.5 mm** M3 pilots on **69 × 42 mm** centres (Joe, lengthways 69 mm).

**PTDNC04-A** — overall board 72 × 46 × 18 mm per listing; **mounting holes 69 × 42 mm** centre-to-centre.
- Four **Ø8 × 6 mm** standoffs from the back wall at those centres.
- **≥16 mm unplug clearance** above the 18 mm stack to the lid.
- Terminals face the service lid. Pop the lid to re-terminate P+/P−/GND.
- Lid is labelled **Mr. Fermi** (channel names live on the shell: CH1 / CH2 / RLY / DC).

**Connectors**
- **Luckfox end** (panel wall): **Ø8.2 mm** DC barrel, raised **DC** label. Jaycar **[PS0522](https://www.jaycar.com.au/2-1mm-bulkhead-male-dc-power-connector/p/PS0522)** (5.5×2.1 mm, M8×0.75, 3 A). Backup **PS0516**. Do not use PS0524 (2.5 mm). USB slot removed.
- **Other end** (ADC wall / bottom): three **Neutrik NC3FD** 3-pin female D-series XLRs left-to-right **CH1 · CH2 · CH3** (raised labels). Cutout is D-size; **hole size is not critical**. Pin 1 = P+ (red), pin 2 = P−, pin 3 = GND.
- **Right side, by the PCB**: one **Neutrik NC4FD** 4-pin XLR **RLY** (two extra-low-voltage trigger pairs to the plug-in 240 V box). Same D-size flange.
- **Left side, by the PCB**: original **vent slots** (no connector).
- Old end drains/grommet and previous side XLRs/DC suppressed.

**Wall / fridge**
- Two **keyholes** in the back wall (Ø6 mm + 4×10 mm slot). Magnets omitted (2.4 mm back is too thin); glue 20 mm fridge magnets to the back if you sit it on the fridge.

## Print settings (PETG or ABS)

| | |
|--|--|
| Layer | 0.20 mm |
| Walls | 4 (≥ 1.6 mm) |
| Infill | 25 % gyroid |
| Nozzle | 0.4 mm |
| Bed | PETG ~80–85 °C; ABS enclosure |
| Supports | **None** if you keep the export print faces |

Orientation (already in the 3MF/STL):

1. **Shell** — back on the bed, opening up. Standoffs and **front 86 seat** print as the last layers (pocket faces up).
2. **Lid** — inner face on the bed; labels/vents on top (40 mm bridges).

Hardware: 4× M3×10 into the 86 corner cubes, 2× M4×16 through the Luckfox 60 mm holes, 4× M3×10 for the lid, 4× M3 for the PTDNC04. 1× 12–16 mm rubber grommet.

## Fit check before glue

- Panel glass must sit proud of the bezel with a full 84 mm window.
- Confirm USB-C lines up with the top slot; if not, open that slot with a file (0.5 mm wall).
- Confirm PTDNC04 hole centres before first M3 bite.

## Caliper list (Joe)

Take these if the first print binds:

1. **86 plate** actual L×W×thickness (design: 86 × 86 × 2.2 mm pocket).
2. **Panel body** L×W behind the glass, and depth from glass to the farthest terminal (design assumes ≤ 72 × 72 × 36.5 mm overall / 22.5 mm into-box).
3. **USB-C / RESET** position from the top edge of the 86 plate.
4. **PTDNC04 hole Ø and hole-to-hole** (board size is locked at 72 × 46 × 18 mm; holes assumed 65 × 39).
5. **Luckfox rear depth** (glass to farthest terminal / USB). Optional for a first print — shell inner depth is ~47.6 mm vs ~22.5 mm typical into-box. Take it if the panel is in hand.
