import datetime
import json
import zoneinfo

import pytest
import responses
from django.contrib.auth.models import User
from django.test import Client

from studio import conf, tasks
from studio.conf import cfg
from studio.models import AppSetting, ChannelConfig, ContentTheme, Video
from studio.services import voice

pytestmark = pytest.mark.django_db


@pytest.fixture
def staff(config):
    client = Client()
    client.force_login(User.objects.create_user("owner", password="x", is_staff=True))
    conf.invalidate()
    return client


def keys_post(client, **values):
    from studio.settings_page import KeysForm

    data = {"tab": "keys"}
    form = KeysForm()
    for name, field in form.fields.items():
        initial = form.initial.get(name)
        if initial not in (None, False) and not name.startswith("clear_"):
            data[name] = "on" if initial is True else initial
    data.update(values)
    return client.post("/settings/", {k: v for k, v in data.items() if v is not False})


def test_settings_page_needs_staff(config):
    assert Client().get("/settings/").status_code == 302


def test_all_tabs_render(staff):
    for tab in ("channel", "themes", "keys", "status"):
        assert staff.get(f"/settings/?tab={tab}").status_code == 200


def test_secret_is_encrypted_masked_and_used(staff, settings):
    settings.ANTHROPIC_API_KEY = "sk-ant-api03-env-key"
    keys_post(staff, ANTHROPIC_API_KEY="sk-ant-api03-secret-1234")
    row = AppSetting.objects.get(key="ANTHROPIC_API_KEY")
    assert row.encrypted and "sk-ant" not in row.value
    assert cfg.ANTHROPIC_API_KEY == "sk-ant-api03-secret-1234"
    page = staff.get("/settings/?tab=keys").content.decode()
    assert "sk-ant-api03-secret-1234" not in page and "••••1234" in page

    keys_post(staff)  # empty field keeps the saved key
    assert cfg.ANTHROPIC_API_KEY == "sk-ant-api03-secret-1234"
    keys_post(staff, clear_ANTHROPIC_API_KEY="on")  # remove → falls back to .env
    assert cfg.ANTHROPIC_API_KEY == "sk-ant-api03-env-key"


def test_plain_settings_override_env_and_reset(staff, settings):
    keys_post(staff, CLAUDE_MODEL="claude-opus-5-5", CLAUDE_MAX_REWRITES="0")
    assert cfg.CLAUDE_MODEL == "claude-opus-5-5" and cfg.CLAUDE_MAX_REWRITES == 0
    keys_post(staff, CLAUDE_MODEL=settings.CLAUDE_MODEL)  # back to the .env value: override dropped
    assert not AppSetting.objects.filter(key="CLAUDE_MODEL").exists()


def test_provider_cost_override(staff):
    keys_post(staff, COST_VEO_PER_SEC="0.5")
    assert cfg.PROVIDER_COST_PER_SECOND["veo"] == 0.5


def test_channel_voice_and_schedule_saved(staff):
    from studio.settings_page import ChannelForm

    data = {k: v for k, v in ChannelForm(instance=ChannelConfig.get()).initial.items() if v is not None}
    data.update(tab="channel", voice_speed="1.1", schedule_days=["1", "3"], schedule_time="18:30",
                enabled="on", voice_speaker_boost="on")
    data.pop("last_scheduled_on", None)
    resp = staff.post("/settings/", data)
    assert resp.status_code == 302, resp.content.decode()[:2000]
    c = ChannelConfig.get()
    assert c.voice_speed == 1.1 and c.schedule_weekdays == [1, 3] and c.schedule_time == datetime.time(18, 30)

    data["voice_speed"] = "3"
    assert "Must be between" in staff.post("/settings/", data).content.decode()


