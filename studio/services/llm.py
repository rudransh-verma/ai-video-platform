"""Everything Claude does: pick a topic and write the script, review it, revise it from your
rejection note, and look at frames from generated clips to judge them."""
import base64
import logging
from functools import lru_cache

from django.conf import settings

from studio.conf import cfg
from pydantic import BaseModel, Field

from studio.services import budget

log = logging.getLogger(__name__)


class ScenePlan(BaseModel):
    narration: str = Field(description="Voiceover for this scene, spoken naturally. 1-2 short sentences.")
    visual_prompt: str = Field(
        description="Detailed prompt for a text-to-video model: subject, action, camera move, lighting, style. "
        "Vertical 9:16. No text, logos, or real people's likeness in the image."
    )
    stock_query: str = Field(description="2-4 word search query for stock footage of the same idea.")
    on_screen_text: str = Field(default="", description="Optional short overlay (max 6 words), or empty.")
    seconds: float = Field(description="Target length of this scene in seconds (3-8).")


class ScriptPlan(BaseModel):
    topic: str
    title: str = Field(description="Internal title, max 80 characters.")
    hook: str = Field(description="The first line viewers hear. Must stop the scroll in under 2 seconds.")
    scenes: list[ScenePlan]
    caption: str = Field(description="Instagram caption without hashtags. 1-3 short paragraphs, ends with a question or call to action.")
    hashtags: list[str] = Field(description="8-15 relevant hashtags, each starting with #.")


class SkitLine(BaseModel):
    character: str = Field(description="Exact name of the speaking character.")
    devanagari: str = Field(description="The line in Hindi/Hinglish written in Devanagari script, for the voice.")
    roman: str = Field(description="The same line in Roman letters (Hinglish), for captions.")
    emotion: str = Field(description="One or two words: how it's said, e.g. smug, shocked, deadpan.")


class SkitScene(BaseModel):
    visual_prompt: str = Field(
        description="Self-contained prompt for an image-to-video model: setting, which characters are on screen "
        "(by name), what they physically do, facial expression, camera framing and movement. Vertical 9:16. "
        "No on-screen text.")
    characters: list[str] = Field(description="Names of the characters visible in this scene.")
    lines: list[SkitLine] = Field(description="Dialogue in this scene, in order. 1-3 short lines.")
    seconds: float = Field(description="Target length of this scene (3-8 seconds).")


class SkitPlan(BaseModel):
    topic: str = Field(description="One-line premise of the skit.")
    title: str = Field(description="Internal title, max 80 characters.")
    hook: str = Field(description="What happens in the first 2 seconds that stops the scroll.")
    scenes: list[SkitScene]
    caption: str = Field(description="Instagram caption in the same language style as the skit, 1-2 lines, "
                                     "ends with a question or call to action. No hashtags.")
    hashtags: list[str] = Field(description="8-15 relevant hashtags, each starting with #. Mix Hindi-audience and comedy tags.")


class ScriptReview(BaseModel):
    score: int = Field(description="Overall quality 1-10 for a viral, accurate Reel.")
    factual_concerns: list[str] = Field(description="Claims that may be false or misleading. Empty if none.")
    problems: list[str] = Field(description="Specific things to fix. Empty if none.")


class FrameQA(BaseModel):
    score: int = Field(description="1-10: how well the frames match the prompt and look professional.")
    problems: list[str] = Field(description="Visible defects: warped faces/hands, text artifacts, wrong subject, blur, watermark, off-topic.")
    improved_prompt: str = Field(description="A better prompt to regenerate this scene with, addressing the problems.")


def client():
    return _client(cfg.ANTHROPIC_API_KEY)


@lru_cache(maxsize=2)
def _client(api_key):
    import anthropic

    # Send the key as x-api-key only. Some SDK versions send api_key as "Authorization: Bearer",
    # which the API rejects for some key types ("Invalid bearer token") while x-api-key works.
    return anthropic.Anthropic(api_key=api_key, max_retries=4,
                               default_headers={"X-Api-Key": api_key or "", "Authorization": anthropic.Omit()})


