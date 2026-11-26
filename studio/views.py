import hmac
import json
import logging
import mimetypes
import re
from pathlib import Path

from django.conf import settings

from studio.conf import cfg
from django.http import FileResponse, Http404, HttpResponse, HttpResponseForbidden, JsonResponse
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
    expected = cfg.TELEGRAM_WEBHOOK_SECRET
    if not (hmac.compare_digest(secret, expected) and hmac.compare_digest(header, expected)):
        return HttpResponseForbidden()
    try:
        handle_update(json.loads(request.body))
    except Exception:  # noqa: BLE001  (always 200, or Telegram retries the same update forever)
        log.exception("Telegram update failed")
    return HttpResponse("ok")


def media_file(request, path):
    """Serves files when STORAGE_BACKEND=local, with byte-range support so browsers can play and seek
    video. In production files come from S3/R2 instead and this returns 404."""
    if cfg.STORAGE_BACKEND != "local":
        raise Http404
    root = Path(settings.MEDIA_ROOT).resolve()
    full = (root / path).resolve()
    if root not in full.parents or not full.is_file():
        raise Http404
    size = full.stat().st_size
    content_type = mimetypes.guess_type(full.name)[0] or "application/octet-stream"
    match = re.match(r"bytes=(\d*)-(\d*)", request.headers.get("Range", ""))
    if match and (match.group(1) or match.group(2)):
        start_s, end_s = match.groups()
        if start_s:
            start, end = int(start_s), min(int(end_s) if end_s else size - 1, size - 1)
        else:  # suffix range: last N bytes
            start, end = max(0, size - int(end_s)), size - 1
        if start >= size or start > end:
            resp = HttpResponse(status=416)
            resp["Content-Range"] = f"bytes */{size}"
            return resp
        with open(full, "rb") as f:
            f.seek(start)
            data = f.read(end - start + 1)
        resp = HttpResponse(data, status=206, content_type=content_type)
        resp["Content-Range"] = f"bytes {start}-{end}/{size}"
    else:
        resp = FileResponse(open(full, "rb"), content_type=content_type)
        resp["Content-Length"] = str(size)
    resp["Accept-Ranges"] = "bytes"
    return resp
