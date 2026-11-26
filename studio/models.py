import datetime
from datetime import timedelta
from decimal import Decimal

from django.db import models
from django.db.models import Sum
from django.utils import timezone


STOCK_PROVIDERS = ("pixabay", "pexels")  # free stock footage, tried in this order


class VideoStyle(models.TextChoices):
    GENERATIVE = "generative", "Faceless explainer, AI-generated clips"
    STOCK = "stock", "Faceless explainer, stock footage (cheap)"
    HYBRID = "hybrid", "Stock footage first, AI clips when stock is weak"


class ContentFormat(models.TextChoices):
    EXPLAINER = "explainer", "Faceless explainer (narration over footage)"
    SKIT = "skit", "Character skit (Hindi/Hinglish comedy with your characters)"


class SkitAudio(models.TextChoices):
    ELEVENLABS = "elevenlabs", "ElevenLabs voice per character (recommended)"
    VEO_NATIVE = "veo_native", "Veo's own generated audio and speech (experimental)"


class CaptionScript(models.TextChoices):
    DEVANAGARI = "devanagari", "Hindi in Devanagari (नमस्ते)"
    HINGLISH = "hinglish", "Hinglish in Roman letters (namaste)"
    NONE = "none", "No captions"


class ChannelConfig(models.Model):
    """Singleton with everything that shapes the channel. Edit it in Django admin."""

    name = models.CharField(max_length=120, default="My channel")
    niche = models.CharField(max_length=300, default="Surprising science and history facts")
    audience = models.CharField(max_length=300, default="Curious adults, 18-35, scrolling Reels")
    tone = models.CharField(max_length=200, default="Energetic, clear, a little witty. No clickbait lies.")
    language = models.CharField(max_length=40, default="English")
    style = models.CharField(max_length=20, choices=VideoStyle.choices, default=VideoStyle.GENERATIVE)
    visual_style = models.CharField(
        max_length=300, default="Cinematic, vivid colour, shallow depth of field, vertical 9:16 framing"
    )
    target_seconds = models.PositiveIntegerField(default=30)
    scene_count = models.PositiveIntegerField(default=6)
    provider_order = models.CharField(
        max_length=200, default="veo,kling,runway,luma",
        help_text="Comma-separated video providers in fallback order. Options: veo, kling, runway, luma, pixabay, pexels.",
    )
    elevenlabs_voice_id = models.CharField(max_length=80, default="21m00Tcm4TlvDq8EAFHz")
    voice_speed = models.FloatField(default=1.0, help_text="0.7 (slow) to 1.2 (fast).")
    voice_stability = models.FloatField(default=0.45, help_text="0-1. Lower is more expressive, higher more even.")
    voice_similarity = models.FloatField(default=0.8, help_text="0-1. How closely to match the original voice.")
    voice_style = models.FloatField(default=0.3, help_text="0-1. Style exaggeration. Keep low for clarity.")
    voice_speaker_boost = models.BooleanField(default=True)
    schedule_days = models.CharField(
        max_length=20, default="0,2,4", help_text="Weekdays to make a video, 0=Monday ... 6=Sunday, comma-separated.")
    schedule_time = models.TimeField(default=datetime.time(9, 0), help_text="Local time to start making the video.")
    last_scheduled_on = models.DateField(null=True, blank=True)
    music_volume = models.FloatField(default=0.12)
    caption_footer = models.TextField(blank=True, default="", help_text="Appended to every Instagram caption.")
    base_hashtags = models.CharField(max_length=300, blank=True, default="")
    min_script_score = models.PositiveIntegerField(default=7, help_text="Claude self-review score (1-10) needed.")
    min_frame_score = models.PositiveIntegerField(default=6, help_text="Claude frame QA score (1-10) needed.")
    per_video_cap_usd = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("15.00"))
    weekly_cap_usd = models.DecimalField(max_digits=8, decimal_places=2, default=Decimal("40.00"))
    auto_approve_hours = models.PositiveIntegerField(
        default=0, help_text="Publish automatically if nobody answers within this many hours. 0 = never."
    )
    enabled = models.BooleanField(default=True, help_text="Turn off to stop scheduled videos.")
    content_format = models.CharField(max_length=20, choices=ContentFormat.choices, default=ContentFormat.EXPLAINER)
    skit_seconds = models.PositiveIntegerField(default=20, help_text="Target skit length, 15-25 works best.")
    skit_language = models.CharField(max_length=100, default="Hinglish (Hindi with everyday English words)",
                                     help_text="How the characters talk.")
    skit_audio = models.CharField(max_length=20, choices=SkitAudio.choices, default=SkitAudio.ELEVENLABS)
    caption_script = models.CharField(max_length=20, choices=CaptionScript.choices, default=CaptionScript.HINGLISH)
    caption_style = models.JSONField(default=dict, blank=True,
                                     help_text="Subtitle look, edited on Settings → Subtitles.")
    skit_keyframes = models.BooleanField(
        default=True, help_text="Draw each scene's first frame with your character in it before animating "
                                "(more consistent; about $0.04 per scene). Off = every scene starts from the reference image.")

    class Meta:
        verbose_name = "Channel settings"
        verbose_name_plural = "Channel settings"

    def __str__(self):
        return self.name

    @classmethod
    def get(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @property
    def schedule_weekdays(self):
        return sorted({int(d) for d in self.schedule_days.split(",") if d.strip().isdigit() and int(d) < 7})

    @property
    def providers(self):
        if self.content_format == ContentFormat.SKIT:  # skits are always fully AI-generated
            return [p.strip() for p in self.provider_order.split(",") if p.strip() and p.strip() not in STOCK_PROVIDERS]
        if self.style == VideoStyle.STOCK:
            return list(STOCK_PROVIDERS)
        order = [p.strip() for p in self.provider_order.split(",") if p.strip()]
        if self.style == VideoStyle.HYBRID:
            return list(STOCK_PROVIDERS) + [p for p in order if p not in STOCK_PROVIDERS]
        return order


class Character(models.Model):
    """A recurring character for skits: an animal, a person, an object with a personality, anything."""

    name = models.CharField(max_length=80)
    kind = models.CharField(max_length=120, blank=True, help_text="e.g. tiger, grandmother, talking auto-rickshaw")
    look = models.TextField(help_text="What they look like, in detail: body, face, clothes, colours, art style.")
    personality = models.TextField(help_text="How they behave and talk: attitude, catchphrases, quirks.")
    voice_id = models.CharField(max_length=80, blank=True, help_text="ElevenLabs voice ID. Empty = channel voice.")
    image_key = models.CharField(max_length=500, blank=True, help_text="Reference image in storage.")
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    @property
    def image_url(self):
        if not self.image_key:
            return ""
        from studio.services import storage

        try:
            return storage.playback_url(self.image_key)
        except Exception:  # noqa: BLE001
            return ""

    def brief(self):
        return f"{self.name} ({self.kind or 'character'}). Looks: {self.look} Personality: {self.personality}"


class ContentTheme(models.Model):
    """Topics Claude rotates through. Weight makes a theme come up more often."""

    title = models.CharField(max_length=200)
    description = models.TextField(blank=True)
    weight = models.PositiveIntegerField(default=1)
    active = models.BooleanField(default=True)

    def __str__(self):
        return self.title


class Video(models.Model):
    class Status(models.TextChoices):
        PLANNED = "planned"
        SCRIPTING = "scripting"
        GENERATING = "generating"
        ASSEMBLING = "assembling"
        AWAITING_APPROVAL = "awaiting_approval"
        APPROVED = "approved"
        PUBLISHING = "publishing"
        PUBLISHED = "published"
        REJECTED = "rejected"
        PAUSED_BUDGET = "paused_budget"
        FAILED = "failed"

    status = models.CharField(max_length=30, choices=Status.choices, default=Status.PLANNED, db_index=True)
    theme = models.ForeignKey(ContentTheme, null=True, blank=True, on_delete=models.SET_NULL)
    style = models.CharField(max_length=20, choices=VideoStyle.choices, default=VideoStyle.GENERATIVE)
    content_format = models.CharField(max_length=20, choices=ContentFormat.choices, default=ContentFormat.EXPLAINER)
    characters = models.ManyToManyField(Character, blank=True, related_name="videos")
    topic = models.CharField(max_length=300, blank=True)
    title = models.CharField(max_length=300, blank=True)
    hook = models.TextField(blank=True)
    script = models.JSONField(default=dict, blank=True)
    caption = models.TextField(blank=True)
    hashtags = models.JSONField(default=list, blank=True)
    script_score = models.IntegerField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)
    feedback = models.TextField(blank=True, help_text="Your notes from rejections, newest last.")

    voiceover_key = models.CharField(max_length=500, blank=True)
    voiceover_alignment = models.JSONField(default=dict, blank=True)
    voiceover_ready = models.BooleanField(default=False)

    final_key = models.CharField(max_length=500, blank=True)
    final_url = models.URLField(max_length=1000, blank=True)
    duration_seconds = models.FloatField(null=True, blank=True)

    telegram_message_id = models.BigIntegerField(null=True, blank=True)
    approval_requested_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)

    instagram_container_id = models.CharField(max_length=100, blank=True)
    instagram_media_id = models.CharField(max_length=100, blank=True)
    instagram_permalink = models.URLField(max_length=500, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)

    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"#{self.pk} {self.title or self.topic or '(untitled)'}"

    @property
    def spent_usd(self):
        return self.costs.aggregate(t=Sum("amount_usd"))["t"] or Decimal("0")

    @property
    def playback_url(self):
        """URL for watching the final video, built fresh (presigned links expire, hosts change)."""
        if not self.final_key:
            return self.final_url
        from studio.services import storage

        try:
            return storage.playback_url(self.final_key)
        except Exception:  # noqa: BLE001
            return self.final_url

    def full_caption(self, config=None):
        config = config or ChannelConfig.get()
        tags = list(self.hashtags or [])
        tags += [t for t in config.base_hashtags.split() if t]
        seen, ordered = set(), []
        for t in tags:
            t = t if t.startswith("#") else f"#{t}"
            if t.lower() not in seen:
                seen.add(t.lower())
                ordered.append(t)
        parts = [self.caption.strip()]
        if config.caption_footer.strip():
            parts.append(config.caption_footer.strip())
        if ordered:
            parts.append(" ".join(ordered[:25]))  # Instagram allows at most 30
        return "\n\n".join(p for p in parts if p)[:2200]


