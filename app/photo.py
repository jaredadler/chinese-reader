"""Reads the text in a photo with Google Cloud Vision."""
import base64
import logging
import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache

log = logging.getLogger(__name__)

URL = "https://vision.googleapis.com/v1/images:annotate"
# Google reads 1,000 photos a month for free. Stop before that.
MONTHLY_LIMIT = 900
FAKE_TEXT = "測試照片\n這是假的文字，因為 FAKE_AI 已開啟。"


class PhotoError(Exception):
    """The message is safe to show."""


def month():
    """Google's billing months follow Pacific time."""
    return datetime.now(timezone(timedelta(hours=-8))).strftime("%Y-%m")


@lru_cache(maxsize=1)
def _session():
    import google.auth
    from google.auth.transport.requests import AuthorizedSession

    # The same sign-in as Gemini's: see ai.py
    credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    return AuthorizedSession(credentials)


def _paragraph(paragraph):
    """Its text on one line. Where a printed line ended, only Latin words need a space."""
    text, gap = "", ""
    for word in paragraph.get("words", []):
        for symbol in word.get("symbols", []):
            char = symbol.get("text", "")
            if gap == "line":
                gap = " " if text[-1:].isascii() and char.isascii() else ""
            text += gap + char
            kind = symbol.get("property", {}).get("detectedBreak", {}).get("type")
            gap = {"SPACE": " ", "SURE_SPACE": " ", "EOL_SURE_SPACE": "line", "LINE_BREAK": "line"}.get(kind, "")
    return text.strip()


def _text(answer):
    return "\n".join(filter(None, (
        _paragraph(paragraph)
        for page in answer.get("fullTextAnnotation", {}).get("pages", [])
        for block in page.get("blocks", [])
        for paragraph in block.get("paragraphs", []))))


def read(image: bytes):
    """The photo's text, one paragraph on each line; empty if it has none."""
    if os.environ.get("FAKE_AI") == "1":
        return FAKE_TEXT
    try:
        res = _session().post(URL, timeout=60, json={"requests": [{
            "image": {"content": base64.b64encode(image).decode()},
            "features": [{"type": "DOCUMENT_TEXT_DETECTION"}],
        }]})
        code = res.status_code
        answer = res.json()["responses"][0] if code == 200 else {}
    except Exception as err:
        log.error("Cloud Vision call failed: %s", type(err).__name__)
        raise PhotoError("The photo could not be read. Try again.") from None
    if code != 200 or "error" in answer:
        # Codes only: nothing from the photo belongs in the log
        log.error("Cloud Vision call failed: %s %s", code, answer.get("error", {}).get("code", ""))
        raise PhotoError(
            "Cloud Vision refused access. Check that the Cloud Vision API is enabled in your project."
            if code in (401, 403) else "The photo could not be read. Try again.")
    return _text(answer)
