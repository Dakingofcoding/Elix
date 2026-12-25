"""ELIX pop-up panel tools: 3D Earth, live nearby aircraft, wireframe blueprints and text (workings, notes).

Each tool sends plain data through emit.panel(...); the HUD draws it. Aircraft are real positions from
opensky-network.org and are never made up. Blueprints are Elix's own illustrative sketches, not real plans.
"""
from __future__ import annotations

import json
import math
import re
import time

import httpx

from info import _geo, _km, _place
from llm import groq_chat, groq_key
from pc import S, tool

_UA = {"User-Agent": "Elix/1.0 (personal assistant)"}
_SHAPES = ("box", "cylinder", "sphere", "cone", "torus")
_RADII = (150, 400)      # km: look close first, then wider before saying the sky is empty
_MAX_PLANES = 40


def _panel(emit, **data) -> bool:
    """Send data to the HUD panel. False when there is no HUD to show it on."""
    if not hasattr(emit, "panel"):
        return False
    emit.panel(**data)
    return True


def _where(city: str) -> tuple[float, float, str] | None:
    return _place(city.strip()) if city.strip() else _geo()


# ------------------------------------------------------------------ earth
@tool("Show a rotating 3D Earth in the pop-up panel, marking the user's area or a named place.", {"city": S})
def show_earth(emit, city: str = "") -> str:
    try:
        where = _where(city)
    except Exception as e:
        print(f"[elix] earth location: {e!r}", flush=True)
        where = None
    if city.strip() and not where:
        return f"I couldn't find a place called {city}, sir."
    lat, lon, place = where or (0.0, 0.0, "")
    if not _panel(emit, kind="earth", title="EARTH" + (f": {place}" if place else ""), lat=lat, lon=lon, place=place):
        return "I couldn't open the panel, sir. The HUD isn't connected."
    return f"Earth is on the panel, sir, with {place} marked." if place else \
        "Earth is on the panel, sir. I don't have your location, so nothing is marked."


# ------------------------------------------------------------------ planes
def _aircraft(lat: float, lon: float, radius: int) -> list[dict]:
    """Airborne aircraft within radius km. Raises if the network refuses or can't be reached."""
    dlat = radius / 111.0
    dlon = radius / (111.0 * max(0.15, math.cos(math.radians(lat))))
    r = httpx.get("https://opensky-network.org/api/states/all", timeout=20, headers=_UA, params={
        "lamin": max(-90, lat - dlat), "lamax": min(90, lat + dlat),
        "lomin": max(-180, lon - dlon), "lomax": min(180, lon + dlon)})
    if r.status_code != 200:
        raise RuntimeError(f"opensky-network {r.status_code}")
    rows = []
    for s in r.json().get("states") or []:
        if s[5] is None or s[6] is None or s[8]:      # no position, or on the ground
            continue
        km = _km(lat, lon, s[6], s[5])
        if km > radius:
            continue
        alt = s[13] if s[13] is not None else s[7]
        rows.append({"cs": (s[1] or "").strip() or "unknown", "country": s[2] or "", "lat": s[6], "lon": s[5],
                     "alt": round(alt or 0), "kmh": round((s[9] or 0) * 3.6), "hdg": round(s[10] or 0), "km": round(km)})
    return sorted(rows, key=lambda p: p["km"])


@tool("Show live aircraft near the user (or a named city) in a 3D view in the pop-up panel. Real positions from a "
      "public flight network.", {"city": S})
