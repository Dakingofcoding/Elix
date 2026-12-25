"""Quick checks: python test_elix.py  (no side effects: commands are routed, never executed)."""
import os
import tempfile
from pathlib import Path

os.environ["ELIX_DB"] = str(Path(tempfile.mkdtemp()) / "server.db")  # keep the real memory untouched

from brain import redact
from commands import route
from hacking import port_scan
from memory import Memory
from tools import HUD_NAMES, REGISTRY, claude_tools

mem = Memory(Path(tempfile.mkdtemp()) / "t.db")


def r(text, smart=False):
    return route(text, mem, smart)


def rh(text, smart=False):   # route in hack mode
    return route(text, mem, smart, hack=True)


def tool_of(text, smart=False):
    a = r(text, smart)
    return a.tool if a else None


# routing -> tools
assert tool_of("open notepad") == "open_app"
assert tool_of("Elix, close chrome") == "close_app"
assert tool_of("open youtube") == "open_url"
assert tool_of("open my downloads") == "open_path"
assert tool_of("shut down the computer") == "power"
assert tool_of("run command Get-Date") == "run_shell"
assert tool_of("new tab") == "browser" and r("close this tab").args == {"action": "close_tab"}
assert tool_of("play enter sandman") == "play_youtube"
assert tool_of("volume up") == "media"
assert tool_of("scan my network") == "scan_network"
assert tool_of("port scan 192.168.1.1") == "port_scan" and r("port scan 192.168.1.1").args["target"] == "192.168.1.1"
assert tool_of("run a security audit") == "security_audit"
assert tool_of("show connections") == "connections"
assert tool_of("scan wifi networks") == "wifi_scan"
assert tool_of("check my password") == "check_password"
assert tool_of("hack mode") == "hack_mode" and r("hack mode off").args == {"on": False}
assert tool_of("change the color to purple") == "set_hud_color" and r("change the color to purple").args == {"color": "purple"}
assert tool_of("set the theme to #00ffaa") == "set_hud_color"
assert tool_of("start recording roblox") == "start_recording" and r("start recording roblox").args == {"window": "Roblox"}
assert tool_of("stop recording") == "stop_recording"
assert tool_of("make me a youtube channel") == "youtube_create_channel"
assert r("what's on my screen?").vision == "screen"
assert r("what am I holding").vision == "camera"
# with an AI brain, ambiguous requests go to the agent
assert r("open the budget spreadsheet from last week", smart=True) is None
assert r("tell me about black holes") is None

# memory keeps original casing
assert r("remember that my name is Ina").say and "my name is Ina" in mem.facts()[0]
assert r("forget my name").say.startswith("Done")

# every routed tool exists; dangerous tools are flagged
for name in ("close_app", "delete_path", "kill_process", "run_shell", "youtube_upload", "youtube_comment", "empty_recycle_bin"):
    assert REGISTRY[name].is_dangerous({"name": "x", "path": "x", "action": "x"}), name
assert REGISTRY["power"].is_dangerous({"action": "shutdown"}) and not REGISTRY["power"].is_dangerous({"action": "lock"})
assert not REGISTRY["open_app"].is_dangerous({"name": "notepad"})
names = {t["name"] for t in claude_tools()}
assert HUD_NAMES <= names and len(names) == len(claude_tools()) > 50

# hacking suite refuses targets outside the user's network
lines = []
assert "outside your network" in port_scan(lines.append, "8.8.8.8")

# secrets never get spoken
assert "[redacted]" in redact("key sk-proj-abcdefghijklmnopqrstuvwxyz0123")
assert "[redacted]" in redact("cc_US1YZ9cIBDetSGRnJZA3Hi9Q5tORgm88")

mem.cache("What is the capital of France?", "Paris, boss.")
assert mem.recall("what is the capital of france") == "Paris, boss."
assert r("kill the process notepad.exe").args == {"name": "notepad.exe"}

# agent loop (OpenAI path) with a simulated model: tool call -> tool result -> final answer
import asyncio  # noqa: E402

import brain as brain_mod  # noqa: E402

seen_msgs, ran = [], []


