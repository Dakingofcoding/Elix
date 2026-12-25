"""ELIX browser agent - Elix drives its own real Edge/Chrome window (Playwright).

The browser keeps its own profile in ./edge_profile, so you sign in to sites
(YouTube, Gmail, ...) once inside Elix's window and it stays signed in.
Public actions (YouTube uploads and comments) always ask for AUTHORIZE first.

All Playwright calls run on one dedicated thread (Playwright objects are thread-bound).
"""
from __future__ import annotations

import base64
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote_plus

from pc import S, I, SITES, expand, tool

CHANNEL = os.getenv("ELIX_BROWSER", "msedge")   # chrome | msedge | chromium  (Elix uses Edge by default)
# Each browser gets its own profile folder. They used to share ./browser_profile, and a Chrome window that Windows
# reopened on that folder stopped Edge from starting at all.
PROFILE = Path(os.getenv("ELIX_BROWSER_PROFILE")
               or Path(__file__).with_name("edge_profile" if CHANNEL == "msedge" else "browser_profile"))
HOME = os.getenv("ELIX_BROWSER_HOME", "https://www.google.com")   # Elix always lands here when he opens a fresh tab
VW, VH = 1200, 800   # headless viewport (only used if ELIX_BROWSER_HEADLESS=1): HUD screenshot maps 1:1
# Elix browses in a REAL, visible Edge window the user can SEE, HEAR and CONTROL directly (sound works; you can
# click/scroll/type in it yourself, and Elix can drive it too). Set ELIX_BROWSER_HEADLESS=1 to go back to the
# old silent in-HUD screenshot view instead.
_headless = os.getenv("ELIX_BROWSER_HEADLESS", "0").strip().lower() not in ("0", "off", "false", "no")
_exec = ThreadPoolExecutor(1, thread_name_prefix="elix-browser")
_state: dict = {}

TAG_JS = r"""() => {
  document.querySelectorAll('[data-elix]').forEach(e => e.removeAttribute('data-elix'));
  const sel = 'a,button,input,textarea,select,summary,[role=button],[role=link],[role=textbox],[role=tab],' +
              '[role=menuitem],[role=checkbox],[role=radio],[role=option],[contenteditable=""],[contenteditable=true]';
  const out = []; let i = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2 || r.bottom < 0 || r.top > innerHeight * 2.5) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || st.opacity === '0') continue;
    el.setAttribute('data-elix', ++i);
    const label = (el.getAttribute('aria-label') || el.innerText || el.value || el.placeholder || el.title ||
                   el.name || el.getAttribute('href') || '').trim().replace(/\s+/g, ' ').slice(0, 70);
    out.push(`[${i}] ${el.tagName.toLowerCase()}${el.type ? '(' + el.type + ')' : ''} ${label}`);
    if (i >= 150) break;
  }
  return out.join('\n');
}"""


class BrowserBusy(RuntimeError):
    """Another window already has Elix's browser profile open, so he can't drive it. Safe to speak."""


def _launch():
    """Open Elix's browser on his saved profile (sign-ins live there and persist). Headless by default, so the
    page is screenshotted into the HUD instead of opening a window; headful only for a sign-in (browser_signin)."""
    from playwright.sync_api import sync_playwright

    if "pw" not in _state:
        _state["pw"] = sync_playwright().start()
    kw = dict(headless=_headless, args=["--disable-blink-features=AutomationControlled"],
              ignore_default_args=["--enable-automation"])
    if _headless:
        kw["viewport"] = {"width": VW, "height": VH}
    else:
        # a real window, offset to the right so the HUD stays visible, with audio autoplay enabled for Elix-started media
        kw["no_viewport"] = True
        kw["args"] = ["--window-size=1280,860", "--window-position=560,40",
                      "--autoplay-policy=no-user-gesture-required",
                      "--disable-blink-features=AutomationControlled"]
    if CHANNEL != "chromium":
        kw["channel"] = CHANNEL
    try:
        _state["ctx"] = _state["pw"].chromium.launch_persistent_context(str(PROFILE), **kw)
    except Exception as e:
        if "existing browser session" in str(e) or "already in use" in str(e):
            raise BrowserBusy("I couldn't open my browser, sir. Another window is already using my browser profile; "
                              "close that window and ask me again.") from None
        raise
    _state.pop("page", None)


