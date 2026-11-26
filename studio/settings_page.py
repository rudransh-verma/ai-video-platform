"""The web Settings page: channel, voice, schedule, budgets, themes, and every API key."""
from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.forms import modelformset_factory
from django.shortcuts import redirect, render

from studio import conf
from studio.services import captions
from studio.conf import SECTIONS, SPECS, cfg
from studio.models import Character, ChannelConfig, ContentTheme

WEEKDAYS = [(str(i), d) for i, d in enumerate(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"])]

CHANNEL_GROUPS = [
    ("Channel", ["name", "niche", "audience", "tone", "language", "enabled"]),
    ("Format", ["content_format", "skit_seconds", "skit_language", "skit_audio", "caption_script", "skit_keyframes"]),
    ("Look and length", ["style", "visual_style", "target_seconds", "scene_count", "provider_order", "music_volume"]),
    ("Voice", ["elevenlabs_voice_id", "voice_speed", "voice_stability", "voice_similarity", "voice_style",
               "voice_speaker_boost"]),
    ("Schedule", ["schedule_days", "schedule_time"]),
    ("Caption", ["caption_footer", "base_hashtags"]),
    ("Quality gates", ["min_script_score", "min_frame_score"]),
    ("Money and approval", ["per_video_cap_usd", "weekly_cap_usd", "auto_approve_hours"]),
]


class ChannelForm(forms.ModelForm):
    schedule_days = forms.MultipleChoiceField(choices=WEEKDAYS, widget=forms.CheckboxSelectMultiple, required=False,
                                              help_text="Days a new video is made.")

    class Meta:
        model = ChannelConfig
        exclude = ["last_scheduled_on", "caption_style"]
        widgets = {
            "schedule_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "niche": forms.Textarea(attrs={"rows": 2}), "audience": forms.Textarea(attrs={"rows": 2}),
            "tone": forms.Textarea(attrs={"rows": 2}), "visual_style": forms.Textarea(attrs={"rows": 2}),
            "caption_footer": forms.Textarea(attrs={"rows": 2}),
            "voice_speed": forms.NumberInput(attrs={"step": "0.05", "min": "0.7", "max": "1.2"}),
            "voice_stability": forms.NumberInput(attrs={"step": "0.05", "min": "0", "max": "1"}),
            "voice_similarity": forms.NumberInput(attrs={"step": "0.05", "min": "0", "max": "1"}),
            "voice_style": forms.NumberInput(attrs={"step": "0.05", "min": "0", "max": "1"}),
            "music_volume": forms.NumberInput(attrs={"step": "0.02", "min": "0", "max": "1"}),
        }
        labels = {
            "per_video_cap_usd": "Max spend per video (USD)", "weekly_cap_usd": "Max spend per 7 days (USD)",
            "auto_approve_hours": "Auto-approve after (hours)", "elevenlabs_voice_id": "ElevenLabs voice ID",
            "voice_speaker_boost": "Speaker boost", "enabled": "Make videos on schedule",
            "min_script_score": "Minimum script score", "min_frame_score": "Minimum clip score",
            "target_seconds": "Target length (seconds)", "scene_count": "Number of scenes",
            "content_format": "Video format", "skit_seconds": "Skit length (seconds)",
            "skit_language": "Dialogue language", "skit_audio": "Skit voices", "caption_script": "Skit captions",
            "skit_keyframes": "Draw a first frame for each scene",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and not self.is_bound:
            self.initial["schedule_days"] = [str(d) for d in self.instance.schedule_weekdays]

    def clean_schedule_days(self):
        return ",".join(sorted(self.cleaned_data["schedule_days"]))

    def clean(self):
        data = super().clean()
        for name, low, high in [("voice_speed", 0.7, 1.2), ("voice_stability", 0, 1), ("voice_similarity", 0, 1),
                                ("voice_style", 0, 1), ("music_volume", 0, 1)]:
            if data.get(name) is not None and not low <= data[name] <= high:
                self.add_error(name, f"Must be between {low} and {high}.")
        return data


def _field_for(spec):
    kw = {"label": spec.label, "help_text": spec.help, "required": False}
    if spec.kind == "secret":
        # "new-password" stops browsers autofilling your saved login password into a key field.
        return forms.CharField(widget=forms.PasswordInput(render_value=False, attrs={
            "autocomplete": "new-password", "autocapitalize": "off", "spellcheck": "false",
            "data-lpignore": "true", "data-1p-ignore": "true"}), **kw)
    if spec.kind == "bool":
        return forms.BooleanField(**kw)
    if spec.kind == "int":
        return forms.IntegerField(min_value=0, **kw)
    if spec.kind == "float":
        return forms.FloatField(min_value=0, **kw)
    if spec.kind == "choice":
        return forms.ChoiceField(choices=[(c, c) for c in spec.choices], **kw)
    return forms.CharField(**kw)


class KeysForm(forms.Form):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        saved = conf.overrides()
        for spec in SPECS:
            self.fields[spec.name] = _field_for(spec)
            current = getattr(cfg, spec.name)
            if spec.kind == "secret":
                self.fields[spec.name].widget.attrs["placeholder"] = (
                    f"saved {conf.mask(current)} (leave empty to keep)" if current else "not set")
                self.fields[f"clear_{spec.name}"] = forms.BooleanField(required=False, label="Remove")
            elif not self.is_bound:
                self.initial[spec.name] = current
            self.fields[spec.name].origin = "saved here" if spec.name in saved else ("from .env" if current not in (None, "") else "")

    def clean(self):
        data = super().clean()
        for spec in SPECS:
            value = (data.get(spec.name) or "").strip() if spec.kind == "secret" else None
            if not value:
                continue
            data[spec.name] = value
            problem = conf.key_problem(spec.name, value)
            if problem:
                self.add_error(spec.name, problem)
        return data

    def sections(self):
        for key, title in SECTIONS:
            rows = []
            for spec in SPECS:
                if spec.section == key:
                    rows.append((self[spec.name], self[f"clear_{spec.name}"] if spec.kind == "secret" else None,
                                 self.fields[spec.name].origin))
            yield title, rows

    def save(self):
        changed = []
        for spec in SPECS:
            value = self.cleaned_data.get(spec.name)
            if spec.kind == "secret":
                if self.cleaned_data.get(f"clear_{spec.name}"):
                    conf.save(spec.name, None)
                    changed.append(spec.name)
                elif value:
                    conf.save(spec.name, value.strip())
                    changed.append(spec.name)
                continue
            env = conf.env_value(spec.name)
            if spec.kind == "bool":
                env = bool(env)
            if value in (None, "") or value == env:
                if spec.name in conf.overrides():
                    conf.save(spec.name, None)  # same as .env again: drop the override
                continue
            if getattr(cfg, spec.name) != value:
                changed.append(spec.name)
            conf.save(spec.name, value)
        return changed


class CharacterForm(forms.ModelForm):
    image = forms.FileField(required=False, label="Reference picture",
                            help_text="Upload a picture (PNG/JPG/WebP), or save and press Draw picture to have one made.")

    class Meta:
        model = Character
        fields = ["name", "kind", "look", "personality", "voice_id", "active"]
        widgets = {"look": forms.Textarea(attrs={"rows": 3}), "personality": forms.Textarea(attrs={"rows": 3})}
        labels = {"kind": "What they are", "look": "Look", "voice_id": "ElevenLabs voice ID"}

    def clean_image(self):
        upload = self.cleaned_data.get("image")
        if not upload:
            return None
        if upload.size > 10 * 1024 * 1024:
            raise forms.ValidationError("Pictures up to 10 MB, please.")
        try:
            return to_png(upload.read())
        except ValueError:
            raise forms.ValidationError("That file isn't a picture I can read. Try a PNG or JPG.") from None


def to_png(data: bytes) -> bytes:
    """Any picture to a PNG no bigger than 1536 px (what the video models expect), using ffmpeg."""
    import subprocess

    proc = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-frames:v", "1",
                           "-vf", "scale='min(1536,iw)':-2", "-f", "image2", "-c:v", "png", "pipe:1"],
                          input=data, capture_output=True)
    if proc.returncode != 0 or not proc.stdout:
        raise ValueError("not an image")
    return proc.stdout


def _store_character_image(character, png: bytes):
    from studio.services import storage

    character.image_key = storage.upload_bytes(png, f"characters/{character.pk}.png", "image/png")
    character.save(update_fields=["image_key"])


def _characters_post(request):
    from studio.services import images

    action = request.POST.get("action", "save")
    character = Character.objects.filter(pk=request.POST.get("id") or None).first()
    if action == "delete" and character:
        character.delete()
        messages.success(request, f"Deleted {character.name}.")
        return redirect(f"{request.path}?tab=characters"), None
    if action == "draw" and character:
        try:
            _store_character_image(character, images.character_portrait(character))
            messages.success(request, f"Drew a new picture of {character.name}. Not right? Edit the look and draw again.")
        except Exception as e:  # noqa: BLE001
            messages.error(request, f"Couldn't draw the picture: {e}")
        return redirect(f"{request.path}?tab=characters&char={character.pk}"), None
    form = CharacterForm(request.POST, request.FILES, instance=character)
    if not form.is_valid():
        return None, form
    character = form.save()
    if form.cleaned_data.get("image"):
        _store_character_image(character, form.cleaned_data["image"])
    messages.success(request, f"Saved {character.name}.")
    return redirect(f"{request.path}?tab=characters&char={character.pk}"), None


ThemeFormSet = modelformset_factory(ContentTheme, fields=["title", "description", "weight", "active"], extra=2,
                                    can_delete=True,
                                    widgets={"description": forms.Textarea(attrs={"rows": 1})})


@staff_member_required
def settings_view(request):
    config = ChannelConfig.get()
    tab = request.GET.get("tab", "channel")
    if request.method == "POST":
        tab = request.POST.get("tab", tab)
        if tab == "channel":
            form = ChannelForm(request.POST, instance=config)
            if form.is_valid():
                form.save()
                messages.success(request, "Channel settings saved.")
                return redirect(f"{request.path}?tab=channel")
        elif tab == "keys":
            keys = KeysForm(request.POST)
            if keys.is_valid():
                changed = keys.save()
                if any(n.startswith("TELEGRAM_") for n in changed) and cfg.TELEGRAM_BOT_TOKEN:
                    _connect_webhook(request, quiet=True)
                messages.success(request, f"Saved {len(changed)} change(s)." if changed else "Nothing changed.")
                return redirect(f"{request.path}?tab=keys")
        elif tab == "themes":
            themes = ThemeFormSet(request.POST, queryset=ContentTheme.objects.order_by("id"))
            if themes.is_valid():
                themes.save()
                messages.success(request, "Topics saved.")
                return redirect(f"{request.path}?tab=themes")
        elif tab == "subtitles":
            config.caption_style = captions.from_form(request.POST)
            config.save(update_fields=["caption_style"])
            messages.success(request, "Subtitle style saved. New videos use it; use Re-render captions on a "
                                      "video's page to apply it to one that's already made.")
            return redirect(f"{request.path}?tab=subtitles")
        elif tab == "characters":
            response, char_form = _characters_post(request)
            if response:
                return response
        elif tab == "webhook":
            _connect_webhook(request)
            return redirect(f"{request.path}?tab=keys")
    form = locals().get("form") or ChannelForm(instance=config)
    keys = locals().get("keys") or KeysForm()
    themes = locals().get("themes") or ThemeFormSet(queryset=ContentTheme.objects.order_by("id"))
    groups = [(title, [form[f] for f in names]) for title, names in CHANNEL_GROUPS]
    editing = Character.objects.filter(pk=request.GET.get("char") or None).first()
    char_form = locals().get("char_form") or CharacterForm(instance=editing)
    checks = None
    if tab == "status":
        from studio.services.health import run_checks

        checks = run_checks()
    return render(request, "studio/settings.html", {
        "tab": tab, "form": form, "groups": groups, "keys": keys, "themes": themes, "checks": checks,
        "time_zone": settings.TIME_ZONE, "characters": Character.objects.all(), "char_form": char_form,
        "editing": char_form.instance if char_form.instance.pk else None, "skit_on": config.content_format == "skit",
        **(_subtitles_context(config) if tab == "subtitles" else {}),
    })


def _sample_clip():
    """A finished scene clip (no captions burned in) to preview subtitles on, newest first."""
    from studio.models import Scene

    return Scene.objects.filter(status=Scene.Status.READY).exclude(clip_key="").order_by("-updated_at").first()


def _subtitles_context(config):
    import json

    from studio.services import storage

    scene = _sample_clip()
    try:
        clip_url = storage.playback_url(scene.clip_key) if scene else ""
    except Exception:  # noqa: BLE001
        clip_url = ""
    sample = "devanagari" if config.caption_script == "devanagari" else (
        "hinglish" if config.content_format == "skit" else "english")
    return {"style": captions.clean(config.caption_style), "fonts": captions.FONTS, "clip_url": clip_url,
            "samples_json": json.dumps(captions.SAMPLES, ensure_ascii=False), "sample": sample,
            "defaults_json": json.dumps(captions.DEFAULTS)}


@staff_member_required
def subtitle_preview(request):
    """Render one frame with the submitted (unsaved) style through the real subtitle engine."""
    import tempfile
    from pathlib import Path

    from django.http import HttpResponse, HttpResponseBadRequest

    from studio.services import media, storage

    if request.method != "POST":
        return HttpResponseBadRequest("POST only")
    style = captions.from_form(request.POST)
    text = (request.POST.get("text") or captions.SAMPLES["english"])[:200]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        background = None
        scene = _sample_clip()
        if scene:
            try:
                background = storage.download(scene.clip_key, tmp / "clip.mp4")
            except Exception:  # noqa: BLE001
                background = None
        try:
            out = media.preview_frame(style, text, tmp / "preview.jpg", background=background)
        except media.MediaError as e:
            return HttpResponse(str(e), status=500, content_type="text/plain")
        return HttpResponse(out.read_bytes(), content_type="image/jpeg")


def _connect_webhook(request, quiet=False):
    from studio.services import telegram

    base = settings.PUBLIC_BASE_URL or request.build_absolute_uri("/").rstrip("/")
    if not base.startswith("https://"):
        if not quiet:
            messages.warning(request, "Telegram needs an https address. On your own computer, run "
                                      "`python manage.py telegram_poll` instead.")
        return
    try:
        telegram.set_webhook(f"{base}/telegram/webhook/{cfg.TELEGRAM_WEBHOOK_SECRET}/")
        messages.success(request, "Telegram bot connected. Send /help to it to test.")
    except Exception as e:  # noqa: BLE001
        messages.error(request, f"Couldn't connect Telegram: {e}")


PREVIEW_FONTS = {"DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSerif.ttf", "DejaVuSerif-Bold.ttf"}


@staff_member_required
def subtitle_font(request, name):
    """The server's DejaVu fonts, so the live preview uses the exact font the videos are rendered with."""
    from pathlib import Path

    from django.http import FileResponse, Http404

    path = Path(settings.FONT_PATH).parent / name
    if name not in PREVIEW_FONTS or not path.is_file():
        raise Http404("font not found")
    response = FileResponse(path.open("rb"), content_type="font/ttf")
    response["Cache-Control"] = "private, max-age=86400"
    return response
