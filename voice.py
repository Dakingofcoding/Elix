"""ELIX voice settings + synthesis (shared by the HUD /tts endpoint and the video voice-over)."""
from __future__ import annotations

import os

# Crisp, refined British male voice in the style of an AI butler.
# en-GB-RyanNeural = mature and composed (default); en-GB-ThomasNeural = younger British voice.
VOICE = os.getenv("ELIX_VOICE", "en-GB-RyanNeural")
VOICE_PITCH = os.getenv("ELIX_PITCH", "-4Hz")   # a touch deeper - more JARVIS gravitas
VOICE_RATE = os.getenv("ELIX_RATE", "+0%")       # measured and composed, never rushed
VOICE_VOLUME = os.getenv("ELIX_VOLUME", "+30%")  # louder at the source so he carries across the room


async def synth(text: str) -> bytes:
    """Return MP3 bytes: ElevenLabs if configured, else free edge-tts."""
    el_key, el_voice = os.getenv("ELEVENLABS_API_KEY"), os.getenv("ELEVENLABS_VOICE_ID")
    if el_key and el_voice:
        import httpx

        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(f"https://api.elevenlabs.io/v1/text-to-speech/{el_voice}", headers={"xi-api-key": el_key},
                             json={"text": text, "model_id": "eleven_flash_v2_5"})
            if r.status_code == 200:
                return r.content
    import edge_tts

    audio = bytearray()
    async for chunk in edge_tts.Communicate(text, VOICE, rate=VOICE_RATE, pitch=VOICE_PITCH, volume=VOICE_VOLUME).stream():
        if chunk["type"] == "audio":
            audio += chunk["data"]
    return bytes(audio)
