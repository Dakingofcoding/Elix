"""ELIX tray app - Elix lives in the background; press F2 and he pops up.

    pythonw elix_tray.pyw                 start Elix and show his window
    pythonw elix_tray.pyw --background    start silently (used at Windows sign-in)
    add --no-autostart to leave the "Start with Windows" setting untouched

* Keeps server.py running with no console window (dies with the tray). Logs: elix.log, elix_server.log
* F2 (or the Apps key, the "menu" key next to right Ctrl) -> show Elix / hide him again.
  Shift+Apps still opens the normal right-click menu. Backup hotkey: Ctrl+Alt+Space or Ctrl+Alt+E.
* Elix's window is a chromeless Edge app window with its own profile, so it never mixes with your tabs.
* Tray icon menu: Show, Open in browser, Start with Windows, Restart, Quit.
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.chdir(HERE)
if (HERE / ".env").exists():
    for _line in (HERE / ".env").read_text(encoding="utf-8-sig").splitlines():
        if "=" in _line and not _line.lstrip().startswith("#"):
            _k, _v = _line.split("=", 1)
            if _v.strip():
                os.environ.setdefault(_k.strip(), _v.strip().strip('"'))

PORT = int(os.getenv("ELIX_PORT", "8777"))
BASE = f"http://127.0.0.1:{PORT}"
DATA = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "Elix"
HUD_PROFILE = DATA / "hud_profile"
NO_AUTOSTART_FLAG = DATA / "autostart_off"
EARS_FLAG = DATA / "ears_on"   # present = always-on voice enabled (persists across restarts)
PINNED_FLAG = DATA / "pinned"   # present once we've created the Desktop/Start shortcuts (first run only)
STARTUP = Path(os.getenv("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Elix.lnk"
LOG = HERE / "elix.log"
SERVER_LOG = HERE / "elix_server.log"
ICON = HERE / "static" / "elix.ico"
NO_WINDOW = 0x08000000

# ------------------------------------------------------------------ win32 plumbing
user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
LRESULT = ctypes.c_ssize_t
HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
H = wintypes.HWND
for _name, _args, _res in (
    ("SetWindowsHookExW", [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD], wintypes.HHOOK),
    ("CallNextHookEx", [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM], LRESULT),
    ("UnhookWindowsHookEx", [wintypes.HHOOK], wintypes.BOOL),
    ("EnumWindows", [ENUMPROC, wintypes.LPARAM], wintypes.BOOL),
    ("GetWindowTextW", [H, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
    ("GetWindowThreadProcessId", [H, ctypes.POINTER(wintypes.DWORD)], wintypes.DWORD),
    ("GetForegroundWindow", [], H),
    ("IsWindowVisible", [H], wintypes.BOOL),
    ("IsIconic", [H], wintypes.BOOL),
    ("ShowWindow", [H, ctypes.c_int], wintypes.BOOL),
    ("SetForegroundWindow", [H], wintypes.BOOL),
    ("BringWindowToTop", [H], wintypes.BOOL),
    ("AttachThreadInput", [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL], wintypes.BOOL),
    ("PostMessageW", [H, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM], wintypes.BOOL),
    ("SetTimer", [H, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p], ctypes.c_size_t),
):
    _f = getattr(user32, _name)
    _f.argtypes, _f.restype = _args, _res
kernel32.GetModuleHandleW.argtypes, kernel32.GetModuleHandleW.restype = [wintypes.LPCWSTR], wintypes.HMODULE
kernel32.CreateJobObjectW.argtypes, kernel32.CreateJobObjectW.restype = [ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE
kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

VK_APPS, VK_SHIFT, VK_MENU, VK_SPACE, VK_E = 0x5D, 0x10, 0x12, 0x20, 0x45
MOD_ALT, MOD_CONTROL, MOD_NOREPEAT = 0x1, 0x2, 0x4000
WM_KEYDOWN, WM_SYSKEYDOWN, WM_HOTKEY, WM_TIMER, WM_QUIT, WM_CLOSE = 0x100, 0x104, 0x312, 0x113, 0x12, 0x10
WH_KEYBOARD_LL, SW_MINIMIZE, SW_RESTORE = 13, 6, 9
BACKUP_KEYS = ((MOD_CONTROL | MOD_ALT, VK_SPACE, "Ctrl+Alt+Space"), (MOD_CONTROL | MOD_ALT, VK_E, "Ctrl+Alt+E"))
VK_F2, F2_ID = 0x71, 20   # F2 summons Elix from anywhere (every keyboard has it; some laptops lack the Apps key)

DATA.mkdir(parents=True, exist_ok=True)
server: subprocess.Popen | None = None
ears = None   # always-on voice listener (ears.Ears), created in main()
hotkey_thread_id = 0
backup_key = None
_log_lock = threading.Lock()


def log(msg: str) -> None:
    with _log_lock, LOG.open("a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")


def pythonw() -> str:
    exe = Path(sys.executable)
    w = exe.with_name("pythonw.exe")
    return str(w if w.exists() else exe)


# ------------------------------------------------------------------ server
class _BasicLimits(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]


class _ExtLimits(ctypes.Structure):
    _fields_ = [("Basic", _BasicLimits), ("IoInfo", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


_job = None


def tie_to_tray(proc: subprocess.Popen) -> None:
    """Put the server in a job that Windows kills when the tray exits, even if the tray crashes.
    SILENT_BREAKAWAY keeps apps Elix opens for you (Chrome, Notepad...) out of the job."""
    global _job
    try:
        if _job is None:
            _job = kernel32.CreateJobObjectW(None, None)
            info = _ExtLimits()
            info.Basic.LimitFlags = 0x2000 | 0x1000  # KILL_ON_JOB_CLOSE | SILENT_BREAKAWAY_OK
            kernel32.SetInformationJobObject(_job, 9, ctypes.byref(info), ctypes.sizeof(info))
        if not kernel32.AssignProcessToJobObject(_job, int(proc._handle)):
            log(f"could not tie server to tray (error {kernel32.GetLastError()}); it is stopped on Quit instead")
    except Exception as e:
        log(f"job object failed: {e!r}")


def server_up() -> bool:
    try:
        with urllib.request.urlopen(f"{BASE}/stats", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def start_server() -> None:
    global server
    if server_up():
        log("server already running")
        return
    out = SERVER_LOG.open("w", encoding="utf-8")
    server = subprocess.Popen([pythonw(), "-u", "server.py", "--no-browser"], cwd=HERE, stdout=out, stderr=subprocess.STDOUT,
                              creationflags=NO_WINDOW)
    tie_to_tray(server)
    log(f"server started pid={server.pid}")
    for _ in range(60):
        if server_up():
            return
        if server.poll() is not None:
            log(f"server exited with code {server.returncode} - see elix_server.log")
            return
        time.sleep(0.5)
    log("server did not come up in 30s - see elix_server.log")


def stop_server() -> None:
    global server
    if server and server.poll() is None:
        server.terminate()
        try:
            server.wait(5)
        except Exception:
            server.kill()
    server = None


_quitting = False


def watchdog() -> None:
    """Keep Elix alive the whole time the PC is on: if the server dies, bring it back."""
    while not _quitting:
        time.sleep(15)
        if _quitting:
            return
        if (server is None or server.poll() is not None) and not server_up():
            log("watchdog: Elix server is down - relaunching")
            start_server()


# ------------------------------------------------------------------ the window
def browser_exe() -> str | None:
    for base in (os.getenv("ProgramFiles(x86)"), os.getenv("ProgramFiles"), os.getenv("LOCALAPPDATA")):
        for rel in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"):
            if base and (p := Path(base) / rel).exists():
                return str(p)
    return None


def find_hud() -> int | None:
    import psutil

    found: list[int] = []

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            buf = ctypes.create_unicode_buffer(64)
            user32.GetWindowTextW(hwnd, buf, 64)
            if buf.value == "ELIX":
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                try:
                    if psutil.Process(pid.value).name().lower() in ("msedge.exe", "chrome.exe"):
                        found.append(hwnd)
                except Exception:
                    pass
        return True

    user32.EnumWindows(ENUMPROC(cb), 0)
    return found[0] if found else None


def force_front(hwnd: int) -> bool:
    """Windows only lets the active app change focus; borrow its input queue for a moment."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    me = kernel32.GetCurrentThreadId()
    for attempt in range(6):
        fg = user32.GetForegroundWindow()
        if fg == hwnd:
            return True
        threads = {user32.GetWindowThreadProcessId(fg, None) if fg else 0, user32.GetWindowThreadProcessId(hwnd, None)} - {0, me}
        attached = [t for t in threads if user32.AttachThreadInput(me, t, True)]
        try:
            if attempt:  # a lone Alt tap also unlocks SetForegroundWindow
                user32.keybd_event(VK_MENU, 0, 0, 0)
                user32.keybd_event(VK_MENU, 0, 2, 0)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            for t in attached:
                user32.AttachThreadInput(me, t, False)
        time.sleep(0.12)
    return user32.GetForegroundWindow() == hwnd