def usage_cost(model: str, usage) -> float:
    """USD for one response, from its token usage."""
    price_in, price_out = settings.CLAUDE_PRICES.get(model, max(settings.CLAUDE_PRICES.values()))
    get = lambda name: getattr(usage, name, 0) or 0  # noqa: E731
    tokens_in = get("input_tokens") + 1.25 * get("cache_creation_input_tokens") + 0.1 * get("cache_read_input_tokens")
    return (tokens_in * price_in + get("output_tokens") * price_out) / 1_000_000


def _parse(schema, system: str, content, *, effort: str, video=None, model=None, max_tokens=8000):
    """One structured call. The system prompt is marked for caching so repeat calls with the same
    channel brief (rewrites, reviews of the same channel) read it at a tenth of the price."""
    model = model or cfg.CLAUDE_MODEL
    kwargs = dict(
        model=model,
        max_tokens=max_tokens,
        system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": content}],
        output_format=schema,
        output_config={"effort": effort},
    )
    if settings.CLAUDE_FALLBACKS and "haiku" not in model:  # Haiku has no server-side fallback
        kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
    response = client().beta.messages.parse(**kwargs)
    served_by = getattr(response, "model", None) or model
    usage = getattr(response, "usage", None)
    cost = usage_cost(served_by, usage) if usage is not None else settings.COST_CLAUDE_PER_CALL
    detail = ""
    if usage is not None:
        detail = f" ({getattr(usage, 'input_tokens', 0)} in / {getattr(usage, 'output_tokens', 0)} out)"
    budget.record(video, "claude", cost, f"{schema.__name__} {served_by}{detail}")
    if response.stop_reason == "refusal":
        raise RuntimeError(f"Claude declined the request ({schema.__name__}).")
    if response.stop_reason == "max_tokens" or response.parsed_output is None:
        raise RuntimeError(f"Claude response for {schema.__name__} was incomplete.")
    return response.parsed_output


def _channel_brief(config) -> str:
    return (
        f"Channel: {config.name}\nNiche: {config.niche}\nAudience: {config.audience}\n"
        f"Tone: {config.tone}\nLanguage of narration and caption: {config.language}\n"
        f"Visual style for every scene: {config.visual_style}\n"
        f"Footage source: {config.get_style_display()}\n"
        f"Target length: about {config.target_seconds} seconds across {config.scene_count} scenes."
    )


WRITER_SYSTEM = (
    "You write short-form vertical videos (Instagram Reels) for a faceless explainer channel. "
    "Every Reel has a scroll-stopping hook in the first scene, one clear idea, concrete surprising details, "
    "and a satisfying ending or loop. Facts must be true and not exaggerated. Narration is read by a "
    "text-to-speech voice and shown as captions, so write numbers the way they should be heard and read: "
    "years before 1000 as 'the year 897' or '897 AD', BC dates with 'BC', big numbers in words where clearer "
    "('two million'), and no symbols or abbreviations a voice would stumble on. Narration must read aloud "
    "naturally at about 2.5 words per second, and each scene's narration must fit its seconds. "
    "Visual prompts must be self-contained (each clip is generated separately), must keep a consistent look "
    "across scenes, and must avoid on-image text, brand logos, and real identifiable people."
)

REVIEWER_SYSTEM = (
    "You are a demanding short-form video editor and fact checker. Score honestly; 7 means "
    "good enough to publish, 9+ is rare. Only list factual_concerns for claims that are actually false "
    "or seriously misleading, not for simplifications that are fine for a 30-second explainer. Be brief."
)


def _writer_system(config):
    return f"{WRITER_SYSTEM}\n\n{_channel_brief(config)}"


def _acceptable(review, config):
    return review.score >= config.min_script_score and not review.factual_concerns