async def fake_events(msgs, tools):
    seen_msgs.append([dict(m) for m in msgs])
    if len(seen_msgs) == 1:
        assert any(t["function"]["name"] == "list_folder" for t in tools)
        yield ("text", "Checking now.")
        yield ("calls", [{"id": "call_1", "name": "list_folder", "args": '{"path": "downloads"}'}])
    else:
        assert msgs[-1]["role"] == "tool" and msgs[-1]["tool_call_id"] == "call_1" and "42 items" in msgs[-1]["content"]
        yield ("text", "You have 42 items in Downloads, boss.")
        yield ("calls", [])


async def runner(name, args):
    ran.append((name, args))
    return "C:/Users/x/Downloads has 42 items: a.txt"


async def agent_run():
    b = brain_mod.Brain(mem)
    b._claude, b._openai = None, True
    brain_mod.openai_events = fake_events
    return "".join([p async for p in b.stream("How many files in downloads?", runner=runner, tools=claude_tools())])


out = asyncio.run(agent_run())
assert ran == [("list_folder", {"path": "downloads"})], ran
assert "42 items in Downloads" in out and len(seen_msgs) == 2, out

# a provider with no credits is benched instead of failing on every question
b = brain_mod.Brain(mem)
b._claude, b._openai = None, True
assert b._ready("openai")
b._bench_if_dead("openai", RuntimeError("OpenAI 429: insufficient_quota, credit_balance_exhausted"))
assert not b._ready("openai") and not b.agentic
b2 = brain_mod.Brain(mem)
b2._claude, b2._openai = None, True
b2._bench_if_dead("openai", RuntimeError("timeout"))  # a blip is not a reason to bench
assert b2._ready("openai")
# small models sometimes write a tool call as text
allowed = {"open_app"}
assert brain_mod.Brain._parse_text_call('{"name": "open_app", "parameters": {"name": "notepad"}}', allowed) == \
    [{"function": {"name": "open_app", "arguments": {"name": "notepad"}}}]
assert brain_mod.Brain._parse_text_call('{"name": "run_shell", "parameters": {}}', allowed) == []
assert brain_mod.Brain._parse_text_call("Certainly, boss.", allowed) == []
local = brain_mod.Brain._local_tools(claude_tools())
assert {t["function"]["name"] for t in local} == set(brain_mod.LOCAL_TOOLS), "a LOCAL_TOOLS name doesn't exist"
# the local brain only gets tools that match what was said, and none for plain chat
pk = brain_mod.pick_local_tools
assert pk("hey Elix, how's it going?") == set() and pk("what's the capital of Japan?") == set()
assert pk("open notepad for me") == {"open_app", "close_app"}
assert {"list_processes", "system_status"} <= pk("which apps are hogging my memory right now?")
assert {"play_youtube", "media"} <= pk("put some lofi music on youtube") and "power" not in pk("restart the song")
assert "power" in pk("restart the computer") and "open_app" not in pk("restart the computer")
assert "type_text" not in brain_mod.LOCAL_TOOLS and "press_keys" not in brain_mod.LOCAL_TOOLS

# "search / find a THING" is a web search, not a file hunt and not a network scan
assert r("search for a tv").tool == "web_search"
assert r("find a tv").tool == "web_search" and r("find a tv").args["query"] == "tv"
# but IN HACK MODE, "search/find the TV" means the real TV *device* on the network
assert rh("search for a tv").tool == "find_device" and rh("search for a tv").args["kind"] == "tv"
assert rh("find the tv on my network").tool == "find_device"
assert rh("find the printer").tool == "find_device" and rh("find the printer").args["kind"] == "printer"
assert rh("search for cats").tool == "web_search"           # a non-device in hack mode is still a web search
assert "find_device" in {t["name"] for t in claude_tools()}  # the device-finder is registered
# intrusion defence: hunt attackers, and block/unblock an IP (the real "fight hackers" / "kick them out")
assert r("am i being hacked").tool == "watch_intruders"
assert r("find the hacker").tool == "watch_intruders" and r("kick the hacker out").tool == "watch_intruders"
assert r("block 203.0.113.5").tool == "block_ip" and r("block 203.0.113.5").args["ip"] == "203.0.113.5"
assert r("unblock 203.0.113.5").tool == "unblock_ip"
assert {"watch_intruders", "block_ip", "unblock_ip"} <= {t["name"] for t in claude_tools()}
# blocking an IP is a dangerous action (asks AUTHORIZE first)
assert REGISTRY["block_ip"].is_dangerous({"ip": "1.2.3.4"})
# incident report (the honest stand-in for "notify police")
assert r("make an incident report").tool == "incident_report"
assert r("report the hacker 203.0.113.5").tool == "incident_report"
assert r("report the hacker 203.0.113.5").args["ip"] == "203.0.113.5"
assert "incident_report" in {t["name"] for t in claude_tools()}
assert r("look for a cheap monitor").tool == "web_search"
assert r("find my resume file").tool == "find_files"
assert r("find a device on my network").tool == "scan_network"
assert "web_search" in pk("find a tv") and "scan_network" not in pk("find a tv")
# real-world info tools are wired
assert r("what's the weather").tool == "weather"
assert r("weather in Tokyo").tool == "weather" and r("weather in Tokyo").args["city"] == "tokyo"
assert r("what planes are overhead").tool == "show_planes"
assert r("any aircraft flying over right now").tool == "show_planes" and r("any aircraft flying over right now").args["city"] == ""
assert "weather" in pk("is it going to rain") and "flights_overhead" in pk("what's flying overhead")
# the honesty limits are in both brains
for p in (brain_mod.PERSONA, brain_mod.LOCAL_PERSONA):
    assert "CANNOT" in p and "crack" in p and "police" in p and "imagine" in p
