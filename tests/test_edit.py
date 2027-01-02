"""Editing articles made from pasted text."""
import base64
import re
import time
import uuid
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app import ai, highlights, main, pasted, storage

CODE = "\U000e01e1"
JPEGS = [base64.b64encode(b"\xff\xd8\xff" + name).decode() for name in (b"one", b"two", b"three")]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "store", main.storage.LocalStorage(tmp_path))
    return TestClient(main.app, headers={"X-Requested-With": "x"})


def add(client, **body):
    return client.post("/api/articles/text", json=body).json()["id"]


def page(client, article_id):
    res = client.get(f"/api/articles/{article_id}")
    return res.text, res.headers["x-version"]


def edit(client, article_id, **body):
    return client.put(f"/api/articles/{article_id}/text", json={"version": page(client, article_id)[1], **body})


def texts(html):
    return [re.sub(pasted.CODES, "", line) for line in pasted.parse(html.encode()).lines]


def test_edit(client, monkeypatch):
    asked = []

    async def choose(passage, options):
        asked.append(passage)
        return {}

    monkeypatch.setattr(ai, "choose_readings", choose)
    article = add(client, title="手冊", text="他為人很好 & <b>。\n第二段。")
    before = page(client, article)[0]
    asked.clear()
    res = edit(client, article, title="手冊", text="他為人很好 & <b>。\n第二段。\n下一頁，他為人很好。")
    after = page(client, article)[0]
    assert texts(after) == ["手冊", "他為人很好 & <b>。", "第二段。", "下一頁，他為人很好。"]
    assert after.startswith(before[:before.index("\n</body>")])
    assert len(asked) == 1 and "下一頁" in asked[0] and "<b>" not in asked[0]
    assert client.get("/api/articles").json()[0] | res.json() == client.get("/api/articles").json()[0]

    # Only what is new is converted: 里長 is right as it is
    edit(client, article, title="新題目", text="里長來了。")
    edit(client, article, title="新題目", text="里長來了。\n头发和干部在台湾里面。")
    assert texts(page(client, article)[0]) == ["新題目", "里長來了。", "頭髮和幹部在臺灣裡面。"]
    edit(client, article, title="一句", text="一句")  # a first line like the title stays
    assert texts(page(client, article)[0]) == ["一句", "一句"]


def test_photos(client):
    article = add(client, title="題", text="字", photos=JPEGS[:2])
    assert edit(client, article, title="題", text="字", photos=[1, JPEGS[2]]).status_code == 200
    assert [p.decode() for p in pasted.parse(page(client, article)[0].encode()).photos] == JPEGS[1:]
    for bad in ([2], [-1], ["x"], [0] * 21):
        assert edit(client, article, title="題", text="字", photos=bad).status_code in (400, 422)


def test_refused(client):
    article = add(client, title="題", text="字")
    old = page(client, article)[1]
    assert edit(client, article, title="題", text=" \n").status_code == 400
    assert edit(client, article, title="題", text="新").status_code == 200
    stale = client.put(f"/api/articles/{article}/text", json={"version": old, "title": "題", "text": "舊"})
    assert stale.status_code == 409 and texts(page(client, article)[0]) == ["題", "新"]
    uploaded = client.post("/api/articles", files={"file": ("a.html", "<h1>題</h1><p>字</p>")}).json()
    assert uploaded["editable"] is False
    assert edit(client, uploaded["id"], title="題", text="新").status_code == 400
    assert client.put(f"/api/articles/{uuid.uuid4()}/text", json={"version": "", "text": "字"}).status_code == 404


@pytest.mark.parametrize("old, new, marked, expected", [
    ("他在銀行工作。", "他在銀行工作。\n下一頁", "銀行", "銀行"),
    ("他在銀行工作。", "新的一段。\n昨天他在銀行工作。", "銀行", "銀行"),
    ("他在銀行\n工作了十年。", "他在銀行工作了十年。", "工作", "工作"),  # lines joined
    ("他在銀行工作。", "他在銀杏工作。", "銀行工作", "銀杏工作"),
    ("他在銀行工作。", "他在家。", "銀行工作", None),
    ("甲。\n他在銀行。\n乙。", "甲。\n乙。", "銀行", None),
    ("𠮷野家" + CODE + "在銀" + CODE + "行。", "😀𠮷野家在銀行" + CODE + "。", "銀" + CODE + "行", "銀行" + CODE),
])
def test_move(old, new, marked, expected):
    def units(text):
        return len(text.encode("utf-16-le")) // 2

    old, new = "\n題\n" + old, "\n題\n" + new
    start = units(old[:old.index(marked)])
    [span] = highlights.move(old.split("\n"), new.split("\n"), [(start, start + units(marked))])
    found = span and new.encode("utf-16-le")[span[0] * 2:span[1] * 2].decode("utf-16-le")
    assert found == expected


def test_notes_follow(client):
    article, other = add(client, title="題", text="他在銀行。\n朋友。"), str(uuid.uuid4())
    note = {"source": "題", "quote": "字", "context": "", "createdAt": "2027-01-02T00:00:00Z"}
    # The page's text is "\n題\n他在銀行。\n朋友。", with a code of 2 units after 行
    for name, article_id, start, end in (("a", article, 5, 9), ("b", article, 11, 13), ("c", other, 5, 7)):
        res = client.put(f"/api/notes/{uuid.uuid5(uuid.NAMESPACE_DNS, name)}",
                         json={**note, "articleId": article_id, "start": start, "end": end})
        assert res.status_code == 200
    edit(client, article, title="新題", text="昨天他在銀行。")
    found = sorted((n["articleId"] == article, n["start"] or 0, n["end"], n["source"]) for n in client.get("/api/notes").json())
    assert found == [(False, 5, 7, "題"), (True, 0, None, "新題"), (True, 8, 12, "新題")]
    assert edit(client, article, title="新題", text="昨天他在銀行。朋友。").status_code == 200  # with one unplaced


def test_rewriting_a_long_article_is_quick():
    old = ["", *(f"{i}他在銀行工作了{i * 7}年，朋友都說很好。" for i in range(4000))]
    new = ["", *(f"{i * 3}她的朋友在學校裡{i}年了，老師說的都很對。" for i in range(4000))]
    started = time.monotonic()
    highlights.move(old, new, [(5, 9)])
    assert time.monotonic() - started < 20


def test_google_puts_the_text_back_if_notes_fail():
    store = storage.GcpStorage.__new__(storage.GcpStorage)
    store.bucket, store.db = MagicMock(), MagicMock()
    blob = store.bucket.blob.return_value
    blob.download_as_bytes.return_value = b"old"
    store.db.batch.return_value.commit.side_effect = RuntimeError
    with pytest.raises(RuntimeError):
        store.replace_article("a", {"title": "x"}, b"new", {"n": {"start": 1}})
    assert [call.args[0] for call in blob.upload_from_string.call_args_list] == [b"new", b"old"]
