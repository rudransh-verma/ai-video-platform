"""Character skit mode: characters, keyframes, image-to-video, per-character Hindi voices, captions."""
import base64
import json
import re
import subprocess

import pytest
import responses as responses_lib
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from studio import conf, tasks
from studio.models import Character, ChannelConfig, Scene, Video
from studio.services import media, storage
from studio.services.providers import registry
from studio.services.providers.fake import FakeProvider

from .conftest import make_skit

pytestmark = pytest.mark.django_db(transaction=True)
GEMINI_IMAGE = re.compile(r"https://generativelanguage\.googleapis\.com/v1beta/models/.*:generateContent")


def png_bytes(color="orange") -> bytes:
    return subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c={color}:s=288x512", "-frames:v", "1",
         "-f", "image2", "-c:v", "png", "pipe:1"], capture_output=True, check=True).stdout


@pytest.fixture
def skit(config, http, settings):
    settings.VEO_API_KEY = "gemini-key"
    conf.invalidate()
    config.content_format = "skit"
    config.caption_script = "devanagari"
    config.save()
    bholu = Character.objects.create(name="Bholu", kind="tiger", look="Big orange tiger in a kurta",
                                     personality="Dramatic, lazy", voice_id="voice-bholu")
    dadi = Character.objects.create(name="Dadi", kind="grandmother", look="Small, round glasses, green saree",
                                    personality="Deadpan, always right", voice_id="voice-dadi")
    image_calls = []

    def image_callback(request):
        image_calls.append(json.loads(request.body))
        body = {"candidates": [{"content": {"parts": [
            {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(png_bytes()).decode()}}]}}]}
        return 200, {"Content-Type": "application/json"}, json.dumps(body)

    http.add_callback(responses_lib.POST, GEMINI_IMAGE, callback=image_callback)
    http.image_calls = image_calls
    return {"config": config, "bholu": bholu, "dadi": dadi, "http": http}


def elevenlabs_voices(http):
    return [c.request.url.split("/text-to-speech/")[1].split("/")[0] for c in http.calls
            if "elevenlabs" in c.request.url]


def test_skit_with_character_voices_and_devanagari_captions(skit, claude, tmp_path, monkeypatch):
    submitted = []
    real_submit = FakeProvider.submit
    monkeypatch.setattr(FakeProvider, "submit",
                        lambda self, prompt, seconds, query="", image=None:
                        submitted.append((prompt, seconds, image)) or real_submit(self, prompt, seconds))

    video = tasks.start_video()
    video.refresh_from_db()

    assert video.status == Video.Status.AWAITING_APPROVAL, video.error
    assert video.content_format == "skit" and claude.count("SkitPlan") == 1 and claude.count("ScriptPlan") == 0
    assert set(video.characters.values_list("name", flat=True)) == {"Bholu", "Dadi"}
    # Each line is voiced by its own character.
    assert elevenlabs_voices(skit["http"]) == ["voice-bholu", "voice-dadi", "voice-bholu"]
    timing = video.voiceover_alignment
    assert len(timing["scene_durations"]) == 2 and [l["character"] for l in timing["lines"]] == ["Bholu", "Dadi", "Bholu"]
    assert timing["lines"][1]["start"] > timing["lines"][0]["end"]
    # Both characters got a reference picture drawn once, and each scene a keyframe built from them.
    for c in Character.objects.all():
        assert c.image_key == f"characters/{c.pk}.png"
    calls = skit["http"].image_calls
    assert len(calls) == 4  # 2 portraits + 2 keyframes
    keyframe_scene2 = calls[-1]["contents"][0]["parts"]
    assert sum(1 for p in keyframe_scene2 if "inline_data" in p) == 2  # Bholu and Dadi both referenced
    assert all(s.keyframe_key for s in video.scenes.all())
    # The video model animates the keyframe, and each clip is as long as its dialogue.
    assert len(submitted) == 2 and all(img and img.startswith(b"\x89PNG") for _, _, img in submitted)
    assert "talk expressively" in submitted[0][0]
    for (_, seconds, _), dur in zip(submitted, timing["scene_durations"]):
        assert seconds == pytest.approx(dur)
    # QA was told what the characters must look like.
    qa = [kw for name, kw in claude.calls if name == "FrameQA"]
    assert "Big orange tiger" in json.dumps(qa[0]["messages"])

    final = storage.download(video.final_key, tmp_path / "f.mp4")
    info = media.probe(final)
    assert (info["width"], info["height"]) == (1080, 1920) and info["has_audio"]
    assert abs(info["duration"] - sum(timing["scene_durations"])) < 1.0
    # Captions are in Devanagari, with the Devanagari font, not upper-cased.
    work_ass = media.line_caption_events(timing["lines"], "devanagari")
    assert any("फ्रिज" in text for _, _, text in work_ass)


