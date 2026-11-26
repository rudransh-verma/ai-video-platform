"""Runtime settings you can edit on the web Settings page.

`cfg.NAME` returns the value saved on the Settings page if there is one, otherwise the environment
variable / Django setting of the same name. Secrets are stored encrypted with a key derived from
DJANGO_SECRET_KEY (so keep that one stable: if it changes, saved secrets must be re-entered).
"""
import base64
import hashlib
import logging
import time
from dataclasses import dataclass, field

from django.conf import settings

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Spec:
    name: str
    label: str
    section: str
    kind: str = "str"  # str | secret | int | float | bool | choice
    help: str = ""
    choices: tuple = field(default_factory=tuple)


CLAUDE_MODELS = ("claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5")
EFFORTS = ("low", "medium", "high")

SPECS = [
    # Claude
    Spec("ANTHROPIC_API_KEY", "Anthropic API key", "claude", "secret", "console.anthropic.com → API keys"),
    Spec("CLAUDE_MODEL", "Script writer model", "claude", "choice", "Sonnet is the best value; Opus writes best at about 2x the cost.", CLAUDE_MODELS),
    Spec("CLAUDE_QA_MODEL", "Frame check model", "claude", "choice", "Haiku is plenty for checking clips.", CLAUDE_MODELS),
    Spec("CLAUDE_WRITER_EFFORT", "Writing effort", "claude", "choice", "Higher thinks longer and costs more.", EFFORTS),
    Spec("CLAUDE_REVIEW_EFFORT", "Review effort", "claude", "choice", "", EFFORTS),
    Spec("CLAUDE_QA_EFFORT", "Frame check effort", "claude", "choice", "", EFFORTS),
    Spec("CLAUDE_MAX_REWRITES", "Max script rewrites", "claude", "int", "Extra drafts when the review score is low (0-3)."),
    Spec("FRAME_QA_ENABLED", "Check every clip with Claude", "claude", "bool", "Catches warped or off-topic clips; costs well under 1 cent per clip."),
    # Video providers
    Spec("GEMINI_API_KEY", "Google Veo (Gemini API) key", "video", "secret", "aistudio.google.com → Get API key"),
    Spec("VEO_MODEL", "Veo model", "video", "str",
         "veo-3.1-lite-generate-preview is the cheapest (about $0.05/s at 720p). veo-3.1-fast-generate-preview "
         "or veo-3.1-generate-preview look better and cost more. Set its price under Cost estimates."),
    Spec("VEO_RESOLUTION", "Veo resolution", "video", "choice", "720p is cheaper and fine for Reels.", ("720p", "1080p")),
    Spec("IMAGE_MODEL", "Image model (characters and keyframes)", "video", "str",
         "Gemini image model, uses the same Gemini API key. e.g. gemini-2.5-flash-image"),
    Spec("KLING_ACCESS_KEY", "Kling access key", "video", "secret"),
    Spec("KLING_SECRET_KEY", "Kling secret key", "video", "secret"),
    Spec("KLING_MODEL", "Kling model", "video"),
    Spec("RUNWAY_API_KEY", "Runway API key", "video", "secret"),
    Spec("RUNWAY_MODEL", "Runway model", "video"),
    Spec("LUMA_API_KEY", "Luma API key", "video", "secret"),
    Spec("LUMA_MODEL", "Luma model", "video"),
    Spec("PIXABAY_API_KEY", "Pixabay API key (free stock footage)", "video", "secret",
         "Free: sign up at pixabay.com, then copy the key from pixabay.com/api/docs"),
    Spec("PEXELS_API_KEY", "Pexels API key (free stock footage)", "video", "secret",
         "Pexels has paused new keys; use Pixabay if you don't already have one."),
    Spec("SCENE_MAX_ATTEMPTS", "Max tries per scene", "video", "int"),
    # Voice
    Spec("ELEVENLABS_API_KEY", "ElevenLabs API key", "voice", "secret"),
    Spec("ELEVENLABS_MODEL", "ElevenLabs model", "voice", "str", "e.g. eleven_multilingual_v2, eleven_turbo_v2_5"),
    # Storage
    Spec("STORAGE_BACKEND", "Storage", "storage", "choice", "local only works for testing; Instagram needs a public URL.", ("s3", "local")),
    Spec("S3_BUCKET", "Bucket name", "storage"),
    Spec("S3_ENDPOINT_URL", "Endpoint URL", "storage", "str", "R2: https://<account-id>.r2.cloudflarestorage.com. Empty for AWS S3."),
    Spec("S3_ACCESS_KEY_ID", "Access key ID", "storage", "secret"),
    Spec("S3_SECRET_ACCESS_KEY", "Secret access key", "storage", "secret"),
    Spec("S3_REGION", "Region", "storage", "str", "auto for R2"),
    Spec("STORAGE_PUBLIC_BASE_URL", "Public base URL", "storage", "str", "e.g. https://pub-xxxx.r2.dev"),
    # Telegram
    Spec("TELEGRAM_BOT_TOKEN", "Bot token", "telegram", "secret", "From @BotFather. Leave empty to approve only on this website."),
    Spec("TELEGRAM_CHAT_ID", "Your chat ID", "telegram"),
    Spec("TELEGRAM_WEBHOOK_SECRET", "Webhook secret", "telegram", "secret", "Any random letters and digits."),
    # Instagram
    Spec("INSTAGRAM_USER_ID", "Instagram user ID", "instagram"),
    Spec("INSTAGRAM_ACCESS_TOKEN", "Access token", "instagram", "secret", "System-user token that never expires is best."),
    Spec("GRAPH_API_VERSION", "Graph API version", "instagram"),
    Spec("INSTAGRAM_DRY_RUN", "Dry run (don't actually post)", "instagram", "bool"),
    # Costs
    Spec("COST_VEO_PER_SEC", "Veo $ per second", "costs", "float"),
    Spec("COST_KLING_PER_SEC", "Kling $ per second", "costs", "float"),
    Spec("COST_RUNWAY_PER_SEC", "Runway $ per second", "costs", "float"),
    Spec("COST_LUMA_PER_SEC", "Luma $ per second", "costs", "float"),
    Spec("COST_IMAGE", "$ per generated image", "costs", "float"),
    Spec("COST_ELEVENLABS_PER_1K_CHARS", "ElevenLabs $ per 1,000 characters", "costs", "float"),
]
SPEC_BY_NAME = {s.name: s for s in SPECS}
SECTIONS = [
    ("claude", "Claude (scripts and quality checks)"),
    ("video", "Video clip providers"),
    ("voice", "Voice"),
    ("storage", "Storage"),
    ("telegram", "Telegram (optional)"),
    ("instagram", "Instagram"),
    ("costs", "Cost estimates for budget caps"),
]
_COST_KEYS = {"COST_VEO_PER_SEC": "veo", "COST_KLING_PER_SEC": "kling", "COST_RUNWAY_PER_SEC": "runway",
              "COST_LUMA_PER_SEC": "luma"}
