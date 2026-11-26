import json

import pytest
from django.test import Client

from studio import tasks
from studio.models import CostEntry, Scene, Video
from studio.services import media, storage
from studio.services.providers import registry
from studio.services.providers.base import ProviderError
from studio.services.providers.fake import FakeProvider

from .conftest import make_plan

pytestmark = pytest.mark.django_db(transaction=True)


def tap(client, action, video_id, chat=42):
    update = {"update_id": 1, "callback_query": {"id": "cb1", "data": f"{action}:{video_id}",
              "message": {"message_id": 555, "chat": {"id": chat}}}}
    return client.post("/telegram/webhook/s3cret/", data=json.dumps(update), content_type="application/json",
                       HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="s3cret")


def say(client, text, chat=42):
    update = {"update_id": 2, "message": {"message_id": 9, "chat": {"id": chat}, "text": text}}
    return client.post("/telegram/webhook/s3cret/", data=json.dumps(update), content_type="application/json",
                       HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="s3cret")


def test_full_run_from_schedule_to_instagram(config, claude, http, tmp_path):
    video_id = tasks.scheduled_create_video()
    video = Video.objects.get(pk=video_id)

    assert video.status == Video.Status.AWAITING_APPROVAL, video.error
    assert video.scenes.count() == 3 and all(s.status == Scene.Status.READY for s in video.scenes.all())
    assert claude.count("ScriptPlan") == 1 and claude.count("ScriptReview") == 1 and claude.count("FrameQA") == 3

    # The final file meets Instagram Reels specs.
    final = storage.download(video.final_key, tmp_path / "check.mp4")
    info = media.probe(final)
    assert (info["width"], info["height"]) == (1080, 1920) and info["has_audio"] and info["video_codec"] == "h264"
    assert media.validate_final(final, info["duration"]).ok

    assert "sendVideo" in http.telegram.methods()
    assert video.telegram_message_id

    resp = tap(Client(), "approve", video.pk)
    assert resp.status_code == 200
    video.refresh_from_db()
    assert video.status == Video.Status.PUBLISHED
    assert video.instagram_media_id == "M1"
    assert video.instagram_permalink.endswith("/reel/abc/")
    assert any("Posted" in t for t in http.telegram.texts())
    assert CostEntry.objects.filter(video=video, service="elevenlabs").exists()


def test_reject_with_note_reuses_unchanged_scenes(config, claude, http):
    video = Video.objects.get(pk=tasks.scheduled_create_video())
    old_clips = {s.index: s.clip_key for s in video.scenes.all()}

    revised = make_plan()
    revised.scenes[1].visual_prompt = "A darker, moodier shot of Venus"
    claude.revised = revised
    client = Client()
    tap(client, "reject", video.pk)
    assert "What should change" in http.telegram.texts()[-1]
    say(client, "Scene 2 should be darker")

    video.refresh_from_db()
    assert video.status == Video.Status.AWAITING_APPROVAL, video.error
    assert video.revision == 2
    assert "Scene 2 should be darker" in video.feedback
    clips = {s.index: s.clip_key for s in video.scenes.all()}
    assert clips[0] == old_clips[0] and clips[2] == old_clips[2]  # reused
    assert clips[1] != old_clips[1]  # regenerated
    assert video.final_key.endswith("-r2.mp4")


def test_bad_frames_trigger_regeneration_with_better_prompt(config, claude, http):
    claude.frame_scores = [3]  # first clip judged bad
    video = Video.objects.get(pk=tasks.scheduled_create_video())
    assert video.status == Video.Status.AWAITING_APPROVAL
    first = video.scenes.get(index=0)
    assert first.attempts == 2 and first.visual_prompt == "Better shot of Venus"


class BrokenProvider(FakeProvider):
    name = "broken"

    def submit(self, prompt, seconds, query=""):
        raise ProviderError("service down")


def test_falls_back_to_next_provider(config, claude, http, monkeypatch):
    monkeypatch.setitem(registry.PROVIDERS, "broken", BrokenProvider)
    config.provider_order = "broken,fake"
    config.save()
    video = Video.objects.get(pk=tasks.scheduled_create_video())
    assert video.status == Video.Status.AWAITING_APPROVAL
    for scene in video.scenes.all():
        assert scene.provider == "fake"
        assert scene.provider_failures == {"broken": 2}


def test_all_providers_failing_fails_video_and_alerts(config, claude, http, monkeypatch):
    monkeypatch.setitem(registry.PROVIDERS, "broken", BrokenProvider)
    config.provider_order = "broken"
    config.save()
    video = Video.objects.get(pk=tasks.scheduled_create_video())
    assert video.status == Video.Status.FAILED
    assert "no video provider left" in video.error
    assert any("failed" in t for t in http.telegram.texts())


def test_weekly_cap_pauses_pipeline(config, claude, http):
    config.weekly_cap_usd = 1
    config.save()
    CostEntry.objects.create(service="veo", amount_usd=5)
    video = Video.objects.get(pk=tasks.scheduled_create_video())
    assert video.status == Video.Status.PAUSED_BUDGET
    assert claude.count("ScriptPlan") == 0
    assert any("Paused" in t for t in http.telegram.texts())

    config.weekly_cap_usd = 100
    config.save()
    tasks.resume(video)
    video.refresh_from_db()
    assert video.status == Video.Status.AWAITING_APPROVAL


def test_auto_approve_after_timeout(config, claude, http):
    from datetime import timedelta

    from django.utils import timezone

    config.auto_approve_hours = 24
    config.save()
    video = Video.objects.get(pk=tasks.scheduled_create_video())
    Video.objects.filter(pk=video.pk).update(approval_requested_at=timezone.now() - timedelta(hours=25))
    assert tasks.auto_approve_stale() == 1
    video.refresh_from_db()
    assert video.status == Video.Status.PUBLISHED


def test_disabled_channel_makes_nothing(config, claude, http):
    config.enabled = False
    config.save()
    assert tasks.scheduled_create_video() is None
    assert Video.objects.count() == 0
