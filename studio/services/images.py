"""Gemini image generation: character reference pictures, and per-scene keyframes that put your
character into each scene so every clip shows the same character."""
import base64

import requests

from studio.conf import cfg
from studio.services import budget

BASE = "https://generativelanguage.googleapis.com/v1beta"


class ImageError(Exception):
    pass


def _generate(parts: list, video=None) -> bytes:
    if not cfg.GEMINI_API_KEY:
        raise ImageError("Add a Gemini API key on the Settings page to generate images.")
    budget.check(video, cfg.COST_IMAGE)
    body = {"contents": [{"parts": parts}],
            "generationConfig": {"responseModalities": ["IMAGE"], "imageConfig": {"aspectRatio": "9:16"}}}
    resp = requests.post(f"{BASE}/models/{cfg.IMAGE_MODEL}:generateContent", json=body,
                         headers={"x-goog-api-key": cfg.GEMINI_API_KEY}, timeout=120)
    if resp.status_code >= 400:
        raise ImageError(f"Image model HTTP {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    for cand in data.get("candidates", []):
        for part in (cand.get("content") or {}).get("parts", []):
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                budget.record(video, "image", cfg.COST_IMAGE, cfg.IMAGE_MODEL)
                return base64.b64decode(inline["data"])
    raise ImageError(f"No image returned (maybe blocked): {str(data)[:300]}")


def _inline(png: bytes) -> dict:
    return {"inline_data": {"mime_type": "image/png", "data": base64.b64encode(png).decode()}}


def character_portrait(character) -> bytes:
    prompt = (
        f"Character design reference for a recurring comedy Reels character named {character.name}, "
        f"a {character.kind or 'character'}. {character.look} Personality shows in the pose and expression: "
        f"{character.personality} Full body, centred, vertical 9:16, plain softly lit background, cinematic "
        "photoreal 3D style, highly detailed, no text, no watermark. An original character, not resembling "
        "any real person or existing franchise character."
    )
    return _generate([{"text": prompt}])


def scene_keyframe(scene_prompt: str, references: list[tuple[str, bytes]], visual_style: str, video=None) -> bytes:
    """First frame of a scene, keeping each referenced character exactly as in its picture."""
    parts = []
    for name, png in references:
        parts.append({"text": f"Reference picture of {name}:"})
        parts.append(_inline(png))
    names = ", ".join(n for n, _ in references)
    parts.append({"text": (
        f"Create the opening frame of this scene, vertical 9:16: {scene_prompt}\n"
        f"Keep {names} looking exactly like the reference picture(s): same face, body, colours and outfit. "
        f"Style: {visual_style}. No text, captions or watermarks."
    )})
    return _generate(parts, video=video)
