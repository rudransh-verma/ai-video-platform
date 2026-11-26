"""The pipeline as Celery tasks. Every step stores its state in Postgres, so a crashed worker can
pick up where it left off (the watchdog task re-kicks anything stuck)."""
import logging
import random
import shutil
import time
from datetime import timedelta
from pathlib import Path

from celery import shared_task
from django.conf import settings

from studio.conf import cfg
from django.db import transaction
from django.utils import timezone

from studio.models import Character, ChannelConfig, ContentFormat, ContentTheme, Scene, SkitAudio, Video
from studio.services import budget, images, instagram, llm, media, storage, telegram, voice
from studio.services.budget import BudgetExceeded
from studio.services.providers import registry
from studio.services.providers.base import ProviderError

log = logging.getLogger(__name__)
S = Video.Status
ACTIVE = [S.PLANNED, S.SCRIPTING, S.GENERATING, S.ASSEMBLING]


def workdir(video) -> Path:
    path = Path(settings.WORK_DIR) / f"video_{video.pk}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def set_status(video, status, error=""):
    video.status = status
    video.error = error
    video.save(update_fields=["status", "error", "updated_at"])


def pause_for_budget(video, reason: str):
    set_status(video, S.PAUSED_BUDGET, reason)
    telegram.notify(f"⏸ Paused #{video.pk}: {reason}\nRaise the cap in admin, then use the Resume action.")


def fail(video, reason: str):
    set_status(video, S.FAILED, reason[:4000])
    telegram.notify(f"❌ Video #{video.pk} failed: {reason[:500]}")


def guarded(task, video, fn, max_retries=3):
    """Run a step: budget problems pause the video, other errors retry with backoff, then fail it."""
    try:
        return fn()
    except BudgetExceeded as e:
        pause_for_budget(video, str(e))
    except Exception as e:  # noqa: BLE001
        log.exception("Step %s failed for video %s", task.name, video.pk)
        if getattr(e, "status_code", None) in (401, 403):  # bad key: retrying won't help
            return fail(video, f"{task.name}: {e}. Check the key on Settings → Check connections.")
        if task.request.retries < max_retries and not task.request.is_eager:
            raise task.retry(exc=e, countdown=60 * 2 ** task.request.retries, max_retries=max_retries)
        fail(video, f"{task.name}: {e}")


# ---------------------------------------------------------------- start / script

def start_video(theme_id=None) -> Video:
    config = ChannelConfig.get()
    video = Video.objects.create(style=config.style, theme_id=theme_id, content_format=config.content_format)
    write_script.delay(video.pk)
    return video


@shared_task
def scheduled_create_video():
    config = ChannelConfig.get()
    if not config.enabled:
        return None
    return start_video().pk


@shared_task
def schedule_tick(now=None):
    """Runs every few minutes. Starts today's video once the scheduled day and time have come.
    The schedule is edited on the Settings page."""
    now = timezone.localtime(now)
    with transaction.atomic():
        config = ChannelConfig.objects.select_for_update().get(pk=ChannelConfig.get().pk)
        due = (config.enabled and now.weekday() in config.schedule_weekdays
               and now.time() >= config.schedule_time and config.last_scheduled_on != now.date())
        if not due:
            return None
        config.last_scheduled_on = now.date()
        config.save(update_fields=["last_scheduled_on"])
    return start_video().pk


def pick_theme():
    themes = list(ContentTheme.objects.filter(active=True))
    if not themes:
        return None
    return random.choices(themes, weights=[max(1, t.weight) for t in themes])[0]


def _apply_plan(video, plan, review=None):
    video.topic, video.title, video.hook = plan.topic[:300], plan.title[:300], plan.hook
    video.caption, video.hashtags = plan.caption, plan.hashtags
    video.script = plan.model_dump()
    if review is not None:
        video.script_score = review.score
    video.save()