class Scene(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending"
        SUBMITTED = "submitted"
        READY = "ready"
        FAILED = "failed"

    video = models.ForeignKey(Video, related_name="scenes", on_delete=models.CASCADE)
    index = models.PositiveIntegerField()
    narration = models.TextField()
    visual_prompt = models.TextField()
    stock_query = models.CharField(max_length=200, blank=True)
    on_screen_text = models.CharField(max_length=200, blank=True)
    target_seconds = models.FloatField(default=5)
    lines = models.JSONField(default=list, blank=True,
                             help_text="Skit dialogue: [{character, devanagari, roman, emotion}]")
    keyframe_key = models.CharField(max_length=500, blank=True)

    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)
    provider = models.CharField(max_length=30, blank=True)
    external_job_id = models.CharField(max_length=300, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    provider_failures = models.JSONField(default=dict, blank=True)
    clip_key = models.CharField(max_length=500, blank=True)
    qa_score = models.IntegerField(null=True, blank=True)
    qa_notes = models.TextField(blank=True)
    error = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["video", "index"]
        unique_together = [("video", "index")]

    def __str__(self):
        return f"Video {self.video_id} scene {self.index}"


class CostEntry(models.Model):
    video = models.ForeignKey(Video, related_name="costs", null=True, on_delete=models.SET_NULL)
    service = models.CharField(max_length=40)
    description = models.CharField(max_length=300, blank=True)
    amount_usd = models.DecimalField(max_digits=10, decimal_places=4)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name_plural = "Cost entries"

    @classmethod
    def spent_last_7_days(cls):
        since = timezone.now() - timedelta(days=7)
        return cls.objects.filter(created_at__gte=since).aggregate(t=Sum("amount_usd"))["t"] or Decimal("0")


class TelegramState(models.Model):
    """Remembers that we're waiting for a rejection note from the user."""

    chat_id = models.CharField(max_length=50, unique=True)
    awaiting_note_for = models.ForeignKey(Video, null=True, blank=True, on_delete=models.SET_NULL)
    prompt_message_id = models.BigIntegerField(null=True, blank=True)


class AppSetting(models.Model):
    """A value saved on the Settings page. Secrets are encrypted (see studio/conf.py)."""

    key = models.CharField(max_length=80, unique=True)
    value = models.TextField()
    encrypted = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.key
