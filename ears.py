"""ELIX ears - always-on wake word, so Elix answers even with no window open.

Runs headless inside the tray process. Pipeline, all on this PC:
    microphone -> Vosk (offline speech-to-text) -> hear "Elix ..." -> send the command to the
    already-running Elix server over its local WebSocket -> speak each streamed sentence in Elix's
    own voice (server /tts -> Windows MCI playback).

Nothing is sent to the cloud for listening: Vosk is fully local. The mic is only open while
"Always-on voice" is ON (tray menu, or ELIX_EARS=on). Needs: vosk, sounddevice, and the small
English model (auto-downloaded to %LOCALAPPDATA%\\Elix on first use, ~40 MB).
"""
from __future__ import annotations

import ctypes
import json
import os
import queue
import re
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

PORT = int(os.getenv("ELIX_PORT", "8777"))
BASE = f"http://127.0.0.1:{PORT}"
WS_URL = f"ws://127.0.0.1:{PORT}/ws"
DATA = Path(os.getenv("LOCALAPPDATA", str(Path.home()))) / "Elix"
MODEL_DIR = DATA / "vosk-model-small-en-us-0.15"
MODEL_URL = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
SAMPLE_RATE = 16000
# Wake word at the START of what was heard, with common mishears. The rest is the command.
WAKE = re.compile(r"^(?:hey |ok |okay )?(elix|alex|felix|helix|elex|ellix|alexa|elise|elvis)\b[\s,.:!-]*(.*)$", re.I)


def _mci(cmd: str) -> str:
    buf = ctypes.create_unicode_buffer(256)
    ctypes.windll.winmm.mciSendStringW(cmd, buf, 256, 0)
    return buf.value