def _page():
    """Elix's browser page, opening (or reopening) the window if needed. Runs on the browser thread."""
    for attempt in (1, 2):
        try:
            if "ctx" not in _state:
                _launch()
            ctx, page = _state["ctx"], _state.get("page")
            if page is None or page.is_closed():
                page = _state["page"] = ctx.pages[-1] if ctx.pages else ctx.new_page()
            page.bring_to_front()   # raises if the user closed the window
            break
        except Exception:
            _state.pop("page", None)
            if ctx := _state.pop("ctx", None):
                try:
                    ctx.close()
                except Exception:
                    pass
            if attempt == 2:
                raise
    if (page.url or "about:blank") in ("about:blank", "chrome://newtab/", "edge://newtab/"):
        try:  # a fresh tab always starts on the home page (Google)
            page.goto(HOME, wait_until="domcontentloaded", timeout=30000)
        except Exception:
            pass
    return page

def on_browser(fn):
    """Run fn(page, ...) on the browser thread and wait for it."""
    def wrapper(*a, **k):
        return _exec.submit(lambda: fn(_page(), *a, **k)).result(timeout=1800)
    return wrapper


def _snapshot(page, chars: int = 2500) -> str:
    try:
        page.wait_for_load_state("domcontentloaded", timeout=8000)
    except Exception:
        pass
    elements = page.evaluate(TAG_JS)
    text = re.sub(r"\n{3,}", "\n\n", page.inner_text("body"))[:chars]
    return f"URL: {page.url}\nTITLE: {page.title()}\n\nPAGE TEXT:\n{text}\n\nCLICKABLE ELEMENTS (use the number):\n{elements}"


def _target(page, target: str):
    t = str(target).strip()
    if t.isdigit():
        return page.locator(f'[data-elix="{t}"]').first
    return page.get_by_text(t, exact=False).first


# ------------------------------------------------------------------ paint the page into the HUD
def _shot(page) -> str:
    try:
        png = page.screenshot(type="jpeg", quality=55, timeout=12000)
    except Exception:
        png = page.screenshot(type="jpeg", quality=55, timeout=12000, animations="disabled")
    return base64.b64encode(png).decode()


def _emit_panel(emit, page, title: str | None = None) -> None:
    """Send a fresh screenshot of the current page to the HUD browser panel (runs on the browser thread)."""
    if not _headless:   # the real browser window is visible with sound; no HUD screenshot copy needed
        return
    if not hasattr(emit, "panel"):
        return
    try:
        emit.panel(kind="browser", title=(title or page.title() or "BROWSER")[:80],
                   url=page.url, img=_shot(page), vw=VW, vh=VH)
    except Exception as e:
        print(f"[elix] browser panel failed: {e!r}", flush=True)


def push_panel(emit) -> None:
    """Screenshot whatever Elix's browser is on now and paint it in the HUD (safe to call from the server)."""
    try:
        on_browser(lambda page: _emit_panel(emit, page))()
    except Exception as e:
        print(f"[elix] push_panel failed: {e!r}", flush=True)