def write_script(config, theme, recent_topics, video=None, feedback: str = "") -> tuple[ScriptPlan, ScriptReview]:
    """Write a script and have it reviewed. Rewrites at most CLAUDE_MAX_REWRITES times; keeps the best draft."""
    theme_text = f"Theme to draw from: {theme.title}. {theme.description}" if theme else "Choose any fitting topic."
    avoid = "\n".join(f"- {t}" for t in recent_topics) or "(none yet)"
    base = f"{theme_text}\n\nTopics already covered recently (pick something different):\n{avoid}"
    if feedback:
        base += f"\n\nThe channel owner's notes on earlier attempts (follow them):\n{feedback}"

    prompt = base + "\n\nWrite the Reel."
    best = None
    for attempt in range(1 + max(0, cfg.CLAUDE_MAX_REWRITES)):
        plan = _parse(ScriptPlan, _writer_system(config), prompt, effort=cfg.CLAUDE_WRITER_EFFORT,
                      video=video, max_tokens=12000)
        review = review_script(config, plan, video=video)
        log.info("Script attempt %s scored %s", attempt + 1, review.score)
        rank = (_acceptable(review, config), review.score)
        if best is None or rank > best[0]:
            best = (rank, plan, review)
        if _acceptable(review, config):
            break
        prompt = (
            base
            + "\n\nA previous draft was reviewed. Write a better Reel that fixes these points.\n"
            + f"Draft:\n{plan.model_dump_json()}\n\nReview:\n{review.model_dump_json()}"
        )
    return best[1], best[2]


SKIT_SYSTEM = (
    "You write short viral comedy skits for Instagram Reels for an Indian audience, performed by the channel's "
    "own recurring AI characters. Structure: an instant hook in the first 2 seconds, a relatable everyday "
    "situation (family, office, traffic, exams, relatives, cricket, food, prices, dating, festivals), a twist, "
    "and a sharp punchline in the last scene. Characters stay true to their personalities. Lines are short and "
    "punchy, natural spoken Hindi/Hinglish the way people really talk, never textbook Hindi. Keep it clean and "
    "kind: no insults about religion, caste, region, gender or real people, no politics. Original jokes only, "
    "do not copy existing creators' skits or catchphrases. Each scene is generated separately from a picture of "
    "the characters, so every visual_prompt must name who is on screen and describe the full setting."
)


def _skit_brief(config, characters) -> str:
    cast = "\n".join(f"- {c.brief()}" for c in characters)
    return (
        f"Channel: {config.name}\nAudience: {config.audience}\nTone: {config.tone}\n"
        f"Language of dialogue: {config.skit_language}\nVisual style: {config.visual_style}\n"
        f"Target length: about {config.skit_seconds} seconds in 3-5 scenes.\n"
        f"Cast (use only these, 1-2 per skit):\n{cast}"
    )


SKIT_REVIEWER_SYSTEM = (
    "You are a tough comedy editor for Indian Instagram Reels. Score 1-10: would people watch to the end, "
    "laugh, and share it? 7 means publishable. Check the hook, the twist, the punchline, natural Hindi/Hinglish, "
    "and that characters act in character. Put anything offensive or copied in factual_concerns. Be brief."
)


