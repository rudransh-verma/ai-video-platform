"""Telegram bot: sends you each finished video with Approve / Reject / Redo buttons."""
import logging
from pathlib import Path

import requests
from django.conf import settings

log = logging.getLogger(__name__)


def _api(method: str, **kwargs):
    if not settings.TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")
    resp = requests.post(f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/{method}", timeout=120, **kwargs)
    data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
    if not data.get("ok"):
        raise RuntimeError(f"Telegram {method} failed: {resp.status_code} {resp.text[:300]}")
    return data["result"]


def enabled() -> bool:
    return bool(settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_CHAT_ID)


def call(method: str, payload: dict):
    return _api(method, json=payload)


def notify(text: str):
    """Best-effort message to the owner. Never raises."""
    try:
        if enabled():
            call("sendMessage", {"chat_id": settings.TELEGRAM_CHAT_ID, "text": text[:4000],
                                 "disable_web_page_preview": True})
    except Exception:  # noqa: BLE001
        log.exception("Telegram notify failed")


def approval_keyboard(video_id: int) -> dict:
    return {"inline_keyboard": [
        [{"text": "✅ Approve & post", "callback_data": f"approve:{video_id}"}],
        [{"text": "✏️ Reject with note", "callback_data": f"reject:{video_id}"},
         {"text": "🔁 Redo", "callback_data": f"redo:{video_id}"}],
    ]}


def preview_caption(video) -> str:
    lines = [
        f"🎬 #{video.pk} (version {video.revision}): {video.title}",
        f"⏱ {video.duration_seconds or 0:.0f}s · script score {video.script_score}/10 · cost ${video.spent_usd:.2f}",
        "",
        video.full_caption(),
    ]
    if settings.PUBLIC_BASE_URL:
        lines.insert(2, f"🔗 {settings.PUBLIC_BASE_URL}/review/{video.pk}/")
    text = "\n".join(lines)
    return text if len(text) <= 1000 else text[:997] + "..."


def send_preview(video, local_path: Path | None = None) -> int:
    payload = {"chat_id": settings.TELEGRAM_CHAT_ID, "caption": preview_caption(video),
               "reply_markup": approval_keyboard(video.pk), "supports_streaming": True}
    import json

    if local_path and Path(local_path).exists() and Path(local_path).stat().st_size < 49 * 1024 * 1024:
        with open(local_path, "rb") as f:
            data = {k: (json.dumps(v) if isinstance(v, dict) else v) for k, v in payload.items()}
            result = _api("sendVideo", data=data, files={"video": ("reel.mp4", f, "video/mp4")})
    else:
        result = call("sendVideo", {**payload, "video": video.final_url})
    return result["message_id"]


def clear_buttons(message_id: int, note: str = ""):
    try:
        call("editMessageReplyMarkup", {"chat_id": settings.TELEGRAM_CHAT_ID, "message_id": message_id,
                                        "reply_markup": {"inline_keyboard": []}})
    except Exception:  # noqa: BLE001
        log.info("Could not clear buttons on %s", message_id)
    if note:
        notify(note)


def answer_callback(callback_id: str, text: str = ""):
    try:
        call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:190]})
    except Exception:  # noqa: BLE001
        log.info("answerCallbackQuery failed")


def ask_for_note(video) -> int:
    result = call("sendMessage", {
        "chat_id": settings.TELEGRAM_CHAT_ID,
        "text": f"What should change in #{video.pk} \"{video.title}\"? Reply to this message. Send /skip to redo without a note.",
        "reply_markup": {"force_reply": True, "input_field_placeholder": "e.g. hook is weak, use darker visuals"},
    })
    return result["message_id"]


def set_webhook(url: str):
    return call("setWebhook", {"url": url, "secret_token": settings.TELEGRAM_WEBHOOK_SECRET,
                               "allowed_updates": ["message", "callback_query"]})


def get_updates(offset: int | None, timeout: int = 30):
    payload = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
    if offset is not None:
        payload["offset"] = offset
    return call("getUpdates", payload)
