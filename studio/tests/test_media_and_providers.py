import re
import subprocess

import pytest
import responses

from studio.services import media
from studio.services.providers import registry


def make_clip(path, size="720x1280", seconds=3, color=None):
    src = f"color=c={color}:s={size}:d={seconds}" if color else f"testsrc2=s={size}:d={seconds}"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", src, "-pix_fmt", "yuv420p", str(path)],
                   check=True)
    return path


def test_validate_clip(tmp_path):
    assert media.validate_clip(make_clip(tmp_path / "ok.mp4")).ok
    landscape = media.validate_clip(make_clip(tmp_path / "wide.mp4", size="1280x720"))
    assert not landscape.ok and any("vertical" in p for p in landscape.problems)
    black = media.validate_clip(make_clip(tmp_path / "black.mp4", color="black"))
    assert any("black" in p for p in black.problems)


def test_scene_timings_follow_voice():
    narr = ["Hello there.", "Second part here."]
    text = " ".join(narr)
    alignment = {"character_start_times_seconds": [i * 0.1 for i in range(len(text))]}
    d = media.scene_timings(narr, alignment, audio_seconds=len(text) * 0.1)
    assert d[0] == pytest.approx(1.3)  # second scene starts at char 13
    assert sum(d) == pytest.approx(len(text) * 0.1 + 0.6)


def test_caption_events_group_words():
    text = "one two three four"
    al = {"characters": list(text), "character_start_times_seconds": [i * 0.1 for i in range(len(text))],
          "character_end_times_seconds": [(i + 1) * 0.1 for i in range(len(text))]}
    events = media.caption_events(al, words_per_line=3)
    assert [e[2] for e in events] == ["one two three", "four"]


@responses.activate
def test_veo_adapter(settings):
    settings.VEO_API_KEY = "k"
    p = registry.get("veo")
    responses.add(responses.POST, re.compile(r".*:predictLongRunning"), json={"name": "models/veo/operations/op1"})
    responses.add(responses.GET, re.compile(r".*/operations/op1"), json={"done": True, "response": {
        "generateVideoResponse": {"generatedSamples": [{"video": {"uri": "https://x/v.mp4"}}]}}})
    job = p.submit("a cat", 5)
    assert job == "models/veo/operations/op1"
    st = p.poll(job)
    assert st.state == "done" and st.video_url == "https://x/v.mp4" and st.download_headers
    assert p.pick_duration(5) == 6


@responses.activate
def test_runway_luma_kling_adapters(settings):
    settings.RUNWAY_API_KEY = settings.LUMA_API_KEY = "k"
    settings.KLING_ACCESS_KEY, settings.KLING_SECRET_KEY = "ak", "sk"
    responses.add(responses.POST, "https://api.dev.runwayml.com/v1/text_to_video", json={"id": "r1"})
    responses.add(responses.GET, "https://api.dev.runwayml.com/v1/tasks/r1", json={"status": "SUCCEEDED", "output": ["https://r/v.mp4"]})
    responses.add(responses.POST, "https://api.lumalabs.ai/dream-machine/v1/generations", json={"id": "l1"})
    responses.add(responses.GET, "https://api.lumalabs.ai/dream-machine/v1/generations/l1", json={"state": "failed", "failure_reason": "nsfw"})
    responses.add(responses.POST, f"{settings.KLING_BASE_URL}/v1/videos/text2video", json={"code": 0, "data": {"task_id": "k1"}})
    responses.add(responses.GET, f"{settings.KLING_BASE_URL}/v1/videos/text2video/k1", json={"data": {"task_status": "processing"}})

    rw = registry.get("runway")
    assert rw.poll(rw.submit("x", 4)).video_url == "https://r/v.mp4"
    lu = registry.get("luma")
    st = lu.poll(lu.submit("x", 4))
    assert st.state == "failed" and "nsfw" in st.error
    kl = registry.get("kling")
    assert kl.poll(kl.submit("x", 4)).state == "pending"
    assert responses.calls[4].request.headers["Authorization"].startswith("Bearer ey")


@responses.activate
def test_pexels_picks_portrait_hd(settings):
    settings.PEXELS_API_KEY = "k"
    responses.add(responses.GET, "https://api.pexels.com/videos/search", json={"videos": [
        {"duration": 12, "video_files": [{"width": 1920, "height": 1080, "link": "wide"},
                                         {"width": 1080, "height": 1920, "link": "tall"}]},
        {"duration": 2, "video_files": [{"width": 1080, "height": 1920, "link": "short"}]},
    ]})
    assert registry.get("pexels").submit("ocean", 5, query="ocean waves") == "tall"


def test_unconfigured_providers_are_skipped(settings):
    assert [p.name for p in registry.chain(["veo", "runway", "fake"])] == ["fake"]


@responses.activate
def test_pixabay_prefers_vertical_then_landscape(settings):
    settings.PIXABAY_API_KEY = "k"
    responses.add(responses.GET, "https://pixabay.com/api/videos/", json={"hits": [
        {"duration": 12, "videos": {"large": {"url": "wide-big", "width": 1920, "height": 1080},
                                    "small": {"url": "wide-small", "width": 960, "height": 540}}},
        {"duration": 15, "videos": {"large": {"url": "tall", "width": 1080, "height": 1920}}},
        {"duration": 2, "videos": {"large": {"url": "too-short", "width": 1080, "height": 1920}}},
    ]})
    p = registry.get("pixabay")
    assert p.is_configured() and p.cost(5) == 0
    assert p.submit("x", 5, query="ocean waves") == "tall"
    assert responses.calls[0].request.params["q"] == "ocean waves"

    responses.replace(responses.GET, "https://pixabay.com/api/videos/", json={"hits": [
        {"duration": 12, "videos": {"large": {"url": "wide-big", "width": 1920, "height": 1080},
                                    "small": {"url": "wide-small", "width": 960, "height": 540}}}]})
    assert p.submit("x", 5, query="ocean") == "wide-big"


@responses.activate
def test_pixabay_broadens_query_then_gives_up(settings):
    from studio.services.providers.base import ProviderError

    settings.PIXABAY_API_KEY = "k"
    responses.add(responses.GET, "https://pixabay.com/api/videos/", json={"hits": []})
    with pytest.raises(ProviderError):
        registry.get("pixabay").submit("x", 5, query="frozen wood frog")
    assert [c.request.params["q"] for c in responses.calls] == ["frozen wood frog", "frozen wood"]


def test_stock_landscape_clip_allowed_and_cropped(tmp_path):
    wide = make_clip(tmp_path / "wide.mp4", size="1920x1080")
    assert media.validate_clip(wide, allow_landscape=True).ok
    out = media.normalize_clip(wide, tmp_path / "norm.mp4", 2.0)
    info = media.probe(out)
    assert (info["width"], info["height"]) == (1080, 1920)


@pytest.mark.django_db
def test_stock_style_uses_pixabay_first(config):
    from studio.models import VideoStyle

    config.style = VideoStyle.STOCK
    assert config.providers == ["pixabay", "pexels"]
    config.style = VideoStyle.HYBRID
    config.provider_order = "veo,pexels"
    assert config.providers == ["pixabay", "pexels", "veo"]
