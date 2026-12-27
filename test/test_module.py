"""Controller polling against an off-the-shelf PT100 module layout (func 3, reg 0/1, x0.1),
including the -5000 'probe open' value these modules return."""
import asyncio
import os
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import fermenter as F  # noqa: E402

A, B = "/tmp/ferm_modA", "/tmp/ferm_modB"
soc = subprocess.Popen(["socat", f"pty,raw,echo=0,link={A}", f"pty,raw,echo=0,link={B}"])
time.sleep(1)


def server():
    from pymodbus.datastore import ModbusSequentialDataBlock, ModbusServerContext
    try:
        from pymodbus.datastore import ModbusDeviceContext as Ctx
    except ImportError:
        from pymodbus.datastore import ModbusSlaveContext as Ctx
    from pymodbus.server import StartAsyncSerialServer
    hr = ModbusSequentialDataBlock(1, [185, -5000 & 0xFFFF])  # CH1 18.5 °C, CH2 open probe
    ctx = ModbusServerContext(devices={1: Ctx(hr=hr)}, single=False)
    asyncio.run(StartAsyncSerialServer(context=ctx, port=B, baudrate=9600))


threading.Thread(target=server, daemon=True).start()
time.sleep(2)

tmp = tempfile.mkdtemp()
for n in (32, 33):
    os.makedirs(f"{tmp}/gpio/gpio{n}")
    open(f"{tmp}/gpio/gpio{n}/value", "w").write("0")
cfgp = f"{tmp}/config.json"
cfg = F.Config(cfgp)
cfg.c["data_dir"] = f"{tmp}/data"
cfg.c["modbus"]["port"] = A
cfg.c["relays"]["gpio_base"] = f"{tmp}/gpio"
cfg.c["mqtt"]["enabled"] = False


async def main():
    ctrl = F.Controller(cfg)
    await ctrl.poll()
    return ctrl

ctrl = asyncio.run(main())
soc.terminate()
fails = 0
ok = ctrl.temp("fermenter") == 18.5
print("PASS" if ok else "FAIL", "CH1 default preset ->", ctrl.temp("fermenter"))
fails += not ok
ok = ctrl.temp("chamber") is None and "implausible" in ctrl.sensor_err.get("chamber", "")
print("PASS" if ok else "FAIL", "CH2 -5000 treated as probe fault ->", ctrl.sensor_err.get("chamber"))
fails += not ok
sys.exit(1 if fails else 0)
