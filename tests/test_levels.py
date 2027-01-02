"""Reading levels from the TOCFL and HSK word lists."""
import json

import pytest
from fastapi.testclient import TestClient

from app import levels, main

EASY = "我的爸爸媽媽在家吃飯，弟弟喝茶。你是學生，他是老師。"
HARD = "政府研議修訂相關法規，學者質疑其正當性，呼籲審慎評估衝擊。"


def level(html, test):
    return next(i for i, percent in enumerate(levels.score(html)[test]["covers"], 1) if percent >= 90)


def test_lists():
    listed = levels._levels()
    assert len(listed) == 26012 and all(0 <= n <= 7 for pair in listed.values() for n in pair)
    assert listed["愛"] == (1, 1) and listed["爱"] == (1, 1)
    assert listed["爸爸"][0] == listed["爸"][0] == 1  # written 爸爸／爸 in the list
    assert "舞台" in listed and not any("臺" in word for word in listed)


@pytest.mark.parametrize("test", levels.TESTS)
def test_harder_text_scores_higher(test):
    assert level(EASY, test) <= 2 and level(HARD, test) >= 5
    covers = levels.score(EASY + HARD)[test]["covers"]
    assert covers == sorted(covers) and covers[-1] == 100


def test_only_the_text_counts():
    plain = levels.score(f"<p>{EASY}</p>")
    page = (f"<html><head><title>{HARD}</title><style>/* {HARD} */</style></head><body><script>'{HARD}'</script>"
            f"<p>{EASY.replace('爸爸', '爸<b>爸</b>').replace('老', '老\U000e01e1')}</p><footer>{HARD}</footer></body></html>")
    assert levels.score(page) == plain
    # Blocks aren't read as one word, but inline tags don't split one
    assert levels.text_of("<p>銀</p><p>行</p>").split() == ["銀", "行"]
    assert levels.text_of("<p>銀<i>行</i></p>").split() == ["銀行"]


def test_words_on_no_list():
    assert [length for _, length in levels._pieces("國民政府", 0)] == [2, 2]  # its parts are listed
    assert levels._pieces("餛", 0) == [(0, 1)]
    scores = levels.score(EASY + "蔣" * 5)["tocfl"]
    assert scores["covers"] == levels.score(EASY)["tocfl"]["covers"] and scores["unlisted"] > 10
    for nothing in ("", "<p>Hello</p>", "<p>你好</p>"):
        assert levels.score(nothing) is None


def test_old_articles(tmp_path, monkeypatch):
    store = main.storage.LocalStorage(tmp_path)
    monkeypatch.setattr(main, "store", store)
    client = TestClient(main.app, headers={"X-Requested-With": "x"})
    saved = client.post("/api/articles", files={"file": ("a.html", f"\ufeff<h1>{EASY}</h1>".encode())}).json()
    assert saved["levels"] == levels.score(EASY)

    path = store.articles / f"{saved['id']}.json"
    path.write_text(json.dumps({k: v for k, v in saved.items() if k != "levels"}))
    assert client.post(f"/api/articles/{saved['id']}/details").json() == {k: saved[k] for k in ("size", "levels", "editable")}
    assert client.get("/api/articles").json() == [saved]

    client.delete(f"/api/articles/{saved['id']}")
    assert client.post(f"/api/articles/{saved['id']}/details").status_code == 404
    assert client.get("/api/articles").json() == []