def test_themes_tab_adds_topic(staff):
    data = {"tab": "themes", "form-TOTAL_FORMS": "2", "form-INITIAL_FORMS": "1", "form-MIN_NUM_FORMS": "0",
            "form-MAX_NUM_FORMS": "1000"}
    existing = ContentTheme.objects.get()
    data.update({"form-0-id": existing.pk, "form-0-title": existing.title, "form-0-weight": "1", "form-0-active": "on",
                 "form-1-title": "Ancient engineering", "form-1-weight": "3", "form-1-active": "on"})
    assert staff.post("/settings/", data).status_code == 302
    assert ContentTheme.objects.filter(title="Ancient engineering", weight=3).exists()


@responses.activate
def test_voice_settings_reach_elevenlabs(config, tmp_path, http=None):
    import base64

    config.voice_speed, config.voice_stability = 1.15, 0.6
    responses.add(responses.POST, f"https://api.elevenlabs.io/v1/text-to-speech/{config.elevenlabs_voice_id}/with-timestamps",
                  json={"audio_base64": base64.b64encode(b"x").decode(), "alignment": {}})
    voice.synthesize("Hello", config, tmp_path / "a.mp3")
    sent = json.loads(responses.calls[0].request.body)["voice_settings"]
    assert sent["speed"] == 1.15 and sent["stability"] == 0.6 and sent["use_speaker_boost"] is True


def test_schedule_tick_runs_once_on_scheduled_days(config, monkeypatch):
    started = []
    monkeypatch.setattr(tasks, "start_video", lambda: started.append(1) or Video.objects.create())
    config.schedule_days, config.schedule_time = "2", datetime.time(9, 0)  # Wednesdays 09:00
    config.save()
    tz = zoneinfo.ZoneInfo("Asia/Kolkata")
    wed_early = datetime.datetime(2026, 12, 2, 8, 0, tzinfo=tz)
    wed_late = datetime.datetime(2026, 12, 2, 9, 5, tzinfo=tz)
    thu = datetime.datetime(2026, 12, 3, 10, 0, tzinfo=tz)
    assert tasks.schedule_tick(wed_early) is None
    assert tasks.schedule_tick(wed_late) is not None
    assert tasks.schedule_tick(wed_late + datetime.timedelta(minutes=5)) is None  # once per day
    assert tasks.schedule_tick(thu) is None
    assert len(started) == 1


def test_autofilled_password_is_rejected_not_saved(staff, settings):
    settings.ANTHROPIC_API_KEY = "sk-ant-api03-from-env"
    resp = keys_post(staff, ANTHROPIC_API_KEY="hunter2pass")  # browser autofilled the login password
    assert resp.status_code == 200 and "start with sk-ant-api" in resp.content.decode()
    assert not AppSetting.objects.filter(key="ANTHROPIC_API_KEY").exists()
    assert cfg.ANTHROPIC_API_KEY == "sk-ant-api03-from-env"


def test_masked_or_spaced_values_rejected(staff):
    for bad in ("••••1234", "abc def ghi"):
        keys_post(staff, ELEVENLABS_API_KEY=bad)
        assert not AppSetting.objects.filter(key="ELEVENLABS_API_KEY").exists()
    keys_post(staff, ELEVENLABS_API_KEY="  sk_elevenkey123  ")
    assert cfg.ELEVENLABS_API_KEY == "sk_elevenkey123"


def test_key_fields_block_browser_autofill(staff):
    page = staff.get("/settings/?tab=keys").content.decode()
    assert 'name="ANTHROPIC_API_KEY"' in page and 'autocomplete="new-password"' in page


def test_login_tokens_rejected_and_flagged(staff, settings):
    keys_post(staff, ANTHROPIC_API_KEY="sk-ant-usr01-abcdefghijkl")
    assert not AppSetting.objects.filter(key="ANTHROPIC_API_KEY").exists()
    settings.ANTHROPIC_API_KEY = "sk-ant-usr01-abcdefghijkl"  # same token in .env
    from studio.services.health import run_checks

    claude = next(c for c in run_checks(ping=False) if c[0] == "Claude")
    assert claude[1] is False and "sk-ant-usr" in claude[2]
