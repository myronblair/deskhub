"""The Hub's thermostat card: what the server passes on, and which page commands it turns into a Home Assistant call."""
import asyncio
import importlib.util
import pathlib
import sys

p = pathlib.Path(__file__).resolve().parents[2] / "web" / "server.py"
spec = importlib.util.spec_from_file_location("hubserver", p)
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)

bad = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        bad.append(name)


def entity(eid, state, **attrs):
    return {"entity_id": eid, "state": state, "attributes": {
        "hvac_modes": ["off", "auto", "heat_cool", "heat", "cool"], "min_temp": 55, "max_temp": 99, "target_temp_step": 1.0,
        "fan_modes": ["Auto", "On"], "fan_mode": "Auto", "current_temperature": 74, "temperature": None,
        "target_temp_low": None, "target_temp_high": None, **attrs}}


STATES = [entity("climate.one", "heat", temperature=70), entity("climate.two", "heat_cool", target_temp_low=66, target_temp_high=74),
          entity("climate.other", "heat", temperature=70), entity("climate.gone", "unavailable", temperature=70)]
LISTED = {"climate.one": "Hall", "climate.two": "", "climate.gone": "Gone", "climate.missing": "Missing", "lock.door": "Door"}
msg = srv.ha_message(STATES + [{"entity_id": "lock.door", "state": "locked"}], [], [], LISTED)
one, two, gone = msg["climate"]
check("only listed climate entities that exist", [t["id"] for t in msg["climate"]] == ["climate.one", "climate.two", "climate.gone"])
check("name from the settings, else Home Assistant's", one["name"] == "Hall" and two["name"] == "climate.two")
check("schedule mode is not offered", one["modes"] == ["heat", "cool", "heat_cool", "off"])
check("no thermostats set up", srv.ha_message(STATES, [], [])["climate"] == [])

strip = [{"entity_id": f"switch.strip_{n}", "state": "off", "attributes": {"friendly_name": "Channel 1 Socket"}} for n in ("a", "b")]
items = srv.ha_message(strip, ["switch.strip_a", "switch.strip_b"], [], None, {"switch.strip_a": "Reading Lamp"})["items"]
check("a button's name from the settings, else Home Assistant's", [i["name"] for i in items] == ["Reading Lamp", "Channel 1 Socket"])

call = srv.climate_call
check("target", call(one, {"temp": 71}) == ("climate/set_temperature", {"entity_id": "climate.one", "temperature": 71}))
for v in (54, 100, "71", None, True, float("nan"), float("inf"), [71]):
    check(f"target {v!r} refused", call(one, {"temp": v}) is None)
check("range", call(two, {"lo": 65, "hi": 75}) == ("climate/set_temperature", {"entity_id": "climate.two", "target_temp_low": 65, "target_temp_high": 75}))
for lo, hi in ((75, 65), (70, 70), (40, 70), (70, 120), (None, 70)):
    check(f"range {lo}-{hi} refused", call(two, {"lo": lo, "hi": hi}) is None)
check("range refused with one target", call(one, {"lo": 65, "hi": 75}) is None)
check("target refused with a range", call(two, {"temp": 70}) is None)
check("mode", call(one, {"mode": "cool"}) == ("climate/set_hvac_mode", {"entity_id": "climate.one", "hvac_mode": "cool"}))
check("other modes refused", call(one, {"mode": "auto"}) is None and call(one, {"mode": ["heat"]}) is None)
check("fan", call(one, {"fan": "On"}) == ("climate/set_fan_mode", {"entity_id": "climate.one", "fan_mode": "On"}))
check("unknown fan refused", call(one, {"fan": "Turbo"}) is None)
check("nothing to do", call(one, {}) is None)
check("not answering: refused", call(gone, {"temp": 71}) is None)


async def board():
    b, calls = srv.Board("t", True), []
    b.feeds = {"ha": {}}
    b.climate = {t["id"]: t for t in msg["climate"]}

    async def change(service, data, timeout=10):
        calls.append((service, data["entity_id"]))
        return took
    took, said = True, []

    async def service(name, data, timeout=10):
        calls.append((name, data["entity_id"]))

    async def broadcast(text):
        said.append(text)
    b.ha_service, b.broadcast, srv.THERMO_NUDGES = service, broadcast, (0, 0)
    b.ha_change = change
    for eid in ("climate.one", "climate.other", "lock.door", ""):
        await b.ha_climate({"type": "ha_climate", "id": eid, "temp": 71})
    await b.ha_climate({"type": "ha_climate", "id": ["climate.one"], "temp": 71})
    check("only a listed thermostat is ever called", calls == [("climate/set_temperature", "climate.one")])

    await asyncio.gather(*b.nudges.values())
    check("a change is followed by fresh readings", calls[1:] == [("homeassistant/update_entity", "climate.one")] * 2 and not said)
    calls.clear()
    took = False
    await b.ha_climate({"type": "ha_climate", "id": "climate.one", "temp": 71})
    check("a refused change is reported and not followed up", len(calls) == 1 and not b.nudges and said == ['{"type": "_ha_failed", "id": "climate.one"}'])

    calls.clear()
    b.feeds = {"ha": {"toggle": ["light.a", "valve.a", "lock.a", "cover.a"]}}
    for eid, to in (("light.a", ""), ("valve.a", "open"), ("valve.a", "close"), ("valve.a", ""), ("valve.a", "toggle"),
                    ("valve.b", "open"), ("lock.a", "open"), ("cover.a", "open")):
        await b.ha_toggle(eid, to)
    check("lights toggle, valves open or close, nothing else",
          calls == [("light/toggle", "light.a"), ("valve/open_valve", "valve.a"), ("valve/close_valve", "valve.a")])

asyncio.run(board())
print(f"{len(bad)} problem(s)" if bad else "OK")
sys.exit(1 if bad else 0)
