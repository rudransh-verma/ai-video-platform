import hmac
import json
import logging

from django.conf import settings
from django.http import HttpResponse, HttpResponseForbidden, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from studio.telegram_bot import handle_update

log = logging.getLogger(__name__)


def health(request):
    return JsonResponse({"ok": True})


@csrf_exempt
@require_POST
def telegram_webhook(request, secret):
    header = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    expected = settings.TELEGRAM_WEBHOOK_SECRET
    if not (hmac.compare_digest(secret, expected) and hmac.compare_digest(header, expected)):
        return HttpResponseForbidden()
    try:
        handle_update(json.loads(request.body))
    except Exception:  # noqa: BLE001  (always 200, or Telegram retries the same update forever)
        log.exception("Telegram update failed")
    return HttpResponse("ok")
