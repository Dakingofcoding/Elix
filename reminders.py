"""ELIX reminders, timers and alarms.

Kept in reminders.json next to this file, so they survive a restart: anything that came due while Elix was
off is handed back by the next due_reminders() call. The server polls due_reminders() and announces them.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from pc import S, tool

FILE = Path(__file__).with_name("reminders.json")
_lock = threading.RLock()

_WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())}
_WORDS |= {"fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "ninety": 90,
           "a": 1, "an": 1, "half a": 0.5, "half an": 0.5, "a couple of": 2, "a few": 3}
_SECS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

_Q = r"\d+(?:\.\d+)?|" + "|".join(sorted((re.escape(w) for w in _WORDS), key=len, reverse=True))
_ONE = rf"\b({_Q})[\s-]*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?|weeks?)\b(\s+and\s+a\s+half)?"
_ONE_NC = re.sub(r"\((?!\?)", "(?:", _ONE)
_DUR = rf"{_ONE_NC}(?:\s*,?\s*(?:and\s+)?{_ONE_NC})*"
_AP = r"(?:\s*[ap]\.?m\b\.?)"
_CLOCK = rf"(?:\d{{1,2}}[:.]\d{{2}}{_AP}?|\d{{1,2}}{_AP}|(?:at|by|around)\s+\d{{1,2}}\b(?:\s+o'?clock)?|\d{{1,2}}\s+o'?clock|noon|midday|midnight)"
_DAY = (rf"(?:tomorrow(?:\s+(?:morning|afternoon|evening|night))?|tonight|today|this\s+(?:morning|afternoon|evening)|"
        rf"in\s+the\s+(?:morning|afternoon|evening)|(?:on\s+|next\s+|this\s+)?(?:{'|'.join(_DAYS)}))")
_AT = rf"(?:(?:at|by|around|for)\s+)?(?:{_CLOCK})"
# a day and a clock time in either order, or just one of them
_MOMENT = rf"\b(?:(?:for\s+)?{_DAY}(?:\s*,?\s*{_AT})?|{_AT}(?:\s*,?\s*{_DAY})?)"


def _read() -> list[dict]:
    try:
        rows = json.loads(FILE.read_text(encoding="utf-8"))
        return [r for r in rows if isinstance(r, dict) and "text" in r and "at" in r]
    except FileNotFoundError:
        return []
    except (ValueError, TypeError):   # damaged file: keep it for inspection rather than silently wiping it
        os.replace(FILE, FILE.with_suffix(".json.bad"))
        return []


def _write(rows: list[dict]) -> None:
    tmp = FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    for attempt in range(10):   # OneDrive can hold the file for a moment while it syncs
        try:
            return os.replace(tmp, FILE)
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.1)


def _seconds(s: str) -> float:
    total = 0.0
    for q, unit, half in re.findall(_ONE, s, re.I):
        q = re.sub(r"\s+", " ", q.lower())
        total += ((_WORDS[q] if q in _WORDS else float(q)) + (0.5 if half else 0)) * _SECS[unit[0].lower()]
    return total


def parse_when(s: str) -> datetime | None:
    """'in 10 minutes', '5pm', 'at 17:30', 'tomorrow at 9', 'friday at noon', '2026-12-26 09:00' -> datetime."""
    s, now = s.lower().strip(), datetime.now()
    try:
        at = datetime.fromisoformat(s.upper())
        return at.astimezone().replace(tzinfo=None) if at.tzinfo else at
    except ValueError:
        if re.match(r"\d{4}-\d", s):   # looks like a date but isn't a real one
            return None
    if re.search(_ONE, s):
        try:
            return now + timedelta(seconds=_seconds(s))
        except OverflowError:
            return None

    part = next((p for p in ("morning", "afternoon", "evening", "night") if p in s), "")
    weekday = next((i for i, d in enumerate(_DAYS) if d in s), None)
    ahead = 1 if "tomorrow" in s else None
    if ahead is None and weekday is not None:
        ahead = (weekday - now.weekday()) % 7
    ap = ""
    if "midnight" in s:
        h, mi, ap = 0, 0, "x"
    elif "noon" in s.replace("afternoon", "") or "midday" in s:
        h, mi, ap = 12, 0, "x"
    elif m := re.search(rf"\b(\d{{1,2}})(?:[:.](\d{{2}}))?({_AP})?(?!\d)", s):
        h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").strip()[:1]
        if h > 23 or mi > 59 or (ap and not 1 <= h <= 12):
            return None
        if ap:
            h = h % 12 + (12 if ap == "p" else 0)
        elif 1 <= h <= 11 and part in ("afternoon", "evening", "night"):
            h, ap = h + 12, "p"
        elif part == "morning":
            ap = "a"
        elif ahead and 1 <= h <= 6:   # "tomorrow at 5" means the afternoon
            h, ap = h + 12, "p"
    elif part or ahead is not None:
        h, mi, ap = {"morning": 9, "afternoon": 15, "evening": 19, "night": 21}.get(part, 9), 0, "x"
    else:
        return None

    at = now.replace(hour=h, minute=mi, second=0, microsecond=0) + timedelta(days=ahead or 0)
    if at > now:
        return at
    if not ap and 1 <= h <= 11 and at + timedelta(hours=12) > now:   # "at 5" said at 2 pm -> 5 pm today
        return at + timedelta(hours=12)
    return at + timedelta(days=7 if weekday is not None and ahead == 0 else 1)


def parse_request(text: str) -> tuple[str, str] | None:
    """A whole spoken sentence -> (what, when), or None if it isn't a reminder request or has no time in it."""
    t = re.sub(r"\s+", " ", text).strip().rstrip(".!?")
    t = re.sub(r"^(?:(?:hey|ok|okay|yo|elix|please|can you|could you|will you|would you)[, ]+)+", "", t, flags=re.I)
    if re.match(r"(?:cancel|delete|remove|clear|stop|list|show|what|which|when|how|why|who|do|did|don'?t|never)\b", t, re.I):
        return None
    timer = re.search(r"\btimer\b", t, re.I)
    alarm = re.search(r"\balarm\b|\bwake me\b", t, re.I)
    if not (timer or alarm or re.search(r"\bremind me\b|\b(?:set|make|create|add) (?:me )?(?:a |an )?reminder\b|^reminder\b", t, re.I)):
        return None

    # "in 10 minutes" counts for anything; a bare "5 minutes" / "for 5 minutes" only for timers and alarms, so
    # "remind me to walk for 10 minutes at 5pm" still means 5pm
    dur = re.search(rf"\b(?:in|after)\s+{_DUR}|{_DUR}\s+from now", t, re.I)
    if not dur and (timer or alarm):
        dur = re.search(rf"(?:\bfor\s+)?{_DUR}", t, re.I)
    moment = re.search(_MOMENT, t, re.I) or (re.search(r"\bfor\s+\d{1,2}\b", t, re.I) if alarm else None)
    found = [m for m in (dur, moment) if m]
    if not found:
        return None
    hit = min(found, key=lambda m: m.start())
    when = hit.group(0).strip()
    if parse_when(when) is None:
        return None

    what = t[:hit.start()] + " " + t[hit.end():]
    what = re.sub(r"\b(?:remind me|wake me(?: up)?|(?:set|make|create|add|start|give me)?\s*(?:me )?(?:a |an |the |my )?"
                  r"(?:reminder|timer|alarm))\b", " ", what, count=1, flags=re.I)
    what = re.sub(r"\s+", " ", what).strip(" ,.-")
    what = re.sub(r"^(?:(?:to|about|that|for|called|named|saying|and|please)\s+)+", "", what, flags=re.I)
    what = re.sub(r"^(?:set|start|make|create|add|give me)(?: (?:a|an|the|my|me))*$|(?:^|\s+)(?:to|for|please|and)$", "", what, flags=re.I).strip()
    if not what:
        span = re.sub(r"^(?:in|after|for)\s+|\s+from now$", "", when, flags=re.I)
        what = f"your {span.removesuffix('s')} timer is up" if timer else "time to wake up" if alarm else "you asked me to remind you"
    return what, when


