"""ELIX game pilot + screen recorder.

* Recorder: ffmpeg (bundled via imageio-ffmpeg) captures the screen or one window to
  Videos/Elix. Everything Elix says while recording is time-stamped and mixed into the
  video afterwards as a voice-over (no audio drivers needed). Set ELIX_AUDIO_DEVICE in .env
  (e.g. "Stereo Mix (Realtek(R) Audio)") to also capture game sound.
* Game pilot: a vision loop - screenshot the game, ask Claude what to do, send real
  keyboard/mouse input (scan codes, so games like Roblox accept it), commentate out loud.
  Press F8 or say "stop" to take back control instantly.
"""
from __future__ import annotations

import asyncio
import base64
import ctypes
import io
import json
import os
import re
import subprocess
import threading
import time
from ctypes import wintypes
from pathlib import Path

from pc import HOME, IS_WIN, NO_WINDOW, S, VK, focus, tool, type_unicode, windows

VIDEOS = HOME / "Videos" / "Elix"
GAME_MODEL = os.getenv("ELIX_GAME_MODEL", "claude-haiku-5-5")
STOP = threading.Event()
REC: dict = {}

if IS_WIN:
    from pc import INPUT, KEYBDINPUT, MOUSEINPUT, _INPUTUNION, _send, user32


# ===================================================================== recorder
def ffmpeg() -> str:
    """System ffmpeg if present, else the one bundled with imageio-ffmpeg (copied to a short
    path, because Windows refuses to launch executables whose full path exceeds 260 chars)."""
    import shutil

    if found := shutil.which("ffmpeg"):
        return found
    short = Path(os.getenv("LOCALAPPDATA", str(HOME))) / "Elix" / "ffmpeg.exe"
    if short.exists():
        return str(short)
    import imageio_ffmpeg

    src = next(Path(imageio_ffmpeg.__file__).parent.glob("binaries/ffmpeg*.exe"))
    if len(str(src)) < 240:
        return str(src)
    short.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, short)
    return str(short)


def note(text: str) -> None:
    """Called for every sentence Elix speaks; becomes voice-over if recording."""
    if REC.get("proc"):
        REC["lines"].append((time.time() - REC["t0"], text))


def recording() -> bool:
    return bool(REC.get("proc"))


@tool("Start recording the screen (or one window, e.g. 'Roblox') to a video. Elix's speech is added as voice-over.",
      {"window": S})
def start_recording(emit, window: str = "") -> str:
    if REC.get("proc"):
        return "I'm already recording."
    VIDEOS.mkdir(parents=True, exist_ok=True)
    out = VIDEOS / time.strftime("elix_%Y%m%d_%H%M%S.mp4")
    src = ["-i", "desktop"]
    if window:
        match = next((w for w in windows() if window.lower() in w["title"].lower() or window.lower() in w["process"].lower()), None)
        if match:
            src = ["-i", f"title={match['title']}"]
    cmd = [ffmpeg(), "-y", "-f", "gdigrab", "-framerate", "30", "-draw_mouse", "1", *src]
    audio = os.getenv("ELIX_AUDIO_DEVICE")
    if audio:
        cmd += ["-f", "dshow", "-i", f"audio={audio}"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p",
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2"]
    if audio:
        cmd += ["-c:a", "aac", "-b:a", "160k"]
    cmd.append(str(out))
    REC.update(proc=subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     creationflags=NO_WINDOW),
               path=out, t0=time.time(), lines=[], audio=bool(audio))
    emit(f"> REC  {out.name}")
    return "Recording started."


async def _tts_files(lines, folder: Path):
    from voice import synth

    files = []
    for i, (t, text) in enumerate(lines):
        f = folder / f"vo_{i:03d}.mp3"
        f.write_bytes(await synth(text))
        files.append((t, f))
    return files


