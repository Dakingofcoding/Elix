"""ELIX core server - Enhanced Logical Intelligent Xystem.

    python server.py          -> http://127.0.0.1:8777

Pipeline: mic -> browser speech recognition -> /ws -> fast command router or the AI agent
(tool use) -> sentence-by-sentence streaming -> /tts (Elix voice) -> HUD plays while the
rest generates. Dangerous tools pause for an AUTHORIZE card in the HUD.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import itertools
import json
import os
import re
import sys
import webbrowser
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

HERE = Path(__file__).parent
os.chdir(HERE)
sys.path.insert(0, str(HERE))

# tiny .env loader (no extra dependency)
if (HERE / ".env").exists():
    for line in (HERE / ".env").read_text(encoding="utf-8-sig").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            if v.strip():
                os.environ.setdefault(k.strip(), v.strip().strip('"'))

import game  # noqa: E402
from brain import ADDRESS, OFFLINE_LINES, Brain, redact, speakable  # noqa: E402
from commands import route  # noqa: E402
from memory import Memory  # noqa: E402
from reminders import due_reminders, notify  # noqa: E402
from tools import CLOUD, CLOUD_TOOLS, HUD_NAMES, REGISTRY, claude_tools  # noqa: E402
from voice import synth  # noqa: E402

PORT = int(os.getenv("ELIX_PORT", "8777"))
CONFIRM = os.getenv("ELIX_CONFIRM", "on").strip().lower() not in ("off", "0", "false", "no")
# LAN mode lets your OWN devices (phone/tablet) reach Elix over Wi-Fi as a remote. Off by default (localhost only).
# When on, remote devices must present a pairing code; the PC's own HUD never needs it. The code is random and
# persisted so you only pair a device once.
LAN = os.getenv("ELIX_LAN", "off").strip().lower() in ("on", "1", "true", "yes") or CLOUD  # cloud mode is always network-reachable


def _lan_token() -> str:
    if t := os.getenv("ELIX_LAN_TOKEN", "").strip():
        return t
    f = HERE / ".elix_lan_token"
    try:
        if f.exists():
            return f.read_text().strip()
        import random
        t = f"{random.randint(0, 999999):06d}"
        f.write_text(t)
        return t
    except Exception:
        return "000000"


TOKEN = _lan_token()


def _lan_ip() -> str:
    import socket as _s
    s = _s.socket(_s.AF_INET, _s.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def _tailscale_ip() -> str:
    """The PC's Tailscale (mesh VPN) address, if Tailscale is installed and up - this is the
    address a device reaches Elix at from anywhere in the world. Empty if Tailscale isn't set up."""
    import ipaddress
    import socket as _s
    try:  # fast path: ask the tailscale CLI
        import subprocess
        r = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=4,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        for line in r.stdout.splitlines():
            if line.strip():
                return line.strip()
    except Exception:
        pass
    net = ipaddress.ip_network("100.64.0.0/10")  # the tailnet (CGNAT) range
    try:
        for res in _s.getaddrinfo(_s.gethostname(), None, _s.AF_INET):
            ip = res[4][0]
            if ipaddress.ip_address(ip) in net:
                return ip
    except Exception:
        pass
    return ""

mem = Memory()
brain = Brain(mem)
TOOLS = claude_tools()
@contextlib.asynccontextmanager
async def lifespan(_app):
    # bring the free local brain up in the background: start Ollama, download the model if missing,
    # then keep Ollama running for the whole session (relaunch it if it ever drops).
    async def _local():
        await brain.ensure_local()
        await brain.watch_local()
    tasks = [asyncio.create_task(_local())]
    if not CLOUD:
        tasks.append(asyncio.create_task(reminder_loop()))
    yield
    for task in tasks:
        task.cancel()


app = FastAPI(title="ELIX", lifespan=lifespan)
STATIC = HERE / "static"
# Cache-busting token: changes whenever any static file changes, so the HUD never runs stale cached
# code. A flaky connection used to leave the window stuck on an old copy with no pop-up panels.
try:
    CACHE_V = str(int(max((p.stat().st_mtime for p in STATIC.rglob("*") if p.is_file()), default=0)))
