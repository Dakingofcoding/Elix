# ELIX: Enhanced Logical Intelligent Xystem

A Windows AI that runs your PC like the butler AI from the Iron Man films. It is polite,
unflappable and dry-witted, it speaks with a crisp British voice, and it sits behind a fire HUD
whose colors you can change.

## Start it

1. Install Python 3.10+ (Microsoft Edge is already on Windows).
2. Press **Win+R**, type **`elix`** and press Enter. (Or double-click **`START_ELIX.bat`**.)
   The first run installs anything missing (a few minutes).
3. Elix now lives in your system tray (the fire icon by the clock) and starts with Windows.

Three ways to call him:
- **Win+R → `elix` → Enter** starts Elix, or brings his window up if he's already running.
- **The Apps key** (the "menu" key next to right Ctrl) pops him up, greets you and listens.
  Press it again to hide him. Shift+Apps still opens the normal right-click menu.
- **Ctrl+Alt+Space** does the same as the Apps key, for keyboards without one
  (if another app already uses it, Elix takes **Ctrl+Alt+E** instead; `elix.log` says which).

The first time, his window asks for the microphone: click **Allow**.

`elix` works from Win+R because `bin\elix.exe` (built from `launcher\elix_launcher.cs`) is on your
user PATH. If you move the Elix folder, run `START_ELIX.bat` once to point it at the new place.
To remove it: `powershell -ExecutionPolicy Bypass -File launcher\build_launcher.ps1 -Remove`.

Right-click the tray icon for: Show Elix, Open in browser, Start with Windows (on/off), Restart, Quit.
Logs: `elix.log` (tray) and `elix_server.log` (server).

### The brain

Elix uses the first of these that works. Set it in `.env`:

| Brain | Key | What you get |
|---|---|---|
| Claude | `ANTHROPIC_API_KEY` | Full agent: uses every tool, vision, game playing |
| OpenAI | `OPENAI_API_KEY` (a `sk-proj-` key) | Full agent: uses every tool, vision, game playing |
| Ollama (free, local) | install [Ollama](https://ollama.com) | Chat plus core PC tools (apps, web, YouTube, files, media, power, network, flights, weather). Webcam/screen vision too if you install a vision model (`ollama pull moondream`, set by `OLLAMA_VISION`). |
| none | n/a | Built-in commands and cached answers |

Never put `sk-admin-` keys in `.env`. They manage your OpenAI organization and can't run models.

**The local brain runs itself.** When Elix starts, he starts Ollama if it isn't running, and downloads
`OLLAMA_MODEL` (default `llama3.2:3b`, 2 GB) the first time. The HUD shows the download progress, and
Elix answers built-in commands meanwhile. If a cloud key runs out of credits, Elix switches to the
local brain by himself and tries the cloud again after 30 minutes. Turn the auto-start off with
`ELIX_AUTO_OLLAMA=off`. Quitting Elix leaves Ollama running, since it's your app.

## What Elix can do

**Full PC control.** Open and close apps and sites, switch, snap and minimize windows,
type text, press shortcuts, read and write the clipboard, set brightness, control media and volume.
It can also list, find, open, read, write and delete files (deleted files go to the Recycle Bin),
empty the Recycle Bin, list and kill processes, take screenshots, check system status, run PowerShell,
and lock, sleep, sign out, restart or shut down the PC.

**Browser.** Elix drives its own Edge window: it opens pages, reads them, clicks, types, scrolls and
looks at screenshots. It can also control the tabs in your normal browser (new, close, next, back,
refresh and so on). It keeps its own profile in `browser_profile/`, so sign in to sites there once.

**YouTube.**
- "Make me a YouTube channel": opens YouTube's channel setup for you to finish. Google requires the account owner to do this.
- "Upload my last recording as unlisted": uploads through YouTube Studio.
- "Comment 'great video' on <link>": posts the comment from your account.

**Games and recording.**
- "Record my screen", then "stop recording": saves an MP4 to `Videos/Elix`. Everything Elix says is mixed in as voice-over.
- "Play Roblox for 3 minutes and try to win the obby, and record it": Elix looks at the game, presses keys, moves the camera, chats and commentates out loud.
- Press **F8** or say **"stop"** to take control back instantly. Needs Claude or OpenAI.
- Bots and macros may be against some games' rules, so check before using it on your main account.

**Hacking suite** (your own PC and network only):

| Say | Does |
|---|---|
| "scan my network" | Finds every device on your Wi-Fi/LAN with its MAC address and name |
| "port scan 192.168.1.1" / "scan ports" | Open ports on your devices, flagging risky ones. It refuses public addresses. |
| "show connections" | What on this PC is talking to the internet |
| "security audit" | Firewall, Defender, UAC, Remote Desktop, exposed ports, startup programs |
| "wifi scan" | Nearby networks, signal strength and security, flagging unsecured ones |
| "traceroute google.com", "dns lookup github.com", "what's my IP" | Network recon |
| "virus scan" | Microsoft Defender quick scan |
| "check my password" | Strength plus known-breach check. Only 5 characters of its hash ever leave the PC. |
| "hack mode" / **H** | Turns on the hacker visuals and terminal |

**HUD.** Fire-core orb, rising embers, live fire, code rain in hack mode, a terminal for tool output, and approval cards.

**Colors.** Click a swatch or the custom color picker, or say "change the color to purple".
Themes: fire, inferno, blood, gold, plasma, rose, arc, ice, toxic, matrix. Any color name or hex code also works.

## Approvals

With `ELIX_CONFIRM=on` (the default), these actions wait for you to click **AUTHORIZE**:
shutdown/restart/sleep/sign out, closing apps, killing processes, deleting or overwriting files,
emptying the Recycle Bin, PowerShell commands, YouTube uploads and comments.
Set `ELIX_CONFIRM=off` for full autonomy.

## Voice

Elix uses a free, crisp British neural voice (Ryan), in the style of a refined AI butler. The HUD
adds light clarity, a faint digital sheen and a small room, with no pitch change. It is not a copy
of any actor's voice. You can change it in `.env`:
- `ELIX_VOICE`: `en-GB-RyanNeural` (mature, default) or `en-GB-ThomasNeural` (younger British).
- `ELIX_PITCH` and `ELIX_RATE`: fine-tune the pitch and speed.
- Or use any voice from your ElevenLabs library with `ELEVENLABS_API_KEY` and `ELEVENLABS_VOICE_ID`.

Elix ignores his own voice if the mic picks it up, and stops listening whenever his window is hidden.

## Security

Elix's server listens only on 127.0.0.1, and only Elix's own page may connect to it. Other websites
you visit can't send him commands or approve actions.

## Files

```
elix_tray.pyw  tray app: keeps Elix running, Apps-key popup, start with Windows
bin/elix.exe   Win+R launcher (source and build script in launcher/)
server.py    core: WebSocket, tool runner, approvals, TTS endpoint
brain.py     persona + agent loop (Claude / OpenAI / Ollama / offline)
llm.py       OpenAI over plain HTTPS
commands.py  instant offline command router
pc.py        PC control tools          hacking.py  security suite
browser.py   browser agent + YouTube   game.py     recorder + game pilot
voice.py     TTS                       memory.py   SQLite memory
static/      HUD (index.html, style.css, app.js, orb.js)
```
