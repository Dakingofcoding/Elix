"""ELIX fast command router.

Matches common commands instantly (and offline) and maps them onto the same tools
Claude uses. route() returns an Action or None ("let the brain handle it").
With `smart=True` (Claude available) ambiguous requests are left to the brain.
"""
from __future__ import annotations

import os
import random
import re
import time
from dataclasses import dataclass, field

from apps import find_app
from pc import APPS, SITES
from reminders import parse_request

YOU = os.getenv("ELIX_CALL_ME", "sir")


@dataclass
class Action:
    say: str = ""                 # spoken line (if empty, the tool's own result is spoken)
    tool: str = ""                # tool name in the registry (or a HUD tool)
    args: dict = field(default_factory=dict)
    vision: str = ""              # "screen" | "camera"
    question: str = ""


def pick(*lines: str) -> str:
    return random.choice(lines)


WAKE = r"^(hey |ok |okay |yo )?(elix|alex|felix)[, ]*"
FOLDERS = r"(desktop|downloads|documents|pictures|music|videos)"


ALERTS = r"(?:reminders?|timers?|alarms?)"
HERE_WORDS = r"(?!(?:me|us|here|my|the|our|right|now|head|this)\b)"


def _reminders(t: str, raw: str, smart: bool) -> Action | None:
    if re.search(rf"\b(cancel|delete|remove|clear|forget|stop|turn off)\b.*\b{ALERTS}\b", t):
        if m := re.search(rf"\b{ALERTS}\s+(?:about|to|for|called|named|that says)\s+(.+)", t):
            about = m.group(1)
        else:
            m = re.search(rf"\b(?:cancel|delete|remove|clear|forget|stop|turn off)\s+(?:about\s+)?((?:(?:all|my|the|every|of)\s+)*)(.*?)\s*\b({ALERTS})\b", t)
            word = m.group(3)
            # timers and alarms are stored as "your 5 minute timer is up" / "time to wake up"; only "reminders" means everything
            about = m.group(2) or ("timer" if word.startswith("timer") else "wake up" if word.startswith("alarm") else "all")
        return Action(tool="cancel_reminder", args={"about": about.strip()})
    if re.search(rf"\b(what|which|list|show|any|read|tell me|do i have)\b.*\b{ALERTS}\b|^(my )?(reminders|timers|alarms)$", t) \
            and not re.search(r"\bset\b|\bremind me\b", t):
        return Action(tool="list_reminders")
    if re.search(rf"\bremind me\b|\b(set|start|create|make|add|put|give me)\b.*\b{ALERTS}\b|\bwake me\b|^{ALERTS}\b|\b{ALERTS}$", t):
        if p := parse_request(raw):
            return Action(tool="set_reminder", args={"text": p[0], "when": p[1]})
        if not smart and not re.search(r"remind me (what|who|where|why|how|which)\b", t):
            return Action(f"When would you like that, {YOU}? Say it with a time, like in ten minutes or at five pm.")
    return None