@shared_task(bind=True)
def write_script(self, video_id):
    video = Video.objects.get(pk=video_id)
    config = ChannelConfig.get()

    def step():
        set_status(video, S.SCRIPTING)
        budget.check(video, settings.COST_CLAUDE_PER_CALL * 2 * (1 + cfg.CLAUDE_MAX_REWRITES))
        if video.theme is None:
            video.theme = pick_theme()
        recent = list(Video.objects.exclude(pk=video.pk).exclude(topic="").values_list("topic", flat=True)[:30])
        if video.content_format == ContentFormat.SKIT:
            return _write_skit(video, config, recent)
        plan, review = llm.write_script(config, video.theme, recent, video=video, feedback=video.feedback)
        _apply_plan(video, plan, review)
        video.scenes.all().delete()
        for i, sp in enumerate(plan.scenes):
            Scene.objects.create(video=video, index=i, narration=sp.narration, visual_prompt=sp.visual_prompt,
                                 stock_query=sp.stock_query, on_screen_text=sp.on_screen_text,
                                 target_seconds=max(2.0, min(10.0, sp.seconds)))
        video.voiceover_ready = False
        video.save(update_fields=["theme", "voiceover_ready"])
        dispatch_generation(video)

    guarded(self, video, step)


def _skit_scene(sp, video, index) -> Scene:
    lines = [line.model_dump() for line in sp.lines]
    return Scene(video=video, index=index, narration=_line_text(lines), visual_prompt=sp.visual_prompt,
                 lines=lines, target_seconds=max(3.0, min(8.0, sp.seconds)))


def _line_text(lines) -> str:
    return "\n".join(f"{l.get('character', '')}: {l.get('roman') or l.get('devanagari', '')}" for l in lines)


def _write_skit(video, config, recent):
    cast = list(Character.objects.filter(active=True))
    if not cast:
        return fail(video, "Character skit mode needs at least one active character. Add one on Settings → Characters.")
    plan, review = llm.write_skit(config, cast, video.theme, recent, video=video, feedback=video.feedback)
    _apply_plan(video, plan, review)
    video.scenes.all().delete()
    for i, sp in enumerate(plan.scenes):
        _skit_scene(sp, video, i).save()
    used = {n for sp in plan.scenes for n in sp.characters} | {l.character for sp in plan.scenes for l in sp.lines}
    video.characters.set([c for c in cast if c.name in used] or cast[:1])
    video.voiceover_ready = False
    video.save(update_fields=["theme", "voiceover_ready"])
    dispatch_generation(video)


def _voice_first(video) -> bool:
    """ElevenLabs skits voice the dialogue first, so each clip can be made as long as its lines."""
    return (video.content_format == ContentFormat.SKIT and not video.voiceover_ready
            and ChannelConfig.get().skit_audio == SkitAudio.ELEVENLABS)


def dispatch_generation(video):
    set_status(video, S.GENERATING)
    if not video.voiceover_ready:
        generate_voiceover.delay(video.pk)
    if _voice_first(video):
        return  # generate_voiceover dispatches the scenes when the voice is ready
    for scene in video.scenes.exclude(status=Scene.Status.READY):
        generate_scene.delay(scene.pk)
    maybe_assemble.delay(video.pk)


# ---------------------------------------------------------------- voice

@shared_task(bind=True)
def generate_voiceover(self, video_id):
    video = Video.objects.get(pk=video_id)
    config = ChannelConfig.get()

    def step():
        if video.content_format == ContentFormat.SKIT:
            return _skit_voice(video, config)
        text = " ".join(s.narration.strip() for s in video.scenes.order_by("index"))
        dest = workdir(video) / f"voice_r{video.revision}.mp3"
        alignment = voice.synthesize(text, config, dest, video=video)
        video.voiceover_key = storage.upload(dest, f"voice/{video.pk}/r{video.revision}.mp3", "audio/mpeg")
        video.voiceover_alignment = alignment
        video.voiceover_ready = True
        video.save(update_fields=["voiceover_key", "voiceover_alignment", "voiceover_ready"])
        maybe_assemble.delay(video.pk)

    guarded(self, video, step)


