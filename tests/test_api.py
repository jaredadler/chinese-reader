import marshal
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main, words

FIXTURE = (Path(__file__).parent / "fixtures" / "article.html").read_bytes()
CSRF = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "store", main.storage.LocalStorage(tmp_path))
    return TestClient(main.app, headers=CSRF)


def upload(client, data=FIXTURE, name="a.html"):
    return client.post("/api/articles", files={"file": (name, data)})


def note(**changes):
    return {
        "articleId": str(uuid.uuid4()), "source": "標題", "start": 3, "end": 5, "quote": "銀行",
        "context": "他在銀行工作", "aiNote": "", "createdAt": "2027-01-01T00:00:00.000Z", **changes,
    }


def test_article_round_trip(client):
    saved = upload(client).json()
    assert set(saved) == {"id", "title", "createdAt", "size", "levels", "editable"}
    assert saved["title"] == "銀行的長假"  # h1 wins; reading codes removed
    assert saved["size"] == len(FIXTURE)
    newer = upload(client, b"<title>Second</title>").json()
    assert client.get("/api/articles").json() == [newer, saved]

    got = client.get(f"/api/articles/{saved['id']}")
    assert got.content == FIXTURE  # byte for byte, reading codes included
    assert got.headers["content-type"] == "text/plain; charset=utf-8"

    assert client.delete(f"/api/articles/{saved['id']}").json() == {}
    assert client.get(f"/api/articles/{saved['id']}").status_code == 404
    assert client.get("/api/articles").json() == [newer]


@pytest.mark.parametrize("html, title", [
    ("<title> From\n title </title><p>x", "From title"),
    ("<p>x", "my file"),
    ("<title>t</title><h1><b>銀</b>行 &amp; co</h1><h1>later</h1>", "銀行 & co"),
])
def test_title_fallbacks(client, html, title):
    assert upload(client, html.encode(), "my file.htm").json()["title"] == title


def test_upload_rules(client, monkeypatch):
    assert upload(client, name="a.pdf").status_code == 415
    assert upload(client, "銀行".encode("big5")).status_code == 400
    assert client.post("/api/articles").status_code == 422
    monkeypatch.setattr(main, "MAX_UPLOAD", 10)
    assert upload(client, b"x" * 10).status_code == 200
    assert upload(client, b"x" * 11).status_code == 413


def test_notes(client):
    note_id, body = str(uuid.uuid4()), note()
    assert client.put(f"/api/notes/{note_id}", json=body).json() == {}
    assert client.get("/api/notes").json() == [{"id": note_id, **body}]
    body["aiNote"] = "答案"
    client.put(f"/api/notes/{note_id}", json=body)
    assert client.get("/api/notes").json() == [{"id": note_id, **body}]
    assert client.delete(f"/api/notes/{note_id}").json() == {}
    assert client.get("/api/notes").json() == []


def test_deleting_article_keeps_notes(client):
    article = upload(client).json()
    client.put(f"/api/notes/{uuid.uuid4()}", json=note(articleId=article["id"]))
    client.delete(f"/api/articles/{article['id']}")
    assert len(client.get("/api/notes").json()) == 1


@pytest.mark.parametrize("bad", [
    {"articleId": "nope"}, {"start": -1}, {"start": 5, "end": 5}, {"start": "x"}, {"quote": ""},
    {"quote": "x" * 20_001}, {"context": "x" * 4001}, {"aiNote": "x" * 20_001},
    {"createdAt": "yesterday"},
])
def test_bad_notes(client, bad):
    res = client.put(f"/api/notes/{uuid.uuid4()}", json=note(**bad))
    assert res.status_code == 422
    assert isinstance(res.json()["detail"], str)  # the page shows this as is
    assert client.get("/api/notes").json() == []


