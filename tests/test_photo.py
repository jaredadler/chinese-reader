"""Reading photos, with Cloud Vision replaced."""
import base64
import re
from types import SimpleNamespace as NS

import pytest
from fastapi.testclient import TestClient

from app import main, photo

JPEG = b"\xff\xd8\xff\xe0 not really a photo"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "store", main.storage.LocalStorage(tmp_path))
    return TestClient(main.app, headers={"X-Requested-With": "x"})


def paragraph(*lines):
    """As Cloud Vision describes printed lines. A space in a line is a space on the photo."""
    words = []
    for line in lines:
        symbols = []
        for char in line:
            if char == " ":
                symbols[-1]["property"] = {"detectedBreak": {"type": "SPACE"}}
            else:
                symbols.append({"text": char})
        symbols[-1]["property"] = {"detectedBreak": {"type": "EOL_SURE_SPACE"}}
        words.append({"symbols": symbols})
    words[-1]["symbols"][-1]["property"]["detectedBreak"]["type"] = "LINE_BREAK"
    return {"words": words}


@pytest.fixture
def vision(monkeypatch):
    monkeypatch.delenv("FAKE_AI")
    state = NS(sent=[], status=200, answer={})

    def post(url, json, timeout):
        state.sent.append(json["requests"][0])
        return NS(status_code=state.status, json=lambda: {"responses": [state.answer]})

    monkeypatch.setattr(photo, "_session", lambda: NS(post=post))
    return state


def read(client, image=JPEG):
    return client.post("/api/photos/text", files={"file": ("a.jpg", image)})


def test_read(client, vision):
    vision.answer = {"fullTextAnnotation": {"pages": [{"blocks": [
        {"paragraphs": [paragraph("翠玉白菜")]},
        {"paragraphs": [paragraph("這件作品藏於國立故宮", "博物院，清代。"), paragraph("The Jadeite Cabbage is", "from the Qing dynasty.")]},
    ]}]}}
    assert read(client).json() == {
        "text": "翠玉白菜\n這件作品藏於國立故宮博物院，清代。\nThe Jadeite Cabbage is from the Qing dynasty."}
    assert base64.b64decode(vision.sent[0]["image"]["content"]) == JPEG
    vision.answer = {}
    assert read(client).json() == {"text": ""}


def test_refused(client, vision):
    assert read(client, b"GIF89a").status_code == 415
    assert read(client, JPEG + bytes(main.MAX_PHOTO)).status_code == 413
    assert vision.sent == []


@pytest.mark.parametrize("status, answer, words", [
    (403, {}, "Cloud Vision API is enabled"), (500, {}, "Try again"), (200, {"error": {"code": 3, "message": "x"}}, "Try again")])
def test_failures(client, vision, status, answer, words):
    vision.status, vision.answer = status, answer
    res = read(client)
    assert res.status_code == 502 and words in res.json()["detail"]


def test_monthly_limit(client, vision, monkeypatch):
    monkeypatch.setattr(photo, "MONTHLY_LIMIT", 2)
    monkeypatch.setattr(photo, "month", lambda: "2027-01")
    assert [read(client).status_code for _ in range(4)] == [200, 200, 429, 429]
    assert len(vision.sent) == 2
    monkeypatch.setattr(photo, "month", lambda: "2027-02")
    assert read(client).status_code == 200


def test_photos_stay_with_the_article(client):
    data = base64.b64encode(JPEG).decode()
    saved = client.post("/api/articles/text", json={"text": "標題\n內容", "photos": [data]}).json()
    page = client.get(f"/api/articles/{saved['id']}").text
    assert re.search(rf'內容</p>\n<figure><img src="data:image/jpeg;base64,{re.escape(data)}" alt=""></figure>\n</body>', page)
    for bad in ('"><script>', base64.b64encode(b"GIF89a").decode(), "é"):
        assert client.post("/api/articles/text", json={"text": "字", "photos": [bad]}).status_code == 422
    assert client.post("/api/articles/text", json={"text": "字", "photos": [data] * 21}).status_code == 422
    assert client.get("/api/articles").json() == [saved]