class Ears:
    """Always-on voice. Call set_enabled(True/False); it owns a mic thread and a speech thread."""

    def __init__(self, log=print, show=None):
        self.log = log            # tray's log(msg)
        self.show = show          # tray's show() - used to pop the HUD when something needs authorization
        self.enabled = False
        self._stream = None
        self._rec = None
        self._model = None
        self._audio_q: "queue.Queue[bytes]" = queue.Queue()
        self._say_q: "queue.Queue[str]" = queue.Queue()
        self._speaking = False
        self._listen_thread = None
        self._say_thread = None
        self._stop = threading.Event()

    # ---------------------------------------------------------------- lifecycle
    def set_enabled(self, on: bool) -> bool:
        on = bool(on)
        if on == self.enabled:
            return self.enabled
        if on:
            try:
                self._start()
                self.enabled = True
                self.log("always-on voice: ON - say 'Elix ...'")
            except Exception as e:
                self.log(f"always-on voice failed to start: {e}")
                self._teardown()
                self.enabled = False
        else:
            self._stop_all()
            self.enabled = False
            self.log("always-on voice: OFF")
        return self.enabled

    def toggle(self) -> bool:
        return self.set_enabled(not self.enabled)

    # ---------------------------------------------------------------- setup
    def _ensure_model(self) -> None:
        if MODEL_DIR.exists():
            return
        self.log("always-on voice: downloading the offline speech model (~40 MB, one time)...")
        DATA.mkdir(parents=True, exist_ok=True)
        zip_path = DATA / "vosk-model.zip"
        urllib.request.urlretrieve(MODEL_URL, zip_path)
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(DATA)                       # extracts a vosk-model-small-en-us-0.15/ folder
        zip_path.unlink(missing_ok=True)
        if not MODEL_DIR.exists():                   # tolerate a differently-named top folder
            for p in DATA.glob("vosk-model-small-en-us*"):
                if p.is_dir():
                    p.rename(MODEL_DIR)
                    break
        self.log("always-on voice: speech model ready")

    def _start(self) -> None:
        import sounddevice as sd
        from vosk import KaldiRecognizer, Model, SetLogLevel

        SetLogLevel(-1)
        self._ensure_model()
        self._model = Model(str(MODEL_DIR))
        self._rec = KaldiRecognizer(self._model, SAMPLE_RATE)
        self._stop.clear()

        def cb(indata, frames, t, status):           # mic -> queue (dropped while Elix is speaking)
            if not self._speaking:
                self._audio_q.put(bytes(indata))

        self._stream = sd.RawInputStream(samplerate=SAMPLE_RATE, blocksize=8000, dtype="int16",
                                         channels=1, callback=cb)
        self._stream.start()
        self._say_thread = threading.Thread(target=self._say_worker, daemon=True)
        self._say_thread.start()
        self._listen_thread = threading.Thread(target=self._listen_worker, daemon=True)
        self._listen_thread.start()

    def _stop_all(self) -> None:
        self._stop.set()
        self._teardown()

    def _teardown(self) -> None:
        try:
            if self._stream:
                self._stream.stop(); self._stream.close()
        except Exception:
            pass
        self._stream = self._rec = self._model = None
        with self._audio_q.mutex:
            self._audio_q.queue.clear()

    # ---------------------------------------------------------------- listen
    def _listen_worker(self) -> None:
        while not self._stop.is_set():
            try:
                chunk = self._audio_q.get(timeout=0.3)
            except queue.Empty:
                continue
            if self._speaking or not self._rec:
                continue
            if self._rec.AcceptWaveform(chunk):
                text = json.loads(self._rec.Result()).get("text", "").strip()
                if text:
                    self._on_utterance(text)

    def _on_utterance(self, text: str) -> None:
        m = WAKE.match(text)
        if not m:
            return                                   # not addressed to Elix - ignore
        command = (m.group(2) or "").strip()
        if not command:
            self._enqueue_say("Yes, sir?")
            return
        self.log(f"heard: {command}")
        threading.Thread(target=self._run_command, args=(command,), daemon=True).start()

    # ---------------------------------------------------------------- talk to the brain
    def _run_command(self, command: str) -> None:
        try:
            from websockets.sync.client import connect
        except Exception as e:
            self._enqueue_say("My voice link is unavailable, sir.")
            self.log(f"ears: websockets missing: {e}")
            return
        try:
            with connect(WS_URL, open_timeout=6, max_size=None) as ws:
                ws.recv(timeout=6)                   # hello
                ws.send(json.dumps({"type": "user", "text": command}))
                while not self._stop.is_set():
                    raw = ws.recv(timeout=120)
                    msg = json.loads(raw)
                    kind = msg.get("type")
                    if kind == "sentence":
                        self._enqueue_say(msg.get("text", ""))
                    elif kind == "done":
                        break
                    elif kind == "confirm":          # dangerous action - voice can't authorize; deny safely
                        ws.send(json.dumps({"type": "confirm", "id": msg.get("id"), "ok": False}))
                        self._enqueue_say("That one needs your authorization in the window, sir.")
                        if self.show:
                            try:
                                self.show()
                            except Exception:
                                pass
                        break
                    elif kind == "error":
                        self._enqueue_say("I hit a snag with that, sir.")
                        break
        except TimeoutError:
            self._enqueue_say("That took too long, sir.")
        except Exception as e:
            self.log(f"ears command failed: {e}")
            self._enqueue_say("I couldn't reach my brain just now, sir.")

    # ---------------------------------------------------------------- speak
    def _enqueue_say(self, text: str) -> None:
        text = (text or "").strip()
        if text:
            self._say_q.put(text)

    def _say_worker(self) -> None:
        import httpx

        while not self._stop.is_set():
            try:
                text = self._say_q.get(timeout=0.3)
            except queue.Empty:
                continue
            self._speaking = True
            try:
                r = httpx.post(f"{BASE}/tts", json={"text": text}, timeout=30)
                if r.status_code == 200 and r.content:
                    f = Path(tempfile.gettempdir()) / f"elix_say_{os.getpid()}.mp3"
                    f.write_bytes(r.content)
                    _mci(f'close elixsay')
                    _mci(f'open "{f}" alias elixsay')
                    _mci(f'play elixsay wait')
                    _mci(f'close elixsay')
            except Exception as e:
                self.log(f"ears speak failed: {e}")
            finally:
                time.sleep(0.35)                     # let the tail fade before the mic listens again
                if self._say_q.empty():
                    self._speaking = False


if __name__ == "__main__":   # standalone test: python ears.py  (Ctrl+C to stop)
    e = Ears()
    e.set_enabled(True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        e.set_enabled(False)