except Exception:
    CACHE_V = "0"
app.mount("/static", StaticFiles(directory=STATIC), name="static")
_ids = itertools.count(1)
CLIENTS: set = set()


@app.middleware("http")
async def _no_store(request, call_next):
    """Never let the browser cache the HUD code (the page or anything under /static)."""
    resp = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


async def reminder_loop(every: float = 2.0):
    """Announce reminders as they fall due: every HUD open on this PC says it, or Windows shows it if none is."""
    popups = set()
    while True:
        try:
            for what in await asyncio.to_thread(due_reminders):
                line = (f"{what[0].upper()}{what[1:]}, {ADDRESS}." if what.lower().startswith(("your ", "time to "))
                        else f"Your reminder, {ADDRESS}: {what}.")
                mem.log("assistant", line)
                heard = 0
                for s in [c for c in CLIENTS if c.local]:
                    try:
                        await s.announce(line)
                        heard += 1
                    except Exception as e:
                        print(f"[elix] reminder not delivered to a HUD: {e!r}", flush=True)
                if not heard:   # notify() may wait for a click, so never hold the loop up for it
                    t = asyncio.create_task(asyncio.to_thread(notify, what))
                    popups.add(t)
                    t.add_done_callback(popups.discard)
        except Exception as e:
            print(f"[elix] reminder check failed: {e!r}", flush=True)
        await asyncio.sleep(every)

# Only Elix's own page may drive him. Browsers send an Origin header with every WebSocket, so this
# stops any other website you visit from connecting to 127.0.0.1 and issuing (and approving) commands.
# Local scripts and the tray app send no Origin at all.
OWN_ORIGINS = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}


def own_origin(origin: str | None) -> bool:
    return origin is None or origin.rstrip("/") in OWN_ORIGINS


def ws_allowed(origin: str | None, host: str, client_ip: str, token: str | None) -> bool:
    """Who may drive Elix over the WebSocket.
    - The PC itself (loopback client with an own/localhost origin, or the tray with no origin): always, no code.
    - A device on your network: only in LAN mode, with the pairing code, and only from Elix's own served page.
    A remote client can't slip in by forging a localhost Origin header, because it isn't a loopback client."""
    o = (origin or "").rstrip("/")
    loopback = client_ip in ("127.0.0.1", "::1", "")
    if loopback and own_origin(origin):
        return True
    return bool(LAN and token == TOKEN and o and o == f"http://{host}")


def _index_html() -> str:
    """Serve index.html with a cache-busting version stamped onto the code URLs, so the HUD always
    loads the current app.js / style.css / panel.js (dynamic imports read window.__ELIX_V__)."""
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    v = CACHE_V
    html = html.replace("/static/style.css", f"/static/style.css?v={v}")
    html = html.replace("/static/app.js", f"/static/app.js?v={v}")
    html = html.replace("</head>", f'<script>window.__ELIX_V__="{v}";</script>\n</head>', 1)
    return html


@app.get("/")
def index():
    return Response(_index_html(), media_type="text/html", headers={"Cache-Control": "no-store"})


@app.get("/stats")
def stats():
    import psutil

    vm = psutil.virtual_memory()
    bat = psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
    return {"cpu": psutil.cpu_percent(), "ram": vm.percent, "brain": brain.provider,
            "battery": round(bat.percent) if bat else None, "rec": game.recording()}


class TTSIn(BaseModel):
    text: str


@app.post("/tts")
async def tts(body: TTSIn):
    text = speakable(body.text)
    if not text:
        return Response(status_code=204)
    try:
        return Response(await synth(text), media_type="audio/mpeg")
    except Exception as e:
        print(f"[elix] voice failed: {e!r}", flush=True)
        return JSONResponse({"error": "voice unavailable"}, status_code=503)


# --------------------------------------------------------------------------
def grab_screen_b64() -> str:
    from PIL import ImageGrab

    img = ImageGrab.grab()
    img.thumbnail((1568, 1568))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode()