def test_skit_with_veo_native_audio_and_hinglish(skit, claude, tmp_path, monkeypatch):
    config = skit["config"]
    config.skit_audio, config.caption_script, config.skit_keyframes = "veo_native", "hinglish", False
    config.save()
    prompts = []
    real_submit = FakeProvider.submit
    monkeypatch.setattr(FakeProvider, "submit", lambda self, prompt, seconds, query="", image=None:
                        prompts.append(prompt) or real_submit(self, prompt, seconds))

    video = tasks.start_video()
    video.refresh_from_db()

    assert video.status == Video.Status.AWAITING_APPROVAL, video.error
    assert elevenlabs_voices(skit["http"]) == []  # no TTS: Veo speaks the lines
    assert 'Dadi says (deadpan): "बेटा, पहले प्लग तो लगा"' in prompts[1]
    assert len(skit["http"].image_calls) == 2  # portraits only, no keyframes
    assert not any(s.keyframe_key for s in video.scenes.all())
    info = media.probe(storage.download(video.final_key, tmp_path / "f.mp4"))
    assert info["has_audio"] and (info["width"], info["height"]) == (1080, 1920)


def test_skit_redo_keeps_unchanged_scene(skit, claude):
    video = tasks.start_video()
    video.refresh_from_db()
    first_clip = video.scenes.get(index=0).clip_key
    revised = make_skit()
    revised.scenes[1].visual_prompt = "Dadi bursts in laughing"
    revised.scenes[1].lines[0].roman = "Arre beta, plug!"
    claude.revised_skit = revised

    tasks.reject(video, "make Dadi funnier")
    video.refresh_from_db()

    assert video.status == Video.Status.AWAITING_APPROVAL, video.error
    assert video.revision == 2 and claude.count("SkitPlan") == 2
    assert video.scenes.get(index=0).clip_key == first_clip  # reused
    assert video.scenes.get(index=1).visual_prompt == "Dadi bursts in laughing"
    assert "Arre beta, plug!" in video.scenes.get(index=1).narration


def test_skit_needs_a_character(config, claude, http):
    config.content_format = "skit"
    config.save()
    video = tasks.start_video()
    video.refresh_from_db()
    assert video.status == Video.Status.FAILED and "Characters" in video.error


def test_skit_only_uses_image_capable_ai_providers(config, settings):
    settings.VEO_API_KEY = settings.LUMA_API_KEY = settings.PIXABAY_API_KEY = "k"
    conf.invalidate()
    config.content_format = "skit"
    config.provider_order = "luma,pixabay,veo,fake"
    assert config.providers == ["luma", "veo", "fake"]
    assert [p.name for p in registry.chain(config.providers, need_image=True)] == ["veo", "fake"]


@responses_lib.activate
def test_veo_sends_start_image(settings):
    settings.VEO_API_KEY = "k"
    conf.invalidate()
    responses_lib.add(responses_lib.POST, re.compile(r".*:predictLongRunning"), json={"name": "op"})
    registry.get("veo").submit("tiger dances", 6, image=b"\x89PNGfake")
    body = json.loads(responses_lib.calls[0].request.body)
    assert body["instances"][0]["image"]["bytesBase64Encoded"] == base64.b64encode(b"\x89PNGfake").decode()
    assert body["parameters"]["personGeneration"] == "allow_adult" and body["parameters"]["resolution"] == "720p"