def _skit_voice(video, config):
    scenes = list(video.scenes.order_by("index"))
    if config.skit_audio == SkitAudio.VEO_NATIVE:  # the clips bring their own speech
        video.voiceover_key, video.voiceover_alignment, video.voiceover_ready = "", {}, True
        video.save(update_fields=["voiceover_key", "voiceover_alignment", "voiceover_ready"])
        return maybe_assemble.delay(video.pk)
    voices = {c.name: c.voice_id for c in Character.objects.all() if c.voice_id}
    dest = workdir(video) / f"voice_r{video.revision}.mp3"
    timing = voice.synthesize_dialogue([(s.target_seconds, s.lines) for s in scenes], config, voices, dest, video=video)
    video.voiceover_key = storage.upload(dest, f"voice/{video.pk}/r{video.revision}.mp3", "audio/mpeg")
    video.voiceover_alignment = timing
    video.voiceover_ready = True
    video.save(update_fields=["voiceover_key", "voiceover_alignment", "voiceover_ready"])
    for s, seconds in zip(scenes, timing["scene_durations"]):
        if s.status != Scene.Status.READY:
            s.target_seconds = seconds
            s.save(update_fields=["target_seconds"])
    dispatch_generation(video)


# ---------------------------------------------------------------- scenes

def scene_characters(scene) -> list:
    """The characters on screen in a skit scene (from the script), as Character rows."""
    video = scene.video
    planned = ((video.script or {}).get("scenes") or [])
    names = planned[scene.index].get("characters", []) if scene.index < len(planned) else []
    names = list(dict.fromkeys(list(names) + [l.get("character") for l in scene.lines or []]))
    cast = {c.name: c for c in Character.objects.filter(name__in=[n for n in names if n])}
    found = [cast[n] for n in names if n in cast]
    return found or list(video.characters.all()[:1])


def character_image(character, video=None) -> bytes:
    """The character's reference picture; drawn once (and saved) if there isn't one yet."""
    if character.image_key:
        return storage.read_bytes(character.image_key)
    png = images.character_portrait(character)
    key = f"characters/{character.pk}.png"
    character.image_key = storage.upload_bytes(png, key, "image/png")
    character.save(update_fields=["image_key"])
    return png


def skit_start_image(scene, config) -> bytes:
    """The first frame the video model animates: a keyframe with the cast in this scene's setting
    (cached on the scene), or the character's reference picture."""
    video = scene.video
    if scene.keyframe_key:
        return storage.read_bytes(scene.keyframe_key)
    refs = [(c.name, character_image(c, video)) for c in scene_characters(scene)]
    if not refs:
        raise images.ImageError("this skit has no characters with pictures")
    if not config.skit_keyframes:
        return refs[0][1]
    try:
        png = images.scene_keyframe(scene.visual_prompt, refs, config.visual_style, video=video)
    except BudgetExceeded:
        raise
    except Exception as e:  # noqa: BLE001  (a missing keyframe shouldn't stop the video)
        log.warning("Keyframe failed for scene %s, using the reference picture: %s", scene.pk, e)
        return refs[0][1]
    scene.keyframe_key = storage.upload_bytes(
        png, f"keyframes/{video.pk}/r{video.revision}_scene_{scene.index:02d}.png", "image/png")
    scene.save(update_fields=["keyframe_key"])
    return png


def skit_prompt(scene, config) -> str:
    prompt = f"{scene.visual_prompt} Style: {config.visual_style}."
    if config.skit_audio == SkitAudio.VEO_NATIVE and scene.lines:
        said = " ".join(f'{l.get("character")} says ({l.get("emotion", "")}): "{l.get("devanagari") or l.get("roman")}"'
                        for l in scene.lines)
        return f"{prompt} Spoken dialogue in Hindi, lip-synced: {said} No background music."
    talking = ", ".join(dict.fromkeys(l.get("character", "") for l in scene.lines or [])) or "the characters"
    return f"{prompt} {talking} talk expressively to each other, with natural mouth movement."


def _next_provider(scene, config):
    tried = scene.provider_failures or {}
    need_image = scene.video.content_format == ContentFormat.SKIT
    for provider in registry.chain(config.providers, need_image=need_image):
        if tried.get(provider.name, 0) < 2:  # each provider gets two goes per scene
            return provider
    return None