def summon() -> None:
    """Tell the HUD to wake: greet, unmute the mic, focus the input."""
    try:
        req = urllib.request.Request(f"{BASE}/summon", data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=2) as r:
            log(f"summon -> {r.read().decode()}")
    except Exception as e:
        log(f"summon failed: {e!r}")


def open_hud() -> None:
    exe = browser_exe()
    url = f"{BASE}/?popup=1"
    if not exe:
        webbrowser.open(url)
        return
    w, h = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    ww, wh = min(1320, int(w * 0.8)), min(860, int(h * 0.82))
    subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={HUD_PROFILE}", "--autoplay-policy=no-user-gesture-required",
                      # the chromeless app window shows no permission bubble, so auto-grant camera/mic for Elix's
                      # own origin-locked HUD (this profile only ever loads the local Elix page).
                      "--use-fake-ui-for-media-stream",
                      f"--window-size={ww},{wh}", f"--window-position={(w - ww) // 2},{(h - wh) // 2}",
                      "--no-first-run", "--no-default-browser-check"], creationflags=NO_WINDOW)
    for _ in range(60):
        time.sleep(0.25)
        if hwnd := find_hud():
            log(f"window opened, in front: {force_front(hwnd)}")  # a fresh window boots and greets by itself
            return
    log("window did not appear")