def test_hinglish_captions_spread_over_line():
    lines = [{"start": 1.0, "end": 3.0, "roman": "ye fridge phir se band ho gaya", "devanagari": "x"}]
    events = media.line_caption_events(lines, "hinglish")
    assert [e[2] for e in events] == ["ye fridge phir", "se band ho", "gaya"]
    assert events[0][0] == 1.0 and events[-1][1] == pytest.approx(3.0)


# ---------------------------------------------------------------- Characters tab

@pytest.fixture
def staff(config, settings):
    settings.VEO_API_KEY = "gemini-key"
    conf.invalidate()
    client = Client()
    client.force_login(User.objects.create_user("owner", password="x", is_staff=True))
    return client


def test_character_create_upload_draw_delete(staff):
    page = staff.get("/settings/?tab=characters")
    assert page.status_code == 200 and "New character" in page.content.decode()

    upload = SimpleUploadedFile("tiger.jpg", png_bytes("red"), content_type="image/jpeg")
    resp = staff.post("/settings/", {"tab": "characters", "action": "save", "name": "Bholu", "kind": "tiger",
                                     "look": "orange tiger", "personality": "dramatic", "voice_id": "",
                                     "active": "on", "image": upload})
    assert resp.status_code == 302, resp.content.decode()[:1500]
    c = Character.objects.get(name="Bholu")
    assert c.image_key and storage.read_bytes(c.image_key).startswith(b"\x89PNG")
    assert c.image_url in staff.get(f"/settings/?tab=characters&char={c.pk}").content.decode()

    with responses_lib.RequestsMock() as rsps:
        rsps.add(responses_lib.POST, GEMINI_IMAGE, json={"candidates": [{"content": {"parts": [
            {"inlineData": {"data": base64.b64encode(png_bytes("blue")).decode()}}]}}]})
        staff.post("/settings/", {"tab": "characters", "action": "draw", "id": c.pk})
        prompt = json.loads(rsps.calls[0].request.body)["contents"][0]["parts"][0]["text"]
    assert "orange tiger" in prompt and "Bholu" in prompt

    bad = staff.post("/settings/", {"tab": "characters", "action": "save", "name": "X", "look": "a", "personality": "b",
                                    "image": SimpleUploadedFile("x.png", b"not an image")})
    assert bad.status_code == 200 and "isn&#x27;t a picture" in bad.content.decode()

    staff.post("/settings/", {"tab": "characters", "action": "delete", "id": c.pk})
    assert not Character.objects.exists()


def test_channel_form_has_format_options(staff):
    html = staff.get("/settings/?tab=channel").content.decode()
    for name in ("content_format", "skit_audio", "caption_script", "skit_keyframes"):
        assert f'name="{name}"' in html


@responses_lib.activate
def test_kling_and_runway_animate_a_picture(settings):
    settings.KLING_ACCESS_KEY, settings.KLING_SECRET_KEY, settings.RUNWAY_API_KEY = "ak", "sk", "rk"
    conf.invalidate()
    base = settings.KLING_BASE_URL
    responses_lib.add(responses_lib.POST, f"{base}/v1/videos/image2video", json={"code": 0, "data": {"task_id": "k9"}})
    responses_lib.add(responses_lib.GET, f"{base}/v1/videos/image2video/k9", json={"data": {"task_status": "processing"}})
    responses_lib.add(responses_lib.POST, "https://api.dev.runwayml.com/v1/image_to_video", json={"id": "r9"})
    kl = registry.get("kling")
    job = kl.submit("tiger", 5, image=b"\x89PNG")
    assert job == "image2video/k9" and kl.poll(job).state == "pending"
    assert json.loads(responses_lib.calls[0].request.body)["image"] == base64.b64encode(b"\x89PNG").decode()
    registry.get("runway").submit("tiger", 5, image=b"\x89PNG")
    assert json.loads(responses_lib.calls[2].request.body)["promptImage"].startswith("data:image/png;base64,")
