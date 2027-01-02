"""Importing Wikipedia articles, with Wikipedia and Gemini replaced."""
import asyncio
import json
import re
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS

import httpx
import pytest
from fastapi.testclient import TestClient
from google.genai import types

from app import ai, annotate, main, wikipedia

URL = "https://zh.wikipedia.org/zh-tw/%E9%95%B7%E5%9F%8E"
SOURCE = """<div class="mw-parser-output"><style>.x{}</style><!-- note -->
<div class="hatnote">關於其他用法</div><table class="infobox"><tr><td>表格</td></tr></table>
<p class="mw-empty-elt"></p>
<p onclick="bad()"><b>長城</b>的長度<sup class="reference">[1]</sup>很<a href="/wiki/X">長</a>，校<i>長</i>說。<script>bad()</script></p>
<figure><a href="/x"><img src="//upload.wikimedia.org/a.jpg?utm=1" width="250" height="100" onerror="bad()"></a>
<figcaption>圖片</figcaption></figure>
<figure><img src="//evil.example/b.jpg"></figure>
<div class="mw-heading"><h2 id="a">歷史</h2></div><div><ul><li>為了<ul><li>銀行</li></ul></li></ul></div>
<div class="mw-heading"><h2>空的</h2></div><div class="mw-heading"><h3>也是空的</h3></div>
<div class="mw-heading"><h2>參考文獻</h2></div><p>書目</p><div class="mw-heading"><h3>書</h3></div><p>書名</p>
<div class="mw-heading"><h2>結尾</h2></div>零散文字 &lt;b&gt;
</div>"""


@pytest.fixture
def wiki(monkeypatch):
    """Set .page or .parse to change the replies. Records the requests."""
    state = NS(page={"ns": 0, "title": "長城"}, asked=[], status=200,
               parse={"displaytitle": "<i>長城</i>", "text": SOURCE, "revid": 123})

    def reply(request):
        state.asked.append(request.url)
        if request.url.params["action"] == "query":
            return httpx.Response(state.status, json={"query": {"pages": [state.page]}})
        return httpx.Response(200, json={"parse": state.parse})

    monkeypatch.setattr(wikipedia, "_transport", httpx.MockTransport(reply))
    return state


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "store", main.storage.LocalStorage(tmp_path))
    return TestClient(main.app, headers={"X-Requested-With": "x"})


def run(coroutine):
    # Playwright's tests leave an event loop running in this thread
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, coroutine).result()


def shown(text):
    """Codes as digits: 長1 is the second reading of 長."""
    return re.sub("[\U000e0100-\U000e01ef]", lambda m: str(ord(m[0]) - 0xE01E0), text)


def test_import(client, wiki):
    res = client.post("/api/articles/import", json={"url": URL})
    assert res.status_code == 200
    saved = res.json()
    assert saved["title"] == "長城" and client.get("/api/articles").json() == [saved]
    assert [u.host for u in wiki.asked] == ["zh.wikipedia.org"] * 2
    assert wiki.asked[1].params["variant"] == "zh-tw"

    page = shown(client.get(f"/api/articles/{saved['id']}").text)
    body = page[page.index("<body>"):]
    assert "<p><b>長城</b>的長度很長，校長1說。</p>" in body  # a word split by a tag keeps its reading
    assert '<img alt="" height="100" loading="lazy" referrerpolicy="no-referrer" src="https://upload.wikimedia.org/a.jpg" width="250"/>' in body
    assert "<figcaption>圖片</figcaption>" in body
    assert re.search(r"<h2>歷史</h2>\s*<ul><li>為1了<ul><li>銀行1</li></ul></li></ul>", body)
    assert "&lt;b&gt;" in body and "oldid=123" in body
    for gone in ("關於", "表格", "[1]", "bad", "evil", "空的", "參考文獻", "書", "note", "class"):
        assert gone not in body