@shared_task(bind=True)
def generate_scene(self, scene_id):
    scene = Scene.objects.select_related("video").get(pk=scene_id)
    video = scene.video
    if scene.status != Scene.Status.PENDING or video.status != S.GENERATING:
        return
    config = ChannelConfig.get()
    if scene.attempts >= cfg.SCENE_MAX_ATTEMPTS:
        scene.status = Scene.Status.FAILED
        scene.save(update_fields=["status"])
        return fail(video, f"Scene {scene.index + 1} failed after {scene.attempts} attempts: {scene.error}")
    provider = _next_provider(scene, config)
    if provider is None:
        scene.status = Scene.Status.FAILED
        scene.save(update_fields=["status"])
        hint = (" Skits need an AI provider that animates a picture (Veo, Kling, Runway)."
                if video.content_format == ContentFormat.SKIT else "")
        return fail(video, f"Scene {scene.index + 1}: no video provider left to try ({scene.error}). "
                           f"Check API keys and provider_order.{hint}")
    # Claim the scene so two workers never submit the same one.
    claimed = Scene.objects.filter(pk=scene.pk, status=Scene.Status.PENDING).update(
        status=Scene.Status.SUBMITTED, submitted_at=timezone.now(), external_job_id="")
    if not claimed:
        return
    try:
        cost = provider.cost(scene.target_seconds)
        budget.check(video, cost)
        if video.content_format == ContentFormat.SKIT:
            job_id = provider.submit(skit_prompt(scene, config), scene.target_seconds,
                                     image=skit_start_image(scene, config))
        else:
            job_id = provider.submit(scene.visual_prompt, scene.target_seconds, query=scene.stock_query)
    except BudgetExceeded as e:
        return pause_for_budget(video, str(e))
    except (ProviderError, Exception) as e:  # noqa: BLE001
        log.warning("Submit to %s failed for scene %s: %s", provider.name, scene.pk, e)
        return scene_attempt_failed(scene, provider.name, f"{provider.name} submit: {e}")
    budget.record(video, provider.name, cost, f"scene {scene.index + 1}")
    scene.status, scene.provider, scene.external_job_id = Scene.Status.SUBMITTED, provider.name, job_id
    scene.submitted_at = timezone.now()
    scene.attempts += 1
    scene.save()
    poll_scene.apply_async((scene.pk,), countdown=0 if provider.name in ("pexels", "fake") else settings.SCENE_POLL_SECONDS)


def scene_attempt_failed(scene, provider_name, reason, count_against_provider=True):
    if count_against_provider:
        failures = dict(scene.provider_failures or {})
        failures[provider_name] = failures.get(provider_name, 0) + 1
        scene.provider_failures = failures
    scene.status, scene.error, scene.external_job_id = Scene.Status.PENDING, reason[:2000], ""
    scene.save()
    generate_scene.apply_async((scene.pk,), countdown=15)


@shared_task(bind=True, max_retries=None)
def poll_scene(self, scene_id):
    scene = Scene.objects.select_related("video").get(pk=scene_id)
    video = scene.video
    if scene.status != Scene.Status.SUBMITTED or video.status != S.GENERATING:
        return
    provider = registry.get(scene.provider or "fake")
    try:
        status = provider.poll(scene.external_job_id) if scene.external_job_id else None
    except Exception as e:  # noqa: BLE001  (network blip: just poll again)
        log.warning("Poll failed for scene %s: %s", scene.pk, e)
        status = None
    elapsed = (timezone.now() - scene.submitted_at).total_seconds() if scene.submitted_at else 0
    if status is None or status.state == "pending":
        if elapsed > settings.SCENE_POLL_TIMEOUT_SECONDS:
            return scene_attempt_failed(scene, provider.name, f"{provider.name} timed out after {elapsed:.0f}s")
        poll_scene.apply_async((scene.pk,), countdown=settings.SCENE_POLL_SECONDS)
        return
    if status.state == "failed":
        return scene_attempt_failed(scene, provider.name, f"{provider.name}: {status.error}")
    check_and_store_clip(scene, provider, status)


