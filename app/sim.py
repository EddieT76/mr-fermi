"""Simulated fermentation chamber + Crestron STI-PC for testing without hardware.

The STI-PC is modelled faithfully: a relay pulse (rising then falling edge on the
'button') TOGGLES the outlet. `miss_next(name)` drops the next pulse to test
desync handling. Thermal model runs `speed` x faster than real time.
"""
import os
import random
import time


class SimButton:
    def __init__(self, sim, name):
        self.sim, self.name, self.level = sim, name, False

    def write(self, on):
        if self.level and not on:  # release = toggle (front-panel button)
            if self.sim.drop.get(self.name):
                self.sim.drop[self.name] = False
            else:
                self.sim.outlet[self.name] = not self.sim.outlet[self.name]
        self.level = on


class Simulator:
    def __init__(self, cfg):
        self.speed = float(os.environ.get("SIM_SPEED", "30"))
        self.room = float(os.environ.get("SIM_ROOM", "24"))
        self.air = self.room
        self.beer = float(os.environ.get("SIM_BEER", "24"))
        self.outlet = {"fridge": False, "heater": False}
        self.drop = {}
        self.last = time.time()
        self.fail = set()

    def attach(self, ctrl):
        self.ctrl = ctrl
        # real hardware keeps state; start consistent with restored software state
        self.outlet["fridge"], self.outlet["heater"] = ctrl.fridge.on, ctrl.heater.on

    def button(self, name):
        return SimButton(self, name)

    def miss_next(self, name):
        self.drop[name] = True

    def step(self):
        now = time.time()
        dt = (now - self.last) * self.speed / 60.0  # minutes of sim time
        self.last = now
        for _ in range(max(1, int(dt * 4))):
            d = dt / max(1, int(dt * 4))
            q = 0.05 * (self.room - self.air)               # leak to room
            if self.outlet["fridge"]:
                q -= 1.5                                     # °C/min cooling
            if self.outlet["heater"]:
                q += 0.25
            q += 0.08 * (self.beer - self.air)              # beer thermal mass
            self.air += q * d
            self.beer += 0.012 * (self.air - self.beer) * d + 0.0008 * d  # + yeast heat

    def read_temps(self):
        self.step()
        out = {}
        for name, v in (("fermenter", self.beer), ("chamber", self.air)):
            out[name] = IOError("simulated timeout") if name in self.fail else v + random.uniform(-0.02, 0.02)
        out["extra1"] = self.room + random.uniform(-0.3, 0.3)
        out["extra2"] = self.room - 1.0
        return out
