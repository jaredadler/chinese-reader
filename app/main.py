"""Routes, security headers and static files."""
import asyncio
import base64
import hashlib
import re
import threading
import uuid
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator, model_validator
from starlette.datastructures import Headers, MutableHeaders

from . import ai, dictionary, highlights, levels, pasted, photo, storage, wikipedia, words

MAX_PHOTO = 4 * 1024 * 1024  # the page shrinks photos to under 1 MB or so
MAX_UPLOAD = 30 * 1024 * 1024  # Cloud Run caps HTTP/1 requests at 32 MiB
CSP = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; "
    "font-src 'self' data:; script-src 'self'; connect-src 'self'; frame-src 'self'; "
    "object-src 'none'; base-uri 'none'"
)

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
store = storage.from_env()


# ---------- security ----------
class Guard:
    """Adds security headers, and refuses writes without the CSRF header."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Content-Security-Policy"] = CSP
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Cache-Control"] = (
                    "no-store" if scope["path"].startswith("/api/")
                    else "private, max-age=2592000" if scope["path"].startswith("/fonts/")
                    else "no-cache"
                )
            await send(message)

        if scope["method"] not in ("GET", "HEAD", "OPTIONS") and not Headers(scope=scope).get(
            "x-requested-with"
        ):
            refusal = JSONResponse({"detail": "Missing X-Requested-With header."}, 403)
            return await refusal(scope, receive, send_with_headers)
        await self.app(scope, receive, send_with_headers)


app.add_middleware(Guard)


@app.exception_handler(RequestValidationError)
async def invalid_request(_: Request, err: RequestValidationError):
    # The page shows `detail` as is, so send a sentence, not FastAPI's list
    first = err.errors()[0]
    field = ".".join(str(part) for part in first["loc"] if part not in ("body", "path"))
    return JSONResponse({"detail": f"{field}: {first['msg']}" if field else first["msg"]}, 422)


# ---------- articles ----------
class _TitleParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = {}
        self.open = None

    def handle_starttag(self, tag, attrs):
        if tag in ("h1", "title") and tag not in self.found:
            self.open = tag
            self.found[tag] = ""

    def handle_endtag(self, tag):
        if tag == self.open:
            self.open = None

    def handle_data(self, data):
        if self.open:
            self.found[self.open] += data


def article_title(html: str, filename: str) -> str:
    parser = _TitleParser()
    parser.feed(html)
    parser.close()
    for text in (parser.found.get("h1"), parser.found.get("title"), Path(filename).stem):
        # Drop the invisible reading codes, from the title only
        text = " ".join(re.sub("[\U000e0100-\U000e01ef]", "", text or "").split())
        if text:
            return text[:300]
    return "Untitled"


@app.get("/api/articles")
def list_articles():
    return store.list_articles()


@app.post("/api/articles")
def add_article(file: UploadFile):
    name = file.filename or ""
    if not name.lower().endswith((".html", ".htm")):
        raise HTTPException(415, "Only .html or .htm files can be uploaded.")
    html = file.file.read(MAX_UPLOAD + 1)
    if len(html) > MAX_UPLOAD:
        raise HTTPException(413, "File is over 30 MB.")
    try:
        text = html.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(400, "The file is not valid UTF-8.") from None
    return save_article(article_title(text, name), html)


def details(html: bytes):
    """What the list shows about an article, besides its title and date."""
    # Without photos, which would take 4 times their size as text
    text = re.sub(rb'"data:image/[^"]*"', b'""', html).decode("utf-8-sig")
    return {"size": len(html), "levels": levels.score(text), "editable": pasted.parse(html) is not None}


def save_article(title, html: bytes):
    if len(html) > MAX_UPLOAD:
        raise HTTPException(413, "The article would be over 30 MB. Remove a photo.")
    meta = {
        "id": str(uuid.uuid4()),
        "title": title,
        "createdAt": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
        **details(html),
    }
    store.add_article(meta, html)
    return meta


@app.post("/api/articles/{article_id}/details")
def add_details(article_id: uuid.UUID):
    """For an article saved before the app noted these."""
    try:
        found = details(store.get_article(str(article_id)))
        store.update_article(str(article_id), found)
    except storage.NotFound:
        raise HTTPException(404, "Article not found.") from None
    return found


class Link(BaseModel):
    url: str = Field(max_length=2000)


importing = asyncio.Lock()  # one at a time, to limit memory use


@app.post("/api/articles/import")
async def import_article(link: Link):
    """Takes up to a few minutes. Saves the article even if the page is closed meanwhile."""
    try:
        wikipedia.title_from(link.url)  # refuse a bad link without waiting for the lock
        async with importing:
            title, html = await wikipedia.load(link.url)
    except wikipedia.ImportFailed as err:
        raise HTTPException(err.status, str(err)) from None
    return await asyncio.to_thread(save_article, title[:300], html.encode())


JPEG = b"\xff\xd8\xff"
counting = threading.Lock()


@app.post("/api/photos/text")
def read_photo(file: UploadFile):
    """The text in one photo, for the reader to check before adding it."""
    image = file.file.read(MAX_PHOTO + 1)
    if len(image) > MAX_PHOTO:
        raise HTTPException(413, "The photo is too large.")
    if not image.startswith(JPEG):
        raise HTTPException(415, "The photo is not a JPEG.")
    with counting:
        allowed = store.count_photo(photo.month(), photo.MONTHLY_LIMIT)
    if not allowed:
        raise HTTPException(
            429, f"That is {photo.MONTHLY_LIMIT} photos this month, the app's limit to stay free of charge.")
    try:
        return {"text": photo.read(image)}
    except photo.PhotoError as err:
        raise HTTPException(502, str(err)) from None


class PastedText(BaseModel):
    title: str = Field("", max_length=300)
    text: str = Field(max_length=100_000)
    gemini: bool = True
    photos: list[Annotated[str, Field(max_length=MAX_PHOTO * 4 // 3 + 4)]] = Field([], max_length=20)  # base64

    @field_validator("photos")
    @classmethod
    def are_jpegs(cls, photos):
        for data in photos:
            if isinstance(data, str) and not base64.b64decode(data, validate=True).startswith(JPEG):
                raise ValueError("must be JPEGs")
        return photos


@app.post("/api/articles/text")
async def add_text(body: PastedText):
    """Like an import, but of text the reader pasted, or checked after a photo was read."""
    async with importing:
        made = await pasted.load(body.title, body.text, body.gemini, [p.encode() for p in body.photos])
    if not made:
        raise HTTPException(400, "There is no text to add.")
    title, html = made
    return await asyncio.to_thread(save_article, title[:300], html)


def version(html: bytes):
    return hashlib.sha256(html).hexdigest()


class EditedText(PastedText):
    version: str = Field(max_length=64)  # the one that was edited
    photos: list[
        Annotated[int, Field(ge=0)]  # a photo the article already has, by position
        | Annotated[str, Field(max_length=MAX_PHOTO * 4 // 3 + 4)]
    ] = Field([], max_length=20)


@app.put("/api/articles/{article_id}/text")
async def edit_text(article_id: uuid.UUID, body: EditedText):
    """Replaces the text of a pasted article. Its highlights move along with their words."""
    async with importing:
        try:
            old = await asyncio.to_thread(store.get_article, str(article_id))
            if version(old) != body.version:
                raise HTTPException(
                    409, "The article has changed since you opened it. Copy your changes, cancel, and edit it again.")
            saved = pasted.parse(old)
            if not saved:
                raise HTTPException(400, "Only pasted text and photos can be edited.")
            if any(isinstance(p, int) and p >= len(saved.photos) for p in body.photos):
                raise HTTPException(400, "The article has no such photo.")
            photos = [saved.photos[p] if isinstance(p, int) else p.encode() for p in body.photos]
            made = await pasted.edit(saved, body.title, body.text, body.gemini, photos)
            if not made:
                raise HTTPException(400, "There is no text to save.")
            title, html = made
            if len(html) > MAX_UPLOAD:
                raise HTTPException(413, "The article would be over 30 MB. Remove a photo.")
            return await asyncio.to_thread(replace_article, str(article_id), title[:300], saved.lines, html)
        except storage.NotFound:
            raise HTTPException(404, "Article not found.") from None


def replace_article(article_id, title, old_lines, html):
    changes = {"title": title, **details(html)}
    notes = [n for n in store.list_notes() if n["articleId"] == article_id]
    placed = [n for n in notes if n["start"] is not None]
    spans = highlights.move(
        ["", *old_lines], ["", *pasted.parse(html).lines], [(n["start"], n["end"]) for n in placed]) if placed else []
    moved = {n["id"]: {"source": title} for n in notes}
    for note, span in zip(placed, spans):
        moved[note["id"]] |= dict(zip(("start", "end"), span or (None, None)))
    store.replace_article(article_id, changes, html, moved)
    return {"id": article_id, **changes}


@app.get("/api/articles/{article_id}")
def get_article(article_id: uuid.UUID):
    try:
        html = store.get_article(str(article_id))
    except storage.NotFound:
        raise HTTPException(404, "Article not found.") from None
    # Never text/html: untrusted markup is only rendered in the sandboxed iframe
    return Response(html, media_type="text/plain; charset=utf-8", headers={"X-Version": version(html)})


@app.delete("/api/articles/{article_id}")
def delete_article(article_id: uuid.UUID):
    store.delete_article(str(article_id))
    return {}


# ---------- notes ----------
Offset = Annotated[int, Field(ge=0, le=100_000_000)]


class Note(BaseModel):
    articleId: uuid.UUID
    source: str = Field(max_length=500)
    start: Offset | None  # None once its text was edited away
    end: Offset | None
    quote: str = Field(min_length=1, max_length=20_000)
    context: str = Field(max_length=4000)
    aiNote: str = Field("", max_length=20_000)
    createdAt: str = Field(max_length=40)

    @field_validator("createdAt")
    @classmethod
    def is_iso(cls, value):
        datetime.fromisoformat(value)
        return value

    @model_validator(mode="after")
    def in_order(self):
        if self.start is None and self.end is None:
            return self
        if self.start is None or self.end is None or self.end <= self.start:
            raise ValueError("end must be after start")
        return self


@app.get("/api/notes")
def list_notes():
    return store.list_notes()


@app.put("/api/notes/{note_id}")
def put_note(note_id: uuid.UUID, note: Note):
    store.put_note({"id": str(note_id), **note.model_dump(mode="json")})
    return {}


@app.delete("/api/notes/{note_id}")
def delete_note(note_id: uuid.UUID):
    store.delete_note(str(note_id))
    return {}


# ---------- dictionary and AI ----------
# How each button's Gemini requests are labelled in billing and logs
FEATURES = {"define": "define", "explain": "explain-chinese", "english": "explain-english"}
AI_LABEL = "Source: Gemini (AI answer, no dictionary entry found)\n"


class Explain(BaseModel):
    action: Literal["define", "explain", "english"]
    text: str = Field(min_length=1, max_length=1000)
    context: str = Field("", max_length=4000)


@app.post("/api/explain")
async def explain(body: Explain):
    action, label = body.action, ""
    if action == "define":
        entry = await dictionary.define(body.text)
        if entry:
            return Response(entry, media_type="text/plain; charset=utf-8")
        action, label = "explain", AI_LABEL
    pieces = ai.explain(action, body.text, body.context, FEATURES[body.action])
    try:
        # Wait for the first piece, so an early failure is a real error status
        first = await anext(pieces)
    except ai.AIError as err:
        raise HTTPException(502, str(err)) from None

    async def reply():
        yield label + first
        async for piece in pieces:
            yield piece

    return StreamingResponse(reply(), media_type="text/plain; charset=utf-8")


# ---------- words ----------
class Texts(BaseModel):
    texts: list[str] = Field(max_length=100_000)


@app.post("/api/words")
def split_words(body: Texts):
    """For each text, the length of each word in characters, and how common the word is."""
    split = [words.split(text) for text in body.texts]
    return {
        "lengths": [[len(word) for word in text] for text in split],
        "ranks": [[words.rank(word) for word in text] for text in split],
    }


@app.get("/fonts/BpmfZihiKaiStd.woff2")
def old_font():
    """Articles added before the font was changed still ask for it by this name."""
    return RedirectResponse("/fonts/BpmfReaderKai.woff2")


app.mount("/", StaticFiles(directory=Path(__file__).parent.parent / "static", html=True))
