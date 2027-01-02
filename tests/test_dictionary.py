"""Dictionary lookups, with moedict.tw replaced by canned replies."""
import asyncio
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient

from app import dictionary, main

ENTRIES = {
    "銀行": [{"bopomofo": "ㄧㄣˊ ㄏㄤˊ", "definitions": [
        {"def": "一種金融機構。"}, {"def": "做金銀首飾的行業。", "quote": ["《金瓶梅》"]}]}],
    "長": [
        {"bopomofo": "ㄔㄤˊ", "definitions": [{"type": "名", "def": "長度。", "example": ["如：「全長」。"]}]},
        {"bopomofo": "ㄓㄤˇ", "definitions": [{"type": "動", "def": "生育。"}]}],
    "臺灣": [{"bopomofo": "ㄊㄞˊ ㄨㄢ", "definitions": [{"def": "指臺灣本島。"}]}],
}


@pytest.fixture
def asked(monkeypatch):
    """Turns moedict on. Returns the list of words it was asked for."""
    words = []

    def reply(request):
        word = unquote(request.url.path.removeprefix("/uni/"))
        words.append(word)
        if word in ENTRIES:
            return httpx.Response(200, json={"title": word, "heteronyms": ENTRIES[word]})
        return httpx.Response(404, json={"error": "Not Found"})

    monkeypatch.delenv("MOEDICT")
    monkeypatch.setattr(dictionary, "_transport", httpx.MockTransport(reply))
    return words


def define(text):
    # In its own thread: the browser tests leave an event loop running in this one
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, dictionary.define(text)).result()


def ask(text, action="define"):
    return TestClient(main.app, headers={"X-Requested-With": "x"}).post(
        "/api/explain", json={"action": action, "text": text, "context": ""})


@pytest.mark.parametrize("pinyin, expected", [
    ("yin2 hang2", "ㄧㄣˊ ㄏㄤˊ"), ("zhi1 shi5", "ㄓ ˙ㄕ"), ("lu:e4 nu:3", "ㄌㄩㄝˋ ㄋㄩˇ"),
    ("xue2 jun1 qiong2", "ㄒㄩㄝˊ ㄐㄩㄣ ㄑㄩㄥˊ"), ("yuan2 wen4 you3 weng1", "ㄩㄢˊ ㄨㄣˋ ㄧㄡˇ ㄨㄥ"),
    ("Tai2 wan1", "ㄊㄞˊ ㄨㄢ"), ("yi1 dian3 r5", "ㄧ ㄉㄧㄢˇ ㄦ"), ("K T V", "K T V"), ("qian1ke4", "ㄑㄧㄢ ㄎㄜˋ"),
])
def test_zhuyin(pinyin, expected):
    assert dictionary.zhuyin(pinyin) == expected


def test_every_cedict_reading_converts():
    readings = {line[line.index("[") + 1:line.index("]")]
                for lines in dictionary._cedict().values() for line in lines}
    left = {part for reading in readings for part in dictionary.zhuyin(reading).split()
            if re.fullmatch("[A-Za-zü:]{2,}[1-5]", part)}
    assert len(readings) > 50_000
    assert left <= {"xx5", "ng2", "ng3", "ng4", "hm5", "hng5"}  # no reading, or not a zhuyin sound


def test_both_dictionaries(asked):
    entry = define("「銀行」，")
    assert asked == ["銀行"]
    assert entry.startswith(
        f"Source: {dictionary.MOEDICT_SOURCE}\nㄧㄣˊ ㄏㄤˊ\n1. 一種金融機構。\n2. 做金銀首飾的行業。\n\n"
        f"Source: {dictionary.CEDICT_SOURCE}\n1. bank")
    assert "金瓶梅" not in entry
    assert entry.count("Source: ") == 2


def test_every_reading_is_shown(asked):
    entry = define("長")
    assert "ㄔㄤˊ\n［名］長度。如：「全長」。" in entry and "ㄓㄤˇ\n［動］生育。" in entry


def test_taiwan_spelling_and_readings(asked):
    assert define("台灣").startswith(f"Source: {dictionary.MOEDICT_SOURCE}\nㄊㄞˊ ㄨㄢ\n指臺灣本島。")
    assert asked == ["台灣", "臺灣"]
    assert define("垃圾").startswith(f"Source: {dictionary.CEDICT_SOURCE}\nㄌㄜˋ ㄙㄜˋ\n")


def test_only_cedict_has_it(asked):
    entry = define("手機")
    assert entry.startswith(f"Source: {dictionary.CEDICT_SOURCE}\nㄕㄡˇ ㄐㄧ\ncell phone") and "教育部" not in entry


@pytest.mark.parametrize("reply", [
    httpx.ConnectError("銀行"), httpx.Response(500), httpx.Response(200, text="<html>"),
    httpx.Response(200, json={"odd": 1}), httpx.Response(200, json=[]),
])
def test_moedict_down(asked, monkeypatch, caplog, reply):
    def broken(_):
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(dictionary, "_transport", httpx.MockTransport(broken))
    assert "bank" in define("銀行")
    assert "銀行" not in caplog.text


@pytest.mark.parametrize("text", ["他在銀行工作了十年，終於決定休假，真好。", "hello", "，", "銀行 bank"])
def test_passages_are_not_looked_up(asked, text):
    assert define(text) is None
    assert asked == []


def test_define_route(asked):
    res = ask("銀行")
    assert res.headers["content-type"] == "text/plain; charset=utf-8"
    assert "bank" in res.text and "test reply" not in res.text


def test_falls_back_to_gemini(asked):
    text = ask("很好吃的飯").text
    assert text.startswith("Source: Gemini (AI answer, no dictionary entry found)\n") and "test reply" in text


def test_explain_skips_the_dictionary(asked):
    text = ask("銀行", "explain").text
    assert "test reply" in text and "Source: " not in text
    assert asked == []