def act(emit, action: str, nx=None, ny=None, text=None, key=None, direction=None, url=None) -> None:
    """Carry out one interaction the user made on the HUD browser panel, then repaint it.
    Coordinates arrive normalised (0..1) so they map to the headless viewport whatever size the panel is shown at."""
    a = (action or "").lower().strip()

    @on_browser
    def do(page):
        if a == "click" and nx is not None and ny is not None:
            page.mouse.click(min(1.0, max(0.0, float(nx))) * VW, min(1.0, max(0.0, float(ny))) * VH)
            time.sleep(0.7)
        elif a == "scroll":
            page.mouse.wheel(0, -700 if str(direction) == "up" else 700)
            time.sleep(0.4)
        elif a == "type" and text:
            page.keyboard.type(str(text))
        elif a == "key" and key:
            page.keyboard.press(str(key))
            time.sleep(0.4)
        elif a == "nav" and url:
            u = str(url).strip()
            page.goto(u if "://" in u else "https://" + u, wait_until="domcontentloaded", timeout=45000)
            time.sleep(1.0)
        elif a == "back":
            page.go_back(wait_until="domcontentloaded"); time.sleep(0.6)
        elif a == "forward":
            page.go_forward(wait_until="domcontentloaded"); time.sleep(0.6)
        elif a == "reload":
            page.reload(wait_until="domcontentloaded"); time.sleep(0.6)
        # "shot" and anything else just repaints the current view
        _emit_panel(emit, page)
    do()


# ------------------------------------------------------------------ generic browser tools (for Claude)
@tool("Open a URL in Elix's browser - a real, visible window the user can see, hear and control - and return the page text plus numbered clickable elements.", {"url": S}, ("url",))
def web_open(emit, url: str) -> str:
    @on_browser
    def go(page):
        page.goto(url if "://" in url else "https://" + url, wait_until="domcontentloaded", timeout=45000)
        time.sleep(1.2)
        _emit_panel(emit, page)
        return _snapshot(page)
    out = go()
    emit(out[:1500])
    return out


@tool("Read the current page in Elix's browser: text and numbered clickable elements.", {"max_chars": I})
def web_read(emit, max_chars: int = 5000) -> str:
    return on_browser(lambda page: _snapshot(page, max_chars))()


@tool("Click an element in Elix's browser by its number from web_read/web_open, or by visible text.", {"target": S}, ("target",))
def web_click(emit, target: str) -> str:
    @on_browser
    def click(page):
        _target(page, target).click(timeout=10000)
        time.sleep(1.2)
        _emit_panel(emit, page)
        return _snapshot(page, 1500)
    return click()


@tool("Type into a field in Elix's browser (number or visible text/placeholder), optionally pressing Enter.",
      {"target": S, "text": S, "submit": {"type": "boolean"}}, ("target", "text"))
def web_type(emit, target: str, text: str, submit: bool = False) -> str:
    @on_browser
    def typ(page):
        loc = _target(page, target) if target.isdigit() else page.get_by_placeholder(target).or_(page.get_by_label(target)).first
        loc.fill(text, timeout=10000)
        if submit:
            loc.press("Enter")
            time.sleep(1.5)
        _emit_panel(emit, page)
        return _snapshot(page, 1500)
    return typ()


@tool("Press a key in Elix's browser (Enter, Escape, Tab, PageDown, ArrowDown, Control+A ...).", {"key": S}, ("key",))
def web_key(emit, key: str) -> str:
    @on_browser
    def press(page):
        page.keyboard.press(key)
        time.sleep(0.6)
        _emit_panel(emit, page)
        return _snapshot(page, 1200)
    return press()


@tool("Scroll Elix's browser page up or down.", {"direction": {"type": "string", "enum": ["up", "down"]}, "pages": I}, ("direction",))
def web_scroll(emit, direction: str, pages: int = 1) -> str:
    def s(page):
        page.mouse.wheel(0, (800 if direction == "down" else -800) * max(1, pages))
        time.sleep(0.8)
        _emit_panel(emit, page)
        return _snapshot(page, 1500)
    return on_browser(s)()


@tool("Go back in Elix's browser.")
def web_back(emit) -> str:
    @on_browser
    def back(page):
        page.go_back()
        time.sleep(1)
        _emit_panel(emit, page)
        return _snapshot(page, 1500)
    return back()


