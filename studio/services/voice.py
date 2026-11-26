"""ElevenLabs voiceover with character-level timestamps (used for scene timing and captions)."""
import base64
from pathlib import Path

import requests
from django.conf import settings

from studio.services import budget


class VoiceError(Exception):
    pass


def synthesize(text: str, voice_id: str, dest: Path, video=None) -> dict:
    """Write an mp3 to dest, return the alignment dict {characters, character_start_times_seconds, ...}."""
    if not settings.ELEVENLABS_API_KEY:
        raise VoiceError("ELEVENLABS_API_KEY is not set")
    cost = len(text) / 1000 * settings.COST_ELEVENLABS_PER_1K_CHARS
    budget.check(video, cost)
    resp = requests.post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}/with-timestamps",
        params={"output_format": "mp3_44100_128"},
        headers={"xi-api-key": settings.ELEVENLABS_API_KEY, "Content-Type": "application/json"},
        json={"text": text, "model_id": settings.ELEVENLABS_MODEL,
              "voice_settings": {"stability": 0.45, "similarity_boost": 0.8, "style": 0.3}},
        timeout=180,
    )
    if resp.status_code >= 400:
        raise VoiceError(f"ElevenLabs HTTP {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(base64.b64decode(data["audio_base64"]))
    budget.record(video, "elevenlabs", cost, f"{len(text)} chars")
    return data.get("normalized_alignment") or data["alignment"]
