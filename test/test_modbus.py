"""Test fermenter.ModbusRTU against an independent Modbus RTU slave (pymodbus) over a socat pty pair."""
import asyncio
import os
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from fermenter import ModbusRTU  # noqa: E402

A, B = "/tmp/ferm_ptyA", "/tmp/ferm_ptyB"
soc = subprocess.Popen(["socat", f"pty,raw,echo=0,link={A}", f"pty,raw,echo=0,link={B}"])
time.sleep(1)


def server():
    from pymodbus.datastore import ModbusSequentialDataBlock, ModbusServerContext
    try:
        from pymodbus.datastore import ModbusDeviceContext as Ctx
    except ImportError:
        from pymodbus.datastore import ModbusSlaveContext as Ctx
    from pymodbus.server import StartAsyncSerialServer
    # pymodbus blocks are 1-based internally: address 0 -> index 1
    regs = [1852, -310 & 0xFFFF, 0, 42]  # 18.52 °C, -3.10 °C, status, heartbeat
    hr = ModbusSequentialDataBlock(1, regs)
    ctx = ModbusServerContext(devices={1: Ctx(hr=hr, ir=ModbusSequentialDataBlock(1, [32767, 2150]))}, single=False)
    asyncio.run(StartAsyncSerialServer(context=ctx, port=B, baudrate=9600))


threading.Thread(target=server, daemon=True).start()
time.sleep(2)
fails = 0
try:
    m = ModbusRTU(A, 9600, 0.5)
    v = m.read(1, 3, 0, 4)
    print("holding 0..3:", v)
    ok = v == [1852, -310, 0, 42]
    print("PASS" if ok else "FAIL", "func 3 multi-register + signed")
    fails += not ok
    v = m.read(1, 4, 0, 2)
    print("input 0..1:", v)
    ok = v == [32767, 2150]
    print("PASS" if ok else "FAIL", "func 4 (XY-MD02 style) + fault sentinel")
    fails += not ok
    try:
        m.read(7, 3, 0, 1)
        print("FAIL no timeout for missing slave")
        fails += 1
    except (TimeoutError, OSError) as e:  # pymodbus answers exception 11 (gateway target failed)
        print("PASS missing slave ->", e)
finally:
    soc.terminate()
sys.exit(1 if fails else 0)
