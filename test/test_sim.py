"""End-to-end test against the simulator: run fermenter.py --sim first."""
import json
import sys
import time
import urllib.request

sys.path.insert(0, "app/vendor")
import paho.mqtt.client as mqtt  # noqa: E402

API = "http://127.0.0.1:18080"
msgs = {}


def req(path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(API + path, data=data, headers={"Content-Type": "application/json"})
    try:
        return json.load(urllib.request.urlopen(r))
    except urllib.error.HTTPError as e:
        return {"_status": e.code, **json.load(e)}


def sim(**kw):
    return req("/api/sim", kw)


def check(name, cond, info=""):
    print(("PASS " if cond else "FAIL ") + name, info)
    if not cond:
        check.failed += 1


check.failed = 0

req("/api/config", {"air_min": 0.5})
req("/api/control", {"mode": "beer", "setpoint": 18})
c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
c.on_message = lambda cl, u, m: msgs.__setitem__(m.topic, m.payload.decode())
c.connect("127.0.0.1", 18830)
c.subscribe("#")
c.loop_start()
time.sleep(2)

# 1. discovery + state
disc = [t for t in msgs if t.startswith("homeassistant/")]
check("HA discovery published", len(disc) >= 10, f"{len(disc)} topics")
st = json.loads(msgs.get("fermenter/state", "{}"))
check("state topic", "fermenter_temp" in st)
check("availability online", msgs.get("fermenter/availability") == "online")

# 2. software state matches simulated STI-PC
for _ in range(40):  # compressor rest / changeover may delay the first start
    s, r = req("/api/status"), sim()
    if s["cooling"]:
        break
    time.sleep(1)
check("cooling from warm start", s["cooling"] and r["real"]["fridge"], f"air={r['air']:.1f}")

# 3. iSpindel via MQTT and HTTP
for k, v in {"gravity": "1.048", "temperature": "21.3", "battery": "3.95", "tilt": "55.1"}.items():
    c.publish(f"ispindel/iSpindel001/{k}", v)
time.sleep(1.5)
s = req("/api/status")
check("ispindel via MQTT", s["ispindel"]["gravity"] == 1.048 and s["ispindel"]["name"] == "iSpindel001")
req("/ispindel", {"name": "iSpindel001", "gravity": 1.046, "temperature": 20.9, "battery": 3.9, "angle": 54})
s = req("/api/status")
check("ispindel via HTTP", s["ispindel"]["gravity"] == 1.046)
req("/api/config", {"ispindel": {"temp_blend": True}})
time.sleep(6)
s = req("/api/status")
ferm, isp = s["fermenter_temp"], (s.get("ispindel") or {}).get("temperature")
ok = s.get("control_source") == "average" and ferm is not None and isp is not None
avg = round((ferm + isp) / 2.0, 2) if ok else None
check("control_temp is probe/iSpindel average", ok and abs(s["control_temp"] - avg) < 0.05, s.get("control_temp"))
req("/api/config", {"ispindel": {"temp_blend": False}})

# 4. setpoint via MQTT command
c.publish("fermenter/set/setpoint", "17.5")
time.sleep(1.5)
check("setpoint via MQTT", req("/api/status")["setpoint"] == 17.5)

# 5. validation
check("bad setpoint rejected", req("/api/control", {"setpoint": 99}).get("_status") == 400)
check("manual blocked outside manual mode", req("/api/manual", {"outlet": "heater", "on": True}).get("_status") == 400)
check("secrets masked", req("/api/config")["mqtt"]["password"] == "")

# 6. missed pulse -> desync -> trend alarm
#    turn mode off (fridge off pulse is dropped -> real fridge stays ON)
req("/api/control", {"setpoint": 10})
for _ in range(40):
    if req("/api/status")["cooling"]:
        break
    time.sleep(1)
check("cooling before missed-pulse test", req("/api/status")["cooling"])
req("/api/config", {"air_min": 15})  # raise the floor so the sim runs away quickly
sim(miss="fridge")
req("/api/control", {"mode": "off"})
time.sleep(1.5)
s, r = req("/api/status"), sim()
check("desync created (sw OFF, real ON)", not s["cooling"] and r["real"]["fridge"])
# runaway guard: real fridge keeps cooling -> air drops below air_min-1 -> auto resync
t0 = time.time()
while time.time() - t0 < 120:
    s, r = req("/api/status"), sim()
    if "fridge_stuck_on" in s["alarms"]:
        break
    time.sleep(1)
time.sleep(3)
s, r = req("/api/status"), sim()
check("runaway detected + auto-resynced", "fridge_stuck_on" in s["alarms"] and not r["real"]["fridge"],
      f"air={r['air']:.1f} real={r['real']}")

time.sleep(5)
check("no double toggle while latched", not sim()["real"]["fridge"] and "fridge_stuck_on" in req("/api/status")["alarms"])
req("/api/alarms/clear", {})
check("latched alarm cleared by user", "fridge_stuck_on" not in req("/api/status")["alarms"])
req("/api/config", {"air_min": 0.5})

# 7. manual resync endpoint
sim(outlet="heater")  # someone pressed the heater button by hand
req("/api/resync", {"outlet": "heater", "on": True})
check("resync marks state without pulse", req("/api/status")["heating"] and sim()["real"]["heater"])
req("/api/control", {"mode": "manual"})
req("/api/manual", {"outlet": "heater", "on": False})
check("manual off", not req("/api/status")["heating"] and not sim()["real"]["heater"])
check("manual interlock/rest", req("/api/manual", {"outlet": "fridge", "on": True}).get("_status") in (None, 400))

# 8. sensor failure -> safe off; iSpindel temp backup
req("/api/control", {"mode": "beer", "setpoint": 30})
sim(fail=["fermenter"])
time.sleep(12)
s = req("/api/status")
check("probe failure alarm", "sensor_fermenter" in s["alarms"])
check("falls back to iSpindel temp", "using_ispindel_temp" in s["alarms"], s["status"])
sim(fail=[])
time.sleep(3)
check("alarm clears", "sensor_fermenter" not in req("/api/status")["alarms"])
req("/api/control", {"mode": "off"})
time.sleep(2)
s, r = req("/api/status"), sim()
check("final consistency", s["cooling"] == r["real"]["fridge"] and s["heating"] == r["real"]["heater"], str(r["real"]))
print("\nFAILED:", check.failed)
sys.exit(1 if check.failed else 0)