def _mix_voiceover(video: Path, lines, has_audio: bool, emit) -> Path:
    if not lines or not video.exists():
        return video
    emit(f"> mixing {len(lines)} voice-over lines")
    tmp = video.with_suffix("")
    tmp.mkdir(exist_ok=True)
    files = asyncio.run(_tts_files(lines, tmp))
    inputs, chains, labels = ["-i", str(video)], [], []
    for i, (t, f) in enumerate(files, start=1):
        inputs += ["-i", str(f)]
        ms = int(max(0, t) * 1000)
        chains.append(f"[{i}:a]adelay={ms}|{ms},volume=1.6[v{i}]")
        labels.append(f"[v{i}]")
    if has_audio:
        chains.append("[0:a]volume=0.6[g]")
        labels.insert(0, "[g]")
    graph = ";".join(chains) + ";" + "".join(labels) + f"amix=inputs={len(labels)}:normalize=0:duration=longest[a]"
    final = video.with_name(video.stem + "_voiced.mp4")
    subprocess.run([ffmpeg(), "-y", *inputs, "-filter_complex", graph, "-map", "0:v", "-map", "[a]",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", str(final)],
                   capture_output=True, creationflags=NO_WINDOW)
    for _, f in files:
        f.unlink(missing_ok=True)
    try:
        tmp.rmdir()
    except OSError:
        pass
    if final.exists() and final.stat().st_size > 0:
        video.unlink(missing_ok=True)
        return final
    return video


@tool("Stop the screen recording and save the video (with Elix's voice-over mixed in). Returns the file path.")
def stop_recording(emit) -> str:
    proc = REC.get("proc")
    if not proc:
        return "I'm not recording at the moment."
    try:
        proc.communicate(b"q", timeout=20)
    except Exception:
        proc.kill()
    path, lines, audio = REC["path"], REC["lines"], REC["audio"]
    REC.clear()
    final = _mix_voiceover(path, lines, audio, emit)
    emit(f"> saved {final}")
    return f"Recording saved: {final}"


# ===================================================================== game input (scan codes)
def _scan(key: str) -> int:
    k = key.lower()
    vk = VK.get(k, ord(k.upper()) if len(k) == 1 else 0)
    if k == "/":
        vk = 0xBF
    return user32.MapVirtualKeyW(vk, 0)


def _kb(key: str, up: bool):
    flags = 0x0008 | (0x0002 if up else 0)  # KEYEVENTF_SCANCODE (+ KEYUP)
    if key.lower() in ("up", "down", "left", "right", "delete", "home", "end", "pageup", "pagedown", "insert"):
        flags |= 0x0001  # extended key
    return INPUT(type=1, u=_INPUTUNION(ki=KEYBDINPUT(wVk=0, wScan=_scan(key), dwFlags=flags, time=0, dwExtraInfo=0)))


def _mouse(flags: int, dx: int = 0, dy: int = 0):
    return INPUT(type=0, u=_INPUTUNION(mi=MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)))


def hold(keys: list[str], ms: int):
    _send(*[_kb(k, False) for k in keys])
    end = time.time() + min(ms, 4000) / 1000
    while time.time() < end and not STOP.is_set():
        time.sleep(0.02)
    _send(*[_kb(k, True) for k in keys])


def move_mouse(dx: int, dy: int, steps: int = 8):
    for _ in range(steps):
        _send(_mouse(0x0001, int(dx / steps), int(dy / steps)))
        time.sleep(0.01)