class _SkipQA(Exception):
    pass


def check_and_store_clip(scene, provider, status):
    video = scene.video
    config = ChannelConfig.get()
    path = workdir(video) / f"r{video.revision}_scene_{scene.index:02d}_try{scene.attempts}.mp4"
    try:
        provider.download(status, path)
    except Exception as e:  # noqa: BLE001
        return scene_attempt_failed(scene, provider.name, f"download failed: {e}")
    check = media.validate_clip(path, allow_landscape=getattr(provider, "stock", False))
    if not check.ok:
        return scene_attempt_failed(scene, provider.name, "validation: " + "; ".join(check.problems))

    last_chance = scene.attempts >= cfg.SCENE_MAX_ATTEMPTS
    try:
        if not cfg.FRAME_QA_ENABLED:
            raise _SkipQA("frame QA turned off")
        budget.check(video, settings.COST_CLAUDE_PER_CALL)
        brief = ("; ".join(c.brief() for c in scene_characters(scene))
                 if video.content_format == ContentFormat.SKIT else "")
        qa = llm.judge_frames([media.contact_sheet(path)], scene.visual_prompt, config, video=video,
                              characters_brief=brief)
        scene.qa_score, scene.qa_notes = qa.score, "; ".join(qa.problems)
        if qa.score < config.min_frame_score and not last_chance:
            # Not the provider's fault as such: rewrite the prompt and try again.
            if qa.improved_prompt.strip():
                scene.visual_prompt = qa.improved_prompt.strip()
            return scene_attempt_failed(scene, provider.name, f"frame QA {qa.score}/10: {scene.qa_notes}",
                                        count_against_provider=False)
    except BudgetExceeded as e:
        return pause_for_budget(video, str(e))
    except _SkipQA as e:
        scene.qa_notes = str(e)
    except Exception as e:  # noqa: BLE001  (QA is a safety net; don't lose a good clip over it)
        log.warning("Frame QA skipped for scene %s: %s", scene.pk, e)
        scene.qa_notes = f"QA skipped: {e}"

    scene.clip_key = storage.upload(path, f"clips/{video.pk}/r{video.revision}_scene_{scene.index:02d}_try{scene.attempts}.mp4",
                                    "video/mp4")
    scene.status, scene.error = Scene.Status.READY, ""
    scene.save()
    maybe_assemble.delay(video.pk)


# ---------------------------------------------------------------- assembly

@shared_task
def maybe_assemble(video_id):
    with transaction.atomic():
        video = Video.objects.select_for_update().get(pk=video_id)
        if video.status != S.GENERATING or not video.voiceover_ready:
            return False
        scenes = list(video.scenes.all())
        if not scenes or any(s.status != Scene.Status.READY for s in scenes):
            return False
        video.status = S.ASSEMBLING
        video.save(update_fields=["status", "updated_at"])
        transaction.on_commit(lambda: assemble_video.delay(video_id))
    return True


@shared_task(bind=True)
def assemble_video(self, video_id):
    video = Video.objects.get(pk=video_id)
    config = ChannelConfig.get()

    def step():
        work = workdir(video) / f"assembly_r{video.revision}"
        if work.exists():
            shutil.rmtree(work)
        work.mkdir(parents=True)
        scenes = list(video.scenes.order_by("index"))
        clips = [storage.download(s.clip_key, work / f"clip_{s.index:02d}.mp4") for s in scenes]
        if video.content_format == ContentFormat.SKIT:
            durations, voice_path, ass = _skit_timeline(video, config, scenes, clips, work)
            return _finish_assembly(video, config, clips, durations, voice_path, ass, work)
        voice_path = storage.download(video.voiceover_key, work / "voice.mp3")
        voice_len = media.probe(voice_path)["duration"]
        durations = media.scene_timings([s.narration.strip() for s in scenes], video.voiceover_alignment, voice_len)
        overlays, t = [], 0.0
        for s, d in zip(scenes, durations):
            overlays.append((t, t + d, s.on_screen_text))
            t += d
        ass = media.write_ass(work / "captions.ass", media.alignment_words(video.voiceover_alignment), overlays,
                              style=config.caption_style)
        _finish_assembly(video, config, clips, durations, voice_path, ass, work)

    guarded(self, video, step, max_retries=2)


