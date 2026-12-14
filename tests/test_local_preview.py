from io import BytesIO
import base64
from pathlib import Path

from PIL import Image

from photostory.cli import main
from photostory.review import focal_crop


def test_small_album_review_and_link_free_handoff(tmp_path, monkeypatch):
    album = tmp_path / "private-album"
    album.mkdir()
    for i in range(2):
        Image.new("RGB", (1000, 1000), "red").save(album / f"confidential-{i}.jpg")
    config = Path(__file__).resolve().parents[1] / "config.yaml"
    review = tmp_path / "review.html"
    args = ["--config", str(config), "--source-path", str(album)]
    assert main(["review", *args, "--out", str(review)]) == 0
    html = review.read_text()
    assert html.count('type="checkbox"') == 2
    assert "Publishing still requires at least 3" in html
    assert "Select at least three" in html
    monkeypatch.setenv("PUBLISH_BASE_URL", "https://private.example/token")
    monkeypatch.setattr("photostory.cli.Secrets.from_env", lambda: (_ for _ in ()).throw(AssertionError()))
    handoff = tmp_path / "handoff.md"
    assert main(["handoff-preview", *args, "--out", str(handoff)]) == 0
    report = handoff.read_text()
    assert "Local eligible candidates: 2" in report
    assert "More eligible photos are needed" in report
    assert "https://" not in report and "confidential-" not in report


def test_focal_crop_keeps_selected_point_in_both_orientations():
    image = Image.new("RGB", (200, 200), "black")
    image.paste((255, 255, 255), (0, 0, 35, 35))
    original = BytesIO()
    image.save(original, "JPEG")
    for width, height in [(160, 90), (90, 160)]:
        uri = focal_crop(original.getvalue(), width, height, 0.08, 0.08)
        with Image.open(BytesIO(base64.b64decode(uri.split(",")[1]))) as cropped:
            assert cropped.size == (width, height)
            assert min(cropped.getpixel((8, 8))) > 240