# Settings that use a different Django settings name than their env var.
_DJANGO_NAME = {"GEMINI_API_KEY": "VEO_API_KEY"}


def _fernet():
    from cryptography.fernet import Fernet

    digest = hashlib.sha256(f"reelforge-settings:{settings.SECRET_KEY}".encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(text: str) -> str:
    return _fernet().encrypt(text.encode()).decode()


def decrypt(token: str):
    from cryptography.fernet import InvalidToken

    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        log.error("A saved secret can't be decrypted (DJANGO_SECRET_KEY changed?). Re-enter it in Settings.")
        return None


def convert(spec: Spec, raw: str):
    if spec.kind == "int":
        return int(raw)
    if spec.kind == "float":
        return float(raw)
    if spec.kind == "bool":
        return raw in ("1", "true", "True", "on", "yes")
    return raw


_cache = {"at": 0.0, "values": {}}
TTL = 15


def invalidate():
    _cache["at"] = 0.0


def overrides() -> dict:
    """Saved values from the database, refreshed every few seconds (workers run in other processes)."""
    if time.monotonic() - _cache["at"] < TTL:
        return _cache["values"]
    from studio.models import AppSetting

    values = {}
    try:
        for row in AppSetting.objects.all():
            spec = SPEC_BY_NAME.get(row.key)
            if spec is None:
                continue
            raw = decrypt(row.value) if row.encrypted else row.value
            if raw is None:
                continue
            values[row.key] = convert(spec, raw)
    except Exception:  # noqa: BLE001  (e.g. before migrations run)
        log.debug("Settings table not readable yet", exc_info=True)
        return {}
    _cache.update(at=time.monotonic(), values=values)
    return values


def env_value(name):
    return getattr(settings, _DJANGO_NAME.get(name, name), None)


class _Cfg:
    def __getattr__(self, name):
        saved = overrides()
        if name == "PROVIDER_COST_PER_SECOND":
            costs = dict(settings.PROVIDER_COST_PER_SECOND)
            for key, provider in _COST_KEYS.items():
                if key in saved:
                    costs[provider] = saved[key]
            return costs
        if name == "VEO_API_KEY":
            name = "GEMINI_API_KEY"
        if name in saved and name in SPEC_BY_NAME:
            return saved[name]
        return env_value(name)


cfg = _Cfg()


def save(name: str, value):
    """Store a value (None or "" clears it, so the env var applies again)."""
    from studio.models import AppSetting

    spec = SPEC_BY_NAME[name]
    if value is None or value == "":
        AppSetting.objects.filter(key=name).delete()
    else:
        text = ("true" if value else "false") if spec.kind == "bool" else str(value)
        encrypted = spec.kind == "secret"
        AppSetting.objects.update_or_create(
            key=name, defaults={"value": encrypt(text) if encrypted else text, "encrypted": encrypted})
    invalidate()


KEY_PREFIXES = {"ANTHROPIC_API_KEY": ("sk-ant-",)}
ANTHROPIC_KEY_HELP = "Anthropic keys start with sk-ant-. Create one at console.anthropic.com → API keys."


def key_problem(name: str, value: str):
    """Catch values that can't be keys (e.g. a password the browser autofilled) before saving them."""
    if "•" in value:
        return "That's the masked placeholder, not a key. Paste the full key, or leave the field empty."
    if any(c.isspace() for c in value):
        return "Keys don't contain spaces. Paste just the key."
    prefixes = KEY_PREFIXES.get(name)
    if prefixes and not value.startswith(prefixes):
        return ANTHROPIC_KEY_HELP + " If your browser filled this in, clear it."
    if len(value) < 8:
        return "Too short to be a key."
    return None


def mask(value) -> str:
    if not value:
        return ""
    value = str(value)
    return "••••" + value[-4:] if len(value) > 8 else "••••"