def _skit_timeline(video, config, scenes, clips, work):
    timing = video.voiceover_alignment or {}
    if timing.get("scene_durations") and video.voiceover_key:  # ElevenLabs dialogue
        durations = [float(d) for d in timing["scene_durations"]]
        voice_path, lines = storage.download(video.voiceover_key, work / "voice.mp3"), timing.get("lines", [])
    else:  # Veo's own speech: keep each clip's length and sound, spread the lines over each scene
        durations = [max(2.0, min(10.0, media.probe(c)["duration"])) for c in clips]
        voice_path, lines, t = None, [], 0.0
        for s, d in zip(scenes, durations):
            spoken = [l for l in s.lines or [] if l.get("roman") or l.get("devanagari")]
            step = (d - 0.6) / max(1, len(spoken))
            for i, l in enumerate(spoken):
                lines.append({**l, "start": t + 0.3 + i * step, "end": t + 0.3 + (i + 1) * step})
            t += d
    script = config.caption_script
    words = [] if script == "none" else media.line_words(lines, script)
    ass = media.write_ass(work / "captions.ass", words, [], style=config.caption_style)
    return durations, voice_path, ass


def _finish_assembly(video, config, clips, durations, voice_path, ass, work):
    out = media.assemble(clips, durations, voice_path, ass, work / "final.mp4",
                         music=media.pick_music(), music_volume=config.music_volume)
    check = media.validate_final(out, sum(durations))
    if not check.ok:
        raise media.MediaError("final video failed checks: " + "; ".join(check.problems))
    # A fresh name each render, so browsers don't show an old copy after captions are re-rendered.
    key = storage.upload(out, f"final/{video.pk}-r{video.revision}-{int(time.time())}.mp4", "video/mp4")
    video.final_key, video.final_url = key, storage.public_url(key)
    video.duration_seconds = media.probe(out)["duration"]
    video.status = S.AWAITING_APPROVAL
    video.save()
    request_approval.delay(video.pk, str(out))


# ---------------------------------------------------------------- approval

@shared_task(bind=True, max_retries=5)
def request_approval(self, video_id, local_path=None):
    video = Video.objects.get(pk=video_id)
    if not telegram.enabled():
        # Web-only approval: the video waits on the /review page.
        video.approval_requested_at = timezone.now()
        video.save(update_fields=["approval_requested_at"])
        if local_path:
            shutil.rmtree(Path(local_path).parent, ignore_errors=True)
        return
    try:
        video.telegram_message_id = telegram.send_preview(video, Path(local_path) if local_path else None)
    except Exception as e:  # noqa: BLE001
        if not self.request.is_eager and self.request.retries < self.max_retries:
            raise self.retry(exc=e, countdown=120)
        log.exception("Could not send approval request for %s", video.pk)
        video.error = f"Telegram preview failed: {e}. Approve from Django admin instead."
    video.approval_requested_at = timezone.now()
    video.save(update_fields=["telegram_message_id", "approval_requested_at", "error"])
    if local_path:
        shutil.rmtree(Path(local_path).parent, ignore_errors=True)


def approve(video, source="telegram"):
    with transaction.atomic():
        video = Video.objects.select_for_update().get(pk=video.pk)
        if video.status != S.AWAITING_APPROVAL:
            return False
        video.status, video.approved_at = S.APPROVED, timezone.now()
        video.save(update_fields=["status", "approved_at", "updated_at"])
    log.info("Video %s approved via %s", video.pk, source)
    publish_video.delay(video.pk)
    return True