@pytest.mark.parametrize("url", [
    "https://en.wikipedia.org/wiki/Taiwan", "https://example.com/wiki/a", "nonsense", "",
    "https://zh.wikipedia.org.example.com/wiki/a", "https://zh.wikipedia.org@example.com/wiki/a",
    "https://example.com/?https://zh.wikipedia.org/wiki/a", "ftp://zh.wikipedia.org/wiki/a",
    "https://zh.wikipedia.org:8080/wiki/a", "https://zh.wikipedia.org/", "https://zh.wikipedia.org/w/index.php?title=a",
    "https://[bad/wiki/a",
])
def test_other_links_are_refused(client, wiki, url):
    res = client.post("/api/articles/import", json={"url": url})
    assert res.status_code == 400 and "Only Chinese Wikipedia" in res.json()["detail"]
    assert wiki.asked == [] and client.get("/api/articles").json() == []


@pytest.mark.parametrize("page, words", [
    ({"missing": True, "title": "x"}, "no article"), ({"invalid": True}, "no article"),
    ({"ns": 14, "title": "Category:x"}, "not an article"), ({"ns": -1, "title": "Special:x"}, "not an article"),
])
def test_not_an_article(client, wiki, page, words):
    wiki.page = page
    res = client.post("/api/articles/import", json={"url": URL})
    assert res.status_code == 400 and words in res.json()["detail"]


def test_wikipedia_down(client, wiki):
    wiki.status = 503
    assert client.post("/api/articles/import", json={"url": URL}).status_code == 502
    wiki.status, wiki.parse = 200, {"displaytitle": "x", "text": "<table></table>", "revid": 1}
    res = client.post("/api/articles/import", json={"url": URL})
    assert res.status_code == 400 and "no text" in res.json()["detail"]
    assert client.get("/api/articles").json() == []


@pytest.fixture
def gemini(monkeypatch):
    monkeypatch.delenv("FAKE_AI")
    state = NS(calls=[], reply=lambda prompt: "[]")

    async def generate_content(**kwargs):
        types.GenerateContentConfig.model_validate(kwargs["config"])
        state.calls.append(kwargs["contents"])
        return NS(text=state.reply(kwargs["contents"]), usage_metadata=None)

    monkeypatch.setattr(ai, "_client", lambda: NS(aio=NS(models=NS(generate_content=generate_content))))
    return state


def test_gemini_chooses_open_readings(gemini):
    def reply(prompt):
        number = int(re.search(r"任期為\[(\d+)\]", prompt)[1])
        # A wrong number or a reading the font lacks is ignored
        return json.dumps([{"number": number + 1000, "reading": "ㄨㄟˋ"}, {"number": 1, "reading": "ㄅㄚ"}]
                          + [{"number": number + 0, "reading": "ㄨㄟˋ"}])

    gemini.reply = reply
    assert [shown(t) for t in run(annotate.annotate(["任期為三年", "abc", ""]))] == ["任期為1三年", "abc", ""]
    assert len(gemini.calls) == 1 and "為: ㄨㄟˊ, ㄨㄟˋ" in gemini.calls[0]


def test_gemini_failure_keeps_usual_readings(gemini, caplog):
    gemini.reply = lambda prompt: "not json"
    assert [shown(t) for t in run(annotate.annotate(["他為校長"]))] == ["他為校長1"]
    assert "1 of 1" in caplog.text and "校長" not in caplog.text


def test_long_text_goes_in_parts(gemini):
    text = "他為人很好。" * 1000
    assert run(annotate.annotate([text])) == [text]
    assert 3 <= len(gemini.calls) <= 12 and max(map(len, gemini.calls)) < 6000
    assert sum(len(re.findall(r"為\[\d+\]", call)) for call in gemini.calls) == 1000


def test_every_phrase_fits_the_font():
    codes, phrases = annotate._load()
    assert len(codes) > 12_000 and len(phrases) > 100_000
    assert list(codes["長"]) == ["ㄔㄤˊ", "ㄓㄤˇ", "ㄓㄤˋ"]
    assert codes["長"]["ㄔㄤˊ"] == "" and codes["長"]["ㄓㄤˇ"] == "\U000e01e1"