def show() -> None:
    if not server_up():
        start_server()
    if hwnd := find_hud():
        log(f"showing window, in front: {force_front(hwnd)}")
        summon()
    else:
        open_hud()


_greeted = [False]


def greet_on_login() -> None:
    """On sign-in (tray started with --background), wait for the server then open the HUD once so
    Elix greets out loud. Runs a single time per login - manually popping Elix later won't re-greet."""
    if _greeted[0]:
        return
    _greeted[0] = True
    for _ in range(90):  # the server can take a while to boot right after sign-in
        if server_up():
            break
        time.sleep(1)
    else:
        log("login greeting skipped: server did not come up in time")
        return
    time.sleep(1.5)  # let audio/voice settle before he speaks
    log("login greeting")
    show()


def toggle(source: str) -> None:
    """Apps key: show Elix, or hide him if he's already in front."""
    try:
        hwnd = find_hud()
        if hwnd and user32.GetForegroundWindow() == hwnd and not user32.IsIconic(hwnd):
            log(f"{source}: hiding window")
            user32.ShowWindow(hwnd, SW_MINIMIZE)  # the page stops listening when hidden
        else:
            log(f"{source}: showing")
            show()
    except Exception as e:
        log(f"toggle failed: {e!r}")


# ------------------------------------------------------------------ hotkeys
_last_trigger = [0.0]
_apps_down = [False]


def trigger(source: str) -> None:
    now = time.monotonic()
    if now - _last_trigger[0] < 0.45:
        return
    _last_trigger[0] = now
    threading.Thread(target=toggle, args=(source,), daemon=True).start()


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


@HOOKPROC
def _kb_hook(n, wparam, lparam):
    # Kept tiny: Windows drops hooks that take too long. Catches the Apps key even where
    # RegisterHotKey can't, and swallows it so no context menu pops up underneath Elix.
    if n == 0:
        k = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
        if k.vkCode == VK_APPS and not user32.GetAsyncKeyState(VK_SHIFT) & 0x8000:
            if wparam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                if not _apps_down[0]:
                    _apps_down[0] = True
                    trigger("apps key")
            else:
                _apps_down[0] = False
            return 1
    return user32.CallNextHookEx(None, n, wparam, lparam)


def _install_hook():
    return user32.SetWindowsHookExW(WH_KEYBOARD_LL, _kb_hook, kernel32.GetModuleHandleW(None), 0)


