"""Gemini replies, with the network call replaced."""
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient
from google.genai import errors, types

from app import ai, main


def chunk(text=None, finish=None):
    parts = [types.Part(text=text)] if text else []
    return types.GenerateContentResponse(candidates=[
        types.Candidate(content=types.Content(parts=parts), finish_reason=finish)])


@pytest.fixture
def gemini(monkeypatch):
    """Call with the stream's items; an exception item is raised. Returns the recorded requests."""
    monkeypatch.delenv("FAKE_AI")
    calls = []

    def install(*items):
        async def stream():
            for item in items:
                if isinstance(item, Exception):
                    raise item
                yield item

        async def generate_content_stream(**kwargs):
            types.GenerateContentConfig.model_validate(kwargs["config"])
            calls.append(kwargs)
            return stream()

        models = NS(generate_content_stream=generate_content_stream)
        monkeypatch.setattr(ai, "_client", lambda: NS(aio=NS(models=models)))
        return calls

    return install


def ask():
    return TestClient(main.app, headers={"X-Requested-With": "x"}).post(
        "/api/explain", json={"action": "english", "text": "銀行", "context": "他在銀行工作"})


def api_error(code):
    return errors.APIError(code, {"error": {"message": "他在銀行工作", "status": "X"}})


def test_reply_and_prompt(gemini):
    calls = gemini(chunk("Hel"), chunk("lo"), chunk(finish="STOP"))
    assert ask().text == "Hello"
    assert calls[0]["model"] == "gemini-3.8-flash"
    assert calls[0]["contents"].endswith("Target: 「銀行」\nContext: 「他在銀行工作」")


@pytest.mark.parametrize("items, words", [
    ([api_error(403)], "refused access"),
    ([api_error(429)], "quota"),
    ([RuntimeError("boom")], "failed"),
    ([chunk(finish="SAFETY")], "SAFETY"),
    ([chunk(finish="MAX_TOKENS")], "cut off"),
    ([chunk(finish="STOP")], "no reply"),
])
def test_failure_before_any_text(gemini, items, words):
    gemini(*items)
    res = ask()
    assert res.status_code == 502
    assert words in res.json()["detail"]


@pytest.mark.parametrize("last, words", [
    (api_error(500), "failed"),
    (chunk(finish="MAX_TOKENS"), "cut off"),
])
def test_failure_midway(gemini, caplog, last, words):
    gemini(chunk("Partial"), last)
    res = ask()
    assert res.status_code == 200
    assert res.text.startswith("Partial\n\n[error: ") and words in res.text
    assert "銀行" not in caplog.text  # article text stays out of the logs