@tool("Take a screenshot of Elix's browser to visually inspect the page (returns an image).")
def web_look(emit):
    png = on_browser(lambda page: page.screenshot(type="jpeg", quality=70))()
    return ("Screenshot of the current page.", base64.b64encode(png).decode())


# ------------------------------------------------------------------ YouTube
@tool("Open YouTube's create-channel page in Elix's browser so the user can create their own channel "
      "(the user must sign in and confirm; Elix cannot create Google accounts).")
def youtube_create_channel(emit) -> str:
    on_browser(lambda page: page.goto("https://www.youtube.com/create_channel", wait_until="domcontentloaded"))()
    return ("I've opened YouTube's channel setup in my browser window. Sign in with your Google account, pick a name, "
            "and confirm. Once that's done I can upload and comment for you.")


@tool("Upload a video file to the user's YouTube channel via YouTube Studio in Elix's browser.",
      {"path": S, "title": S, "description": S, "visibility": {"type": "string", "enum": ["private", "unlisted", "public"]}},
      ("path", "title"), dangerous=True,
      confirm=lambda a: f"Upload to YouTube as {a.get('visibility', 'private').upper()}: \"{a.get('title')}\"  ({Path(a.get('path', '')).name})")
def youtube_upload(emit, path: str, title: str, description: str = "", visibility: str = "private") -> str:
    p = expand(path)
    if not p.exists():
        return f"I can't find {p}."

    @on_browser
    def upload(page):
        page.goto("https://studio.youtube.com", wait_until="domcontentloaded", timeout=60000)
        time.sleep(3)
        if "accounts.google.com" in page.url:
            return "You'll need to sign in to YouTube in my browser window first."
        if "create_channel" in page.url or "channel" in page.title().lower() and "create" in page.url:
            return "Your Google account doesn't have a YouTube channel yet. Ask me to create one first."
        emit("> opening upload dialog")
        page.click("#create-icon", timeout=20000)
        page.click("#text-item-0", timeout=10000)
        page.set_input_files("input[type=file]", str(p))
        emit(f"> uploading {p.name}")
        box = page.locator("#title-textarea #textbox")
        box.wait_for(timeout=90000)
        box.click()
        page.keyboard.press("Control+A")
        page.keyboard.type(title[:100])
        if description:
            d = page.locator("#description-textarea #textbox")
            d.click()
            page.keyboard.type(description[:4900])
        page.click('tp-yt-paper-radio-button[name="VIDEO_MADE_FOR_KIDS_NOT_MFK"]', timeout=15000)
        for _ in range(3):
            page.click("#next-button", timeout=15000)
            time.sleep(1.2)
        page.click(f'tp-yt-paper-radio-button[name="{visibility.upper()}"]', timeout=15000)
        link = ""
        try:
            link = page.locator("span.video-url-fadeable a, a.ytcp-video-info").first.get_attribute("href", timeout=5000) or ""
        except Exception:
            pass
        emit("> waiting for upload to finish")
        deadline = time.time() + 3600
        while time.time() < deadline:
            label = " ".join(page.locator(".progress-label").all_inner_texts()).lower()
            if any(w in label for w in ("upload complete", "checks complete", "processing", "finished")):
                break
            emit(f"  {label.strip()[:80]}")
            time.sleep(5)
        page.click("#done-button", timeout=15000)
        time.sleep(3)
        emit(f"> published {link}")
        return f"Uploaded \"{title}\" as {visibility}." + (f" Link: {link}" if link else "")

    try:
        return upload()
    except Exception as e:
        return f"YouTube Studio didn't cooperate ({str(e)[:120]}). I can finish it step by step with the browser tools."


@tool("Post a comment on a YouTube video from the user's signed-in account in Elix's browser.",
      {"video_url": S, "text": S}, ("video_url", "text"), dangerous=True,
      confirm=lambda a: f"Post this YouTube comment on {a.get('video_url')}:\n\"{a.get('text')}\"")
