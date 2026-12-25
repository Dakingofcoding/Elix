"""ELIX apps: launch installed apps and CHECK they really opened, plus reading and clicking app windows.

Launching packaged apps through shell:AppsFolder and reading a window's controls through Windows UI
Automation follow the approach of Opensky (https://github.com/saadkamal/opensky, MIT License,
Copyright (c) 2026 Saad Kamal and Opensky contributors).

Import this after pc.py: open_app here replaces the old one, which never checked anything.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path

import httpx

from pc import APPS, NO_WINDOW, S, combo, tool, type_unicode, user32, windows

HERE = Path(__file__).parent
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130 Safari/537.36"}

_apps: list[dict] = []
_apps_at = 0.0
_lock = threading.Lock()
_JUNK = re.compile(r"uninstall|manual|documentation|licen[sc]e|website|release notes|\bhelp\b|error reporter|updater", re.I)
_ALIAS = {"vs code": "visual studio code", "vscode": "visual studio code", "code": "visual studio code",
          "calc": "calculator", "chrome": "google chrome", "edge": "microsoft edge", "browser": "microsoft edge",
          "vlc": "vlc media player", "explorer": "file explorer", "files": "file explorer", "cmd": "command prompt",
          "powershell": "windows powershell", "store": "microsoft store", "zoom": "zoom workplace",
          "epic games": "epic games launcher", "minecraft": "minecraft launcher", "obs": "obs studio"}
_BROWSERS = ("chrome", "msedge", "firefox", "brave", "opera", "vivaldi")


# ===================================================================== finding an app
def start_apps() -> list[dict]:
    """Everything in this user's Start menu as [{Name, AppID}], refreshed every 15 minutes."""
    global _apps, _apps_at
    with _lock:
        if not _apps or time.time() - _apps_at > 900:
            try:
                r = subprocess.run(["powershell", "-NoProfile", "-Command",
                                    "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Get-StartApps | ConvertTo-Json -Compress"],
                                   capture_output=True, timeout=40, creationflags=NO_WINDOW)
                got = json.loads(r.stdout.decode("utf-8", "replace"))
                _apps, _apps_at = (got if isinstance(got, list) else [got]), time.time()
            except (ValueError, OSError, subprocess.SubprocessError) as e:
                print(f"[elix] start menu list failed: {e!r}", flush=True)
        return _apps


def _n(s: str) -> str:
    s = re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+]+", " ", s.lower())).strip()
    return re.sub(r"^(the|my) ", "", s)


def find_app(name: str) -> dict | None:
    """The installed app the user means, or None. Never guesses wildly."""
    want = _n(re.sub(r"\s+(app|application|program)$", "", name.strip(), flags=re.I))
    want = _ALIAS.get(want, want)
    if not want:
        return None
    apps = [a for a in start_apps() if _JUNK.search(want) or not _JUNK.search(a["Name"])]
    for test in (lambda n: n == want, lambda n: n.startswith(want + " "), lambda n: f" {want} " in f" {n} "):
        if hits := [a for a in apps if test(_n(a["Name"]))]:
            return min(hits, key=lambda a: len(a["Name"]))
    close = difflib.get_close_matches(want, [_n(a["Name"]) for a in apps], n=1, cutoff=0.82)
    return next((a for a in apps if _n(a["Name"]) == close[0]), None) if close else None


# ===================================================================== launching, then checking
def _matcher(label: str, app_id: str = ""):
    """A test for 'this window belongs to that app'."""
    exe = app_id.rsplit("\\", 1)[-1].lower() if app_id.lower().endswith(".exe") else ""
    words = [w for w in _n(label).split() if len(w) > 2] or [_n(label)]

    def match(w: dict) -> bool:
        title, proc = w["title"].lower(), w["process"].lower()
        stem = proc.removesuffix(".exe")
        if exe and stem == exe.removesuffix(".exe"):
            return True
        # A browser tab or a folder that merely mentions the name is not the app.
        if stem in _BROWSERS and not any(b in _n(label) for b in ("chrome", "edge", "firefox", "brave", "opera", "vivaldi")):
            return False
        if stem == "explorer" and "explorer" not in words:
            return False
        return all(x in f"{title} {proc}" for x in words)
    return match


