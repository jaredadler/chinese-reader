"""The whole reading flow in a real browser, on desktop and phone-sized screens."""
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).parent.parent
FIXTURE = ROOT / "tests" / "fixtures" / "article.html"
VS = "\U000e01e0"


@pytest.fixture
def server(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "STORAGE": "local", "FAKE_AI": "1", "DATA_DIR": str(tmp_path)}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)], cwd=ROOT, env=env)
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(url, timeout=1).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("server did not start")
        yield url
    finally:
        proc.terminate()
        proc.wait(10)


SCREENS = {
    "desktop": {"viewport": {"width": 1280, "height": 800}},
    "phone": {"viewport": {"width": 390, "height": 844}, "has_touch": True, "is_mobile": True},
}


@pytest.fixture(params=SCREENS)
def page(request, browser, server):
    context = browser.new_context(**SCREENS[request.param], base_url=server)
    page = context.new_page()
    page.press_button = lambda loc: loc.tap() if request.param == "phone" else loc.click()
    problems = []
    page.on("console", lambda m: problems.append(m.text) if m.type in ("error", "warning") else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.problems = problems
    page.goto("/")
    yield page
    context.close()


def select(page, selector, start, end):
    """Select characters of an element's text, as a drag or long press would."""
    page.evaluate("""([selector, start, end]) => {
        const doc = document.getElementById("viewer").contentDocument;
        const walker = doc.createTreeWalker(doc.querySelector(selector), NodeFilter.SHOW_TEXT);
        const range = doc.createRange();
        let pos = 0, node;
        while ((node = walker.nextNode())) {
          if (start >= pos && start <= pos + node.length) range.setStart(node, start - pos);
          if (end >= pos && end <= pos + node.length) { range.setEnd(node, end - pos); break; }
          pos += node.length;
        }
        const sel = doc.getSelection();
        sel.removeAllRanges();
        sel.addRange(range);
    }""", [selector, start, end])


def upload(page, path=FIXTURE):
    page.locator("#fileInput").set_input_files(path)
    article = page.frame_locator("#viewer")
    expect(article.locator("#reader-style")).to_be_attached()
    return article


def test_reading_flow(page):
    page.on("dialog", lambda d: d.accept())
    article = upload(page)
    expect(page.locator("#articleSelect option:checked")).to_have_text("銀行的長假")
    expect(article.locator("#first")).to_contain_text(f"銀行{VS}")

    # "銀行": stop before the invisible code that follows it
    bar = page.locator("#actionBar")
    select(page, "#first", 2, 4)
    expect(bar).to_be_visible()
    box, width = bar.bounding_box(), page.viewport_size["width"]
    assert box["x"] >= 0 and box["x"] + box["width"] <= width  # fits the screen
    with page.expect_request("**/api/explain") as sent:
        page.press_button(page.get_by_role("button", name="Define"))
    body = sent.value.post_data_json
    assert body["text"] == "銀行"
    assert body["context"].startswith("他在銀行工作了十年")
    assert VS not in body["text"] + body["context"]
    expect(page.locator("#aiOutput")).to_contain_text("ㄧㄣˊ ㄏㄤˊ\n1. bank")

    # A later answer replaces the dictionary entry
    page.evaluate("document.getElementById('viewer').contentDocument.getSelection().removeAllRanges()")
    expect(bar).to_be_hidden()
    select(page, "#first", 2, 4)
    page.press_button(page.get_by_role("button", name="Explain"))
    expect(page.locator("#aiOutput")).to_contain_text("This is a test reply.")

    # Highlight the same words; the answer is saved with them
    page.evaluate("document.getElementById('viewer').contentDocument.getSelection().removeAllRanges()")
    expect(bar).to_be_hidden()
    select(page, "#first", 2, 4)
    page.press_button(page.get_by_role("button", name="Highlight", exact=True))
    mark = article.locator("mark.user-hl")
    expect(mark).to_have_text(f"銀行{VS}")  # the code stays with its character

    page.reload()
    expect(mark).to_have_text(f"銀行{VS}")
    expect(page.locator("#noteCount")).to_have_text("1")

    with page.expect_download() as download:
        page.press_button(page.get_by_role("button", name="Export notes"))
    exported = Path(download.value.path()).read_text("utf-8")
    assert "## 銀行\n- Source: 銀行的長假" in exported and "This is a test reply." in exported
    assert VS not in exported

    if not page.locator(".sidebar").is_visible():
        page.press_button(page.get_by_role("button", name="Panel"))
    page.press_button(page.locator("[data-tab=notesPane]"))
    page.press_button(page.locator("#notesPane").get_by_role("button", name="Delete"))
    expect(page.locator("#noteCount")).to_have_text("0")
    expect(mark).to_have_count(0)

    page.press_button(page.locator("#deleteArticleBtn"))
    expect(page.locator("#articleSelect")).to_have_text("No articles yet")
    assert page.problems == []


def test_long_highlight_across_paragraphs(page, tmp_path):
    long = tmp_path / "long.html"
    long.write_text(f"<h1>長文</h1><p id=a>{'文' * 3000}</p><p id=b>{'字' * 3000}</p>", "utf-8")
    article = upload(page, long)
    select(page, "body", 2, 6002)
    page.press_button(page.get_by_role("button", name="Highlight", exact=True))
    expect(article.locator("mark.user-hl")).to_have_count(2)
    page.reload()
    expect(article.locator("mark.user-hl")).to_have_count(2)
    assert page.problems == []


def test_article_scripts_never_run(page, tmp_path):
    bad = tmp_path / "bad.html"
    bad.write_text(
        "<h1>x</h1><script>parent.hacked = 1</script>"
        "<img src='data:,' onerror='parent.hacked = 1'><p id=p>text", "utf-8")
    upload(page, bad)
    page.wait_for_timeout(300)
    assert page.evaluate("window.hacked") is None