def _panel(t: str, raw: str) -> Action | None:
    if re.fullmatch(r"(please )?(close|hide|dismiss|clear|shut|remove|get rid of) (the |this |that |your )?(pop ?-?up|panel|globe|earth|"
                    r"blueprints?|schematics?|radar|report|workings)( panel| window| view)?", t):
        return Action(tool="close_panel")
    # research, only when asked for by name
    if m := re.match(r"(?:please |can you |could you |i want you to |go )*(?:do |run |give me |start )?(?:some |a |an )?(?:proper |more )?"
                     r"(?:deep[- ]?)?(?:research|deep dive)(?:ing)?(?: (?:on|about|into|for))? (.+)", raw, re.I):
        return Action(tool="deep_research", args={"topic": m.group(1).strip()})
    # blueprints / sketches / technical drawings -> always the 3D blueprint panel (never ASCII text)
    _DNOUN = r"(?:blue ?prints?|schematics?|sketch(?:es)?|drafts?|diagrams?|wireframes?|floor ?plans?|technical drawings?)"
    if re.search(rf"\b{_DNOUN}\b", t) or re.match(r"(?:please\s+)?(?:can you\s+|could you\s+)?(?:draw|sketch|diagram|draft|illustrate)\b", t):
        m = (re.search(rf"\b{_DNOUN}\s+(?:of|for)\s+(?:a |an |the |my |some )?(.+)", raw, re.I) or
             re.search(rf"\b(?:show|draw|make|give|create|design|build|pull up|bring up|open|do|sketch|draft|diagram|illustrate)"
                       rf"(?: me)?(?: up)? (?:a |an |the |some )?(.+?)\s+{_DNOUN}s?$", raw, re.I) or
             re.search(r"\b(?:draw|sketch|diagram|draft|illustrate)\s+(?:me\s+)?(?:a |an |the )?(.+)", raw, re.I))
        subj = re.sub(r"[?.!,]+$", "", m.group(1)).strip() if m else ""
        if subj and subj.lower() not in ("3d", "the", "some", "cool", "it", "that", "this", "anything", "something", "picture", "a picture"):
            return Action(tool="show_blueprint", args={"subject": subj})
        return Action(f"A blueprint of what, {YOU}?")
    # aircraft nearby (not airline tickets)
    if re.search(r"\b(flights?|planes?|aircraft|airspace)\b", t) and not re.search(r"\bflights? (to|from)\b|\b(book|cheap|tickets?|paper)\b", t) \
            and re.search(r"\b(overhead|above|over|in the sky|flying|near|nearby|around|show|find|track|3d|radar)\b", t) \
            or re.search(r"what('?s| is) flying (over|above|around|near)", t):
        city = re.search(rf"\b(?:over|near|around|above|in)\s+{HERE_WORDS}([a-z .'-]+?)(?: right now| now| today| in 3d)?$", t)
        name = city.group(1).strip() if city else ""
        return Action(tool="show_planes", args={"city": "" if name in ("3d", "sky") else name})
    # 3D earth
    if m := re.match(r"(?:show|find|point to|mark)(?: me)? (?:where )?(.+?)(?: is)? on (?:the |a )?(?:3d )?globe$", t):
        return Action(tool="show_earth", args={"city": m.group(1)})
    if m := re.search(r"(?:^|\b(?:show|open|pull up|bring up|display|give|see|spin|launch|load)(?: me)?(?: up)? )(?:the |a |your )?"
                      r"(?:(?:3d|three d|rotating|spinning|live|view of|model of|the|planet) )*(?:earth|globe)"
                      r"(?: (?:in 3d|on the panel|panel|view|model))?(?: (?:at|over|near|with|cent(?:er|re)d on) ([a-z .'-]+))?$", t):
        return Action(tool="show_earth", args={"city": (m.group(1) or "").strip()})
    # a named Roblox game
    m = re.match(r"(?:please )?(?:open|launch|start|run|load)(?: up)? (?:the )?roblox(?: player)?(?: app)?[, ]*(?:and then|and|then)? ?"
                 r"(?:play|join|open|launch|start|go (?:on|to|into))(?: the game| a game called)? (.+)", raw, re.I) or \
        re.match(r"(?:please )?(?:play|join|open|launch|start)(?: up)? (.+?) (?:on|in) roblox(?: player)?$", raw, re.I) or \
        re.match(r"(?:please )?(?:play|join|open|launch|start)(?: up)? (?:the )?(?:roblox game )?(ashen miles)\b", raw, re.I)
    if m and not re.fullmatch(r"(a|any|some) (game|thing)|something|anything", m.group(1).strip(), re.I):
        return Action(tool="roblox_play", args={"game": m.group(1).strip()})
    return None


