"""Local, explicit approval of exact normalized photos before generation."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from io import BytesIO
from datetime import date
from pathlib import Path

from markupsafe import escape
from PIL import Image

from .selector import photo_key
from .sources.base import Photo, PhotoRef, PhotoSource


def digest(photo: Photo) -> str:
    return hashlib.sha256(photo.jpeg).hexdigest()


def focal_crop(jpeg: bytes, width: int, height: int, x: float, y: float) -> str:
    """Return a local-only crop, centering the focal point when edges allow."""
    if not (0 <= x <= 1 and 0 <= y <= 1):
        raise ValueError("Cover focal coordinates must be between 0 and 1")
    with Image.open(BytesIO(jpeg)) as image:
        iw, ih = image.size
        scale = max(width / iw, height / ih)
        cw, ch = width / scale, height / scale
        left = max(0, min(x * iw - cw / 2, iw - cw))
        top = max(0, min(y * ih - ch / 2, ih - ch))
        output = BytesIO()
        image.convert("RGB").resize((width, height), Image.Resampling.LANCZOS,
                                    box=(left, top, min(iw, left + cw), min(ih, top + ch))).save(output, "JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode()


def review_page(photos: list[Photo], episode_date: date, *, max_count: int = 10,
                focal: tuple[float, float] = (0.5, 0.5)) -> str:
    """Self-contained local review page. Nothing is selected by default."""
    cards = "".join(
        f'<label class="card"><img src="data:image/jpeg;base64,{base64.b64encode(p.jpeg).decode()}" alt="">'
        f'<span><input type="checkbox" data-id="{photo_key(p.ref.id)}" data-sha="{digest(p)}"> '
        f'Include {escape(p.ref.name)}</span><details><summary>Cover crop preview</summary>'
        f'<img src="{focal_crop(p.jpeg, 320, 180, *focal)}" alt="Landscape cover crop">'
        f'<img src="{focal_crop(p.jpeg, 180, 320, *focal)}" alt="Portrait cover crop"></details></label>'
        for p in photos
    )
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex,noarchive">
<title>Private PhotoStory review</title>
<style>body{{max-width:60rem;margin:auto;padding:1rem;font:1rem system-ui}}main{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,15rem),1fr));gap:1rem}}.card{{border:1px solid;padding:.5rem;overflow-wrap:anywhere}}img{{display:block;width:100%;height:12rem;object-fit:contain}}button{{margin-block:1rem}}</style>
</head><body><h1>Choose photos for {episode_date.isoformat()}</h1>
<p>Select 3 to {max_count} photos. Only checked photos will be included. This file contains private images; keep it local.</p>
<main>{cards}</main><p id="preview" role="status">0 selected.</p><button type="button" id="download">Download approval file</button>
<p role="status" id="result"></p><script>
document.querySelector("main").onchange = () => {{
 const count = document.querySelectorAll("main input:checked").length;
 document.getElementById("preview").textContent =
    count + (count < 3 ? " selected for local review. Publishing still requires at least 3." : " selected.");
}};
document.getElementById("download").onclick = () => {{
 const photos = Array.from(document.querySelectorAll("input:checked"), n => ({{id:n.dataset.id,sha256:n.dataset.sha}}));
 if (photos.length < 3) {{ document.getElementById("result").textContent="Select at least three photos."; return; }}
 if (photos.length > {max_count}) {{ document.getElementById("result").textContent="Select at most {max_count} photos."; return; }}
 const url = URL.createObjectURL(new Blob([JSON.stringify({{version:1,date:"{episode_date.isoformat()}",photos}})], {{type:"application/json"}}));
 const a = document.createElement("a"); a.href=url; a.download="photo-approval-{episode_date.isoformat()}.json"; a.click();
 setTimeout(() => URL.revokeObjectURL(url), 1000);
 document.getElementById("result").textContent="Approval file created; nothing was published.";
}};
</script></body></html>"""


def write_private(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # No silent overwrite, and no world-readable file even with the default umask.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(value)


def reviewed_photos(path: Path, today: date, refs: list[PhotoRef], source: PhotoSource,
                    max_side: int, max_count: int) -> list[Photo]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != 1 or data.get("date") != today.isoformat():
        raise ValueError("Approval must be a version 1 file for this episode date")
    chosen = data.get("photos")
    if not isinstance(chosen, list) or not 3 <= len(chosen) <= max_count:
        raise ValueError(f"Approve between 3 and {max_count} photos")
    allowed = {photo_key(p.id): p for p in refs}
    photos = []
    seen = set()
    for row in chosen:
        key = row.get("id") if isinstance(row, dict) else None
        if not isinstance(key, str) or key not in allowed or key in seen:
            raise ValueError("Approval has unknown, filtered or duplicate photos; create a new review")
        seen.add(key)
        photo = source.fetch(allowed[key], max_side)
        if digest(photo) != row.get("sha256"):
            raise ValueError("An approved photo changed. Create a new review; no substitutions were made.")
        photos.append(photo)
    return photos



def approval_matches(path: Path, day: date, photos: list[Photo]) -> bool:
    """Do not deliver a previously staged episode against a changed approval."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("version") != 1 or data.get("date") != day.isoformat():
        return False
    return data.get("photos") == [
        {"id": photo_key(p.ref.id), "sha256": digest(p)} for p in photos
    ]
