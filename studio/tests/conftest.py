import base64
import json
import re
import subprocess
from types import SimpleNamespace

import pytest
import responses as responses_lib

from config.celery import app as celery_app
from studio.services import llm

TG = re.compile(r"https://api\.telegram\.org/bot.*")


@pytest.fixture(autouse=True)
def _settings(settings, tmp_path):
    settings.STORAGE_BACKEND = "local"
    settings.MEDIA_ROOT = tmp_path / "media"
    settings.WORK_DIR = tmp_path / "work"
    settings.MUSIC_DIR = tmp_path / "music"
    settings.TELEGRAM_BOT_TOKEN = "123:abc"
    settings.TELEGRAM_CHAT_ID = "42"
    settings.TELEGRAM_WEBHOOK_SECRET = "s3cret"
    settings.ELEVENLABS_API_KEY = "el-key"
    settings.ANTHROPIC_API_KEY = "test"
    settings.INSTAGRAM_USER_ID = "1789"
    settings.INSTAGRAM_ACCESS_TOKEN = "ig-token"
    settings.INSTAGRAM_DRY_RUN = False
    settings.SCENE_POLL_SECONDS = 0
    for key in ("VEO_API_KEY", "RUNWAY_API_KEY", "LUMA_API_KEY", "KLING_ACCESS_KEY", "KLING_SECRET_KEY",
                "PEXELS_API_KEY"):
        setattr(settings, key, None)
    celery_app.conf.task_always_eager = True
    celery_app.conf.task_eager_propagates = True
    yield


@pytest.fixture
def config(db):
    from studio.models import ChannelConfig, ContentTheme

    cfg = ChannelConfig.get()
    cfg.provider_order = "fake"
    cfg.scene_count = 3
    cfg.save()
    ContentTheme.objects.create(title="Space facts", description="Things about space")
    return cfg


# ------------------------------------------------------------------ fake Claude

def make_plan(n=3, tag=""):
    return llm.ScriptPlan(
        topic=f"Why Venus spins backwards{tag}",
        title=f"Venus spins backwards{tag}",
        hook="On Venus the sun rises in the west.",
        scenes=[llm.ScenePlan(narration=f"Scene {i} narration about Venus{tag}.",
                              visual_prompt=f"Shot {i} of planet Venus",
                              stock_query="venus planet", on_screen_text="Venus" if i == 0 else "",
                              seconds=2.5) for i in range(n)],
        caption="Venus is weird. Did you know?",
        hashtags=["#space", "#venus"],
    )


class FakeClaude:
    def __init__(self):
        self.calls = []
        self.frame_scores = []  # pop from front; default 9
        self.revised = None

    def parse(self, **kwargs):
        schema = kwargs["output_format"]
        self.calls.append((schema.__name__, kwargs))
        if schema is llm.ScriptPlan:
            text = json.dumps(kwargs["messages"][0]["content"]) if not isinstance(kwargs["messages"][0]["content"], str) else kwargs["messages"][0]["content"]
            out = self.revised if ("rejected it" in text and self.revised) else make_plan()
        elif schema is llm.ScriptReview:
            out = llm.ScriptReview(score=8, factual_concerns=[], problems=[])
        else:
            score = self.frame_scores.pop(0) if self.frame_scores else 9
            out = llm.FrameQA(score=score, problems=[] if score > 5 else ["warped"], improved_prompt="Better shot of Venus")
        usage = SimpleNamespace(input_tokens=1000, output_tokens=2000, cache_creation_input_tokens=0,
                                cache_read_input_tokens=0)
        return SimpleNamespace(parsed_output=out, stop_reason="end_turn", model=kwargs["model"], usage=usage)

    def count(self, name):
        return sum(1 for n, _ in self.calls if n == name)


@pytest.fixture
def claude(monkeypatch):
    fake = FakeClaude()
    monkeypatch.setattr(llm, "client", lambda: SimpleNamespace(beta=SimpleNamespace(messages=fake)))
    return fake


# ------------------------------------------------------------------ fake HTTP services

def _mp3_bytes(seconds: float) -> bytes:
    return subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", f"sine=frequency=330:duration={seconds}",
         "-c:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"], capture_output=True, check=True).stdout


def elevenlabs_callback(request):
    text = json.loads(request.body)["text"]
    per_char = 0.05
    seconds = round(len(text) * per_char + 0.2, 2)
    alignment = {
        "characters": list(text),
        "character_start_times_seconds": [i * per_char for i in range(len(text))],
        "character_end_times_seconds": [(i + 1) * per_char for i in range(len(text))],
    }
    body = {"audio_base64": base64.b64encode(_mp3_bytes(seconds)).decode(), "alignment": alignment}
    return 200, {"Content-Type": "application/json"}, json.dumps(body)


class Telegram:
    def __init__(self):
        self.sent = []
        self.counter = 100

    def callback(self, request):
        method = request.url.rsplit("/", 1)[-1]
        ctype = request.headers.get("Content-Type", "")
        payload = json.loads(request.body) if "json" in ctype and request.body else {"multipart": True}
        self.sent.append((method, payload))
        self.counter += 1
        result = {"message_id": self.counter} if method in ("sendMessage", "sendVideo") else True
        return 200, {"Content-Type": "application/json"}, json.dumps({"ok": True, "result": result})

    def methods(self):
        return [m for m, _ in self.sent]

    def texts(self):
        return [p.get("text", "") for m, p in self.sent if m == "sendMessage"]


@pytest.fixture
def http():
    with responses_lib.RequestsMock(assert_all_requests_are_fired=False) as rsps:
        tg = Telegram()
        rsps.add_callback(responses_lib.POST, TG, callback=tg.callback)
        rsps.add_callback(responses_lib.POST, re.compile(r"https://api\.elevenlabs\.io/.*"), callback=elevenlabs_callback)
        rsps.add(responses_lib.POST, "https://graph.facebook.com/v21.0/1789/media", json={"id": "C1"})
        rsps.add(responses_lib.GET, "https://graph.facebook.com/v21.0/C1", json={"status_code": "FINISHED"})
        rsps.add(responses_lib.POST, "https://graph.facebook.com/v21.0/1789/media_publish", json={"id": "M1"})
        rsps.add(responses_lib.GET, "https://graph.facebook.com/v21.0/M1",
                 json={"permalink": "https://www.instagram.com/reel/abc/"})
        rsps.telegram = tg
        yield rsps