def _front(w: dict) -> None:
    combo("alt")  # lets us take focus legitimately when raising a freshly launched app
    if user32.IsIconic(w["hwnd"]):
        user32.ShowWindow(w["hwnd"], 9)  # SW_RESTORE
    user32.SetForegroundWindow(w["hwnd"])
    time.sleep(0.15)


def _focus(w: dict) -> bool:
    """Bring a window to the front WITHOUT the Alt press. The Alt blast in _front corrupts a UIA read that
    follows it (it drops the window into menu mode), so reading and clicking use this gentle version instead.
    Returns True if the window is now the foreground window."""
    if user32.IsIconic(w["hwnd"]):
        user32.ShowWindow(w["hwnd"], 9)  # SW_RESTORE
    user32.SetForegroundWindow(w["hwnd"])
    time.sleep(0.15)
    return user32.GetForegroundWindow() == w["hwnd"]


def _launch(label: str, start, app_id: str = "", wait: float = 15) -> tuple[bool, str]:
    match = _matcher(label, app_id)
    before = {w["hwnd"] for w in windows()}
    start()
    t0, now = time.time(), []
    while time.time() - t0 < wait:
        time.sleep(0.4)
        now = windows()
        if any(w["hwnd"] not in before and match(w) for w in now):
            # Let it finish building its window (grabbing focus too early closes some Store apps),
            # then look again: it only counts as open if it is still there.
            time.sleep(2.5)
            if hit := next((w for w in windows() if w["hwnd"] not in before and match(w)), None):
                if user32.GetForegroundWindow() != hit["hwnd"]:
                    _front(hit)
                return True, f"{label} is open, sir."
            continue
        if time.time() - t0 > 4 and (hit := next((w for w in now if match(w)), None)):
            _front(hit)
            return True, f"{label} was already open, sir. I've brought it to the front."
    new = next((w for w in now if w["hwnd"] not in before), None)
    if new:
        return False, (f"I couldn't confirm that {label} opened, sir. A window titled {new['title'][:60]} appeared, "
                       "which may or may not be it.")
    return False, f"I couldn't confirm that {label} opened, sir. I started it, but no window has appeared yet."


@tool("Open an installed app or game on this PC by name (e.g. The Jeffy Game, Roblox Player, Discord). Checks that its "
      "window really appeared and reports honestly.", {"name": S}, ("name",))
def open_app(emit, name: str) -> str:
    app, alias = find_app(name), APPS.get(name.lower().strip())
    try:
        if app:
            aid = app["AppID"]
            if re.match(r"[a-z][\w+.-]*://", aid, re.I):
                return _launch(app["Name"], lambda: os.startfile(aid))[1]
            return _launch(app["Name"], lambda: os.startfile("shell:AppsFolder\\" + aid), aid)[1]
        if alias:
            return _launch(name, lambda: os.startfile(alias))[1]
    except OSError as e:
        print(f"[elix] open_app {name}: {e!r}", flush=True)
        return f"I couldn't start {name}, sir."
    return f"I couldn't find an app called {name} on this PC, sir."


def find_roblox_game(game: str) -> tuple[dict | None, str]:
    """(the game, "") when the name really matches, else (None, closest name)."""
    r = httpx.get("https://apis.roblox.com/search-api/omni-search", timeout=15, headers=UA,
                  params={"searchQuery": game, "sessionId": str(uuid.uuid4()), "pageType": "all"})
    r.raise_for_status()
    games = [c for g in r.json().get("searchResults", []) for c in g.get("contents", []) if c.get("rootPlaceId")]
    ratio = lambda c: difflib.SequenceMatcher(None, _n(game), _n(c.get("name", ""))).ratio() + (_n(game) in _n(c.get("name", "")))
    if not games:
        return None, ""
    best = max(games, key=ratio)
    return (best, "") if ratio(best) >= 0.8 else (None, best["name"])   # never join a game they didn't name