@pytest.mark.parametrize("method, path", [
    ("GET", "/api/articles/"), ("DELETE", "/api/articles/"),
    ("PUT", "/api/notes/"), ("DELETE", "/api/notes/"),
])
@pytest.mark.parametrize("bad_id", ["nope", "..%2F..%2Fetc%2Fpasswd"])
def test_bad_ids(client, method, path, bad_id):
    res = client.request(method, path + bad_id, json=note() if method == "PUT" else None)
    assert res.status_code in (404, 405, 422)
    assert isinstance(res.json()["detail"], str)


def test_explain(client):
    res = client.post("/api/explain", json={"action": "explain", "text": "銀行", "context": ""})
    assert res.status_code == 200 and "測試" in res.text
    assert res.headers["content-type"] == "text/plain; charset=utf-8"


@pytest.mark.parametrize("bad", [
    {"action": "other"}, {"action": "simple_zh"}, {"text": ""}, {"text": "x" * 1001}, {"context": "x" * 4001},
])
def test_bad_explain(client, bad):
    body = {"action": "define", "text": "銀行", "context": "", **bad}
    assert client.post("/api/explain", json=body).status_code == 422


@pytest.mark.parametrize("method, path", [
    ("POST", "/api/articles"), ("DELETE", f"/api/articles/{uuid.uuid4()}"),
    ("PUT", f"/api/notes/{uuid.uuid4()}"), ("DELETE", f"/api/notes/{uuid.uuid4()}"),
    ("POST", "/api/explain"), ("POST", "/api/words"),
])
def test_csrf_header_required(client, method, path):
    del client.headers["X-Requested-With"]
    res = client.request(method, path)
    assert res.status_code == 403
    assert "default-src 'self'" in res.headers["content-security-policy"]


@pytest.mark.parametrize("path", ["/", "/app.js", "/api/articles", "/api/articles/nope", "/missing"])
def test_security_headers(client, path):
    res = client.get(path)
    assert "script-src 'self'" in res.headers["content-security-policy"]
    assert res.headers["x-content-type-options"] == "nosniff"
    assert "access-control-allow-origin" not in res.headers


def test_words(client):
    def split(*texts):
        res = client.post("/api/words", json={"texts": texts})
        assert res.status_code == 200
        return res.json()["lengths"]

    assert split("台灣的半導體產業，\n畫蛇添足", "", "𠮷〇 ab銀行") == [
        [2, 1, 3, 2, 1, 1, 4], [], [1, 1, 1, 2, 2]]
    for text in ("他在 ABC-12 銀行，3.5%\r\n𠮷野家〇〇\t…", "研究生命的起源" * 50):
        assert sum(split(text)[0]) == len(text)


def test_common_words(client):
    ranks = client.post("/api/words", json={"texts": ["我的臺灣，畫蛇添足", ""]}).json()["ranks"]
    assert ranks[1] == [] and len(ranks[0]) == 5
    assert ranks[0][1] == 1 and 0 < ranks[0][2] < 500 and ranks[0][3:] == [0, 0]
    assert words.rank("銀行") == 1288
    assert words.rank("國民政府") == max(words.rank("國民"), words.rank("政府")) > 0
    assert words.rank("辛亥革命") == 0 < words.rank("革命")


def test_old_font_address(client):
    res = client.get("/fonts/BpmfZihiKaiStd.woff2", follow_redirects=False)
    assert res.status_code == 307 and res.headers["location"] == "/fonts/BpmfReaderKai.woff2"


def test_saved_words_match(tmp_path, monkeypatch):
    saved = tmp_path / "words.bin"
    built = words._build()
    saved.write_bytes(marshal.dumps((built.FREQ, built.total)))
    monkeypatch.setattr(words, "SAVED", saved)
    monkeypatch.setattr(words, "_tokenizer", None)
    assert words.split("行政院長研究生命的起源") == ["行政院長", "研究", "生命", "的", "起源"]


def test_iframe_never_allows_scripts(client):
    assert 'sandbox="allow-same-origin"' in client.get("/").text