# but the user's own webcam is explicitly allowed (not lumped in with the fantasy items)
assert "own webcam" in brain_mod.CANNOT and "allowed and consented" in brain_mod.CANNOT
# camera requests route to the vision path
for phrase in ("use the camera", "turn on my webcam", "take a photo", "who is in the room", "what am I looking at"):
    a = r(phrase)
    assert a and a.vision == "camera", phrase
# "search X and play the first video" -> deterministic youtube_play with the right query
for phrase in ("open youtube search cash and find the first video that pops up",
               "search cash and play the first video", "play the first video for cash"):
    a = r(phrase)
    assert a and a.tool == "youtube_play" and a.args["query"] == "cash", (phrase, a and (a.tool, a.args))

# routing table with a smart brain live: (sentence, tool or None for "ask the brain", args that must match)
ROUTES = [
    ("remind me to call mum in 10 minutes", "set_reminder", {}),
    ("remind me to check the camera at 5pm", "set_reminder", {}),
    ("set a timer for 5 minutes", "set_reminder", {}),
    ("set an alarm for 7am", "set_reminder", {}),
    ("wake me up at 6:30 am", "set_reminder", {}),
    ("remind me what a black hole is", None, {}),
    ("what reminders do I have", "list_reminders", {}),
    ("show my reminders", "list_reminders", {}),
    ("cancel all my reminders", "cancel_reminder", {"about": "all"}),
    ("cancel the dentist reminder", "cancel_reminder", {"about": "dentist"}),
    ("cancel the reminder to call mum", "cancel_reminder", {"about": "call mum"}),
    ("cancel my timer", "cancel_reminder", {"about": "timer"}),
    ("cancel all my timers", "cancel_reminder", {"about": "timer"}),
    ("turn off the alarm", "cancel_reminder", {"about": "wake up"}),
    ("research Mars colonies", "deep_research", {"topic": "Mars colonies"}),
    ("do deep research on electric cars", "deep_research", {"topic": "electric cars"}),
    ("show me a 3d earth", "show_earth", {"city": ""}),
    ("show the globe", "show_earth", {}),
    ("show me Tokyo on the globe", "show_earth", {"city": "tokyo"}),
    ("what's the tallest mountain on earth", None, {}),
    ("FIND NEARBY PLANES", "show_planes", {"city": ""}),
    ("show me a 3d view of planes nearby", "show_planes", {"city": ""}),
    ("planes over London", "show_planes", {"city": "london"}),
    ("find flights to Paris", None, {}),
    ("show me a blueprint of an iron man helmet", "show_blueprint", {"subject": "iron man helmet"}),
    ("show me the arc reactor blueprints", "show_blueprint", {"subject": "arc reactor"}),
    ("close the panel", "close_panel", {}),
    ("hide the globe", "close_panel", {}),
    ("close chrome", "close_app", {"name": "chrome"}),
    ("play Ashen Miles", "roblox_play", {"game": "Ashen Miles"}),
    ("play Adopt Me on roblox", "roblox_play", {"game": "Adopt Me"}),
    ("open roblox player and play ashen miles", "roblox_play", {"game": "ashen miles"}),
    ("play sunflower", "play_youtube", {"query": "sunflower"}),
    ("play enter sandman on youtube", "play_youtube", {"query": "enter sandman"}),
    ("google best pizza near me", "web_search", {"query": "best pizza near me"}),
    ("search for a tv", "web_search", {"query": "a tv"}),
    ("google it", None, {}),
    ("what is the capital of Japan", None, {}),
    ("who invented the telephone", None, {}),
    ("open notepad", "open_app", {"name": "notepad"}),
    ("open youtube", "open_url", {"url": "youtube"}),
    ("open your browser", "open_url", {"url": "https://www.google.com"}),
    ("start recording roblox", "start_recording", {}),
    ("volume up", "media", {}),
    ("scan my network", "scan_network", {}),
    ("shut down the computer", "power", {}),
]
_bad = []
for _text, _tool, _args in ROUTES:
    _a = r(_text, smart=True)
    _got = (_a.tool or f"says {_a.say!r}") if _a else None
    if _got != _tool or _a and any(_a.args.get(k) != v for k, v in _args.items()):
        _bad.append((_text, _got, _a.args if _a else {}))
    assert not _tool or _tool in REGISTRY, f"{_tool} isn't registered"
