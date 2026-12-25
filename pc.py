"""ELIX full PC control - every capability is a tool.

Each tool is fn(emit, **args) -> str (a short, speakable result). `emit(line)` streams
lines to the HUD terminal. Tools marked dangerous ask for AUTHORIZE in the HUD first
(unless ELIX_CONFIRM=off in .env). The same registry is handed to Claude as its toolset
and used by the offline command router.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import webbrowser
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import httpx

IS_WIN = sys.platform == "win32"
NO_WINDOW = 0x08000000 if IS_WIN else 0
HOME = Path.home()


# ===================================================================== registry
@dataclass
class Tool:
    name: str
    description: str
    schema: dict
    fn: Callable[..., str]
    dangerous: bool | Callable[[dict], bool] = False
    confirm: Callable[[dict], str] | None = None
    hack: bool = False

    def is_dangerous(self, args: dict) -> bool:
        return self.dangerous(args) if callable(self.dangerous) else self.dangerous

    def confirm_text(self, args: dict) -> str:
        if self.confirm:
            return self.confirm(args)
        return f"{self.name.replace('_', ' ')}: {json.dumps(args)[:200]}"

    def claude_schema(self) -> dict:
        return {"name": self.name, "description": self.description, "input_schema": self.schema}


REGISTRY: dict[str, Tool] = {}


def tool(description: str, props: dict | None = None, required: tuple = (), dangerous=False,
         confirm: Callable[[dict], str] | None = None, hack: bool = False):
    def deco(fn):
        REGISTRY[fn.__name__] = Tool(fn.__name__, description,
                                     {"type": "object", "properties": props or {}, "required": list(required)},
                                     fn, dangerous, confirm, hack)
        return fn
    return deco


S = {"type": "string"}
I = {"type": "integer"}


def ps(cmd: str, timeout: int = 30) -> str:
    """Run a PowerShell snippet and return stdout (or stderr)."""
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                         capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
    return (out.stdout or out.stderr or "").strip()


def expand(path: str) -> Path:
    special = {"desktop": HOME / "Desktop", "downloads": HOME / "Downloads", "documents": HOME / "Documents",
               "pictures": HOME / "Pictures", "music": HOME / "Music", "videos": HOME / "Videos", "home": HOME}
    key = path.strip().lower().removeprefix("my ").removesuffix(" folder")
    if key in special:
        return special[key]
    return Path(os.path.expandvars(os.path.expanduser(path.strip().strip('"'))))


# ===================================================================== keyboard (SendInput)
VK = {"ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "windows": 0x5B,
      "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "backspace": 0x08,
      "delete": 0x2E, "del": 0x2E, "space": 0x20, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
      "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "insert": 0x2D, "printscreen": 0x2C,
      "vol_up": 0xAF, "vol_down": 0xAE, "mute": 0xAD, "next": 0xB0, "prev": 0xB1, "play": 0xB3,
      **{f"f{i}": 0x6F + i for i in range(1, 13)}}

if IS_WIN:
    ULONG_PTR = ctypes.c_size_t

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                    ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ULONG_PTR)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

    user32 = ctypes.windll.user32


def _send(*events):
    arr = (INPUT * len(events))(*events)
    user32.SendInput(len(events), arr, ctypes.sizeof(INPUT))


def _key(vk: int, up: bool = False) -> "INPUT":
    return INPUT(type=1, u=_INPUTUNION(ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=2 if up else 0, time=0, dwExtraInfo=0)))


def combo(keys: str, times: int = 1) -> None:
    """Press a combo like 'ctrl+shift+t' or 'alt+f4'."""
    if not IS_WIN:
        return
    codes = []
    for k in keys.lower().replace(" ", "").split("+"):
        if k in VK:
            codes.append(VK[k])
        elif len(k) == 1:
            codes.append(ord(k.upper()))
        else:
            raise ValueError(f"unknown key '{k}'")
    for _ in range(times):
        _send(*[_key(c) for c in codes], *[_key(c, True) for c in reversed(codes)])
        time.sleep(0.03)


def type_unicode(text: str) -> None:
    if not IS_WIN:
        return
    events = []
    data = text.encode("utf-16-le")
    for i in range(0, len(data), 2):
        code = int.from_bytes(data[i:i + 2], "little")
        for up in (False, True):
            events.append(INPUT(type=1, u=_INPUTUNION(ki=KEYBDINPUT(wVk=0, wScan=code, dwFlags=4 | (2 if up else 0), time=0, dwExtraInfo=0))))
    for i in range(0, len(events), 200):
        _send(*events[i:i + 200])
        time.sleep(0.01)


# ===================================================================== windows
def windows() -> list[dict]:
    if not IS_WIN:
        return []
    import psutil

    found = []
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                try:
                    proc = psutil.Process(pid.value).name()
                except Exception:
                    proc = "?"
                if buf.value not in ("Program Manager", "Windows Input Experience"):
                    found.append({"hwnd": hwnd, "title": buf.value, "process": proc})
        return True

    user32.EnumWindows(proto(cb), 0)
    return found


def focus(match: str) -> dict | None:
    m = match.lower()
    for w in windows():
        if m in w["title"].lower() or m in w["process"].lower():
            combo("alt")  # lets us steal focus legitimately
            user32.ShowWindow(w["hwnd"], 9)  # SW_RESTORE
            user32.SetForegroundWindow(w["hwnd"])
            time.sleep(0.15)
            return w
    return None


BROWSERS = ("chrome", "msedge", "firefox", "brave", "opera", "vivaldi")


def focus_browser() -> dict | None:
    fg = user32.GetForegroundWindow() if IS_WIN else None
    for w in windows():
        if w["hwnd"] == fg and any(b in w["process"].lower() for b in BROWSERS):
            return w
    for b in BROWSERS:
        if w := focus(b):
            return w
    return None


# ===================================================================== apps & web
APPS = {
    "notepad": "notepad", "calculator": "calc", "calc": "calc", "paint": "mspaint",
    "file explorer": "explorer", "explorer": "explorer", "files": "explorer",
    "command prompt": "cmd", "cmd": "cmd", "terminal": "wt", "powershell": "powershell",
    "task manager": "taskmgr", "settings": "ms-settings:", "control panel": "control",
    "chrome": "chrome", "google chrome": "chrome", "edge": "msedge", "microsoft edge": "msedge", "browser": "msedge",
    "firefox": "firefox", "brave": "brave", "spotify": "spotify:", "discord": "discord:", "steam": "steam:",
    "vs code": "code", "vscode": "code", "visual studio code": "code", "word": "winword",
    "excel": "excel", "powerpoint": "powerpnt", "outlook": "outlook", "camera": "microsoft.windows.camera:",
    "snipping tool": "ms-screenclip:", "store": "ms-windows-store:", "whatsapp": "whatsapp:",
}
PROCS = {"chrome": "chrome.exe", "google chrome": "chrome.exe", "edge": "msedge.exe", "microsoft edge": "msedge.exe",
         "browser": "msedge.exe", "firefox": "firefox.exe", "brave": "brave.exe", "spotify": "Spotify.exe",
         "discord": "Discord.exe", "notepad": "notepad.exe", "steam": "steam.exe", "word": "WINWORD.EXE",
         "excel": "EXCEL.EXE", "powerpoint": "POWERPNT.EXE", "vs code": "Code.exe", "vscode": "Code.exe",
         "paint": "mspaint.exe", "calculator": "CalculatorApp.exe", "task manager": "Taskmgr.exe"}
SITES = {"youtube": "https://youtube.com", "google": "https://google.com", "github": "https://github.com",
         "gmail": "https://mail.google.com", "reddit": "https://reddit.com", "netflix": "https://netflix.com",
         "wikipedia": "https://wikipedia.org", "chatgpt": "https://chatgpt.com", "claude": "https://claude.ai",
         "instagram": "https://instagram.com", "twitter": "https://x.com", "x": "https://x.com",
         "amazon": "https://amazon.com", "maps": "https://maps.google.com", "spotify web": "https://open.spotify.com"}


@tool("Open an application by common name (e.g. spotify, chrome, notepad, settings) or executable/URI.",
      {"name": S}, ("name",))
def open_app(emit, name: str) -> str:
    target = APPS.get(name.lower().strip(), name)
    subprocess.Popen(f'start "" "{target}"', shell=True, creationflags=NO_WINDOW)
    return f"Opened {name}."


@tool("Close an application by name or process name (e.g. chrome, spotify, notepad.exe). Unsaved work is lost.",
      {"name": S}, ("name",), dangerous=True, confirm=lambda a: f"Close {a.get('name')}? Unsaved work will be lost.")
def close_app(emit, name: str) -> str:
    n = name.lower().strip()
    proc = PROCS.get(n, n if n.endswith(".exe") else n.replace(" ", "") + ".exe")
    r = subprocess.run(["taskkill", "/IM", proc, "/F"], capture_output=True, text=True, creationflags=NO_WINDOW)
    return f"Closed {name}." if r.returncode == 0 else f"{name} doesn't appear to be running."


@tool("Open a website or URL in the default browser.", {"url": S}, ("url",))
def open_url(emit, url: str) -> str:
    u = SITES.get(url.lower().strip(), url.strip())
    if "://" not in u:
        u = "https://" + u
    webbrowser.open(u)
    return f"Opened {url}."


@tool("Search the web with Google in the default browser.", {"query": S}, ("query",))
def web_search(emit, query: str) -> str:
    webbrowser.open("https://www.google.com/search?q=" + urllib.parse.quote(query))
    return f"Searching for {query}."


@tool("Find and play the first YouTube result for a song or video.", {"query": S}, ("query",))
def play_youtube(emit, query: str) -> str:
    url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote(query)
    try:
        html = httpx.get(url, timeout=6, headers={"User-Agent": "Mozilla/5.0"}).text
        if m := re.search(r'"videoId":"([\w-]{11})"', html):
            url = f"https://www.youtube.com/watch?v={m.group(1)}"
    except Exception:
        pass
    webbrowser.open(url)
    return f"Playing {query} on YouTube."


BROWSER_KEYS = {"new_tab": "ctrl+t", "close_tab": "ctrl+w", "reopen_tab": "ctrl+shift+t", "next_tab": "ctrl+tab",
                "previous_tab": "ctrl+shift+tab", "refresh": "f5", "back": "alt+left", "forward": "alt+right",
                "new_window": "ctrl+n", "incognito": "ctrl+shift+n", "bookmark": "ctrl+d", "history": "ctrl+h",
                "downloads": "ctrl+j", "zoom_in": "ctrl+=", "zoom_out": "ctrl+-", "fullscreen": "f11",
                "find": "ctrl+f", "address_bar": "ctrl+l"}


@tool("Control the browser: new_tab, close_tab, reopen_tab, next_tab, previous_tab, refresh, back, forward, "
      "new_window, incognito, bookmark, history, downloads, zoom_in, zoom_out, fullscreen, find, address_bar. "
      "Optional url opens that address in the current tab.",
      {"action": {"type": "string", "enum": list(BROWSER_KEYS)}, "url": S, "times": I}, ("action",))
def browser(emit, action: str, url: str = "", times: int = 1) -> str:
    w = focus_browser()
    if not w:
        return "No browser window is open."
    combo(BROWSER_KEYS[action].replace("=", "+") if action == "zoom_in" else BROWSER_KEYS[action], max(1, times))
    if url:
        time.sleep(0.25)
        combo("ctrl+l")
        type_unicode(url)
        combo("enter")
    return f"Done: {action.replace('_', ' ')} in {w['process'].removesuffix('.exe')}."


@tool("List visible windows with titles (includes the active tab title of every browser window).")
def list_windows(emit) -> str:
    ws = windows()
    for w in ws:
        emit(f"[{w['process']}] {w['title']}")
    return "Open windows: " + "; ".join(f"{w['title']} ({w['process'].removesuffix('.exe')})" for w in ws[:15])


@tool("Bring a window to the front by part of its title or process name.", {"match": S}, ("match",))
def focus_window(emit, match: str) -> str:
    w = focus(match)
    return f"Switched to {w['title']}." if w else f"I couldn't find a window matching {match}."


@tool("Window/desktop actions: minimize_all, switch (alt+tab), maximize, minimize, close_window, snap_left, snap_right, task_view.",
      {"action": {"type": "string", "enum": ["minimize_all", "switch", "maximize", "minimize", "close_window", "snap_left", "snap_right", "task_view"]}},
      ("action",), dangerous=lambda a: a.get("action") == "close_window", confirm=lambda a: "Close the active window?")
def window_action(emit, action: str) -> str:
    keys = {"minimize_all": "win+d", "switch": "alt+tab", "maximize": "win+up", "minimize": "win+down",
            "close_window": "alt+f4", "snap_left": "win+left", "snap_right": "win+right", "task_view": "win+tab"}
    combo(keys[action])
    return "Done."


@tool("Type text into whatever window is focused, optionally pressing enter after.", {"text": S, "enter": {"type": "boolean"}}, ("text",))
def type_text(emit, text: str, enter: bool = False) -> str:
    type_unicode(text)
    if enter:
        combo("enter")
    return "Typed it."


@tool("Press a key or shortcut, e.g. 'ctrl+s', 'alt+tab', 'enter', 'win+e', 'f5'.", {"keys": S, "times": I}, ("keys",))
def press_keys(emit, keys: str, times: int = 1) -> str:
    combo(keys, max(1, min(times, 50)))
    return f"Pressed {keys}."


@tool("Media and volume: play_pause, next, previous, volume_up, volume_down, mute. "
      "'steps' is how many 2%-ish notches to move the volume (default 5 ~= 10%); use a big number like 25 to raise it a lot.",
      {"action": {"type": "string", "enum": ["play_pause", "next", "previous", "volume_up", "volume_down", "mute"]}, "steps": I}, ("action",))
def media(emit, action: str, steps: int = 5) -> str:
    key = {"play_pause": "play", "next": "next", "previous": "prev", "volume_up": "vol_up", "volume_down": "vol_down", "mute": "mute"}[action]
    combo(key, max(1, min(steps, 60)) if action.startswith("volume") else 1)
    return "Done."


@tool("Set the system volume to an approximate level 0-100 (e.g. 'volume to 50 percent', 'max volume' = 100, "
      "'mute' = 0). Approximate: it taps the volume keys, each worth about 2 percent, so it lands close, not exact.",
      {"percent": I}, ("percent",))
def set_volume(emit, percent: int) -> str:
    percent = max(0, min(100, int(percent)))
    # No pycaw, so drive it with the volume media keys: ~2% per press, ~50 presses = full range.
    combo("vol_down", 50)                       # floor it to a known point (0%)
    if percent:
        combo("vol_up", max(1, round(percent / 2)))
    where = "maxed out" if percent >= 100 else ("muted" if percent == 0 else f"around {percent} percent")
    return f"Volume {where}."


@tool("Set screen brightness 0-100 (laptop screens).", {"level": I}, ("level",))
def set_brightness(emit, level: int) -> str:
    level = max(0, min(100, int(level)))
    ps(f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods).WmiSetBrightness(1,{level})")
    return f"Brightness set to {level} percent."


# ===================================================================== clipboard
@tool("Read the clipboard text.")
def clipboard_read(emit) -> str:
    text = ps("Get-Clipboard -Raw")
    emit(text[:2000])
    return f"The clipboard says: {text[:600]}" if text else "The clipboard is empty."


@tool("Put text on the clipboard.", {"text": S}, ("text",))
def clipboard_write(emit, text: str) -> str:
    subprocess.run(["powershell", "-NoProfile", "-Command", "$input | Set-Clipboard"], input=text, text=True, creationflags=NO_WINDOW)
    return "Copied to the clipboard."


# ===================================================================== files
@tool("List the contents of a folder. Accepts paths or names like desktop, downloads, documents.", {"path": S}, ("path",))
def list_folder(emit, path: str) -> str:
    p = expand(path)
    items = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
    for x in items[:200]:
        emit(("[DIR] " if x.is_dir() else "      ") + x.name)
    names = [x.name + ("/" if x.is_dir() else "") for x in items[:40]]
    return f"{p} has {len(items)} items: " + ", ".join(names)


@tool("Search for files by name (substring or glob) under a folder (default: the user's home).",
      {"query": S, "folder": S}, ("query",))
def find_files(emit, query: str, folder: str = "home") -> str:
    root, hits, q = expand(folder), [], query.lower()
    skip = {"appdata", "node_modules", ".git", "$recycle.bin", ".venv", "__pycache__"}
    start = time.time()
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d.lower() not in skip and not d.startswith(".")]
        for f in files:
            if q in f.lower() or (any(c in q for c in "*?") and Path(f).match(q)):
                hits.append(os.path.join(dirpath, f))
                emit(hits[-1])
        if len(hits) >= 40 or time.time() - start > 20:
            break
    return (f"Found {len(hits)} matches: " + "; ".join(hits[:12])) if hits else f"No files matching {query}."


@tool("Open a file or folder with its default app.", {"path": S}, ("path",))
def open_path(emit, path: str) -> str:
    p = expand(path)
    if not p.exists():
        return f"{p} doesn't exist."
    os.startfile(str(p)) if IS_WIN else subprocess.Popen(["xdg-open", str(p)])
    return f"Opened {p.name or p}."


@tool("Read a text file (first 6000 characters).", {"path": S}, ("path",))
def read_file(emit, path: str) -> str:
    text = expand(path).read_text(errors="replace")[:6000]
    emit(text)
    return text


@tool("Create or overwrite a text file with content.", {"path": S, "content": S}, ("path", "content"),
      dangerous=lambda a: expand(a.get("path", "")).exists(), confirm=lambda a: f"Overwrite {a.get('path')}?")
def write_file(emit, path: str, content: str) -> str:
    p = expand(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    return f"Saved {p.name}."


@tool("Delete a file or folder (sent to the Recycle Bin).", {"path": S}, ("path",), dangerous=True,
      confirm=lambda a: f"Move to Recycle Bin: {a.get('path')}?")
def delete_path(emit, path: str) -> str:
    p = expand(path)
    if not p.exists():
        return f"{p} doesn't exist."
    kind = "DeleteDirectory" if p.is_dir() else "DeleteFile"
    ps(f"Add-Type -AssemblyName Microsoft.VisualBasic; [Microsoft.VisualBasic.FileIO.FileSystem]::{kind}("
       f"'{str(p).replace(chr(39), chr(39) * 2)}','OnlyErrorDialogs','SendToRecycleBin')")
    return f"{p.name} is in the Recycle Bin." if not p.exists() else f"I couldn't delete {p.name}."


@tool("Empty the Recycle Bin permanently.", dangerous=True, confirm=lambda a: "Permanently empty the Recycle Bin? This cannot be undone.")
def empty_recycle_bin(emit) -> str:
    ps("Clear-RecycleBin -Force -ErrorAction SilentlyContinue")
    return "Recycle Bin emptied."


# ===================================================================== processes & system
@tool("List running processes using the most memory.", {"count": I})
def list_processes(emit, count: int = 15) -> str:
    import psutil

    procs = []
    for p in psutil.process_iter(["name", "memory_info", "pid"]):
        try:
            procs.append((p.info["memory_info"].rss, p.info["name"], p.info["pid"]))
        except Exception:
            pass
    procs.sort(reverse=True)
    for rss, name, pid in procs[:max(5, count)]:
        emit(f"{pid:>7}  {rss / 2**20:8.0f} MB  {name}")
    return "Top processes: " + ", ".join(f"{n} {r / 2**20:.0f} megabytes" for r, n, _ in procs[:8])


@tool("Force-kill a process by name or PID.", {"name_or_pid": S}, ("name_or_pid",), dangerous=True,
      confirm=lambda a: f"Kill process {a.get('name_or_pid')}?")
def kill_process(emit, name_or_pid: str) -> str:
    arg = ["/PID", name_or_pid] if name_or_pid.isdigit() else ["/IM", name_or_pid if name_or_pid.lower().endswith(".exe") else name_or_pid + ".exe"]
    r = subprocess.run(["taskkill", *arg, "/F", "/T"], capture_output=True, text=True, creationflags=NO_WINDOW)
    return "Process terminated." if r.returncode == 0 else (r.stderr.strip() or "No such process.")


@tool("CPU, memory, disk, battery and uptime report.")
def system_status(emit) -> str:
    import psutil

    cpu = psutil.cpu_percent(interval=0.4)
    ram = psutil.virtual_memory().percent
    disk = psutil.disk_usage(str(HOME.anchor)).percent
    up = (time.time() - psutil.boot_time()) / 3600
    bat = psutil.sensors_battery() if hasattr(psutil, "sensors_battery") else None
    b = f" Battery {bat.percent:.0f} percent{', charging' if bat.power_plugged else ''}." if bat else ""
    for line in (f"CPU   {cpu:.0f}%", f"RAM   {ram:.0f}%", f"DISK  {disk:.0f}%", f"UP    {up:.1f} h"):
        emit(line)
    verdict = "All systems nominal." if cpu < 85 and ram < 90 and disk < 92 else "Something's running hot. I'd take a look."
    return f"Processor at {cpu:.0f} percent, memory {ram:.0f}, main disk {disk:.0f} percent full, up for {up:.0f} hours.{b} {verdict}"


@tool("Take a screenshot and save it to Pictures/Elix.")
def screenshot(emit) -> str:
    from PIL import ImageGrab

    folder = HOME / "Pictures" / "Elix"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / time.strftime("capture_%Y%m%d_%H%M%S.png")
    ImageGrab.grab().save(path)
    return f"Screenshot saved to Pictures, Elix folder, as {path.name}."


@tool("Power: lock, sleep, shutdown, restart, logoff, or cancel a pending shutdown/restart.",
      {"action": {"type": "string", "enum": ["lock", "sleep", "shutdown", "restart", "logoff", "cancel"]}, "delay_seconds": I},
      ("action",), dangerous=lambda a: a.get("action") not in ("lock", "cancel"),
      confirm=lambda a: f"{a.get('action', '').capitalize()} this PC?")
def power(emit, action: str, delay_seconds: int = 10) -> str:
    d = str(max(0, int(delay_seconds)))
    if action == "lock":
        user32.LockWorkStation()
        return "Locked."
    if action == "sleep":
        subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
        return "Going to sleep."
    if action == "logoff":
        subprocess.Popen(["shutdown", "/l"])
        return "Signing you out."
    if action == "cancel":
        subprocess.run(["shutdown", "/a"], capture_output=True)
        return "Cancelled. Carry on."
    subprocess.run(["shutdown", "/s" if action == "shutdown" else "/r", "/t", d])
    return f"{'Shutting down' if action == 'shutdown' else 'Restarting'} in {d} seconds. Say cancel shutdown to abort."


@tool("Run any PowerShell command on this PC and return its output.", {"command": S}, ("command",), dangerous=True,
      confirm=lambda a: f"Run in PowerShell: {a.get('command')}")
def run_shell(emit, command: str) -> str:
    out = ps(command, timeout=120)
    for line in out.splitlines()[:200]:
        emit(line)
    return out[:3000] or "Done. No output."
