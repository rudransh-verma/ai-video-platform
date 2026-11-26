"""Everything Claude does: pick a topic and write the script, review it, revise it from your
rejection note, and look at frames from generated clips to judge them."""
import base64
import logging
from functools import lru_cache

from django.conf import settings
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


class ScriptReview(BaseModel):
    score: int = Field(description="Overall quality 1-10 for a viral, accurate Reel.")
    factual_concerns: list[str] = Field(description="Claims that may be false or misleading. Empty if none.")
    problems: list[str] = Field(description="Specific things to fix. Empty if none.")


class FrameQA(BaseModel):
    score: int = Field(description="1-10: how well the frames match the prompt and look professional.")
    problems: list[str] = Field(description="Visible defects: warped faces/hands, text artifacts, wrong subject, blur, watermark, off-topic.")
    improved_prompt: str = Field(description="A better prompt to regenerate this scene with, addressing the problems.")


@lru_cache(maxsize=1)
def client():
    import anthropic

    return anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY, max_retries=4)


def _parse(schema, system: str, content, video=None, model=None, max_tokens=16000):
    """One structured call. Server-side refusal fallback is on by default (CLAUDE_FALLBACKS)."""
    kwargs = dict(
        model=model or settings.CLAUDE_MODEL,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": content}],
        output_format=schema,
        output_config={"effort": settings.CLAUDE_EFFORT},
    )
    if settings.CLAUDE_FALLBACKS:
        kwargs.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
    response = client().beta.messages.parse(**kwargs)
    budget.record(video, "claude", settings.COST_CLAUDE_PER_CALL, schema.__name__)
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
    "and a satisfying ending or loop. Facts must be true and not exaggerated. Narration must read aloud "
    "naturally at about 2.5 words per second, and each scene's narration must fit its seconds. "
    "Visual prompts must be self-contained (each clip is generated separately), must keep a consistent look "
    "across scenes, and must avoid on-image text, brand logos, and real identifiable people."
)


def write_script(config, theme, recent_topics, video=None, feedback: str = "") -> tuple[ScriptPlan, ScriptReview]:
    """Write a script, have Claude review it, and rewrite up to twice until it clears min_script_score."""
    theme_text = f"Theme to draw from: {theme.title}. {theme.description}" if theme else "Choose any fitting topic."
    avoid = "\n".join(f"- {t}" for t in recent_topics) or "(none yet)"
    base = (
        f"{_channel_brief(config)}\n\n{theme_text}\n\nTopics already covered recently (pick something different):\n{avoid}"
    )
    if feedback:
        base += f"\n\nThe channel owner's notes on earlier attempts (follow them):\n{feedback}"

    prompt = base + "\n\nWrite the Reel."
    plan = review = None
    for attempt in range(3):
        plan = _parse(ScriptPlan, WRITER_SYSTEM, prompt, video=video)
        review = review_script(config, plan, video=video)
        log.info("Script attempt %s scored %s", attempt + 1, review.score)
        if review.score >= config.min_script_score and not review.factual_concerns:
            break
        prompt = (
            base
            + "\n\nA previous draft was reviewed. Write a better Reel that fixes these points.\n"
            + f"Draft:\n{plan.model_dump_json(indent=1)}\n\nReview:\n{review.model_dump_json(indent=1)}"
        )
    return plan, review


def review_script(config, plan: ScriptPlan, video=None) -> ScriptReview:
    system = (
        "You are a demanding short-form video editor and fact checker. Score honestly; 7 means "
        "good enough to publish, 9+ is rare. Flag any claim that is false, unverifiable, or misleading."
    )
    content = f"{_channel_brief(config)}\n\nDraft Reel:\n{plan.model_dump_json(indent=1)}"
    return _parse(ScriptReview, system, content, video=video)


def revise_script(config, current: dict, note: str, video=None) -> ScriptPlan:
    """Apply the owner's rejection note. Scenes whose visual_prompt stays identical keep their clips."""
    content = (
        f"{_channel_brief(config)}\n\nCurrent Reel:\n{current}\n\nThe channel owner rejected it with this note:\n"
        f"\"{note or 'No note given; make it clearly better.'}\"\n\n"
        "Return the full revised Reel. Keep any scene that does not need to change exactly as it is "
        "(same visual_prompt text) so its clip can be reused; change only what the note calls for."
    )
    return _parse(ScriptPlan, WRITER_SYSTEM, content, video=video)


def judge_frames(frames: list[bytes], prompt: str, config, video=None) -> FrameQA:
    content = []
    for jpg in frames:
        content.append(
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                          "data": base64.standard_b64encode(jpg).decode()}}
        )
    content.append(
        {"type": "text", "text": (
            f"These frames come from one AI-generated clip for a Reel.\nPrompt used: {prompt}\n"
            f"Intended look: {config.visual_style}\nJudge whether the clip is usable."
        )}
    )
    system = (
        "You are a strict video QA reviewer. Reject clips with deformed anatomy, garbled text, watermarks, "
        "heavy artifacts, or content that does not match the prompt."
    )
    return _parse(FrameQA, system, content, video=video, model=settings.CLAUDE_QA_MODEL, max_tokens=4000)
