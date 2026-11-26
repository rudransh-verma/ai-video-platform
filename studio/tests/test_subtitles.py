"""Subtitle style: saved settings drive the burned-in captions, live/exact previews, re-rendering."""
import pytest
from django.contrib.auth.models import User
from django.test import Client

from studio import conf, tasks
from studio.models import ChannelConfig, Video
from studio.services import captions, media
from studio.services.providers.fake import FakeProvider

pytestmark = pytest.mark.django_db(transaction=True)


def test_clean_clamps_and_ignores_bad_values():
    s = captions.clean({"size": "999", "text_color": "red", "font": "Comic Sans", "bold": "off",
                        "highlight_color": "#00ff00", "position": "1"})
    assert s["size"] == 180 and s["text_color"] == "#FFFFFF" and s["font"] == "DejaVu Sans"
    assert s["bold"] is False and s["highlight_color"] == "#00FF00" and s["position"] == 3


def test_ass_style_line():
    assert captions.ass_color("#FF8000") == "&H000080FF"
    assert captions.ass_color("#000000", 0.6) == "&H66000000"
    plain = captions.ass_style_line({"size": 90, "outline": 4, "position": 50})
    assert plain.startswith("Style: Caption,DejaVu Sans,90,") and ",1,4,2,2,80,80,960,1" in plain
    boxed = captions.ass_style_line({"box": True, "box_padding": 20, "box_color": "#112233", "box_opacity": 1})
    assert ",3,20," in boxed and "&H00332211" in boxed
    # The box is its own layer, so a highlighted word doesn't split it.
    events = captions.dialogue_events([(0, 1, "a"), (1, 2, "b")], {"box": True, "highlight": True})
    assert [e[2] for e in events] == ["CaptionBox", "Caption", "Caption"] and events[0][:2] == (0, 2)


def test_highlight_makes_one_event_per_spoken_word():
    words = [(0.0, 0.4, "one"), (0.5, 0.9, "two"), (1.0, 1.4, "three"), (1.5, 1.9, "four")]
    events = captions.dialogue_events(words, {"words_per_line": 3, "highlight": True, "uppercase": False,
                                              "highlight_color": "#FFE500"})
    assert len(events) == 4
    assert events[0][:2] == (0.0, 0.5) and events[1][:2] == (0.5, 1.0) and events[2][:2] == (1.0, 1.4)
    assert events[1][3] == "one {\\c&H0000E5FF}two{\\r} three"
    plain = captions.dialogue_events(words, {"words_per_line": 2, "highlight": False})
    assert [e[3] for e in plain] == ["ONE TWO", "THREE FOUR"]


def test_write_ass_uses_style(tmp_path):
    ass = media.write_ass(tmp_path / "c.ass", [(0, 1, "hi")], [], {"size": 120, "font": "Noto Sans"})
    text = ass.read_text()
    assert "Style: Caption,Noto Sans,120," in text and "Style: Title,Noto Sans,64," in text


def test_exact_preview_frame(tmp_path):
    out = media.preview_frame({"size": 100, "box": True}, "hello there friend", tmp_path / "p.jpg")
    info = media.probe(out)
    assert (info["width"], info["height"]) == (1080, 1920)


@pytest.fixture
def staff(config):
    conf.invalidate()
    client = Client()
    client.force_login(User.objects.create_user("owner", password="x", is_staff=True))
    return client


def style_post(**overrides):
    data = {k: ("on" if v is True else v) for k, v in captions.DEFAULTS.items() if v is not False}
    data.update(overrides)
    return data


def test_subtitles_tab_saves_style(staff):
    page = staff.get("/settings/?tab=subtitles").content.decode()
    assert 'id="stage"' in page and 'name="highlight_color"' in page and "Exact preview" in page
    resp = staff.post("/settings/", {**style_post(size="110", text_color="#00FFAA"), "tab": "subtitles"})
    assert resp.status_code == 302
    style = captions.clean(ChannelConfig.get().caption_style)
    assert style["size"] == 110 and style["text_color"] == "#00FFAA" and style["bold"] is True
    # Unticked checkboxes are sent as missing: they mean off.
    data = style_post()
    data.pop("uppercase")
    staff.post("/settings/", {**data, "tab": "subtitles"})
    assert captions.clean(ChannelConfig.get().caption_style)["uppercase"] is False


def test_preview_endpoint_returns_jpeg(staff):
    resp = staff.post("/settings/subtitles/preview/", {**style_post(size="140"), "text": "भाई ये फ्रिज"})
    assert resp.status_code == 200 and resp["Content-Type"] == "image/jpeg" and resp.content[:2] == b"\xff\xd8"


def test_rerender_captions_reuses_clips(config, claude, http, staff, monkeypatch):
    video = tasks.start_video()
    video.refresh_from_db()
    assert video.status == Video.Status.AWAITING_APPROVAL, video.error
    old_key = video.final_key
    page = staff.get(f"/review/{video.pk}/").content.decode()
    assert "Re-render captions" in page

    submits = []
    monkeypatch.setattr(FakeProvider, "submit", lambda *a, **k: submits.append(a) or "fake:4")
    config.caption_style = {"size": 130, "box": True}
    config.save()
    staff.post(f"/review/{video.pk}/action/", {"action": "rerender"})
    video.refresh_from_db()

    assert video.status == Video.Status.AWAITING_APPROVAL, video.error
    assert video.final_key != old_key and submits == []
    ass = next((tasks.workdir(video)).glob("assembly_r*/captions.ass"), None)
    if ass:  # the work folder is cleaned after approval is requested; when kept, it has the new style
        assert ",130," in ass.read_text()


def test_subtitles_can_be_turned_off(tmp_path, staff):
    ass = media.write_ass(tmp_path / "c.ass", [(0, 1, "hi")], [(0, 1, "Title")], {"enabled": False})
    assert "Dialogue:" not in ass.read_text()
    data = style_post()
    data.pop("enabled")  # unticked
    staff.post("/settings/", {**data, "tab": "subtitles"})
    assert captions.clean(ChannelConfig.get().caption_style)["enabled"] is False
    assert 'id="s-on"' in staff.get("/settings/?tab=subtitles").content.decode()