# A tool result that starts like this did not work, so Elix must never speak the cheerful line for it.
FAILED = ("Error", "Unknown tool", "The user denied", "I couldn't", "I can't")
# For these the tool's own result is spoken, never a line written before it ran.
REPORT = {"open_app", "close_app", "open_url", "web_search", "play_youtube", "youtube_play", "roblox_play", "set_reminder",
          "list_reminders", "cancel_reminder", "deep_research", "show_earth", "show_planes", "show_blueprint", "show_panel",
          "close_panel", "browser_signin", "browser_resume"}
# API keys only: the wider redact() would also mangle long web links in a research report.
_KEYS = re.compile(r"(?<![A-Za-z0-9])(gsk_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_\-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})")


def spoken_result(tool: str, result, say: str = "") -> str:
    """What to say after a routed tool ran: the truth, in plain words."""
    if isinstance(result, tuple):   # (text, image)
        result = result[0]
    result = str(result or "")
    if result.startswith("The user denied"):
        return f"Understood, {ADDRESS}. Standing down."
    if result.startswith(("Error", "Unknown tool")):   # the details are in the log
        return f"I'm afraid that didn't work, {ADDRESS}."
    if result.startswith(FAILED) or tool in REPORT or not say:
        return result
    return say


_SENT = re.compile(r"(.+?[.!?…]+[\"')\]]*)\s+", re.S)


