"""ElevenLabs voiceover with character-level timestamps (used for scene timing and captions)."""
import base64
from pathlib import Path

import requests
from django.conf import settings

from studio.conf import cfg

from studio.services import budget


class VoiceError(Exception):
    pass


def synthesize(text: str, config, dest: Path, video=None) -> dict:
    """Write an mp3 to dest, return the alignment dict {characters, character_start_times_seconds, ...}."""
    if not cfg.ELEVENLABS_API_KEY:
        raise VoiceError("ELEVENLABS_API_KEY is not set")
    cost = len(text) / 1000 * cfg.COST_ELEVENLABS_PER_1K_CHARS
    budget.check(video, cost)
    resp = requests.post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{config.elevenlabs_voice_id}/with-timestamps",
        params={"output_format": "mp3_44100_128"},
        headers={"xi-api-key": cfg.ELEVENLABS_API_KEY, "Content-Type": "application/json"},
        json={"text": text, "model_id": cfg.ELEVENLABS_MODEL,
              "voice_settings": {"stability": config.voice_stability, "similarity_boost": config.voice_similarity,
                                 "style": config.voice_style, "use_speaker_boost": config.voice_speaker_boost,
                                 "speed": max(0.7, min(1.2, config.voice_speed))}},
        timeout=180,
    )
    if resp.status_code >= 400:
        raise VoiceError(f"ElevenLabs HTTP {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(base64.b64decode(data["audio_base64"]))
    budget.record(video, "elevenlabs", cost, f"{len(text)} chars")
    return data.get("normalized_alignment") or data["alignment"]
