import random
from datetime import date
from urllib.parse import parse_qs, urlparse

import pytest

from photostory import cli
from photostory.config import Secrets
from photostory.publish import PublishPlan, Publisher
from photostory.sources.local import LocalSource


def test_album_check_counts_without_fetch_and_distinguishes_missing(cfg, tmp_path, monkeypatch, capsys):
    def forbidden(*args):
        pytest.fail("Album check must not fetch or generate")
    monkeypatch.setattr(LocalSource, "fetch", forbidden)
    monkeypatch.setattr(cli, "run_episode", forbidden)
    config = str(tmp_path / "default.yaml")
    assert cli.main(["album-check", "--config", config, "--source-path", cfg.source.path]) == 0
    assert "13 images found, 12 eligible, 1 skipped" in capsys.readouterr().out
    assert cli.main(["album-check", "--config", config, "--source-path", str(tmp_path / "missing")]) == 2
    result = capsys.readouterr()
    assert "Album access failed" in result.err and "eligible" not in result.out


def test_reordered_caption_input_is_rejected_before_export(cfg, monkeypatch):
    original = cli.fake_episode
    def shuffle(photos, config):
        result = original(photos, config)
        photos.reverse()
        return result
    monkeypatch.setattr(cli, "fake_episode", shuffle)
    monkeypatch.setattr(cli, "write_outputs", lambda *a: pytest.fail("stale inputs reached disk"))
    with pytest.raises(ValueError, match="Photo order or contents changed"):
        cli.run_episode(cfg, source=LocalSource(cfg.source.path), client=None, channels=[],
                        today=date(2026, 12, 8), rng=random.Random(0), dry_run=True)


class MockPrivateOrigin:
    def __init__(self):
        self.objects = {}
        self.now = 0

    def put_object(self, *, Key, Body, **kwargs):
        assert kwargs["CacheControl"] == "private, no-store"
        self.objects[Key] = Body

    def generate_presigned_url(self, op, *, Params, ExpiresIn):
        return f"https://private.invalid/{Params['Key']}?deadline={self.now + ExpiresIn}"

    def get(self, url):
        parsed = urlparse(url)
        deadline = int(parse_qs(parsed.query)["deadline"][0])
        return self.objects.get(parsed.path[1:]) if self.now < deadline else None

    def delete_object(self, *, Bucket, Key):
        self.objects.pop(Key, None)


def test_share_expiry_and_targeted_unpublish_rehearsal(cfg):
    origin = MockPrivateOrigin()
    pub = Publisher(cfg, Secrets(s3_bucket="mock-bucket"), s3_client=origin)
    plan = pub.plan(date(2026, 12, 8))
    pub.upload(plan, "<p>episode</p>", b"cover")
    assert origin.get(plan.page_url) == b"<p>episode</p>"
    assert origin.get(plan.cover_url) == b"cover"
    origin.now = pub.expiry
    assert origin.get(plan.page_url) is None and origin.get(plan.cover_url) is None
    other = pub.plan(date(2026, 12, 7))
    pub.upload(other, "<p>earlier</p>", b"earlier cover")
    with pytest.raises(ValueError, match="exact generated"):
        pub.unpublish(PublishPlan(plan.page_key, other.cover_key, plan.page_url, other.cover_url))
    assert len(origin.objects) == 4
    pub.unpublish(plan)
    pub.unpublish(plan)
    assert set(origin.objects) == {other.page_key, other.cover_key}