def _spoken(at: datetime) -> str:
    clock = at.strftime("%I:%M %p").lstrip("0")
    days = (at.date() - datetime.now().date()).days
    return clock + ("" if days == 0 else " tomorrow" if days == 1 else at.strftime(" on %A") if 1 < days < 7
                    else at.strftime(" on %d %B"))


@tool("Set a reminder, timer or alarm that Elix announces out loud when it is due. text = what to say. when = "
      "'in 10 minutes', 'at 5pm', 'tomorrow at 9am' or 'YYYY-MM-DD HH:MM'.", {"text": S, "when": S}, ("text", "when"))
def set_reminder(emit, text: str, when: str) -> str:
    at = parse_when(str(when))
    if not at:
        return f"I couldn't work out the time from \"{when}\", sir. Try 'in ten minutes' or 'at 5 pm'."
    if at < datetime.now() - timedelta(seconds=60):
        return f"I couldn't set that, sir. {_spoken(at)} has already passed."
    try:
        with _lock:
            _write(_read() + [{"text": str(text).strip(), "at": at.timestamp()}])
    except OSError as e:
        print(f"[elix] reminder not saved: {e!r}", flush=True)
        return "I couldn't save that reminder, sir."
    return f"Set for {_spoken(at)}, sir: {str(text).strip()}."


@tool("List the reminders, timers and alarms that are still waiting.")
def list_reminders(emit) -> str:
    with _lock:
        rows = sorted(_read(), key=lambda r: r["at"])
    if not rows:
        return "You have no reminders waiting, sir."
    return "Waiting: " + "; ".join(f"{r['text']}, {_spoken(datetime.fromtimestamp(r['at']))}" for r in rows) + "."


@tool("Cancel waiting reminders whose text contains the given words, or 'all' of them.", {"about": S}, ("about",))
def cancel_reminder(emit, about: str) -> str:
    want = str(about).lower().strip()
    if not want:
        return "I couldn't tell which reminder you meant, sir."
    with _lock:
        rows = _read()
        keep = [] if want == "all" else [r for r in rows if want not in r["text"].lower()]
        n = len(rows) - len(keep)
        if n:
            _write(keep)
    return f"Cancelled {n} reminder{'s' if n != 1 else ''}, sir." if n else f"I couldn't find a reminder about {about}, sir."


def due_reminders() -> list[str]:
    """Remove and return everything now due, oldest first (including any missed while Elix was off)."""
    with _lock:
        rows, now = _read(), time.time()
        due = sorted((r for r in rows if r["at"] <= now), key=lambda r: r["at"])
        if due:
            _write([r for r in rows if r["at"] > now])
    return [r["text"] for r in due]


def notify(text: str) -> None:
    """Topmost Windows message box on its own thread, for when no HUD is open. Never blocks."""
    if not hasattr(ctypes, "windll"):
        return
    flags = 0x40 | 0x10000 | 0x40000   # information icon, bring to front, topmost
    threading.Thread(target=lambda: ctypes.windll.user32.MessageBoxW(None, text, "ELIX", flags), daemon=True).start()
