"""Handles updates from Telegram (webhook or polling)."""
import logging

from django.conf import settings

from studio.conf import cfg

from studio import tasks
from studio.models import TelegramState, Video
from studio.services import telegram

log = logging.getLogger(__name__)

HELP = (
    "I send each new Reel here for approval.\n"
    "Buttons: ✅ approve & post, ✏️ reject with a note (I'll fix it), 🔁 redo.\n"
    "Commands: /new make a video now · /status recent videos · /help"
)


def _authorized(chat_id) -> bool:
    return str(chat_id) == str(cfg.TELEGRAM_CHAT_ID)


def handle_update(update: dict):
    if "callback_query" in update:
        return _handle_callback(update["callback_query"])
    if "message" in update:
        return _handle_message(update["message"])


def _handle_callback(cq: dict):
    chat_id = cq.get("message", {}).get("chat", {}).get("id")
    if not _authorized(chat_id):
        telegram.answer_callback(cq["id"], "Not allowed.")
        return
    action, _, raw_id = (cq.get("data") or "").partition(":")
    video = Video.objects.filter(pk=raw_id).first() if raw_id.isdigit() else None
    if video is None:
        telegram.answer_callback(cq["id"], "That video no longer exists.")
        return
    message_id = cq["message"]["message_id"]
    if action == "approve":
        ok = tasks.approve(video)
        telegram.answer_callback(cq["id"], "Approved, posting now." if ok else f"Already {video.get_status_display()}.")
        if ok:
            telegram.clear_buttons(message_id, f"✅ #{video.pk} approved. Posting to Instagram…")
    elif action == "redo":
        ok = tasks.reject(video, "")
        telegram.answer_callback(cq["id"], "Making a new version." if ok else "Can't redo right now.")
        if ok:
            telegram.clear_buttons(message_id, f"🔁 Making a new version of #{video.pk}.")
    elif action == "reject":
        if video.status != Video.Status.AWAITING_APPROVAL:
            telegram.answer_callback(cq["id"], f"Already {video.get_status_display()}.")
            return
        prompt_id = telegram.ask_for_note(video)
        TelegramState.objects.update_or_create(
            chat_id=str(chat_id), defaults={"awaiting_note_for": video, "prompt_message_id": prompt_id})
        telegram.answer_callback(cq["id"], "Tell me what to change.")
        telegram.clear_buttons(message_id)
    else:
        telegram.answer_callback(cq["id"])


def _handle_message(msg: dict):
    chat_id = msg.get("chat", {}).get("id")
    if not _authorized(chat_id):
        log.warning("Ignoring message from chat %s", chat_id)
        return
    text = (msg.get("text") or "").strip()
    state = TelegramState.objects.filter(chat_id=str(chat_id)).select_related("awaiting_note_for").first()
    if state and state.awaiting_note_for and not text.startswith(("/new", "/status", "/help", "/start")):
        video = state.awaiting_note_for
        note = "" if text.lower() == "/skip" else text
        state.awaiting_note_for = None
        state.save()
        if tasks.reject(video, note):
            telegram.notify(f"✏️ Got it. Reworking #{video.pk}" + (f": \"{note}\"" if note else "") + ".")
        else:
            telegram.notify(f"#{video.pk} is {video.get_status_display()} now, so I can't redo it.")
        return
    if text.startswith("/new"):
        video = tasks.start_video()
        telegram.notify(f"🛠 Started video #{video.pk}. I'll send it here when it's ready.")
    elif text.startswith("/status"):
        lines = [f"#{v.pk} {v.get_status_display()}: {v.title or '(writing script)'} (${v.spent_usd:.2f})"
                 for v in Video.objects.all()[:8]]
        telegram.notify("\n".join(lines) or "No videos yet.")
    else:
        telegram.notify(HELP)
