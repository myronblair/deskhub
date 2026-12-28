"""The Hub's website cards: what the server passes on from the statistics server's two answers."""
import asyncio
import importlib.util
import json
import pathlib
import sys

from aiohttp import web

p = pathlib.Path(__file__).resolve().parents[2] / "web" / "server.py"
spec = importlib.util.spec_from_file_location("hubserver", p)
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)

bad = []


def check(name, ok):
    print(("ok   " if ok else "FAIL ") + name)
    if not ok:
        bad.append(name)


NOW = 1_800_000_000
SITES = [{"id": 1, "name": "Shop", "online": 2, "today": 10, "views_today": 30}, {"id": 2, "name": "Blog", "online": 0, "today": 5, "views_today": 6}]


def person(**k):
    return {"site": 1, "page": "/cart", "title": "Cart", "city": "Springfield", "region": "Ohio", "country": "United States", "device": "phone",
            "since": NOW - 90, "ip": "192.0.2.1", **k}


def live(*people, **k):
    return {"online": len(people), "sites": SITES, "visitors": list(people), "more": 0, **k}


m = srv.visitors_message(live(), NOW)
check("nobody: today's figures of all sites", (m["online"], m["today"], m["views"], m["people"]) == (0, 15, 36, []))
check("a site with nobody is listed", m["sites"][1] == {"name": "Blog", "online": 0})
one = srv.visitors_message(live(person()), NOW)["people"][0]
check("one visitor, only the shown fields", one == {"site": "Shop", "page": "Cart", "place": "Springfield, Ohio, United States", "device": "phone", "secs": 90})
check("60 visitors at most", len(srv.visitors_message(live(*[person()] * 80, more=7), NOW)["people"]) == 60)
odd = srv.visitors_message(live(person(title="\u202eevil\x00\n<b>x</b> " + "y" * 500, city=None, region="", country="", device="<i>", site=99, since="nonsense")), NOW)["people"][0]
check("long and odd titles are cut and cleaned", odd["page"].startswith("evil <b>x</b> yyy") and len(odd["page"]) <= 80)
check("unknown place, device, site and time", (odd["place"], odd["device"], odd["site"], odd["secs"]) == ("Unknown", "", "Site", None))
check("no title: the address", srv.visitors_message(live(person(title="")), NOW)["people"][0]["page"] == "/cart")
for v, want in (("2027-01-15T07:58:30Z", 90), ("2027-01-15T07:58:30", 90), ("2027-01-15T02:58:30-05:00", 90), (NOW + 50, 0), (True, None), (None, None), (float("nan"), None)):
    check(f"since {v!r}", srv.visitors_message(live(person(since=v)), NOW)["people"][0]["secs"] == want)
check("wrong figures count as 0", srv.visitors_message({"online": "5", "sites": [{"id": 1, "online": float("inf"), "today": -4}, "x"], "visitors": ["x"]}, NOW)["online"] == 0)
for wrong in ({}, {"sites": {}, "visitors": []}, {"error": "no"}):
    try:
        srv.visitors_message(wrong)
        check(f"{wrong} refused", False)
    except ValueError:
        check(f"{wrong} refused", True)

t = srv.traffic_message({"link": "javascript:alert(1)", "numbers": [{"label": "visitors today", "value": 41}] * 5,
                         "sites": [{"name": "Shop", "up": False}, {"name": "Blog", "up": True}, {"name": "New", "up": None}]})
check("traffic: three figures, sites down, no odd link", len(t["numbers"]) == 3 and t["numbers"][0]["value"] == "41" and t["down"] == ["Shop"] and t["link"] == "")
check("traffic: link from the settings first", srv.traffic_message({"link": "https://a.example/"}, "https://b.example/")["link"] == "https://b.example/")


async def loop():
    asked, answer = [], {"body": json.dumps(live(person())), "status": 200}

    async def handle(request):
        asked.append((request.headers.get("Host"), request.headers.get("Authorization")))
        return web.Response(text=answer["body"], status=answer["status"], content_type="application/json")
    app = web.Application()
    app.router.add_get("/live", handle)
    run = web.AppRunner(app)
    await run.setup()
    site = web.TCPSite(run, "127.0.0.1", 0)
    await site.start()
    url = f"http://127.0.0.1:{run.addresses[0][1]}/live"

    async def first(cfg):
        b, said = srv.Board("t", True), []

        async def broadcast(text):
            said.append(text)
        b.broadcast = broadcast
        job = asyncio.create_task(b.http_feed_loop("visitors", cfg))
        for _ in range(100):
            await asyncio.sleep(0.05)
            if said:
                break
        job.cancel()
        return said[0] if said else ""
    text = await first({"url": url, "token": "read-key", "host": "stats.example.com"})
    check("asked by name with the key", asked == [("stats.example.com", "Bearer read-key")])
    check("the key is not passed on", '"online":1' in text and "read-key" not in text and "192.0.2.1" not in text)
    for name, body, status in (("not JSON", "<html>", 200), ("a list", "[]", 200), ("no access", "{}", 403)):
        answer.update(body=body, status=status)
        check(f"{name}: offline", json.loads(await first({"url": url})) == {"type": "_visitors", "offline": True})
    await run.cleanup()
    check("server gone: offline", json.loads(await first({"url": url})) == {"type": "_visitors", "offline": True})

asyncio.run(loop())
print(f"{len(bad)} problem(s)" if bad else "OK")
sys.exit(1 if bad else 0)
