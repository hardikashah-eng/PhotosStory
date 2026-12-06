"""Local durable weekly delivery checkpoints, containing private episode data."""
from __future__ import annotations

import base64
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import asdict
from datetime import date
from pathlib import Path

from .deliver import Delivery
from .models import Episode
from .render import LinkEmail, Rendered
from .share import SharePack
from .sources.base import Photo, PhotoRef


class DeliveryNotSent(RuntimeError):
    """The adapter knows the external delivery call did not start."""


def _encoded(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _bytes(value: str) -> bytes:
    return base64.b64decode(value, validate=True)


def pack(delivery: Delivery, out_dir: Path) -> str:
    share = delivery.share
    return json.dumps({
        "episode": delivery.ep.model_dump(mode="json"),
        "rendered": asdict(delivery.rendered),
        "photos": [{
            "id": p.ref.id, "name": p.ref.name, "jpeg": _encoded(p.jpeg),
            "width": p.width, "height": p.height,
        } for p in delivery.photos],
        "cover_index": next(i for i, p in enumerate(delivery.photos) if delivery.cover is p),
        "link": asdict(delivery.link) if delivery.link else None,
        "share": {
            "cards": [[p.name, _encoded(p.read_bytes())] for p in share.cards],
            "polls": [share.polls.name, _encoded(share.polls.read_bytes())] if share.polls else None,
            "video": [share.video.name, _encoded(share.video.read_bytes())] if share.video else None,
        } if share else None,
        "out_dir": str(out_dir),
    })


def unpack(payload: str, private_out: Path) -> tuple[Delivery, Path]:
    data = json.loads(payload)
    photos = [
        Photo(PhotoRef(p["id"], p["name"]), _bytes(p["jpeg"]), p["width"], p["height"])
        for p in data["photos"]
    ]
    share = None
    if saved := data["share"]:
        private_out.mkdir(parents=True, exist_ok=True, mode=0o700)

        def restore(record, directory):
            if record is None:
                return None
            name, body = record
            if not name or name in {".", ".."} or name != Path(name).name:
                raise ValueError("Invalid checkpoint attachment filename")
            directory.mkdir(exist_ok=True, mode=0o700)
            target = directory / name
            from tempfile import NamedTemporaryFile
            with NamedTemporaryFile(dir=directory, delete=False) as handle:
                handle.write(_bytes(body))
            os.replace(handle.name, target)
            return target

        share = SharePack(
            dir=private_out,
            cards=[restore(record, private_out / "cards") for record in saved["cards"]],
            polls=restore(saved["polls"], private_out),
            video=restore(saved["video"], private_out),
        )
    return Delivery(
        ep=Episode.model_validate(data["episode"]), rendered=Rendered(**data["rendered"]),
        photos=photos, cover=photos[data["cover_index"]],
        link=LinkEmail(**data["link"]) if data["link"] else None, share=share,
    ), Path(data["out_dir"])


class Journal:
    def __init__(self, path: str, day: date, destinations: dict[str, str]):
        self.path = Path(path)
        self.key = day.isoformat()
        self.destinations = json.dumps(destinations, sort_keys=True)
        self.path.parent.mkdir(exist_ok=True, parents=True)
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            if self.path.is_symlink():
                raise ValueError("Delivery journal must not be a symlink")
            if os.name != "nt" and self.path.stat().st_mode & 0o077:
                raise ValueError("Delivery journal has unsafe permissions; require mode 0600")
        else:
            os.close(fd)
        with closing(self._db()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS episode (
                    day TEXT PRIMARY KEY, destinations TEXT NOT NULL, payload TEXT NOT NULL,
                    page_url TEXT
                );
                CREATE TABLE IF NOT EXISTS channel (
                    day TEXT NOT NULL, name TEXT NOT NULL, status TEXT NOT NULL,
                    PRIMARY KEY(day, name)
                );
            """)

    def _db(self):
        return sqlite3.connect(self.path, timeout=30)

    def load(self):
        with closing(self._db()) as db:
            row = db.execute(
                "SELECT destinations,payload,page_url FROM episode WHERE day=?", (self.key,),
            ).fetchone()
        if row is None:
            return None
        if row[0] != self.destinations:
            raise ValueError("Delivery channels or recipients changed for this episode")
        return row[1:]

    def stage(self, delivery: Delivery, out_dir: Path, page_url: str | None) -> None:
        payload = pack(delivery, out_dir)
        with closing(self._db()) as db, db:
            changed = db.execute(
                "INSERT OR IGNORE INTO episode VALUES (?,?,?,?)",
                (self.key, self.destinations, payload, page_url),
            ).rowcount
        if not changed:
            raise RuntimeError("Another process staged this episode; rerun to use the saved copy")

    def reserve(self, name: str) -> bool:
        """Write sending status before the external operation; never guess delivery state."""
        with closing(self._db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM channel WHERE day=? AND name=?", (self.key, name)).fetchone()
            if row and row[0] == "sent":
                return False
            if row and row[0] == "sending":
                raise RuntimeError(f"Delivery to {name} is uncertain; verify it before retrying")
            db.execute(
                "INSERT OR REPLACE INTO channel VALUES (?,?,'sending')", (self.key, name),
            )
        return True

    def complete(self, name: str, delivered: bool):
        with closing(self._db()) as db, db:
            db.execute(
                "UPDATE channel SET status=? WHERE day=? AND name=?",
                ("sent" if delivered else "ready", self.key, name),
            )