assert not _bad, "\n".join(map(str, _bad))

# startup brings the local brain up: against a fake Ollama with no model, Elix downloads it with progress
import json as _json  # noqa: E402
import socket  # noqa: E402
import threading  # noqa: E402
import time as _time  # noqa: E402

import uvicorn  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.responses import StreamingResponse  # noqa: E402

fake, pulled = FastAPI(), {"done": False}
fake.get("/api/version")(lambda: {"version": "test"})
fake.get("/api/tags")(lambda: {"models": [{"name": brain_mod.OLLAMA_MODEL}] if pulled["done"] else []})


@fake.post("/api/pull")
def _fake_pull():
    def gen():
        for done in (0, 50, 100):
            yield _json.dumps({"status": "pulling", "total": 100, "completed": done}) + "\n"
        pulled["done"] = True
        yield _json.dumps({"status": "success"}) + "\n"
    return StreamingResponse(gen(), media_type="application/x-ndjson")


with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))
    fake_port = _s.getsockname()[1]
fake_srv = uvicorn.Server(uvicorn.Config(fake, host="127.0.0.1", port=fake_port, log_level="error"))
threading.Thread(target=fake_srv.run, daemon=True).start()
while not fake_srv.started:
    _time.sleep(0.05)
real_url, brain_mod.OLLAMA_URL = brain_mod.OLLAMA_URL, f"http://127.0.0.1:{fake_port}"
statuses = []


class SpyBrain(brain_mod.Brain):
    def __setattr__(self, k, v):
        if k == "local_status":
            statuses.append(v)
        super().__setattr__(k, v)


sb = SpyBrain(mem)
sb._claude, sb._openai = None, False
asyncio.run(sb.ensure_local(prefer_app=False))
assert pulled["done"] and "downloading brain 50%" in statuses, statuses
assert sb.provider == f"local {brain_mod.OLLAMA_MODEL}", sb.provider
fake_srv.should_exit = True

# while the model is still downloading, Elix says so instead of a generic "offline"
brain_mod.OLLAMA_URL = f"http://127.0.0.1:{fake_port + 1}"  # nothing there
wb = brain_mod.Brain(mem)
wb._claude, wb._openai, wb.local_status = None, False, "downloading brain 45%"


async def _collect(b):
    return "".join([p async for p in b.stream("tell me a joke")])


said = asyncio.run(_collect(wb))
assert "45% done" in said and wb.provider == "downloading brain 45%", said
brain_mod.OLLAMA_URL = real_url

# security: only Elix's own page may open the control socket; only the tray app may summon
from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

import server  # noqa: E402

# a tool that failed is never announced as a success, and raw errors are never spoken
SR = server.spoken_result
assert SR("open_app", "I couldn't find an app called zorb on this PC, sir.", "Opening zorb.").startswith("I couldn't")
assert SR("media", "I couldn't change the volume.", "Turning it up.").startswith("I couldn't")
assert SR("media", "ok", "Turning it up.") == "Turning it up." and SR("weather", "It's 25 degrees.") == "It's 25 degrees."
assert "Traceback" not in SR("weather", "Error: Traceback boom") and "boom" not in SR("weather", "Error: Traceback boom")


