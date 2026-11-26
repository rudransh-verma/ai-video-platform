from types import SimpleNamespace

import pytest

from studio import tasks
from studio.models import CostEntry, Video
from studio.services import llm

pytestmark = pytest.mark.django_db(transaction=True)


def test_usage_cost_uses_token_prices():
    usage = SimpleNamespace(input_tokens=1_000_000, output_tokens=100_000, cache_creation_input_tokens=0,
                            cache_read_input_tokens=1_000_000)
    # Sonnet 5.5: $2 in + 0.1 * $2 cache read + 0.1M * $10 out
    assert llm.usage_cost("claude-sonnet-5-5", usage) == pytest.approx(2 + 0.2 + 1.0)
    assert llm.usage_cost("claude-haiku-5-5", usage) == pytest.approx(0.10 + 0.01 + 0.05)


def test_cheap_models_and_real_costs_per_video(config, claude, http):
    video = Video.objects.get(pk=tasks.scheduled_create_video())
    assert video.status == Video.Status.AWAITING_APPROVAL

    by_schema = {}
    for name, kwargs in claude.calls:
        by_schema.setdefault(name, []).append(kwargs)
    for kw in by_schema["ScriptPlan"] + by_schema["ScriptReview"]:
        assert kw["model"] == "claude-sonnet-5-5" and kw["fallbacks"] == "default"
        assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert by_schema["ScriptReview"][0]["output_config"] == {"effort": "low"}
    for kw in by_schema["FrameQA"]:
        assert kw["model"] == "claude-haiku-5-5" and "fallbacks" not in kw
        images = [b for b in kw["messages"][0]["content"] if b["type"] == "image"]
        assert len(images) == 1  # one contact sheet, not three frames

    claude_costs = CostEntry.objects.filter(video=video, service="claude")
    # fake usage: 1000 in / 2000 out per call
    sonnet, haiku = (1000 * 2 + 2000 * 10) / 1e6, (1000 * 0.1 + 2000 * 0.5) / 1e6
    expected = 2 * sonnet + 3 * haiku
    assert float(sum(c.amount_usd for c in claude_costs)) == pytest.approx(expected, abs=1e-3)


def test_rewrites_are_capped_and_best_draft_kept(config, claude, http, settings, monkeypatch):
    scores = iter([5, 6, 9])
    real = claude.parse

    def low_reviews(**kwargs):
        resp = real(**kwargs)
        if kwargs["output_format"] is llm.ScriptReview:
            resp.parsed_output = llm.ScriptReview(score=next(scores), factual_concerns=[], problems=["meh"])
        return resp

    monkeypatch.setattr(claude, "parse", low_reviews)
    settings.CLAUDE_MAX_REWRITES = 1
    video = Video.objects.get(pk=tasks.scheduled_create_video())
    assert claude.count("ScriptPlan") == 2  # first draft + one rewrite, no more
    assert video.script_score == 6


def test_frame_qa_can_be_turned_off(config, claude, http, settings):
    settings.FRAME_QA_ENABLED = False
    video = Video.objects.get(pk=tasks.scheduled_create_video())
    assert video.status == Video.Status.AWAITING_APPROVAL
    assert claude.count("FrameQA") == 0


def test_key_sent_as_x_api_key_not_bearer(settings):
    import httpx2

    from studio.services import llm

    seen = {}

    def handler(request):
        seen.update({k.lower(): v for k, v in request.headers.items()})
        return httpx2.Response(200, json={"id": "m", "type": "message", "role": "assistant", "model": "x",
                                          "content": [], "stop_reason": "end_turn", "stop_sequence": None,
                                          "usage": {"input_tokens": 1, "output_tokens": 1}})

    client = llm._client("sk-ant-usr-abc")
    client = client.with_options(http_client=httpx2.Client(transport=httpx2.MockTransport(handler)))
    client.messages.create(model="claude-haiku-5-5", max_tokens=5, messages=[{"role": "user", "content": "hi"}])
    assert seen["x-api-key"] == "sk-ant-usr-abc" and "authorization" not in seen