def reject(video, note: str):
    """Record the note and make a new version that addresses it."""
    with transaction.atomic():
        video = Video.objects.select_for_update().get(pk=video.pk)
        if video.status not in (S.AWAITING_APPROVAL, S.FAILED, S.REJECTED):
            return False
        stamp = timezone.localtime().strftime("%Y-%m-%d")
        video.feedback = (video.feedback + f"\n[{stamp}, v{video.revision}] {note or '(no note)'}").strip()
        video.status = S.REJECTED
        video.save(update_fields=["feedback", "status", "updated_at"])
    redo_video.delay(video.pk, note)
    return True


@shared_task(bind=True)
def redo_video(self, video_id, note=""):
    video = Video.objects.get(pk=video_id)
    config = ChannelConfig.get()

    def step():
        if not video.script:
            video.revision += 1
            video.save(update_fields=["revision"])
            return write_script.delay(video.pk)
        set_status(video, S.SCRIPTING)
        budget.check(video, settings.COST_CLAUDE_PER_CALL)
        if video.content_format == ContentFormat.SKIT:
            return _redo_skit(video, config, note)
        plan = llm.revise_script(config, video.script, note, video=video)
        old = {s.index: s for s in video.scenes.all()}
        old_text = " ".join(s.narration.strip() for s in sorted(old.values(), key=lambda s: s.index))
        video.revision += 1
        _apply_plan(video, plan)
        for i, sp in enumerate(plan.scenes):
            scene = old.pop(i, None) or Scene(video=video, index=i)
            unchanged = scene.pk and scene.status == Scene.Status.READY and scene.visual_prompt == sp.visual_prompt
            scene.narration, scene.stock_query, scene.on_screen_text = sp.narration, sp.stock_query, sp.on_screen_text
            scene.target_seconds = max(2.0, min(10.0, sp.seconds))
            if not unchanged:
                scene.visual_prompt = sp.visual_prompt
                scene.status, scene.attempts, scene.provider_failures = Scene.Status.PENDING, 0, {}
                scene.clip_key = scene.external_job_id = scene.error = ""
            scene.save()
        for leftover in old.values():
            leftover.delete()
        new_text = " ".join(sp.narration.strip() for sp in plan.scenes)
        video.voiceover_ready = video.voiceover_ready and new_text == old_text
        video.save(update_fields=["voiceover_ready", "revision"])
        dispatch_generation(video)

    guarded(self, video, step)


def _redo_skit(video, config, note):
    cast = list(Character.objects.filter(active=True)) or list(video.characters.all())
    plan = llm.revise_skit(config, cast, video.script, note, video=video)
    old = {s.index: s for s in video.scenes.all()}
    old_lines = [s.lines for s in sorted(old.values(), key=lambda s: s.index)]
    video.revision += 1
    _apply_plan(video, plan)
    for i, sp in enumerate(plan.scenes):
        fresh = _skit_scene(sp, video, i)
        scene = old.pop(i, None) or fresh
        unchanged = scene.pk and scene.status == Scene.Status.READY and scene.visual_prompt == sp.visual_prompt
        scene.narration, scene.lines = fresh.narration, fresh.lines
        if not unchanged:
            scene.visual_prompt, scene.target_seconds = sp.visual_prompt, fresh.target_seconds
            scene.status, scene.attempts, scene.provider_failures = Scene.Status.PENDING, 0, {}
            scene.clip_key = scene.external_job_id = scene.error = scene.keyframe_key = ""
        scene.save()
    for leftover in old.values():
        leftover.delete()
    new_lines = [[l.model_dump() for l in sp.lines] for sp in plan.scenes]
    video.voiceover_ready = video.voiceover_ready and new_lines == old_lines
    video.save(update_fields=["voiceover_ready", "revision"])
    dispatch_generation(video)


def rerender_captions(video) -> bool:
    """Re-assemble a finished video with the current subtitle style, reusing its clips and voice."""
    with transaction.atomic():
        video = Video.objects.select_for_update().get(pk=video.pk)
        ready = (video.voiceover_ready and video.scenes.exists()
                 and not video.scenes.exclude(status=Scene.Status.READY).exists())
        if not ready or video.status not in (S.AWAITING_APPROVAL, S.FAILED):
            return False
        video.status, video.error = S.ASSEMBLING, ""
        video.save(update_fields=["status", "error", "updated_at"])
        transaction.on_commit(lambda: assemble_video.delay(video.pk))
    return True


