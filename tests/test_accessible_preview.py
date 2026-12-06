import shutil
import subprocess
from datetime import date

import pytest

from photostory.generator import fake_episode
from photostory.render import render_episode
from photostory.share import W, H, _launch, card_pages, fit_chapter_card

from .conftest import make_photos
from .test_share import needs_browser


@needs_browser
def test_narrow_story_is_keyboard_operable(cfg):
    from playwright.sync_api import sync_playwright

    photos = make_photos(3)
    ep = fake_episode(photos, cfg)
    ep.story[0].text += " " + "unbroken" * 80
    doc = render_episode(ep, photos, date(2026, 12, 6), "Family").page_html
    with sync_playwright() as pw:
        browser = _launch(pw)
        page = browser.new_page(viewport={"width": 320, "height": 750}, reduced_motion="reduce")
        page.set_content(doc)
        assert page.evaluate("document.documentElement.scrollWidth") == 320
        page.keyboard.press("Tab")
        assert page.evaluate("document.activeElement.textContent") == "Skip to episode"
        quiz = page.locator(".quiz-q").first
        answer = quiz.locator("button").first
        answer.focus()
        page.keyboard.press("Enter")
        assert quiz.locator("[role=status]").inner_text()
        assert answer.get_attribute("aria-disabled") == "true"
        assert answer.evaluate("n => n === document.activeElement")
        page.keyboard.press("Tab")
        assert quiz.locator("button").nth(1).evaluate("n => n === document.activeElement")
        assert page.locator("#song h3").inner_text() == ep.song.title
        browser.close()


@needs_browser
def test_long_caption_fits_without_truncation(cfg):
    from playwright.sync_api import sync_playwright

    photos = make_photos(3)
    ep = fake_episode(photos, cfg)
    first = next(c for c in ep.captions if c.photo == ep.story[0].photo)
    first.caption = (("A long but readable caption from the family archive. " * 15).strip())
    with sync_playwright() as pw:
        browser = _launch(pw)
        page = browser.new_page(viewport={"width": W, "height": H})
        page.set_content(card_pages(ep, photos)[1][1])
        assert fit_chapter_card(page)
        assert first.caption in page.locator(".cap").inner_text()
        assert page.locator(".cap").bounding_box()["height"] > 100
        assert page.locator(".body").bounding_box()["y"] + page.locator(".body").bounding_box()["height"] < page.locator(".foot").bounding_box()["y"]
        browser.close()



@needs_browser
@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_unfittable_caption_skips_only_its_card_and_video_scene(cfg, tmp_path):
    from photostory.share import build_share_pack

    photos = make_photos(3)
    ep = fake_episode(photos, cfg)
    first = next(c for c in ep.captions if c.photo == ep.story[0].photo)
    first.caption = "Unfittable headline " * 300
    stale = tmp_path / "cards" / "01_chapter.jpg"
    stale.parent.mkdir()
    stale.write_bytes(b"stale card")
    pack = build_share_pack(ep, photos, tmp_path, chapter_seconds=2)
    assert not stale.exists()
    assert [p.stem for p in pack.cards] == ["00_title", "02_chapter", "03_chapter", "04_ending", "05_song"]
    assert pack.video.is_file() and pack.polls.is_file()
    duration = float(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "csv=p=0", str(pack.video),
    ]))
    assert duration == pytest.approx(4 + 2 * 2 + 4 + 7, abs=0.5)