def youtube_comment(emit, video_url: str, text: str) -> str:
    @on_browser
    def comment(page):
        page.goto(video_url, wait_until="domcontentloaded", timeout=45000)
        time.sleep(3)
        for _ in range(4):
            page.mouse.wheel(0, 600)
            time.sleep(1)
            if page.locator("#simplebox-placeholder").count():
                break
        page.click("#simplebox-placeholder", timeout=20000)
        page.locator("#contenteditable-root").fill(text)
        page.click("#submit-button", timeout=10000)
        time.sleep(2)
        return "Comment posted."
    try:
        return comment()
    except Exception as e:
        return f"I couldn't post the comment ({str(e)[:120]}). Are you signed in to YouTube in my browser?"


@tool("Search YouTube in Elix's browser and return the top video titles and URLs.", {"query": S}, ("query",))
def youtube_search(emit, query: str) -> str:
    @on_browser
    def search(page):
        page.goto("https://www.youtube.com/results?search_query=" + quote_plus(query), wait_until="domcontentloaded")
        page.wait_for_selector("a#video-title", timeout=20000)
        out = []
        for a in page.locator("a#video-title").all()[:8]:
            href = a.get_attribute("href") or ""
            out.append(f"{a.inner_text().strip()} -> https://www.youtube.com{href.split('&')[0]}")
        return "\n".join(out)
    res = search()
    emit(res)
    return res


@tool("Search YouTube and play the FIRST video result right inside the HUD panel. Use for requests like "
      "'search cash and play the first video' or 'play the first video for X'.", {"query": S}, ("query",))
def youtube_play(emit, query: str) -> str:
    @on_browser
    def go(page):
        page.goto("https://www.youtube.com/results?search_query=" + quote_plus(query), wait_until="domcontentloaded")
        page.wait_for_selector("a#video-title", timeout=20000)
        first = page.locator("a#video-title").first
        return (first.inner_text() or "").strip(), (first.get_attribute("href") or "")
    try:
        title, href = go()
    except Exception as e:
        print(f"[elix] youtube_play: {e!r}", flush=True)
        return f"I couldn't get {query} playing on YouTube, sir."
    m = re.search(r"[?&]v=([\w-]{6,})", href) or re.search(r"/(?:shorts|embed|v)/([\w-]{6,})", href)
    if not m:
        return f"I searched YouTube for {query} but couldn't find a video to play, sir."
    vid = m.group(1)
    if hasattr(emit, "panel"):
        emit.panel(kind="video", title=(title or query)[:80], videoId=vid,
                   url=f"https://www.youtube.com/watch?v={vid}")
    emit(f"playing: {title or query} -> {vid}")
    return f"Playing {title or query} in the panel, sir."


@tool("Open a REAL, visible browser window so the user can sign in to a site (YouTube, Gmail and so on). Elix normally "
      "browses inside the HUD; only use this when a login is needed. Afterwards call browser_resume.", {"site": S})
def browser_signin(emit, site: str = "") -> str:
    global _headless

    def close_ctx():
        if ctx := _state.pop("ctx", None):
            try:
                ctx.close()
            except Exception:
                pass
        _state.pop("page", None)
    _exec.submit(close_ctx).result(timeout=60)   # free the profile so it can reopen visibly
    _headless = False
    target = SITES.get(site.lower().strip(), site.strip()) if site else HOME
    if target and "://" not in target and "." not in target:
        target += ".com"
    url = target if "://" in target else "https://" + target
    try:
        on_browser(lambda page: page.goto(url, wait_until="domcontentloaded", timeout=45000))()
    except Exception as e:
        print(f"[elix] browser_signin: {e!r}", flush=True)
    return ("I've opened a real browser window, sir. Sign in to whatever you need, then tell me to come back and "
            "I'll bring the browser back inside the HUD - your sign-in stays saved.")


@tool("Bring Elix's browser window back to the front.")
def browser_resume(emit) -> str:
    try:
        on_browser(lambda page: page.bring_to_front())()
    except Exception:
        pass
    return "My browser window is up front, sir."
