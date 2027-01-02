"""Article and note storage. One interface, two backends: local files and Google Cloud."""
import json
import os
from pathlib import Path


class NotFound(Exception):
    pass


class LocalStorage:
    """Keeps everything in a folder. For development and tests."""

    def __init__(self, root):
        self.articles = Path(root) / "articles"
        self.notes = Path(root) / "notes"
        self.articles.mkdir(parents=True, exist_ok=True)
        self.notes.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _write(path, data: bytes):
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)

    @staticmethod
    def _load(folder):
        return [json.loads(p.read_text("utf-8")) for p in folder.glob("*.json")]

    def list_articles(self):
        return sorted(self._load(self.articles), key=lambda a: a["createdAt"], reverse=True)

    def add_article(self, meta, html: bytes):
        self._write(self.articles / f"{meta['id']}.html", html)
        self._write(self.articles / f"{meta['id']}.json", json.dumps(meta).encode())

    def update_article(self, article_id, changes):
        path = self.articles / f"{article_id}.json"
        try:
            meta = json.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            raise NotFound from None
        self._write(path, json.dumps({**meta, **changes}).encode())

    def get_article(self, article_id) -> bytes:
        try:
            return (self.articles / f"{article_id}.html").read_bytes()
        except FileNotFoundError:
            raise NotFound from None

    def replace_article(self, article_id, changes, html: bytes, notes):
        """New content and details, with changes to its notes: {note id: {field: value}}."""
        self.update_article(article_id, changes)
        self._write(self.articles / f"{article_id}.html", html)
        for note_id, change in notes.items():
            path = self.notes / f"{note_id}.json"
            if path.exists():
                self._write(path, json.dumps({**json.loads(path.read_text("utf-8")), **change}).encode())

    def delete_article(self, article_id):
        (self.articles / f"{article_id}.json").unlink(missing_ok=True)
        (self.articles / f"{article_id}.html").unlink(missing_ok=True)

    def list_notes(self):
        return self._load(self.notes)

    def put_note(self, note):
        self._write(self.notes / f"{note['id']}.json", json.dumps(note).encode())

    def delete_note(self, note_id):
        (self.notes / f"{note_id}.json").unlink(missing_ok=True)

    def count_photo(self, month, limit):
        """Counts one more photo this month. False if that would pass the limit."""
        path = self.articles.parent / f"photos-{month}.json"
        count = json.loads(path.read_text()) if path.exists() else 0
        if count >= limit:
            return False
        self._write(path, json.dumps(count + 1).encode())
        return True


class GcpStorage:
    """Article HTML in Cloud Storage; article details and notes in Firestore."""

    def __init__(self, bucket, database):
        from google.cloud import firestore, storage

        self.bucket = storage.Client().bucket(bucket)
        self.db = firestore.Client(database=database)

    def _blob(self, article_id):
        return self.bucket.blob(f"articles/{article_id}.html")

    def _all(self, collection):
        return [doc.to_dict() for doc in self.db.collection(collection).stream()]

    def list_articles(self):
        return sorted(self._all("articles"), key=lambda a: a["createdAt"], reverse=True)

    def add_article(self, meta, html: bytes):
        # File first, so a listed article always has its content
        self._blob(meta["id"]).upload_from_string(html, content_type="text/plain; charset=utf-8")
        self.db.collection("articles").document(meta["id"]).set(meta)

    def update_article(self, article_id, changes):
        from google.api_core.exceptions import NotFound as GoogleNotFound

        try:
            self.db.collection("articles").document(article_id).update(changes)
        except GoogleNotFound:
            raise NotFound from None

    def get_article(self, article_id) -> bytes:
        from google.api_core.exceptions import NotFound as GoogleNotFound

        try:
            return self._blob(article_id).download_as_bytes()
        except GoogleNotFound:
            raise NotFound from None

    def replace_article(self, article_id, changes, html: bytes, notes):
        old = self.get_article(article_id)
        batch = self.db.batch()
        batch.update(self.db.collection("articles").document(article_id), changes)
        for note_id, change in notes.items():
            batch.update(self.db.collection("notes").document(note_id), change)
        blob = self._blob(article_id)
        blob.upload_from_string(html, content_type="text/plain; charset=utf-8")
        try:
            batch.commit()  # all or nothing
        except Exception:
            # Highlights must match the text, so put the old one back
            blob.upload_from_string(old, content_type="text/plain; charset=utf-8")
            raise

    def delete_article(self, article_id):
        from google.api_core.exceptions import NotFound as GoogleNotFound

        self.db.collection("articles").document(article_id).delete()
        try:
            self._blob(article_id).delete()
        except GoogleNotFound:
            pass

    def list_notes(self):
        return self._all("notes")

    def put_note(self, note):
        self.db.collection("notes").document(note["id"]).set(note)

    def delete_note(self, note_id):
        self.db.collection("notes").document(note_id).delete()

    def count_photo(self, month, limit):
        from google.cloud import firestore

        usage = self.db.collection("usage").document(month)
        if ((usage.get().to_dict() or {}).get("photos", 0)) >= limit:
            return False
        usage.set({"photos": firestore.Increment(1)}, merge=True)
        return True


def from_env():
    kind = os.environ.get("STORAGE", "local")
    if kind == "local":
        return LocalStorage(os.environ.get("DATA_DIR", "data"))
    if kind == "gcp":
        return GcpStorage(os.environ["BUCKET"], os.environ.get("FIRESTORE_DB", "zhuyin"))
    raise RuntimeError(f"Unknown STORAGE value: {kind!r} (use 'local' or 'gcp')")