class Session:
    def __init__(self, ws: WebSocket):
        self.ws = ws
        self.task: asyncio.Task | None = None
        self.pending: dict[int, asyncio.Future] = {}
        self.hack = False   # sticky hack mode (set by the HUD button or the "hack mode" command)
        self.local = True   # connection is from this PC (set in ws_endpoint); remote devices get False
        self.popup = False

    async def send(self, **msg):
        await self.ws.send_json(msg)

    async def sentence(self, text: str):
        text = speakable(text)
        if text:
            game.note(text)  # becomes voice-over if a recording is running
            await self.send(type="sentence", text=text)

    async def say(self, text: str):
        """Speak a complete reply (router lines, tool results, vision answers)."""
        text = (text or "").strip()
        if not text:
            return
        mem.log("assistant", text)
        for s in _SENT.split(text + " "):
            if s.strip():
                await self.sentence(s)
        await self.send(type="done", text=redact(text))

    async def announce(self, text: str):
        """Say something nobody just asked for (a reminder falling due)."""
        await self.send(type="activity", text="reminder")
        await self.sentence(text)
        await self.send(type="done", text=redact(text))

    # ------------------------------------------------------------ tools
    async def ask_confirm(self, text: str) -> bool:
        cid = next(_ids)
        fut = asyncio.get_running_loop().create_future()
        self.pending[cid] = fut
        await self.send(type="activity", text=f"awaiting authorization: {text}")
        await self.send(type="confirm", id=cid, text=text)
        try:
            return await asyncio.wait_for(fut, 180)
        except asyncio.TimeoutError:
            return False
        finally:
            self.pending.pop(cid, None)

    async def run_tool(self, name: str, args: dict):
        if name == "remember":
            fact = str(args.get("fact", "")).strip()
            if not fact:
                return f"There's nothing to remember yet, {ADDRESS} - tell me what to keep in mind."
            mem.remember(fact)
            return f"Noted, {ADDRESS}. I'll remember that."
        if name == "forget":
            about = str(args.get("about", "")).strip()
            n = mem.forget(about) if about else 0
            return (f"Done, {ADDRESS} - I've let go of {n} note{'s' if n != 1 else ''} about {about}." if n
                    else f"I had nothing saved about {about}, {ADDRESS}.")
        if name == "close_elix":
            await self.send(type="close")
            return f"Very good, {ADDRESS}. Closing the interface - say 'Elix' or press the Apps key to bring me back."
        if name in HUD_NAMES:
            if name == "set_hud_color":
                await self.send(type="theme", color=str(args.get("color", "fire")))
                return f"HUD color set to {args.get('color')}."
            if name == "check_password":
                await self.send(type="password_check")
                return "The password checker is open in the HUD. The user types the password there privately."
            if name == "hack_mode":
                self.hack = bool(args.get("on", True))
                await self.send(type="hack", on=self.hack, title="hack mode", sticky=True)
                return "Hack mode visuals toggled."
        if CLOUD and name not in CLOUD_TOOLS:
            return (f"I can't do that from the cloud, {ADDRESS} - '{name}' needs the Elix running on your PC "
                    "(camera, your network, the desktop and so on). Ask the Elix on your computer for that one.")
        tool = REGISTRY.get(name)
        if not tool:
            return f"Unknown tool {name}."
        if CONFIRM and tool.is_dangerous(args):
            if not await self.ask_confirm(tool.confirm_text(args)):
                return "The user denied authorization for this action. Don't retry it unless they ask."
        loop = asyncio.get_running_loop()

        def emit(line):
            asyncio.run_coroutine_threadsafe(self.send(type="term", text=redact(str(line))[:4000]), loop)

        emit.say = lambda text: asyncio.run_coroutine_threadsafe(self.sentence(text), loop)

        def panel(**data):   # pop something up in the HUD: emit.panel(kind="text", title=..., text=...)
            data = {k: _KEYS.sub("[redacted]", v) if isinstance(v, str) else v for k, v in data.items()}
            asyncio.run_coroutine_threadsafe(self.send(type="panel", **data), loop)

        emit.panel = panel
        await self.send(type="activity", text=f"{name} {json.dumps(args)[:120]}")
        if tool.hack:
            await self.send(type="hack", on=True, title=name.replace("_", " "))
            emit(f"$ elix --{name.replace('_', '-')} {' '.join(f'{k}={v}' for k, v in args.items())}")
        try:
            return await asyncio.to_thread(tool.fn, emit, **args)
        except Exception as e:
            print(f"[elix] tool {name} failed: {e!r}", flush=True)
            if isinstance(e, TypeError):
                return f"Error: {name} was called with the wrong arguments. It takes: {', '.join(tool.schema['properties']) or 'none'}."
            return f"Error: {name} didn't work ({type(e).__name__}). Tell the user plainly that it failed."
        finally:
            if tool.hack:
                await self.send(type="hack", on=False)

    # ------------------------------------------------------------ turns
    async def handle_user(self, text: str):
        mem.log("user", text)
        action = await asyncio.to_thread(route, text, mem, smart=brain.agentic, hack=self.hack)

        if action and action.vision:
            if action.vision == "screen":
                await self.send(type="activity", text="vision: capturing screen")
                img = await asyncio.to_thread(grab_screen_b64)
                return await self.say(await brain.see(img, "image/jpeg", action.question))
            return await self.send(type="need_camera", question=action.question)

        if action:
            if action.tool:
                result = await self.run_tool(action.tool, action.args)
                return await self.say(spoken_result(action.tool, result, action.say))
            return await self.say(action.say)

        await self.think(text)

    async def think(self, text: str):
        buf, full = "", ""
        try:
            async for piece in brain.stream(text, runner=self.run_tool, tools=TOOLS):
                full += piece
                buf += piece
                await self.send(type="token", text=piece)
                while (m := _SENT.match(buf)):
                    await self.sentence(m.group(1))
                    buf = buf[m.end():]
            if buf.strip():
                await self.sentence(buf)
            await self.send(type="done", text=redact(full))
            mem.log("assistant", full)
            if full not in OFFLINE_LINES and "out of credits" not in full and "key was rejected" not in full:
                mem.cache(text, full)
        except asyncio.CancelledError:
            if full:
                mem.log("assistant", full + " -- (interrupted by the user)")
            raise

    async def loop(self):
        _ts = _tailscale_ip() if (LAN and self.local) else ""
        await self.send(type="hello", brain=brain.provider, confirm=CONFIRM,
                        lan=LAN and self.local,
                        lan_url=(f"http://{_lan_ip()}:{PORT}" if LAN and self.local else ""),
                        ts_url=(f"http://{_ts}:{PORT}" if _ts else ""),
                        code=(TOKEN if LAN and self.local else ""))
        while True:
            msg = await self.ws.receive_json()
            kind = msg.get("type")
            if kind == "user" and (text := (msg.get("text") or "").strip()):
                self.cancel()
                self.task = asyncio.create_task(self.guard(self.handle_user(text)))
            elif kind == "stop":
                self.cancel()
                game.STOP.set()
                await self.send(type="stopped")
            elif kind == "confirm":
                fut = self.pending.get(int(msg.get("id", 0)))
                if fut and not fut.done():
                    fut.set_result(bool(msg.get("ok")))
            elif kind == "image" and msg.get("data"):
                data = msg["data"].split(",", 1)[-1]
                self.task = asyncio.create_task(self.guard(self._see(data, msg.get("question", ""))))
            elif kind == "hack":   # HUD button toggled hack mode; keep server-side routing in sync
                self.hack = bool(msg.get("on"))
            elif kind == "browser_act":   # the user clicked/typed/scrolled on the in-HUD browser panel
                asyncio.create_task(self.guard(self._browser_act(msg)))

    async def _see(self, data: str, q: str):
        await self.send(type="activity", text="vision: analysing camera frame")
        await self.say(await brain.see(data, "image/jpeg", q))

    async def _browser_act(self, msg: dict):
        """Carry out one interaction the user made on the in-HUD browser panel and repaint it."""
        import browser
        loop = asyncio.get_running_loop()

        def emit(line):
            asyncio.run_coroutine_threadsafe(self.send(type="term", text=redact(str(line))[:4000]), loop)

        def panel(**data):
            data = {k: _KEYS.sub("[redacted]", v) if isinstance(v, str) else v for k, v in data.items()}
            asyncio.run_coroutine_threadsafe(self.send(type="panel", **data), loop)

        emit.panel = panel
        await asyncio.to_thread(browser.act, emit, msg.get("action", ""), msg.get("nx"), msg.get("ny"),
                                msg.get("text"), msg.get("key"), msg.get("direction"), msg.get("url"))

    async def guard(self, coro):
        try:
            await coro
        except asyncio.CancelledError:
            pass
        except Exception as e:
            print(f"[elix] error: {e!r}", flush=True)
            try:
                await self.say(f"Something went wrong on my side, {ADDRESS}. Ask me again in a moment.")
            except Exception:
                pass

    def cancel(self):
        if self.task and not self.task.done():
            self.task.cancel()