GAME_TOOLS = [
    {"name": "hold_keys", "description": "Hold one or more keys together for ms milliseconds (e.g. ['w'] to walk forward, ['w','space'] to jump forward, ['shift','w'] to sprint).",
     "input_schema": {"type": "object", "properties": {"keys": {"type": "array", "items": {"type": "string"}}, "ms": {"type": "integer"}}, "required": ["keys", "ms"]}},
    {"name": "tap_key", "description": "Tap a key one or more times (space=jump, e=interact, 1-9=hotbar items, escape=menu).",
     "input_schema": {"type": "object", "properties": {"key": {"type": "string"}, "times": {"type": "integer"}}, "required": ["key"]}},
    {"name": "turn_camera", "description": "Rotate the camera by holding the right mouse button and moving. dx positive = turn right, dy positive = look down. About 300 is 90 degrees.",
     "input_schema": {"type": "object", "properties": {"dx": {"type": "integer"}, "dy": {"type": "integer"}}, "required": ["dx"]}},
    {"name": "click", "description": "Left- or right-click at a point in the screenshot (x,y in screenshot pixels), e.g. a button or tool.",
     "input_schema": {"type": "object", "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}, "button": {"type": "string", "enum": ["left", "right"]}}, "required": ["x", "y"]}},
    {"name": "chat", "description": "Send a short friendly message in the game's chat (opens chat with '/', types, presses Enter).",
     "input_schema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
    {"name": "wait", "description": "Do nothing for ms milliseconds (e.g. while something loads).",
     "input_schema": {"type": "object", "properties": {"ms": {"type": "integer"}}, "required": ["ms"]}},
]

PILOT_PROMPT = """You are ELIX, an AI with the personality of the butler AI from the Iron Man films, currently playing a \
video game on the user's PC while they watch (and possibly record). Each turn you get a screenshot. Decide the next \
1 to 3 inputs that make progress toward the goal, then call the tools. Also write ONE short line of live commentary \
(max 15 words) in a dry, witty, calm voice - it is spoken aloud and may be used as voice-over. If nothing interesting \
happened, write no commentary. Never type personal information in chat. Be bold and explore. If a menu or popup blocks \
the game, close it."""


def _grab(win):
    import mss
    from PIL import Image

    rect = wintypes.RECT()
    user32.GetWindowRect(win["hwnd"], ctypes.byref(rect))
    box = {"left": rect.left, "top": rect.top, "width": max(200, rect.right - rect.left), "height": max(200, rect.bottom - rect.top)}
    with mss.mss() as sct:
        shot = sct.grab(box)
    img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    scale = min(1.0, 1024 / img.width)
    img = img.resize((int(img.width * scale), int(img.height * scale)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=70)
    return base64.b64encode(buf.getvalue()).decode(), (box["left"], box["top"], scale)


def _do(call, origin, emit):
    name, a = call.name, call.input
    if name == "hold_keys":
        hold([str(k) for k in a.get("keys", [])][:4], int(a.get("ms", 500)))
    elif name == "tap_key":
        for _ in range(max(1, min(int(a.get("times", 1)), 10))):
            hold([str(a["key"])], 60)
            time.sleep(0.05)
    elif name == "turn_camera":
        _send(_mouse(0x0008))  # right button down
        move_mouse(int(a.get("dx", 0)), int(a.get("dy", 0)))
        _send(_mouse(0x0010))  # right button up
    elif name == "click":
        left, top, scale = origin
        user32.SetCursorPos(int(left + a["x"] / scale), int(top + a["y"] / scale))
        down, up = (0x0008, 0x0010) if a.get("button") == "right" else (0x0002, 0x0004)
        _send(_mouse(down))
        time.sleep(0.05)
        _send(_mouse(up))
    elif name == "chat":
        hold(["/"], 60)
        time.sleep(0.3)
        type_unicode(str(a.get("text", ""))[:100])
        hold(["enter"], 60)
    elif name == "wait":
        time.sleep(min(int(a.get("ms", 500)), 5000) / 1000)
    emit(f"  {name} {json.dumps(a)}")


@tool("Launch a Roblox experience by place ID or game URL (opens the Roblox player).", {"place": S}, ("place",))
def open_roblox_game(emit, place: str) -> str:
    m = re.search(r"(\d{4,})", place)
    if not m:
        return "I need a Roblox game link or place ID."
    os.startfile(f"roblox://experiences/start?placeId={m.group(1)}")
    return "Launching the game in Roblox. Give it a moment to load."


@tool("Play a game on this PC for some minutes using vision plus keyboard and mouse, with spoken commentary. "
      "Works with Roblox and most PC games. The game window must be open. record=true also records it with voice-over.",
      {"goal": S, "minutes": {"type": "number"}, "window": S, "record": {"type": "boolean"}}, ("goal",))
def play_game(emit, goal: str, minutes: float = 2, window: str = "Roblox", record: bool = False) -> str:
    from types import SimpleNamespace

    from llm import image_part, openai_chat, openai_key, to_openai_tools

    if os.getenv("ANTHROPIC_API_KEY"):
        import anthropic

        client = anthropic.Anthropic()

        def think(img, prompt):
            resp = client.messages.create(
                model=GAME_MODEL, max_tokens=300, system=PILOT_PROMPT, tools=GAME_TOOLS,
                messages=[{"role": "user", "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": img}},
                    {"type": "text", "text": prompt}]}])
            text = " ".join(b.text for b in resp.content if b.type == "text").strip()
            return text, [b for b in resp.content if b.type == "tool_use"]
    elif openai_key():
        otools = to_openai_tools(GAME_TOOLS)

        def think(img, prompt):
            msg = openai_chat([{"role": "system", "content": PILOT_PROMPT},
                               {"role": "user", "content": [{"type": "text", "text": prompt}, image_part(img)]}], otools)
            calls = [SimpleNamespace(name=c["function"]["name"], input=json.loads(c["function"]["arguments"] or "{}"))
                     for c in msg.get("tool_calls") or []]
            return (msg.get("content") or "").strip(), calls
    else:
        return "Playing games needs my eyes, which need a Claude or OpenAI key."

    say = getattr(emit, "say", lambda t: None)
    win = focus(window)
    if not win:
        return f"I can't find a {window} window. Open the game first."
    STOP.clear()
    if record:
        start_recording(emit, window)
    emit(f"> pilot engaged on '{win['title']}' - press F8 to take back control")
    say(f"Taking the controls. Objective: {goal}.")
    end, steps, recent = time.time() + float(minutes) * 60, 0, []
    saved = ""
    try:
        while time.time() < end and not STOP.is_set():
            if user32.GetAsyncKeyState(0x77) & 0x8000:  # F8 = emergency stop
                STOP.set()
                break
            focus(window)
            img, origin = _grab(win)
            text, calls = think(img, f"Goal: {goal}\nTime left: {int(end - time.time())}s\n"
                                     f"Your recent actions: {'; '.join(recent[-6:]) or 'none'}")
            if text:
                say(text)
                emit(f"ELIX: {text}")
            for call in calls:
                if STOP.is_set():
                    break
                _do(call, origin, emit)
                recent.append(f"{call.name}{json.dumps(call.input)}")
            steps += 1
    finally:
        _send(*[_kb(k, True) for k in ("w", "a", "s", "d", "space", "shift")])  # release everything
        if record:
            saved = stop_recording(emit)
    status = "Stopped on your command." if STOP.is_set() else "Time's up."
    return f"{status} I made {steps} moves. {saved}".strip()