class _FakeWS:
    def __init__(self):
        self.sent = []

    async def send_json(self, m):
        self.sent.append(m)


async def _server_checks():
    from pc import Tool

    def boom(emit):
        emit.panel(kind="text", title="T", text="https://example.com/" + "a" * 60)
        raise RuntimeError("LLM 413: secret internals")

    async def bad_turn():
        raise RuntimeError("LLM 413: secret internals")

    REGISTRY["_boom"] = Tool("_boom", "test", {"type": "object", "properties": {}}, boom)
    s = server.Session(_FakeWS())
    try:
        res = await s.run_tool("_boom", {})
        await s.guard(bad_turn())
        await asyncio.sleep(0.1)
    finally:
        del REGISTRY["_boom"]
    assert res.startswith("Error") and "413" not in res, res
    assert not any("413" in str(m) for m in s.ws.sent), s.ws.sent
    assert any(m["type"] == "panel" and m["text"].endswith("a" * 60) for m in s.ws.sent), s.ws.sent
    assert any(m["type"] == "sentence" for m in s.ws.sent)
    # a due reminder is spoken by the HUDs on this PC only, and falls back to notify() when none is open
    due, told = [["stretch"], ["drink water"]], []
    server.due_reminders, server.notify = (lambda: due.pop(0) if due else []), told.append
    here, phone = server.Session(_FakeWS()), server.Session(_FakeWS())
    phone.local = False
    server.CLIENTS.update({here, phone})
    loop_task = asyncio.create_task(server.reminder_loop(0.3))
    await asyncio.sleep(0.15)
    server.CLIENTS.discard(here)
    await asyncio.sleep(0.5)
    loop_task.cancel()
    server.CLIENTS.discard(phone)
    assert any("stretch" in m.get("text", "") for m in here.ws.sent) and not phone.ws.sent
    assert told == ["drink water"], told


_real = server.due_reminders, server.notify
asyncio.run(_server_checks())
server.due_reminders, server.notify = _real

# who may drive Elix over the WebSocket (pure-function auth check)
A = server.ws_allowed
assert A(f"http://127.0.0.1:{server.PORT}", "x", "127.0.0.1", None)        # the PC's own HUD: no code
assert A(None, "x", "127.0.0.1", None)                                      # the tray (no origin): no code
assert not A(f"http://127.0.0.1:{server.PORT}", "10.0.0.5:8777", "10.0.0.9", None)  # forged localhost from a remote IP: no
assert A("http://10.0.0.5:8777", "10.0.0.5:8777", "10.0.0.9", server.TOKEN)         # paired device, Elix's own page: yes
assert not A("http://10.0.0.5:8777", "10.0.0.5:8777", "10.0.0.9", "nope")           # paired device, wrong code: no
assert not A("https://evil.example", "10.0.0.5:8777", "10.0.0.9", server.TOKEN)     # right code, foreign page: no

# security over a live socket: a paired device connects (LAN mode is on in tests); summon reaches only the popup
client = TestClient(server.app)                 # TestClient's Host is "testserver"
paired = {"origin": "http://testserver"}
with client.websocket_connect(f"/ws?token={server.TOKEN}", headers=paired) as tab, \
        client.websocket_connect(f"/ws?popup=1&token={server.TOKEN}", headers=paired) as ws:
    assert tab.receive_json()["type"] == "hello" and ws.receive_json()["type"] == "hello"
    assert client.post("/summon").json()["clients"] == 1  # the popup only, not ordinary tabs
    assert ws.receive_json()["type"] == "summon"
for bad in [{"origin": "https://evil.example"}, {"origin": "null"}, paired]:  # foreign origin, or (last) no token
    qs = "" if bad is paired else f"?token={server.TOKEN}"
    try:
        with client.websocket_connect("/ws" + qs, headers=bad) as ws:
            ws.receive_json()
        raise AssertionError(f"disallowed connection was allowed: {bad}")
    except WebSocketDisconnect:
        pass
assert client.post("/summon", headers={"origin": "https://evil.example"}).status_code == 403
print(f"ALL ELIX TESTS PASSED ({len(names)} tools, agent loop ok, origin lock ok)")