def hotkey_loop() -> None:
    global hotkey_thread_id, backup_key
    hotkey_thread_id = kernel32.GetCurrentThreadId()
    hook = _install_hook()
    f2_ok = user32.RegisterHotKey(None, F2_ID, MOD_NOREPEAT, VK_F2)
    for hid, (mods, vk, label) in enumerate(BACKUP_KEYS, start=1):
        if user32.RegisterHotKey(None, hid, mods | MOD_NOREPEAT, vk):
            backup_key = label
            break
    log(f"hotkeys: f2={'on' if f2_ok else 'FAILED'} apps_key={'on' if hook else 'FAILED'} backup={backup_key or 'none free'}")
    user32.SetTimer(None, 0, 10 * 60 * 1000, None)  # refresh the hook every 10 min (Windows can drop slow hooks)
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == WM_HOTKEY:
            trigger("F2" if msg.wParam == F2_ID else (backup_key or "backup key"))
        elif msg.message == WM_TIMER:
            if hook:
                user32.UnhookWindowsHookEx(hook)
            hook = _install_hook()
    if hook:
        user32.UnhookWindowsHookEx(hook)
    user32.UnregisterHotKey(None, F2_ID)
    for hid in range(1, len(BACKUP_KEYS) + 1):
        user32.UnregisterHotKey(None, hid)


# ------------------------------------------------------------------ autostart + pins
def _make_lnk(dest: Path, args: str = "") -> bool:
    """Create or refresh a Windows shortcut to the tray. Per-user, no admin needed.
    No args -> clicking it shows Elix; '--background' -> silent (used for the Startup entry)."""
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        q = lambda p: str(p).replace("'", "''")  # noqa: E731
        argline = f'"{q(HERE / "elix_tray.pyw")}"' + (f" {args}" if args else "")
        ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{q(dest)}');"
              f"$s.TargetPath='{q(pythonw())}';"
              f"$s.Arguments='{argline}';"
              f"$s.WorkingDirectory='{q(HERE)}';$s.IconLocation='{q(ICON)}';$s.Description='ELIX - press F2';$s.Save()")
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], creationflags=NO_WINDOW)
        return dest.exists()
    except Exception as e:
        log(f"shortcut {dest.name} failed: {e!r}")
        return False


def autostart_on() -> bool:
    return STARTUP.exists()


def set_autostart(on: bool) -> None:
    if on:
        NO_AUTOSTART_FLAG.unlink(missing_ok=True)
        _make_lnk(STARTUP, "--background")
        log(f"autostart on: {STARTUP}")
    else:
        STARTUP.unlink(missing_ok=True)
        NO_AUTOSTART_FLAG.write_text("off")
        log("autostart off")


def _desktop_dirs() -> list[Path]:
    """Every Desktop this account has - a plain one and/or a OneDrive-redirected one."""
    home = Path(os.environ.get("USERPROFILE", str(Path.home())))
    cands = [home / "Desktop", home / "OneDrive" / "Desktop"]
    if od := os.environ.get("OneDrive"):
        cands.append(Path(od) / "Desktop")
    seen: set[str] = set()
    out: list[Path] = []
    for d in cands:
        key = str(d).lower()
        if d.exists() and key not in seen:
            seen.add(key)
            out.append(d)
    return out


def start_menu_lnk() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Elix.lnk"


def pin_shortcuts() -> list[str]:
    """Put an Elix shortcut on the Desktop(s) and in the Start menu. Clicking it shows Elix."""
    made: list[str] = []
    for d in _desktop_dirs():
        if _make_lnk(d / "Elix.lnk"):
            made.append(str(d / "Elix.lnk"))
    if _make_lnk(start_menu_lnk()):
        made.append(str(start_menu_lnk()))
    log("pinned to Start/Desktop: " + ("; ".join(made) if made else "none"))
    return made


def _msgbox(title: str, text: str) -> None:
    # MB_ICONINFORMATION | MB_SYSTEMMODAL (stays on top); on its own thread so the tray never blocks.
    threading.Thread(target=lambda: user32.MessageBoxW(None, text, title, 0x40 | 0x1000), daemon=True).start()


def pin_taskbar_help() -> None:
    """Windows 11 forbids an app from pinning itself to the taskbar, so guide the user through the one click."""
    pin_shortcuts()  # make sure there's a Start-menu icon to pin
    lnk = start_menu_lnk()
    try:
        subprocess.Popen(["explorer", f"/select,{lnk}"])  # open the folder with Elix.lnk highlighted
    except Exception as e:
        log(f"open start folder failed: {e!r}")
    _msgbox("Pin Elix to taskbar",
            "Elix is now on your Start menu and Desktop.\n\n"
            "Windows doesn't let an app pin itself to the taskbar, so one quick step is yours:\n\n"
            "Right-click the highlighted \"Elix\" shortcut, choose \"Show more options\" if you're on\n"
            "Windows 11, then click \"Pin to taskbar\".")
    log("taskbar: showed pin instructions (self-pin is blocked by Windows 11)")


