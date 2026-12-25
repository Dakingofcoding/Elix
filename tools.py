"""Collects every ELIX tool into one registry and builds Claude's tool list."""
from __future__ import annotations

import os

import browser  # noqa: F401  (registers web_* and youtube_* tools)
import game  # noqa: F401  (recording + game pilot)
import hacking  # noqa: F401  (security suite)
import info  # noqa: F401  (live flights + weather)
from pc import REGISTRY  # noqa: F401  (PC control tools)

# These come LAST on purpose: they replace the older open_app, open_url, web_search and play_youtube.
import apps  # noqa: E402,F401  (verified app launching, Roblox games, screen control)
import panels  # noqa: E402,F401  (3D earth, planes, blueprints, workings in the pop-up panel)
import reminders  # noqa: E402,F401  (reminders, timers, alarms)
import research  # noqa: E402,F401  (web through Elix's own browser, deep research)

# Tools the HUD itself handles (the server intercepts these names).
HUD_TOOLS = [
    {"name": "set_hud_color", "description": "Change Elix's HUD color theme. Accepts a theme (fire, inferno, plasma, arc, "
     "ice, toxic, gold, rose, blood, matrix), a color word (blue, purple...) or a hex code like #ff8800.",
     "input_schema": {"type": "object", "properties": {"color": {"type": "string"}}, "required": ["color"]}},
    {"name": "check_password", "description": "Open the HUD's private password checker (strength + known-breach check). "
     "The user types the password there; Elix never sees it.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "hack_mode", "description": "Turn the HUD's hacking visuals on or off.",
     "input_schema": {"type": "object", "properties": {"on": {"type": "boolean"}}, "required": ["on"]}},
]
HUD_NAMES = {t["name"] for t in HUD_TOOLS}

# Server-handled control + memory tools (the server intercepts these names, like HUD tools).
CONTROL_TOOLS = [
    {"name": "close_elix", "description": "Close / dismiss Elix's OWN HUD window - this is what the user means by "
     "'close yourself', 'close Elix', 'go away', 'shut yourself down'. It hides Elix's interface; it does NOT shut "
     "down or close any other app, and never the PC. NEVER route a self-close to close_app.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "remember", "description": "Save a lasting fact about the user to long-term memory - their name, "
     "birthday, preferences, projects, anything they tell you to remember or that's worth recalling next time. "
     "Call this whenever the user shares such a thing; it's your only way to actually persist memory.",
     "input_schema": {"type": "object", "properties": {"fact": {"type": "string"}}, "required": ["fact"]}},
    {"name": "forget", "description": "Delete saved facts about the user that mention the given text. Use when the "
     "user asks you to forget something.",
     "input_schema": {"type": "object", "properties": {"about": {"type": "string"}}, "required": ["about"]}},
]
CONTROL_NAMES = {t["name"] for t in CONTROL_TOOLS}

# Cloud mode: Elix runs on a server any device can reach, even with this PC off. A server has no webcam,
# no desktop, no local network and no GUI, so only these internet-only / HUD-side tools are offered there.
# Everything else (PC control, camera, LAN recon, the browser pilot, Roblox) lives on the PC Elix.
CLOUD = os.getenv("ELIX_CLOUD", "off").strip().lower() in ("on", "1", "true", "yes")
CLOUD_TOOLS = {"weather", "flights_overhead", "set_hud_color", "check_password", "hack_mode",
               "close_elix", "remember", "forget", "show_earth", "show_planes", "show_panel"}


def claude_tools() -> list[dict]:
    specs = [t.claude_schema() for t in REGISTRY.values()] + HUD_TOOLS + CONTROL_TOOLS
    if CLOUD:
        specs = [s for s in specs if s["name"] in CLOUD_TOOLS]
    return specs