def route(text: str, mem, smart: bool = False, hack: bool = False) -> Action | None:
    t = re.sub(WAKE, "", text.lower().strip().rstrip(".!?"))
    raw = re.sub(WAKE, "", text.strip().rstrip(".!?"), flags=re.I)

    # ---- reminders, timers, alarms (first: "remind me to check the camera at 5" is not a camera request) ----
    if a := _reminders(t, raw, smart):
        return a

    # ---- memory ----
    if m := re.match(r"remember (that )?(.+)", raw, re.I):
        mem.remember(m.group(2))
        return Action(pick(f"Noted, {YOU}. I'll keep that on file.", "Committed to memory.", f"Logged. I won't forget it, {YOU}."))
    if m := re.match(r"forget (about )?(my )?(.+)", t):
        n = mem.forget(m.group(3))
        return Action(f"Done. It's been wiped from my records, {YOU}." if n else "I don't seem to have anything on file about that.")
    if re.search(r"what do you (know|remember) about me", t):
        f = mem.facts()
        return Action(("Here's what I have on file: " + "; ".join(f[-8:]) + ".") if f
                      else f"Nothing yet, {YOU}. You can tell me to remember things whenever you like.")

    # ---- pop-up panel, research, Roblox games ----
    if a := _panel(t, raw):
        return a

    # ---- HUD ----
    if m := re.search(r"(?:change|set|switch|make|turn)\s+(?:the\s+|your\s+|my\s+)?(?:hud\s+|colou?r\s+|theme\s+)*(?:colou?r|theme|hud|it|yourself)?\s*(?:to|into)\s+(#?[\w ]+)$", t):
        return Action(f"Repainting. {m.group(1).strip().capitalize()} it is.", tool="set_hud_color", args={"color": m.group(1).strip()})
    if re.search(r"(check|test) (my |a )?password", t):
        return Action(f"Type it into the box, {YOU}. It never leaves this machine; only a five character fingerprint is checked against known breaches.",
                      tool="check_password")
    if re.search(r"\b(hack(ing)? mode|activate hack|engage hack|hacker mode)\b", t):
        off = re.search(r"\b(off|disengage|deactivate|exit|stop)\b", t)
        return Action("Hack mode disengaged." if off else f"Hack mode engaged. Your network, your rules, {YOU}.",
                      tool="hack_mode", args={"on": not off})

    # ---- vision ----
    if re.search(r"(what('?s| is) on (my|the) screen|look at (my|the) screen|what do you see on)", t):
        return Action(vision="screen", question=text)
    if re.search(r"(what am i (looking at|holding|wearing)|how do i look|"
                 r"look (at )?(this|me|here|around)|look at the (room|camera|door)|"
                 r"(take|have) a (photo|picture|selfie|look)|"
                 r"^what('?s| is) this\??$|(use|turn on|open|check|access) (the |my |your )?(web ?cam|camera)|"
                 r"who('?s| is) (in|at) (the |my )?(room|door|desk|office)|who('?s| is) (here|there|with me)|"
                 r"(can|do|could|will) you see (me|us|this|anything|something)|"
                 r"what do you see|what('?s| is) (in front of (you|the camera|me)|around me)|"
                 r"is (anyone|someone|anybody) (here|there|around|with me)|"
                 r"describe (me|what you see|this|the room|the scene|us|my (outfit|shirt|clothes|appearance|face|surroundings))|"
                 r"see (me|this|us)\b)", t):
        return Action(vision="camera", question=text)

    # ---- hacking suite ----
    if re.search(r"\bfix (the )?(wifi|wi-fi|wireless|wifi scan|location)\b|enable location|turn on location|wifi (isn'?t|not) work", t):
        return Action(tool="fix_wifi")
    if re.search(r"(scan|show|list) (the |nearby )?(wifi|wi-fi|wireless)( networks)?|wifi scan|nearby (wifi|networks)", t):
        return Action(tool="wifi_scan")
    if re.search(r"scan (my |the )?(network|home network|lan)|who('?s| is) on my (network|wifi)|network devices", t):
        return Action(tool="scan_network")
    if m := re.search(r"(?:port ?scan|scan (?:the )?ports(?: on| of)?|scan ports)\s*(.*)", t):
        return Action(tool="port_scan", args={"target": m.group(1).strip() or "this pc"})
    if re.search(r"(active |live |show (my )?)?connections|who('?s| is) connected to (me|my pc)|what('?s| is) connected", t):
        return Action(tool="connections")
    if re.search(r"security (audit|check|scan|sweep)|am i (secure|safe)|audit (my|this) (pc|computer)", t):
        return Action(tool="security_audit")
    if m := re.match(r"trace ?(?:route)? (?:to )?(.+)", t):
        return Action(tool="traceroute", args={"host": m.group(1).strip()})
    if m := re.match(r"(?:dns|look ?up|resolve|lookup) (?:the )?(?:domain )?([\w.-]+\.\w{2,})$", t):
        return Action(tool="dns_lookup", args={"host": m.group(1)})
    if re.search(r"(what('?s| is) )?my (public )?ip( address)?", t):
        return Action(tool="public_ip")
    if re.search(r"(virus|malware|defender) scan|scan (for|my pc for) (viruses|malware)", t):
        return Action("Starting a Defender quick scan. This takes a few minutes; I'll report back.", tool="virus_scan")
    # ---- intrusion defence: hunt attackers, and block (kick) a specific IP ----
    if re.search(r"(fight|catch|find|hunt|detect|stop|kick|boot|throw|get rid of).{0,20}(hacker|intruder|attacker)|"
                 r"intrusion|who('?s| is) (attacking|hacking)|am i (being )?hacked|"
                 r"(any|look for) (hackers?|intruders?)|is (someone|anyone) (on|in|attacking) (my|me|this)", t):
        return Action(tool="watch_intruders")
    if m := re.search(r"\b(block|ban|kick(?: out)?|cut off|firewall)\s+(?:the\s+)?(\d{1,3}(?:\.\d{1,3}){3})", t):
        return Action(tool="block_ip", args={"ip": m.group(2)})
    if m := re.search(r"\bunblock\s+(?:the\s+)?(\d{1,3}(?:\.\d{1,3}){3})", t):
        return Action(tool="unblock_ip", args={"ip": m.group(1)})
    if re.search(r"incident report|(make|create|write|generate|compile|give me|build) (me )?(an? )?(incident |security )?report|"
                 r"report (the|this|an?|that) (hacker|intruder|attack|incident)|(report|evidence) (for|to) (the )?(police|isp|authorities)", t):
        ip = re.search(r"(\d{1,3}(?:\.\d{1,3}){3})", t)
        return Action("Compiling the incident report now.", tool="incident_report", args={"ip": ip.group(1) if ip else ""})
    # In hack mode, "find/search the TV" means the actual TV *device* on the network, not a web lookup.
    if hack and (m := re.search(r"(?:find|search(?: for)?|locate|detect|scan for|where(?:'?s| is)) "
                                r"(?:the |a |my |any )?(.+)", t)):
        thing = m.group(1).strip()
        if re.search(r"\b(tvs?|televisions?|telly|chromecast|chrome ?cast|roku|fire ?tv|apple ?tv|android ?tv|"
                     r"printers?|cameras?|webcams?|speakers?|sonos|echo|alexa|routers?|nas|consoles?|xbox|"
                     r"playstation|ps[45]|nintendo|switch|devices?)\b", thing):
            return Action(f"Scanning your network for a {thing}.", tool="find_device", args={"kind": thing})

    # ---- recording / games ----
    if re.search(r"(start|begin) (screen )?recording|record (my |the )?screen", t):
        win = "Roblox" if "roblox" in t else ""
        return Action(f"Recording, {YOU}. Anything I say goes on the voice-over.", tool="start_recording", args={"window": win})
    if re.search(r"stop (the )?recording|end (the )?recording", t):
        return Action(tool="stop_recording")

    # ---- real-world info ----
    if m := re.search(r"\b(weather|forecast|temperature)\b(?:.*\b(?:in|at|for)\s+([a-z .'-]+))?", t):
        return Action(tool="weather", args={"city": (m.group(2) or "").strip()})

    # ---- time / status ----
    if re.search(r"\bwhat time\b|\bthe time\b", t):
        hour = int(time.strftime("%H"))
        tail = " Might I suggest some sleep?" if 1 <= hour < 5 else ""
        return Action(f"It's {time.strftime('%I:%M %p').lstrip('0')}, {YOU}.{tail}")
    if re.search(r"\b(what('?s| is) the date|what day)\b", t):
        return Action(f"Today is {time.strftime('%A, %B %d')}.")
    if re.search(r"system (stats|status)|status report|diagnostics|how('?s| is) (my|the) (pc|computer)", t):
        return Action(tool="system_status")
    if re.search(r"(what('?s| is) (open|running)|list (the )?windows|what tabs)", t):
        return Action(tool="list_windows")
    if re.search(r"(top|list|show) processes|what('?s| is) using (my )?(memory|ram)", t):
        return Action(tool="list_processes")

    # ---- media ----
    if re.search(r"\b(volume up|turn (it )?up|louder)\b", t):
        return Action(pick("Turning it up.", f"Volume up, {YOU}."), tool="media", args={"action": "volume_up"})
    if re.search(r"\b(volume down|turn (it )?down|quieter)\b", t):
        return Action("Bringing it down.", tool="media", args={"action": "volume_down"})
    if re.search(r"\b(mute|unmute)\b", t):
        return Action("Done.", tool="media", args={"action": "mute"})
    if re.search(r"\b(next (song|track)|skip( this)?( song)?)$", t):
        return Action("Skipping ahead.", tool="media", args={"action": "next"})
    if re.search(r"\b(previous (song|track)|go back a song)\b", t):
        return Action("Going back one.", tool="media", args={"action": "previous"})
    if re.fullmatch(r"(pause|resume|play|stop)( (the )?(music|song|video))?", t):
        return Action(f"Of course, {YOU}.", tool="media", args={"action": "play_pause"})
    if m := re.search(r"brightness (?:to )?(\d{1,3})", t):
        return Action(tool="set_brightness", args={"level": int(m.group(1))})

    # ---- browser ----
    browser_cmds = {r"(open )?(a )?new tab": "new_tab", r"close (this |the )?tab": "close_tab", r"reopen (the )?(last )?tab": "reopen_tab",
                    r"next tab": "next_tab", r"previous tab|last tab": "previous_tab", r"refresh|reload( the page)?": "refresh",
                    r"go back": "back", r"go forward": "forward", r"incognito": "incognito", r"bookmark (this|it)": "bookmark"}
    for pat, act in browser_cmds.items():
        if re.fullmatch(pat, t):
            return Action(tool="browser", args={"action": act})
    # sign in to a site in a REAL window (Elix normally browses inside the HUD), then come back inside
    if re.search(r"\b(sign|log)\s?in\b", t) and not re.search(r"\bpassword\b", t):
        site = ""
        if m := re.search(r"\b(?:in\s?to|into|to|on)\s+([\w.]+)", t):
            site = m.group(1)
        return Action(tool="browser_signin", args={"site": site})
    if re.search(r"\b(come back inside|back inside|back in the hud|you can come back|done signing in|"
                 r"finished signing in|resume(?: the)? browser|i'?m (?:signed|logged) in)\b", t):
        return Action(tool="browser_resume")
    # "search X and play the first video" / "play the first video for X" (deterministic, no brain needed)
    if ("first" in t and re.search(r"\b(video|result|one)\b", t)) or re.search(r"\bplay the first\b", t):
        q = ""
        if m := re.search(r"search (?:for |up )?(.+?)(?:\s+(?:and|then|,|&)|\s+(?:find|play|open|watch|get)\b|$)", t):
            q = m.group(1)
        elif m := re.search(r"first (?:youtube )?(?:video|result|one)(?: (?:for|of|about|on)\s+(.+))?", t):
            q = (m.group(1) or "").strip()
        q = re.sub(r"\b(on |in )?(you ?tube|chrome|the browser)\b", "", q).strip(" .,")
        if q:
            return Action(f"Searching YouTube for {q} and playing the first result.", tool="youtube_play", args={"query": q})
    if m := re.match(r"play (?:the )?(.*\bgame|roblox|minecraft)$", t):   # an installed game, not a song
        if find_app(m.group(1)):
            return Action(tool="open_app", args={"name": m.group(1)})
    if smart and re.match(r"play .*\broblox\b", t):
        return None   # "play a roblox game while recording": a job for the brain
    if m := re.match(r"play (.+?)( on youtube)?$", t):
        return Action(f"Pulling up {m.group(1)} on YouTube.", tool="play_youtube", args={"query": m.group(1)})
    # Only when he's told to: "google X", "search (for) X", "look up X". Ordinary questions go to the brain.
    if m := re.match(r"(?:please |can you |could you )*(?:google|search|look up)(?: up)?(?: (?:google|the web|the internet|online))?(?: for)? (.+)", t):
        q = m.group(1).strip()
        if not (smart and q in ("it", "that", "this", "them")):   # "google it": the brain knows what "it" is
            return Action(tool="web_search", args={"query": q})
    if re.search(r"(make|create) (me )?(a |my )?(own )?(youtube|yt) channel", t):
        return Action(tool="youtube_create_channel")

    # ---- windows / keyboard ----
    if re.search(r"(minimi[sz]e (everything|all)|show (the )?desktop)", t):
        return Action("Clearing the decks.", tool="window_action", args={"action": "minimize_all"})
    if re.fullmatch(r"switch (windows?|apps?)", t):
        return Action(tool="window_action", args={"action": "switch"})
    if m := re.match(r"type (.+)", raw, re.I):
        return Action(tool="type_text", args={"text": m.group(1)})
    if m := re.match(r"press ([\w+ ]+)", t):
        return Action(tool="press_keys", args={"keys": m.group(1).replace(" plus ", "+").replace(" ", "+")})
    if re.search(r"(read|what('?s| is) (in|on)) (my |the )?clipboard", t):
        return Action(tool="clipboard_read")

    # ---- files ----
    if m := re.match(rf"(?:open|show)(?: my| the)? {FOLDERS}(?: folder)?$", t):
        return Action(f"Opening your {m.group(1)}.", tool="open_path", args={"path": m.group(1)})
    # "find X" / "look for X": a FILE only when they say file/folder; a NETWORK DEVICE only when they say so;
    # otherwise it's a thing to look up on the web ("find a tv" = search the web for a tv).
    if m := re.match(r"(?:find|locate|look for|search for) (?:me )?(?:a |an |the |my )?(.+)", t):
        thing = m.group(1).strip()
        if re.search(r"\b(on (my|the) network|network device|device on|on wifi|on the lan)\b", thing):
            return Action(tool="scan_network")
        if re.search(r"\b(file|files|folder|document|photo|picture|pdf|download|\.\w{2,4})\b", thing):
            q = re.sub(r"\b(file|files|the|a|an|my|called|named)\b", "", thing).strip() or thing
            return Action(tool="find_files", args={"query": q})
        if not smart:
            return Action(f"Searching the web for {thing}.", tool="web_search", args={"query": thing})

    # ---- shell ----
    if m := re.match(r"run (the )?command (.+)", raw, re.I):
        return Action(tool="run_shell", args={"command": m.group(2)})

    # ---- apps ----
    if m := re.match(r"(?:open|launch|start|run) (?:up )?(.+)", t):
        name = m.group(1).strip()
        if re.fullmatch(r"(the |your |my )?(own )?(web )?browser", name):
            return Action(tool="open_url", args={"url": "https://www.google.com"})
        if name in SITES or re.search(r"\.\w{2,}$", name):
            return Action(tool="open_url", args={"url": name})
        if name in APPS or not smart or find_app(name):   # no line of its own: open_app reports what really happened
            return Action(tool="open_app", args={"name": name})
    if re.search(r"\b(close|kill|quit|exit|shut\s?down|shut|turn|hide|dismiss|minimi[sz]e|get rid of|dismiss)\b.*\b(yourself|urself|elix|you)\b", t) \
            or t in ("go away", "goodbye", "goodbye elix", "bye elix", "that's all", "thats all", "dismiss", "dismissed"):
        return Action(pick(f"Very good, {YOU}. Powering down the interface - say 'Elix' or press the Apps key to bring me back.",
                           f"Closing up, {YOU}. I'll be a word away."), tool="close_elix")
    if m := re.match(r"(?:close|kill|quit|exit|end) (?:the |my )?(?:process |app |application |program )?(.+?)(?: process| app)?$", t):
        name = m.group(1).strip()
        if name in ("yourself", "urself", "elix", "you", "the hud", "hud"):
            return Action(tool="close_elix")
        if name in ("this tab", "the tab", "tab"):
            return Action(tool="browser", args={"action": "close_tab"})
        if name in ("this window", "the window", "window"):
            return Action(tool="window_action", args={"action": "close_window"})
        return Action(tool="close_app", args={"name": name})

    # ---- power ----
    if re.search(r"\block (the )?(screen|computer|pc)\b|^lock$", t):
        return Action(f"Locking up, {YOU}.", tool="power", args={"action": "lock"})
    if re.search(r"\bscreenshot\b", t):
        return Action(tool="screenshot")
    if re.search(r"\b(cancel|abort) (the )?(shutdown|restart)\b", t):
        return Action(tool="power", args={"action": "cancel"})
    if re.search(r"\b(shut ?down|power off|turn off) (the |my |this )?(pc|computer|laptop|system)?\s*$", t) and "recording" not in t:
        return Action(tool="power", args={"action": "shutdown", "delay_seconds": 10})
    if re.search(r"\b(restart|reboot)( (the |my |this )?(pc|computer|laptop|system))?$", t):
        return Action(tool="power", args={"action": "restart", "delay_seconds": 10})
    if re.search(r"^(go to )?sleep$|put (the |my )?(pc|computer) to sleep", t):
        return Action(tool="power", args={"action": "sleep"})
    if re.search(r"\b(log ?off|sign out)\b", t):
        return Action(tool="power", args={"action": "logoff"})

    return None
