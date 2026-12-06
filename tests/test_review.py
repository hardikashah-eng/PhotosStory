import base64
import json
import random
from datetime import date
from types import SimpleNamespace

import pytest

from photostory.cli import main, run_episode
from photostory.review import digest, review_page
from photostory.selector import photo_key
from photostory.sources.local import LocalSource


def test_review_approval_filters_every_consumer(cfg, tmp_path, monkeypatch):
    src = LocalSource(cfg.source.path)
    refs = [r for r in src.list_photos() if "screenshot" not in r.name.lower()]
    source_photos = [src.fetch(r, cfg.llm.image_max_side) for r in refs[:4]]
    selected, omitted = source_photos[:3], source_photos[3]
    today = date(2026, 12, 6)
    approval = tmp_path / "approval.json"
    approval.write_text(json.dumps({"version": 1, "date": today.isoformat(), "photos": [
        {"id": photo_key(p.ref.id), "sha256": digest(p)} for p in selected
    ]}))
    cfg.review_required = True
    cfg.whatsapp.enabled = True
    observed = {}

    def share(ep, photos, path, **opts):
        observed["cards_and_video"] = [p.jpeg for p in photos]
        return SimpleNamespace(cards=[], video=None)

    class Publisher:
        mode = "public"

        def plan(self, date):
            return SimpleNamespace(cover_url="https://example.invalid/cover.jpg", page_url="https://example.invalid/story")

        def upload(self, plan, html, cover):
            observed["preview"] = cover
            observed["page"] = html

    class Channel:
        name = "test"

        def send(self, delivery):
            observed["email"] = [p.jpeg for p in delivery.photos]

    monkeypatch.setattr("photostory.share.build_share_pack", share)
    result = run_episode(cfg, source=src, client=None, channels=[Channel()], publisher=Publisher(),
                         today=today, rng=random.Random(0), review_file=approval)
    assert len(observed["email"]) == len(observed["cards_and_video"]) == 3
    assert all(omitted.jpeg not in observed[k] for k in ("email", "cards_and_video"))
    assert observed["preview"] in [p.jpeg for p in selected]
    assert base64.b64encode(omitted.jpeg).decode() not in observed["page"]
    assert omitted.ref.name not in (result.out_dir / "photos.json").read_text()
    assert result.out_dir.name.startswith("reviewed-")


def test_review_mutation_and_missing_review_fail_closed(cfg, tmp_path):
    src = LocalSource(cfg.source.path)
    photos = [src.fetch(r, cfg.llm.image_max_side) for r in src.list_photos() if "screenshot" not in r.name.lower()][:3]
    today = date(2026, 12, 6)
    approval = tmp_path / "forged.json"
    approval.write_text(json.dumps({"version": 1, "date": today.isoformat(), "photos": [
        {"id": photo_key(p.ref.id), "sha256": "0" * 64} for p in photos
    ]}))
    cfg.review_required = True
    kwargs = dict(source=src, client=None, channels=[], today=today, rng=random.Random(0))
    with pytest.raises(ValueError, match="required"):
        run_episode(cfg, **kwargs)
    with pytest.raises(ValueError, match="changed"):
        run_episode(cfg, **kwargs, review_file=approval)
    assert not (tmp_path / "out").exists()


def test_cli_review_is_local_and_opt_in(cfg, tmp_path):
    path = tmp_path / "review.html"
    assert main(["review", "--source-path", cfg.source.path, "--config", str(tmp_path / "no.yaml"), "--out", str(path)]) == 0
    html = path.read_text()
    assert html.count('type="checkbox"') == 12  # all 12 shortlist candidates, not the default final 10
    assert "Select at most 10 photos" in html
    assert "Screenshot" not in html
    assert "data:image/jpeg;base64," in html
    assert "type=\"checkbox\" checked" not in path.read_text()
    assert path.stat().st_mode & 0o077 == 0
    assert "Select at least three" in review_page([], date.today())
