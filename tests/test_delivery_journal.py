import random
import sqlite3
from datetime import date

import pytest

from photostory.cli import run_episode
from photostory.journal import DeliveryNotSent
from photostory.sources.local import LocalSource


class Channel:
    def __init__(self, name, failure=None, identity=None):
        self.name = name
        self.failure = failure
        self.delivery_identity = identity or name
        self.received = []

    def send(self, delivery):
        if self.failure:
            raise self.failure
        self.received.append((delivery.ep.title, tuple(p.jpeg for p in delivery.photos)))


def test_retry_uses_saved_selection_and_never_repeats_successful_email(cfg, tmp_path):
    source = LocalSource(cfg.source.path)
    cfg.delivery_journal = str(tmp_path / "private" / "deliver.sqlite3")
    first, second = Channel("email"), Channel("extra", DeliveryNotSent("not started"))
    kwargs = dict(source=source, today=date(2026, 12, 6), client=None, channels=[first, second])
    with pytest.raises(DeliveryNotSent):
        run_episode(cfg, rng=random.Random(0), **kwargs)
    assert len(first.received) == 1 and second.received == []
    second.failure = None

    def no_photo_access():
        raise AssertionError("a retry must reuse the staged episode")

    source.list_photos = no_photo_access
    run_episode(cfg, rng=random.Random(1), **kwargs)
    run_episode(cfg, rng=random.Random(2), **kwargs)
    assert first.received == second.received
    assert len(first.received) == 1
    with sqlite3.connect(cfg.delivery_journal) as db:
        assert db.execute("SELECT count(*) FROM episode").fetchone()[0] == 1


def test_lost_ack_refuses_automatic_resend_and_changed_destination(cfg, tmp_path):
    cfg.delivery_journal = str(tmp_path / "private.sqlite3")
    source = LocalSource(cfg.source.path)
    channel = Channel("email", TimeoutError("could have sent"))
    kwargs = dict(source=source, today=date(2026, 12, 6), client=None, rng=random.Random(0))
    with pytest.raises(TimeoutError):
        run_episode(cfg, channels=[channel], **kwargs)
    channel.failure = None
    with pytest.raises(RuntimeError, match="uncertain"):
        run_episode(cfg, channels=[channel], **kwargs)
    assert channel.received == []
    with pytest.raises(ValueError, match="recipients changed"):
        run_episode(cfg, channels=[Channel("email", identity="new")], **kwargs)