@app.post("/summon")
async def summon(request: Request):
    """Called by the tray app when you press the Apps key: the HUD wakes up, greets you and listens."""
    if request.headers.get("origin"):  # web pages always send an Origin; the tray app never does
        raise HTTPException(403, "summon is only for the Elix tray app")
    popups = [s for s in CLIENTS if s.popup]  # only the Apps-key window, never ordinary browser tabs
    for s in popups:
        try:
            await s.send(type="summon")
        except Exception:
            CLIENTS.discard(s)
    return {"ok": True, "clients": len(popups)}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    client_ip = ws.client.host if ws.client else ""
    origin = ws.headers.get("origin")
    if not ws_allowed(origin, ws.headers.get("host", ""), client_ip, ws.query_params.get("token")):
        print(f"[elix] refused WebSocket from {client_ip or 'local'} origin {origin!r}", flush=True)
        await ws.close(code=1008)
        return
    await ws.accept()
    s = Session(ws)
    s.popup = ws.query_params.get("popup") == "1"
    s.local = client_ip in ("127.0.0.1", "::1", "")
    CLIENTS.add(s)
    try:
        await s.loop()
    except WebSocketDisconnect:
        s.cancel()
    finally:
        CLIENTS.discard(s)


if __name__ == "__main__":
    import uvicorn

    print(f"\n  ELIX online  ->  http://127.0.0.1:{PORT}   (brain: {brain.provider}, tools: {len(TOOLS)}, "
          f"confirmations: {'on' if CONFIRM else 'OFF'})\n")
    if "--no-browser" not in sys.argv:
        webbrowser.open(f"http://127.0.0.1:{PORT}")
    if LAN:
        print(f"  LAN mode ON -> open http://{_lan_ip()}:{PORT} on your own devices; pairing code: {TOKEN}\n", flush=True)
    uvicorn.run(app, host=("0.0.0.0" if LAN else "127.0.0.1"), port=PORT, log_level="warning")
