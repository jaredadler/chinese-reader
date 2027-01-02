"""Articles from pasted text."""
import re

import pytest
from fastapi.testclient import TestClient

from app import ai, main, pasted


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "store", main.storage.LocalStorage(tmp_path))
    return TestClient(main.app, headers={"X-Requested-With": "x"})


def add(client, **body):
    """(what was saved, its page with codes as digits)"""
    res = client.post("/api/articles/text", json=body)
    assert res.status_code == 200, res.text
    page = client.get(f"/api/articles/{res.json()['id']}").text
    return res.json(), re.sub("[\U000e0100-\U000e01ef]", lambda m: str(ord(m[0]) - 0xE01E0), page)


def test_paste(client):
    saved, page = add(client, text="銀行的校長\r\n\r\n  他是校長。<script>alert(1)</script>\n第二段\u200b & 結束。\n")
    assert saved["title"] == "銀行的校長" and client.get("/api/articles").json() == [saved]
    assert "<h1>銀行1的校長1</h1>\n<p>他是校長1。&lt;script&gt;alert(1)&lt;/script&gt;</p>\n<p>第二段 &amp; 結束。</p>\n</body>" in page
    assert "<title>銀行的校長</title>" in page and "BpmfReaderKai" in page


@pytest.mark.parametrize("title, text, expected", [
    ("題目", "第一行\n第二行", ("題目", ["第一行", "第二行"])),
    ("題目", "題目\n第二行", ("題目", ["第二行"])),
    ("", "題目\n第二行", ("題目", ["第二行"])),
    ("", "只有一行", ("只有一行", ["只有一行"])),
    ("", "第一句。第二句。\n第二行", ("第一句", ["第一句。第二句。", "第二行"])),
    ("", "長" * 100 + "\n第二行", ("長" * 60, ["長" * 100, "第二行"])),
    ("", "銀行\U000e01e1\n長\U000e01e1大", ("銀行", ["長大"])),  # copied from the app itself
    ("", " \n ", ("", [])),
])
def test_split(title, text, expected):
    assert pasted.split(title, text) == expected


def test_simplified(client):
    saved, page = add(client, title="头发", text="干部在台湾里面发现软件。")
    assert saved["title"] == "頭髮" and saved["levels"] is None
    assert "幹部在臺灣裡面發現軟件。" in re.sub(r"\d", "", page[page.index("<body>"):])


@pytest.mark.parametrize("text", ["里長在台灣銀行工作，他說皇后很好。", "他在家。", "Hello 123", "𠮷野家"])
def test_traditional_is_unchanged(text):
    assert pasted.to_traditional(text) == text


def test_gemini_is_optional(client, monkeypatch):
    asked = []

    async def choose(passage, options):
        asked.append(passage)
        return {}

    monkeypatch.setattr(ai, "choose_readings", choose)
    add(client, text="標題\n他為人很好。", gemini=False)
    assert asked == []
    add(client, text="標題\n他為人很好。")
    assert len(asked) == 1


def test_refused(client):
    for body, status in (({"text": ""}, 400), ({"text": " \n\u200b"}, 400), ({"title": "只有題目", "text": ""}, 400),
                         ({"text": "字" * 100_001}, 422), ({"title": "字" * 301, "text": "字"}, 422)):
        assert client.post("/api/articles/text", json=body).status_code == status
    assert client.get("/api/articles").json() == []
