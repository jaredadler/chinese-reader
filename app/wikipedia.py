"""Turns a Chinese Wikipedia article into a simple HTML page with zhuyin."""
import asyncio
import html
import re
from urllib.parse import unquote, urlsplit

import httpx
from bs4 import BeautifulSoup, Comment, NavigableString

from . import annotate

API = "https://zh.wikipedia.org/w/api.php"
AGENT = "ZhuyinReader/1.0 (self-hosted reading app)"
HOSTS = ("zh.wikipedia.org", "zh.m.wikipedia.org")
PATH = re.compile(r"/(?:wiki|zh|zh-(?:hans|hant|cn|tw|hk|mo|sg|my))/(.+)")

BLOCKS = ("h2", "h3", "h4", "p", "li", "dt", "dd", "blockquote", "figcaption")
KEEP = {*BLOCKS, "ul", "ol", "dl", "figure", "img", "b", "sub", "sup", "br"}
REMOVE = (
    "style, script, link, meta, table, .reference, .noprint, .hatnote, .navbox, .side-box, .reflist, "
    ".metadata, .mw-editsection, .mw-empty-elt, .toc, .noteTA, audio, video, math, sup.nowrap"
)
# Sections about the article rather than part of it
SKIP_SECTIONS = {
    "注釋", "註釋", "注解", "註解", "腳註", "參見", "參看", "相關條目", "參考", "參考文獻", "參考資料",
    "參考書目", "資料來源", "來源", "延伸閱讀", "外部連結", "外部鏈接",
}
PAGE = """<!doctype html>
<html lang="zh-Hant-TW">
<head><meta charset="utf-8"><title>{title}</title>
<style>
@font-face {{ font-family:"BpmfZihiKaiStd"; src:url("/fonts/BpmfZihiKaiStd.woff2") format("woff2"); }}
body {{ font-family:"BpmfZihiKaiStd", "Noto Sans TC", sans-serif; }}
figure {{ margin:1em 0; }}
figcaption, footer {{ font-size:.8em; }}
</style></head>
<body>
<h1>{heading}</h1>
{body}
<footer><p>{source}<br>{url}</p></footer>
</body>
</html>
"""


class ImportFailed(Exception):
    """The message is safe to show."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


_transport = None  # replaced in tests


def title_from(url):
    """The article a link points to. Only the title is used; the link itself is never opened."""
    try:
        parts = urlsplit(url.strip())
        match = PATH.fullmatch(parts.path)
        ok = parts.scheme in ("http", "https") and parts.netloc.lower() in HOSTS and match
    except ValueError:
        ok = False
    if not ok:
        raise ImportFailed(
            "Only Chinese Wikipedia articles can be added for now, such as https://zh.wikipedia.org/wiki/臺灣")
    return unquote(match[1]).replace("_", " ")


async def _call(client, **params):
    res = await client.get(API, params={"format": "json", "formatversion": 2, **params})
    res.raise_for_status()
    return res.json()


async def _fetch(title):
    """(title, article HTML, version number), in Taiwan's characters and vocabulary."""
    missing = ImportFailed("Wikipedia has no article with that address.")
    if "|" in title:  # would ask for several pages
        raise missing
    try:
        async with httpx.AsyncClient(
            timeout=30, headers={"User-Agent": AGENT}, transport=_transport) as client:
            found = await _call(client, action="query", titles=title, redirects=1, converttitles=1)
            page = (found.get("query", {}).get("pages") or [{"missing": True}])[0]
            if page.get("missing") or page.get("invalid"):
                raise missing
            if page["ns"] != 0:
                raise ImportFailed("That is a Wikipedia page, but not an article.")
            parsed = (await _call(
                client, action="parse", page=page["title"], prop="text|displaytitle|revid",
                variant="zh-tw", disableeditsection=1, disabletoc=1))["parse"]
            return parsed["displaytitle"], parsed["text"], parsed["revid"]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as err:
        raise ImportFailed("Wikipedia could not be read. Try again shortly.", 502) from err


