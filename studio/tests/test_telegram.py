import json

import pytest
from django.test import Client

from studio.models import Video

pytestmark = pytest.mark.django_db


def post(update, secret="s3cret", header="s3cret"):
    return Client().post(f"/telegram/webhook/{secret}/", data=json.dumps(update), content_type="application/json",
                         HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN=header)


def test_webhook_rejects_wrong_secret(config):
    assert post({}, secret="nope").status_code == 403
    assert post({}, header="nope").status_code == 403


def test_strangers_cannot_approve(config, http):
    video = Video.objects.create(status=Video.Status.AWAITING_APPROVAL, title="x")
    update = {"update_id": 1, "callback_query": {"id": "c", "data": f"approve:{video.pk}",
              "message": {"message_id": 1, "chat": {"id": 999}}}}
    assert post(update).status_code == 200
    video.refresh_from_db()
    assert video.status == Video.Status.AWAITING_APPROVAL


def test_double_approve_is_harmless(config, http, monkeypatch):
    from studio import tasks

    calls = []
    monkeypatch.setattr(tasks.publish_video, "delay", lambda pk: calls.append(pk))
    video = Video.objects.create(status=Video.Status.AWAITING_APPROVAL, title="x")
    assert tasks.approve(video) is True
    assert tasks.approve(video) is False
    assert calls == [video.pk]


def test_caption_has_hashtags_once_and_footer(config):
    config.caption_footer = "Follow for more"
    config.base_hashtags = "#facts #space"
    config.save()
    video = Video(caption="Hello", hashtags=["#space", "venus"])
    text = video.full_caption()
    assert text.count("#space") == 1 and "#venus" in text and "Follow for more" in text