# ------------------------------------------------------------------ tray
def make_icon():
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for r, a in ((31, 50), (26, 110), (21, 200)):
        d.ellipse((32 - r, 32 - r, 32 + r, 32 + r), fill=(255, 110, 20, a))
    d.ellipse((21, 21, 43, 43), fill=(255, 205, 90, 255))
    d.ellipse((26, 26, 38, 38), fill=(255, 250, 225, 255))
    if not ICON.exists():
        img.save(ICON, sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
    return img


def main() -> None:
    args = set(sys.argv[1:])
    mutex = kernel32.CreateMutexW(None, False, "Local\\ElixTraySingleton")  # noqa: F841 (held for process lifetime)
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS: Elix already lives here, just show him
        show()
        return

    log(f"--- ELIX tray starting from {HERE}")
    image = make_icon()
    if "--no-autostart" not in args and not NO_AUTOSTART_FLAG.exists():
        set_autostart(True)  # keep the Startup shortcut pointing at this folder
    if not PINNED_FLAG.exists():  # first run: put Elix on the Desktop + Start menu (once, so deletes stick)
        try:
            pin_shortcuts()
        finally:
            PINNED_FLAG.write_text("done")
    threading.Thread(target=hotkey_loop, daemon=True).start()
    start_server()
    threading.Thread(target=watchdog, daemon=True).start()  # keep Elix alive while the PC is on
    global ears
    try:
        from ears import Ears
        ears = Ears(log=log, show=lambda: threading.Thread(target=show, daemon=True).start())
        if EARS_FLAG.exists() or os.getenv("ELIX_EARS", "").strip().lower() in ("on", "1", "true", "yes"):
            threading.Thread(target=lambda: ears.set_enabled(True), daemon=True).start()  # model load can block
    except Exception as e:
        log(f"always-on voice unavailable: {e}")
    if "--background" not in args:
        threading.Thread(target=show, daemon=True).start()
    else:
        threading.Thread(target=greet_on_login, daemon=True).start()  # greet once on sign-in

    import pystray

    def on_quit(icon, _item):
        global _quitting
        _quitting = True  # tell the watchdog this is a real shutdown, not a crash
        log("quit from tray")
        if hwnd := find_hud():
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        if hotkey_thread_id:
            user32.PostThreadMessageW(hotkey_thread_id, WM_QUIT, 0, 0)
        stop_server()
        icon.stop()

    def on_restart(_icon, _item):
        stop_server()
        start_server()

    def on_ears(_icon, _item):
        if not ears:
            log("always-on voice unavailable (missing vosk/sounddevice?)")
            return

        def go():
            on = ears.toggle()
            EARS_FLAG.write_text("on") if on else EARS_FLAG.unlink(missing_ok=True)

        threading.Thread(target=go, daemon=True).start()

    icon = pystray.Icon("elix", image, "ELIX - press F2", pystray.Menu(
        pystray.MenuItem("Show Elix  (F2)", lambda _i, _m: threading.Thread(target=show, daemon=True).start(), default=True),
        pystray.MenuItem("Open in browser", lambda _i, _m: webbrowser.open(BASE)),
        pystray.MenuItem("Start with Windows", lambda _i, _m: set_autostart(not autostart_on()), checked=lambda _m: autostart_on()),
        pystray.MenuItem("Pin to Start && Desktop", lambda _i, _m: threading.Thread(target=pin_shortcuts, daemon=True).start()),
        pystray.MenuItem("Pin to taskbar...", lambda _i, _m: threading.Thread(target=pin_taskbar_help, daemon=True).start()),
        pystray.MenuItem("Always-on voice", on_ears, checked=lambda _m: bool(ears and ears.enabled)),
        pystray.MenuItem("Restart Elix", on_restart),
        pystray.MenuItem("Quit Elix", on_quit),
    ))
    icon.run()


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # pythonw has no console - make failures visible in the log
        log(f"fatal: {e!r}")
        raise