def resume(video):
    """Restart a paused or failed video from the step where it stopped."""
    if not video.script:
        set_status(video, S.PLANNED)
        return write_script.delay(video.pk)
    for scene in video.scenes.exclude(status=Scene.Status.READY):
        scene.status, scene.attempts, scene.provider_failures = Scene.Status.PENDING, 0, {}
        scene.save()
    if video.final_key and video.scenes.exclude(status=Scene.Status.READY).count() == 0 and video.voiceover_ready:
        set_status(video, S.ASSEMBLING)
        return assemble_video.delay(video.pk)
    dispatch_generation(video)


# ---------------------------------------------------------------- publish

@shared_task(bind=True, max_retries=4)
def publish_video(self, video_id):
    video = Video.objects.get(pk=video_id)
    if video.status not in (S.APPROVED, S.PUBLISHING):
        return
    set_status(video, S.PUBLISHING)
    try:
        if not video.instagram_container_id and not cfg.INSTAGRAM_DRY_RUN:
            video.instagram_container_id = instagram.create_container(video.final_url, video.full_caption())
            video.save(update_fields=["instagram_container_id"])
        result = instagram.post_reel(video.final_url, video.full_caption(), video.instagram_container_id)
    except Exception as e:  # noqa: BLE001
        log.exception("Publish failed for %s", video.pk)
        if not self.request.is_eager and self.request.retries < self.max_retries:
            video.instagram_container_id = "" if "EXPIRED" in str(e) or "ERROR" in str(e) else video.instagram_container_id
            video.save(update_fields=["instagram_container_id"])
            raise self.retry(exc=e, countdown=300 * (self.request.retries + 1))
        set_status(video, S.APPROVED, f"Instagram publish failed: {e}")
        telegram.notify(f"⚠️ Couldn't post #{video.pk} to Instagram: {str(e)[:400]}\nUse 'Retry publishing' in admin.")
        return
    video.instagram_media_id, video.instagram_permalink = result["media_id"], result["permalink"]
    video.published_at = timezone.now()
    video.status, video.error = S.PUBLISHED, ""
    video.save()
    telegram.notify(f"🚀 Posted #{video.pk} \"{video.title}\" {video.instagram_permalink}")


# ---------------------------------------------------------------- periodic housekeeping

@shared_task
def auto_approve_stale():
    hours = ChannelConfig.get().auto_approve_hours
    if not hours:
        return 0
    cutoff = timezone.now() - timedelta(hours=hours)
    count = 0
    for video in Video.objects.filter(status=S.AWAITING_APPROVAL, approval_requested_at__lt=cutoff):
        if approve(video, source="auto"):
            telegram.notify(f"⏰ No answer for {hours}h, so #{video.pk} was approved automatically.")
            count += 1
    return count


@shared_task
def watchdog():
    """Re-kick work whose Celery message was lost (worker restart, deploy)."""
    stale = timezone.now() - timedelta(minutes=15)
    for scene in Scene.objects.filter(video__status=S.GENERATING, updated_at__lt=stale):
        if scene.status == Scene.Status.SUBMITTED:
            poll_scene.delay(scene.pk)
        elif scene.status == Scene.Status.PENDING:
            generate_scene.delay(scene.pk)
    for video in Video.objects.filter(status=S.GENERATING, updated_at__lt=stale):
        if not video.voiceover_ready:
            generate_voiceover.delay(video.pk)
        maybe_assemble.delay(video.pk)
    for video in Video.objects.filter(status=S.ASSEMBLING, updated_at__lt=timezone.now() - timedelta(minutes=45)):
        assemble_video.delay(video.pk)
    for video in Video.objects.filter(status=S.SCRIPTING, updated_at__lt=stale):
        if not video.script:
            write_script.delay(video.pk)
        else:
            dispatch_generation(video)