def show_planes(emit, city: str = "") -> str:
    try:
        where = _where(city)
    except Exception as e:
        print(f"[elix] planes location: {e!r}", flush=True)
        return "I couldn't work out the location just now, sir. The connection may be down."
    if not where:
        return f"I couldn't find a place called {city}, sir."
    lat, lon, place = where
    rows, radius, failed = [], _RADII[0], None
    for r in _RADII:
        try:
            rows, radius = _aircraft(lat, lon, r), r
        except Exception as e:
            print(f"[elix] planes: {e!r}", flush=True)
            failed = e
            break
        if rows:
            break
    if failed and not rows:
        why = "it's limiting requests, so give it a minute" if "429" in str(failed) else "it isn't answering"
        return f"I couldn't get live aircraft from the flight network, sir; {why}."
    shown = _panel(emit, kind="planes", title=f"AIRSPACE: {place} ({radius} km)", lat=lat, lon=lon, place=place,
                   planes=rows[:_MAX_PLANES])
    for p in rows[:8]:
        emit(f"[air] {p['cs']:<8} {p['km']:>3} km  alt {p['alt']:>5} m  {p['kmh']:>4} km/h  {p['country']}")
    if not rows:
        return f"The flight network shows no aircraft within {radius} kilometres of {place} right now, sir."
    near = rows[0]
    on = "on the panel" if shown else "in range"
    count = f"{len(rows)} aircraft {on} within {radius} kilometres of {place}, sir"
    if shown and len(rows) > _MAX_PLANES:
        count = f"{len(rows)} aircraft within {radius} kilometres of {place}, sir, with the nearest {_MAX_PLANES} on the panel"
    return f"{count}. The closest is {near['cs']}, {near['km']} kilometres out at {near['alt']} metres."


# ------------------------------------------------------------------ blueprints
_DRAFT = ("You are a draughtsman. Design a recognisable simplified 3D wireframe blueprint of the object the user names. "
          'Reply with ONLY a JSON array of 12 to 24 parts, each {"shape":"box|cylinder|sphere|cone|torus","size":[x,y,z],'
          '"pos":[x,y,z],"rot":[x,y,z],"label":"one to three words"}. size is overall width, height, depth. y is up. rot is '
          "in degrees. Keep every coordinate within -5 to 5. Parts must touch and be arranged so the whole object is clearly "
          "recognisable - include the main body and its distinctive features, each with a short label. Cylinders and cones "
          "stand along y before rot; a torus lies in the xy plane before rot. Output the JSON array and nothing else.")


def _vec(v, lo: float, hi: float, default=None) -> list[float] | None:
    if v is None and default is not None:
        return list(default)
    if not isinstance(v, list) or len(v) != 3:
        return None
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in v):
        return None
    return [round(max(lo, min(hi, float(x))), 3) for x in v]


def _json_objects(text: str):
    """Yield each complete top-level {...} object in text as a string, ignoring braces inside strings.
    Lets us salvage parts from a reply whose JSON array was cut off mid-way (the model ran out of tokens)."""
    depth = start = 0
    started = in_str = esc = False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start, started = i, True
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and started:
                yield text[start:i + 1]
                started = False


def _parts(raw: str) -> list[dict]:
    """Keep only well-formed parts from the model's reply; anything odd (or truncated) is dropped."""
    data = None
    try:
        data = json.loads(raw[raw.index("["):raw.rindex("]") + 1])
    except ValueError:
        data = None
    if not isinstance(data, list):
        # The array didn't parse (often truncated mid-object): keep every complete {...} that did arrive.
        data = []
        for chunk in _json_objects(raw):
            try:
                data.append(json.loads(chunk))
            except ValueError:
                continue
    out = []
    for p in data if isinstance(data, list) else []:
        if not isinstance(p, dict) or p.get("shape") not in _SHAPES:
            continue
        size, pos = _vec(p.get("size"), 0.05, 10), _vec(p.get("pos"), -5, 5)
        rot = _vec(p.get("rot"), -360, 360, default=(0.0, 0.0, 0.0))
        if size and pos and rot:
            label = re.sub(r"[^\w &/+.-]", "", str(p.get("label") or ""))[:24].strip()
            out.append({"shape": p["shape"], "size": size, "pos": pos, "rot": rot, "label": label})
    return out[:30]