@tool("Launch a specific Roblox game by its name in the Roblox player.", {"game": S}, ("game",))
def roblox_play(emit, game: str) -> str:
    try:
        best, closest = find_roblox_game(game)
    except (httpx.HTTPError, ValueError) as e:
        print(f"[elix] roblox search: {e!r}", flush=True)
        return "I couldn't reach Roblox's game search just now, sir."
    if not best:
        return f"I couldn't find a Roblox game called {game}, sir." + (f" The closest I found is {closest}." if closest else "")
    emit(f"[roblox] {best['name']} (place {best['rootPlaceId']})")
    try:
        ok, line = _launch("Roblox", lambda: os.startfile(f"roblox://placeId={best['rootPlaceId']}"), wait=30)
    except OSError:
        return "I couldn't start the Roblox player, sir."
    return f"Roblox is up, sir, and I've asked it to join {best['name']}." if ok else line


# ===================================================================== reading and clicking app windows
def _find_window(match: str) -> dict | None:
    m, ws = match.lower().strip(), windows()
    return (next((w for w in ws if w["title"].lower() == m), None)
            or next((w for w in ws if m in w["title"].lower() or m in w["process"].lower()), None))


def _run_uia(action: str, hwnd: int, target: str = "") -> str:
    """Run uia.ps1 against a window handle. UIA works on a background window, so no focus is forced here."""
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(HERE / "uia.ps1"),
                            "-Action", action, "-Hwnd", str(hwnd)],
                           capture_output=True, timeout=40, creationflags=NO_WINDOW,
                           env={**os.environ, "ELIX_UIA_TARGET": target})   # env, so a name like "-" can't break the arguments
    except subprocess.TimeoutExpired:
        return "__timeout__"
    if err := r.stderr.decode("utf-8", "replace").strip():
        print(f"[elix] uia {action}: {err[:300]}", flush=True)
    return r.stdout.decode("utf-8", "replace").strip()


def _uia(action: str, window: str, target: str = "") -> str:
    # A packaged (UWP) app's frame handle briefly churns right after an invoke, so FromHandle can throw or the
    # window can drop out of the list for a moment. Re-resolve and retry once before giving up.
    for attempt in (1, 2):
        w = _find_window(window)
        if not w:
            if attempt == 1:
                time.sleep(0.3)
                continue
            return f"I couldn't find a window called {window}, sir."
        # Read, and try to click, WITHOUT bringing the window forward: UIA reads a background window fine, and
        # InvokePattern / SelectionItem / Toggle clicks need no focus. (Forcing focus with the Alt trick breaks the read.)
        out = _run_uia(action, w["hwnd"], target)
        # Only the mouse-coordinate fallback for a click needs the window in front. If the script says so, raise it
        # gently (no Alt) and try once more.
        if action == "click" and "isn't in front" in out:
            if not _focus(w):
                return f"I couldn't bring {window} to the front to click {target}, sir."
            out = _run_uia(action, w["hwnd"], target)
        if out == "__timeout__":
            return f"I couldn't read {window} in time, sir. It isn't responding."
        if out.startswith("I couldn't read that window") and attempt == 1:
            time.sleep(0.3)
            continue
        return out or f"I couldn't read the {window} window, sir."


@tool("Read the buttons, links, tabs and fields in an app window on the PC so you can click them with screen_click. "
      "window = part of its title.", {"window": S}, ("window",))
def screen_read(emit, window: str) -> str:
    return _uia("read", window)[:3000]


@tool("Click a button, link, tab or field in an app window by its visible name.", {"window": S, "target": S},
      ("window", "target"),
      dangerous=lambda a: bool(re.search(r"buy|pay|purchase|order|delete|remove|send|post|submit|confirm|uninstall|"
                                         r"accept|agree|allow|sign out|log ?out", str(a.get("target", "")), re.I)),
      confirm=lambda a: f"Click \"{a.get('target')}\" in {a.get('window')}?")
def screen_click(emit, window: str, target: str) -> str:
    return _uia("click", window, target)


@tool("Type text into an app window on the PC (click the field first with screen_click).", {"window": S, "text": S},
      ("window", "text"))
def screen_type(emit, window: str, text: str) -> str:
    w = _find_window(window)
    if not w:
        return f"I couldn't find a window called {window}, sir."
    if not _focus(w):   # typing needs the window focused; use the gentle focus, not the Alt blast
        return f"I couldn't bring {window} to the front, sir, so I typed nothing."
    type_unicode(text)
    return f"Typed it into {window}."


threading.Thread(target=start_apps, daemon=True).start()   # have the list ready before it's needed
