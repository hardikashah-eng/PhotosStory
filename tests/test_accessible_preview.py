from datetime import date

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