def _clean(source):
    """Only headings, text, lists and pictures, without attributes."""
    soup = BeautifulSoup(source, "html.parser")
    root = soup.select_one(".mw-parser-output") or soup
    for node in root.find_all(string=lambda s: isinstance(s, Comment)):
        node.extract()
    for tag in root.select(REMOVE):
        tag.decompose()
    for figure in root.find_all("figure"):
        image = figure.find("img")
        src = re.sub(r"\?.*", "", image.get("src", "")) if image else ""
        if not re.match(r"//(?:upload|thumb)\.wikimedia\.org/", src):
            figure.decompose()
            continue
        size = {k: image[k] for k in ("width", "height") if str(image.get(k, "")).isdigit()}
        caption = figure.find("figcaption")
        picture = soup.new_tag("img", attrs={
            "src": f"https:{src}", "alt": "", "referrerpolicy": "no-referrer", "loading": "lazy", **size})
        figure.clear()
        figure.append(picture)
        if caption and caption.get_text(strip=True):
            figure.append(caption)
    for tag in root.find_all(True):
        if tag.name == "img" and tag.parent.name == "figure":
            continue
        if tag.name == "img":
            tag.decompose()
        elif tag.name in KEEP:
            tag.attrs = {}
        else:
            tag.unwrap()
    root.smooth()
    # Text outside any paragraph
    for node in list(root.find_all(string=True, recursive=False)):
        if node.strip():
            node.wrap(soup.new_tag("p"))
    for tag in reversed(root.find_all(["p", "li", "ul", "ol", "dl", "dt", "dd", "b", "blockquote"])):
        if not tag.get_text(strip=True) and not tag.find("img"):
            tag.decompose()
    _drop_sections(root)
    return root


def _drop_sections(root):
    level = lambda tag: int(tag.name[1]) if re.fullmatch("h[2-4]", tag.name or "") else 9
    skipping = None
    for tag in root.find_all(True, recursive=False):
        if skipping and level(tag) <= skipping:
            skipping = None
        if not skipping and level(tag) < 9 and re.sub(r"\s", "", tag.get_text()) in SKIP_SECTIONS:
            skipping = level(tag)
        if skipping:
            tag.decompose()
    following = 0  # drop headings left with nothing under them
    for tag in reversed(root.find_all(True, recursive=False)):
        if level(tag) < 9 and level(tag) >= following:
            tag.decompose()
        else:
            following = level(tag)


async def load(url):
    """(title, annotated HTML). Raises ImportFailed."""
    display, source, version = await _fetch(title_from(url))
    title = BeautifulSoup(display, "html.parser").get_text()
    root = await asyncio.to_thread(_clean, source)

    # Annotate each block as a whole, since a word can be partly bold
    blocks = {}
    for node in root.find_all(string=True):
        block = node.find_parent(BLOCKS)
        if block:
            blocks.setdefault(id(block), []).append(node)
    if not blocks:
        raise ImportFailed("That article has no text to read.")
    credit = f"來源：維基百科〈{title}〉，以 CC BY-SA 4.0 授權。文字經過整理並加上注音。"
    texts = [title, credit, *("".join(nodes) for nodes in blocks.values())]
    heading, credit, *annotated = await annotate.annotate(texts)
    for nodes, text in zip(blocks.values(), annotated):
        pieces = iter(re.findall(r"[^\U000e0100-\U000e01ef][\U000e0100-\U000e01ef]?", text, re.S))
        for node in nodes:
            node.replace_with(NavigableString("".join(next(pieces) for _ in node)))

    return title, PAGE.format(
        title=html.escape(title), heading=html.escape(heading), body=root.decode_contents(),
        source=html.escape(credit), url=f"https://zh.wikipedia.org/?oldid={int(version)}")
