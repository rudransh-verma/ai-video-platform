"""Connection checks shown on the Settings page and by `manage.py check_setup`."""
import shutil

import requests

from studio.conf import cfg
from studio.models import Character, ChannelConfig, ContentTheme
from studio.services.providers import registry


def run_checks(ping=True) -> list[tuple[str, bool, str]]:
    config = ChannelConfig.get()
    out = [("FFmpeg installed", bool(shutil.which("ffmpeg")), "")]

    from studio import conf

    ok, detail = bool(cfg.ANTHROPIC_API_KEY), "no key"
    if ok and conf.key_problem("ANTHROPIC_API_KEY", str(cfg.ANTHROPIC_API_KEY)):
        ok, detail, ping_claude = False, conf.ANTHROPIC_KEY_HELP, False
    else:
        ping_claude = ping
    if ok and ping_claude:
        try:
            from studio.services import llm

            llm.client().models.retrieve(cfg.CLAUDE_MODEL)
            detail = f"{cfg.CLAUDE_MODEL} reachable"
        except Exception as e:  # noqa: BLE001
            ok, detail = False, str(e)[:160]
    source = " (key saved on Settings page)" if "ANTHROPIC_API_KEY" in conf.overrides() else " (key from .env)"
    out.append(("Claude", ok, (detail if ok or detail != "no key" else "add your Anthropic API key")
                + (source if cfg.ANTHROPIC_API_KEY else "")))

    ok = bool(cfg.ELEVENLABS_API_KEY)
    detail = "" if ok else "add your ElevenLabs API key"
    if ok and ping:
        try:
            r = requests.get("https://api.elevenlabs.io/v1/user", headers={"xi-api-key": cfg.ELEVENLABS_API_KEY}, timeout=10)
            ok, detail = r.ok, ("key works" if r.ok else f"HTTP {r.status_code}")
        except requests.RequestException as e:
            ok, detail = False, str(e)[:160]
    out.append(("ElevenLabs voice", ok, detail))

    chain = registry.chain(config.providers)
    out.append(("Video providers", bool(chain),
                f"will use: {', '.join(p.name for p in chain)}" if chain
                else f"no key for any of: {', '.join(config.providers)}"))
    if config.content_format == "skit":
        animators = registry.chain(config.providers, need_image=True)
        out.append(("Skit video (picture to video)", bool(animators),
                    f"will use: {', '.join(p.name for p in animators)}" if animators
                    else "skits need Veo, Kling or Runway with a key, listed in provider order"))
        cast = Character.objects.filter(active=True)
        missing = [c.name for c in cast if not c.image_key]
        out.append(("Skit characters", cast.exists(),
                    "add one on the Characters tab" if not cast.exists()
                    else (f"{cast.count()} active" + (f"; no picture yet for {', '.join(missing)} (drawn on first use)"
                                                       if missing else ""))))

    if cfg.PIXABAY_API_KEY:
        ok, detail = True, ""
        if ping:
            try:
                r = requests.get("https://pixabay.com/api/videos/",
                                 params={"key": cfg.PIXABAY_API_KEY, "q": "ocean", "per_page": 3}, timeout=10)
                ok = r.ok
                detail = f"key works ({r.json().get('totalHits', 0)} ocean clips)" if r.ok else f"HTTP {r.status_code}: {r.text[:100]}"
            except (requests.RequestException, ValueError) as e:
                ok, detail = False, str(e)[:160]
        out.append(("Pixabay stock footage", ok, detail))

    if cfg.STORAGE_BACKEND == "local":
        out.append(("Storage", True, "local disk (fine for testing; Instagram can't fetch from it)"))
    else:
        ok = bool(cfg.S3_BUCKET and cfg.S3_ACCESS_KEY_ID and cfg.S3_SECRET_ACCESS_KEY)
        detail = "" if ok else "bucket or keys missing"
        if ok and ping:
            try:
                from studio.services import storage

                storage._s3().head_bucket(Bucket=cfg.S3_BUCKET)
                detail = f"bucket {cfg.S3_BUCKET} reachable"
            except Exception as e:  # noqa: BLE001
                ok, detail = False, str(e)[:160]
        if ok and not cfg.STORAGE_PUBLIC_BASE_URL:
            detail += "; no public URL set, presigned links will be used"
        out.append(("Storage", ok, detail))

    if cfg.TELEGRAM_BOT_TOKEN:
        ok, detail = bool(cfg.TELEGRAM_CHAT_ID), "" if cfg.TELEGRAM_CHAT_ID else "chat ID missing"
        if ok and ping:
            try:
                r = requests.get(f"https://api.telegram.org/bot{cfg.TELEGRAM_BOT_TOKEN}/getMe", timeout=10)
                ok = r.ok
                detail = f"@{r.json()['result']['username']}" if r.ok else f"HTTP {r.status_code}"
            except (requests.RequestException, KeyError, ValueError) as e:
                ok, detail = False, str(e)[:160]
        out.append(("Telegram bot", ok, detail))
    else:
        out.append(("Telegram bot", True, "not used; approve on this website"))

    if cfg.INSTAGRAM_DRY_RUN:
        out.append(("Instagram", True, "dry run: videos won't actually be posted"))
    else:
        ok = bool(cfg.INSTAGRAM_ACCESS_TOKEN and cfg.INSTAGRAM_USER_ID)
        detail = "" if ok else "user ID or token missing"
        if ok and ping:
            try:
                r = requests.get(f"https://graph.facebook.com/{cfg.GRAPH_API_VERSION}/{cfg.INSTAGRAM_USER_ID}",
                                 params={"fields": "username", "access_token": cfg.INSTAGRAM_ACCESS_TOKEN}, timeout=10)
                data = r.json()
                ok = r.ok and "username" in data
                detail = f"@{data['username']}" if ok else str(data.get("error", {}).get("message", r.status_code))[:160]
            except (requests.RequestException, ValueError) as e:
                ok, detail = False, str(e)[:160]
        out.append(("Instagram", ok, detail))

    out.append(("Content themes", ContentTheme.objects.filter(active=True).exists(), "add topics under Themes"))
    return out