def write_skit(config, characters, theme, recent_topics, video=None, feedback: str = ""):
    names = {c.name for c in characters}
    theme_text = f"Situation to draw from: {theme.title}. {theme.description}" if theme else "Pick a fresh relatable situation."
    avoid = "\n".join(f"- {t}" for t in recent_topics) or "(none yet)"
    base = f"{theme_text}\n\nPremises already used recently (do something different):\n{avoid}"
    if feedback:
        base += f"\n\nThe channel owner's notes on earlier attempts (follow them):\n{feedback}"
    system = f"{SKIT_SYSTEM}\n\n{_skit_brief(config, characters)}"
    review_system = f"{SKIT_REVIEWER_SYSTEM}\n\n{_skit_brief(config, characters)}"
    prompt, best = base + "\n\nWrite the skit.", None
    for attempt in range(1 + max(0, cfg.CLAUDE_MAX_REWRITES)):
        plan = _parse(SkitPlan, system, prompt, effort=cfg.CLAUDE_WRITER_EFFORT, video=video, max_tokens=12000)
        unknown = {l.character for s in plan.scenes for l in s.lines} - names
        review = _parse(ScriptReview, review_system, f"Draft skit:\n{plan.model_dump_json()}",
                        effort=cfg.CLAUDE_REVIEW_EFFORT, video=video, max_tokens=4000)
        if unknown:
            review.problems.append(f"Uses characters that aren't in the cast: {', '.join(sorted(unknown))}")
            review.score = min(review.score, config.min_script_score - 1)
        log.info("Skit attempt %s scored %s", attempt + 1, review.score)
        rank = (_acceptable(review, config), review.score)
        if best is None or rank > best[0]:
            best = (rank, plan, review)
        if _acceptable(review, config):
            break
        prompt = (base + "\n\nA previous draft was reviewed. Write a funnier skit that fixes these points.\n"
                  + f"Draft:\n{plan.model_dump_json()}\n\nReview:\n{review.model_dump_json()}")
    return best[1], best[2]


def revise_skit(config, characters, current: dict, note: str, video=None) -> SkitPlan:
    content = (
        f"Current skit:\n{current}\n\nThe channel owner rejected it with this note:\n"
        f"\"{note or 'No note given; make it clearly funnier.'}\"\n\n"
        "Return the full revised skit. Keep any scene that does not need to change exactly as it is "
        "(same visual_prompt text) so its clip can be reused; change only what the note calls for."
    )
    return _parse(SkitPlan, f"{SKIT_SYSTEM}\n\n{_skit_brief(config, characters)}", content,
                  effort=cfg.CLAUDE_WRITER_EFFORT, video=video, max_tokens=12000)


def review_script(config, plan: ScriptPlan, video=None) -> ScriptReview:
    system = f"{REVIEWER_SYSTEM}\n\n{_channel_brief(config)}"
    return _parse(ScriptReview, system, f"Draft Reel:\n{plan.model_dump_json()}",
                  effort=cfg.CLAUDE_REVIEW_EFFORT, video=video, max_tokens=4000)


def revise_script(config, current: dict, note: str, video=None) -> ScriptPlan:
    """Apply the owner's rejection note. Scenes whose visual_prompt stays identical keep their clips."""
    content = (
        f"Current Reel:\n{current}\n\nThe channel owner rejected it with this note:\n"
        f"\"{note or 'No note given; make it clearly better.'}\"\n\n"
        "Return the full revised Reel. Keep any scene that does not need to change exactly as it is "
        "(same visual_prompt text) so its clip can be reused; change only what the note calls for."
    )
    return _parse(ScriptPlan, _writer_system(config), content, effort=cfg.CLAUDE_WRITER_EFFORT,
                  video=video, max_tokens=12000)


QA_SYSTEM = (
    "You are a strict video QA reviewer. You get one image with frames from the start, middle and end of an "
    "AI-generated clip, left to right. Reject clips with deformed anatomy, garbled text, watermarks, heavy "
    "artifacts, or content that does not match the prompt. Be brief."
)


def judge_frames(frames: list[bytes], prompt: str, config, video=None, characters_brief: str = "") -> FrameQA:
    content = [
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                      "data": base64.standard_b64encode(jpg).decode()}}
        for jpg in frames
    ]
    text = f"Prompt used: {prompt}\nIntended look: {config.visual_style}\n"
    if characters_brief:
        text += f"These characters must look exactly as described, consistently: {characters_brief}\n"
    content.append({"type": "text", "text": text + "Is this clip usable?"})
    return _parse(FrameQA, QA_SYSTEM, content, effort=cfg.CLAUDE_QA_EFFORT, video=video,
                  model=cfg.CLAUDE_QA_MODEL, max_tokens=2000)