def _fallback_parts(subject: str) -> list[dict]:
    """A last-resort generic schematic so Elix always draws SOMETHING rather than refusing."""
    lbl = subject[:20] or "body"
    return [
        {"shape": "box", "size": [3.0, 1.2, 1.6], "pos": [0, 0, 0], "rot": [0, 0, 0], "label": lbl},
        {"shape": "box", "size": [1.8, 0.9, 1.4], "pos": [0, 1.0, 0], "rot": [0, 0, 0], "label": "upper"},
        {"shape": "box", "size": [0.9, 0.6, 1.3], "pos": [1.4, 0.6, 0], "rot": [0, 0, 0], "label": "front"},
        {"shape": "cylinder", "size": [0.7, 0.5, 0.7], "pos": [-1.0, -0.8, 0.8], "rot": [90, 0, 0], "label": "wheel"},
        {"shape": "cylinder", "size": [0.7, 0.5, 0.7], "pos": [1.0, -0.8, 0.8], "rot": [90, 0, 0], "label": "wheel"},
        {"shape": "cylinder", "size": [0.7, 0.5, 0.7], "pos": [-1.0, -0.8, -0.8], "rot": [90, 0, 0], "label": "wheel"},
        {"shape": "cylinder", "size": [0.7, 0.5, 0.7], "pos": [1.0, -0.8, -0.8], "rot": [90, 0, 0], "label": "wheel"},
    ]


@tool("Draw a 3D wireframe blueprint / sketch / diagram of a physical object in the pop-up panel. USE THIS for ANY request to "
      "draw, sketch, diagram, blueprint, design or illustrate an object - never answer such a request with text or ASCII art, "
      "and never use show_panel for a drawing. (Elix's own illustrative sketch, not real manufacturing plans.)",
      {"subject": S}, ("subject",))
def show_blueprint(emit, subject: str) -> str:
    subject = subject.strip()[:80]
    if not subject:
        return "I couldn't tell what to draw, sir. Give me an object."
    best: list[dict] = []
    if groq_key():
        for attempt in range(3):   # the free brain is often rate-limited; retry and keep the richest draft
            try:
                # gpt-oss spends part of the budget on hidden reasoning, so give the JSON plenty of room or it truncates.
                msg = groq_chat([{"role": "system", "content": _DRAFT},
                                 {"role": "user", "content": f"Object: {subject}"}], max_tokens=2600)
                parts = _parts(msg.get("content") or "")
            except Exception as e:
                print(f"[elix] blueprint attempt {attempt}: {e!r}", flush=True)
                parts = []
            if len(parts) > len(best):
                best = parts
            if len(best) >= 8:
                break
            time.sleep(0.6)
    rough = len(best) < 3
    if rough:   # never refuse a drawing - fall back to a generic schematic
        best = _fallback_parts(subject)
    if not _panel(emit, kind="blueprint", title=f"BLUEPRINT: {subject} (illustrative sketch)", parts=best):
        return "I couldn't open the panel, sir. The HUD isn't connected."
    if rough:
        return (f"A rough schematic of {subject} is on the panel, sir - my cloud brain was too busy for a detailed one. "
                "Ask again in a moment for a finer draught.")
    return f"A blueprint of {subject} is on the panel, sir. It's my own illustrative sketch, not real plans."


# ------------------------------------------------------------------ text and close
@tool("Show TEXT in the pop-up panel: step-by-step math workings, notes, lists or code. Do NOT use this to draw or sketch an "
      "object - use show_blueprint for any drawing, diagram or blueprint.", {"title": S, "text": S}, ("title", "text"))
def show_panel(emit, title: str, text: str) -> str:
    if not _panel(emit, kind="text", title=str(title)[:120], text=str(text)[:20000]):
        return "I couldn't open the panel, sir. The HUD isn't connected."
    return "It's on the panel, sir."


@tool("Close the pop-up panel.")
def close_panel(emit) -> str:
    if not _panel(emit, kind="close"):
        return "I couldn't reach the panel, sir. The HUD isn't connected."
    return "Panel closed, sir."
