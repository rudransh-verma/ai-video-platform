"""ElevenLabs voiceover with character-level timestamps (used for scene timing and captions)."""
import base64
import subprocess
from pathlib import Path

import requests
from django.conf import settings

from studio.conf import cfg

from studio.services import budget


class VoiceError(Exception):
    pass


def synthesize(text: str, config, dest: Path, video=None, voice_id: str = "") -> dict:
    """Write an mp3 to dest, return the alignment dict {characters, character_start_times_seconds, ...}."""
    if not cfg.ELEVENLABS_API_KEY:
        raise VoiceError("ELEVENLABS_API_KEY is not set")
    cost = len(text) / 1000 * cfg.COST_ELEVENLABS_PER_1K_CHARS
    budget.check(video, cost)
    resp = requests.post(
        f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id or config.elevenlabs_voice_id}/with-timestamps",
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



def _words(alignment: dict, offset: float) -> list:
    """[[start, end, word]] from a character alignment, shifted by offset seconds."""
    chars = alignment.get("characters") or []
    starts = alignment.get("character_start_times_seconds") or []
    ends = alignment.get("character_end_times_seconds") or []
    words, cur, w_start, w_end = [], "", None, None
    for ch, s, e in zip(chars, starts, ends):
        if ch.isspace():
            if cur:
                words.append([round(w_start + offset, 3), round(w_end + offset, 3), cur])
            cur, w_start = "", None
            continue
        if w_start is None:
            w_start = s
        cur += ch
        w_end = e
    if cur:
        words.append([round(w_start + offset, 3), round(w_end + offset, 3), cur])
    return words


def _duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True)
    try:
        return float(out.stdout.strip())
    except ValueError:
        raise VoiceError(f"could not read audio length of {path.name}") from None


def synthesize_dialogue(scenes, config, voices: dict, dest: Path, video=None, gap: float = 0.25,
                        lead: float = 0.3, tail: float = 0.5) -> dict:
    """Voice a skit line by line, each character with its own voice, and lay the lines out on one track.

    scenes: [(target_seconds, [{character, devanagari, roman, ...}])]. voices: name -> voice id.
    Returns {"scene_durations": [...], "lines": [{scene, character, start, end, roman, devanagari, words}]}.
    A scene lasts as long as its lines need (at least its target length), so clips are cut to match."""
    work = dest.parent / f"{dest.stem}_lines"
    work.mkdir(parents=True, exist_ok=True)
    placed, durations, t = [], [], 0.0
    for si, (target, lines) in enumerate(scenes):
        scene_start, cursor = t, t + lead
        for li, line in enumerate(lines):
            text = (line.get("devanagari") or line.get("roman") or "").strip()
            if not text:
                continue
            part = work / f"s{si:02d}_l{li:02d}.mp3"
            alignment = synthesize(text, config, part, video=video, voice_id=voices.get(line.get("character"), ""))
            length = _duration(part)
            placed.append((part, cursor, {
                "scene": si, "character": line.get("character", ""), "start": round(cursor, 3),
                "end": round(cursor + length, 3), "roman": line.get("roman", ""),
                "devanagari": line.get("devanagari", ""), "words": _words(alignment, cursor)}))
            cursor += length + gap
        spoken = cursor - gap + tail if lines else 0.0
        length = max(float(target or 0), spoken - scene_start, 2.0)
        durations.append(round(length, 3))
        t = scene_start + length
    if not placed:
        raise VoiceError("the skit has no dialogue to voice")
    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for part, _, _ in placed:
        cmd += ["-i", str(part)]
    chains = "".join(f"[{i}:a]adelay={int(start * 1000)}:all=1[a{i}];" for i, (_, start, _) in enumerate(placed))
    mix = "".join(f"[a{i}]" for i in range(len(placed)))
    cmd += ["-filter_complex", f"{chains}{mix}amix=inputs={len(placed)}:duration=longest:normalize=0,apad[out]",
            "-map", "[out]", "-t", f"{t:.3f}", "-c:a", "libmp3lame", "-b:a", "128k", "-ar", "44100", str(dest)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise VoiceError(f"could not join the dialogue: {proc.stderr[-800:]}")
    return {"scene_durations": durations, "lines": [meta for _, _, meta in placed]}
