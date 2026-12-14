"""Command line: `photostory run`, `photostory onedrive-login`, `photostory list`."""

from __future__ import annotations

import argparse
import logging
import os
import random
import sys
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .config import Config, Secrets, load_config
from .deliver import Channel, Delivery, make_channels
from .generator import fake_episode, generate_episode, shuffle_quiz
from .journal import DeliveryNotSent, Journal, unpack
from .models import Episode
from .publish import Publisher
from .review import approval_matches, review_page, reviewed_photos, write_private
from .render import cover_photo, photo_binding, render_episode, render_link_email, write_outputs
from .share import SharePack  # noqa: F401  (type only; rendering deps load lazily)
from .selector import History, filter_refs, select_photos
from .sources import PhotoSource, make_source
from .sources.base import Photo

log = logging.getLogger("photostory")
EXTRA_CANDIDATES = 5  # spare picks in case a download fails


def fetch_photos(source: PhotoSource, cfg: Config, today: date, history: History, rng: random.Random,
                 *, for_review: bool = False) -> list[Photo]:
    refs = filter_refs(source.list_photos(), cfg.source.exclude_patterns, cfg.source.min_side_px)
    log.info("Found %d candidate photos", len(refs))
    k = cfg.story.photo_count
    picks = select_photos(refs, k + EXTRA_CANDIDATES, history, today, cfg.story.avoid_repeat_days, rng)
    photos: list[Photo] = []
    for ref in picks:
        if not for_review and len(photos) == k:
            break
        try:
            photos.append(source.fetch(ref, cfg.llm.image_max_side))
        except Exception as e:  # one bad file shouldn't ruin Thursday
            log.warning("Skipping %s: %s", ref.name, e)
    if len(photos) < 3 and not for_review:
        raise RuntimeError(f"Only {len(photos)} usable photos found — need at least 3.")
    return photos


@dataclass
class RunResult:
    episode: Episode
    out_dir: Path
    link: str | None = None
    share: "SharePack | None" = None


def run_episode(
    cfg: Config,
    *,
    source: PhotoSource,
    client,  # anthropic.Anthropic or None when fake
    channels: list[Channel],
    today: date,
    rng: random.Random,
    dry_run: bool = False,
    publisher: Publisher | None = None,
    review_file: Path | None = None,
) -> RunResult:
    history = History(cfg.history_file)
    if cfg.review_required and review_file is None:
        raise ValueError("Photo approval required: create a local review and pass --review-file")
    journal = None
    if cfg.delivery_journal and not dry_run and channels:
        identities = {ch.name: getattr(ch, "delivery_identity", ch.name) for ch in channels}
        if len(identities) != len(channels):
            raise ValueError("Delivery channels need distinct names when using a journal")
        journal = Journal(cfg.delivery_journal, today, identities)
        if saved := journal.load():
            payload, page_url = saved
            private_out = journal.path.parent / (journal.path.name + ".attachments") / today.isoformat()
            delivery, out_dir = unpack(payload, private_out)
            if review_file and not approval_matches(review_file, today, delivery.photos):
                raise ValueError("New approval differs from the staged episode; no delivery was attempted")
            deliver_once(channels, delivery, history, today, journal)
            return RunResult(delivery.ep, out_dir, page_url, delivery.share)
    if review_file:
        refs = filter_refs(source.list_photos(), cfg.source.exclude_patterns, cfg.source.min_side_px)
        photos = reviewed_photos(review_file, today, refs, source, cfg.llm.image_max_side, cfg.story.photo_count)
    else:
        photos = fetch_photos(source, cfg, today, history, rng)
    log.info("Writing episode from %d photos", len(photos))
    expected_photos = photo_binding(photos)
    ep = fake_episode(photos, cfg) if client is None else generate_episode(photos, cfg, client, rng)
    ep = shuffle_quiz(ep, rng)

    # Use a fresh, private target for each reviewed output, so a prior selection's
    # cards or video cannot be left beside the approved episode.
    out_dir = Path(cfg.output_dir) / today.isoformat()
    if review_file:
        import tempfile
        out_dir.mkdir(parents=True, exist_ok=True)
        out_dir = Path(tempfile.mkdtemp(prefix="reviewed-", dir=out_dir))

    plan = publisher.plan(today) if (publisher and not dry_run) else None
    rendered = render_episode(
        ep, photos, today, cfg.story.family_name,
        attached=cfg.email.attach_interactive_page,
        cover_url=plan.cover_url if plan else None,
        expected_photos=expected_photos,
    )
    cover = cover_photo(ep, photos)
    out = write_outputs(rendered, photos, out_dir)
    log.info("Episode '%s' written to %s", ep.title, out)

    share = None
    if cfg.whatsapp.enabled:
        try:
            from .share import build_share_pack

            share = build_share_pack(ep, photos, out / "whatsapp", video=cfg.whatsapp.video,
                                     chapter_seconds=cfg.whatsapp.chapter_seconds)
            log.info("WhatsApp pack: %d cards, video=%s", len(share.cards), bool(share.video))
        except Exception as e:  # optional extra: never block Thursday
            log.warning("Skipping WhatsApp pack (%s). Install with: pip install '.[share]' && "
                        "python -m playwright install chromium", e)

    if dry_run:
        log.info("Dry run: not publishing, not sending, not updating history.")
        return RunResult(ep, out, share=share)

    link = None
    if plan:
        try:
            publisher.upload(plan, rendered.page_html, cover.jpeg)
            expires = today + timedelta(days=cfg.publish.link_expiry_days) if publisher.mode == "presigned" else None
            note = None
            if share and cfg.whatsapp.attach_to_email:
                note = (("a short video, " if share.video else "") + f"{len(share.cards)} story cards to send as one album, "
                        "and polls.txt with the quiz as WhatsApp polls.")
            link = render_link_email(ep, today, plan.page_url, expires, pack_note=note)
            log.info("Published episode page (%s link).", publisher.mode)  # never log the URL itself
        except Exception as e:  # still deliver Thursday's episode, just the long way
            log.error("Publishing failed (%s); sending the full episode instead.", e)

    delivery = Delivery(ep=ep, rendered=rendered, photos=photos, cover=cover, link=link, share=share)
    page_url = plan.page_url if link else None
    if journal:
        journal.stage(delivery, out, page_url)
    deliver_once(channels, delivery, history, today, journal)
    return RunResult(ep, out, page_url, share)


def deliver_once(channels, delivery, history, today, journal=None):
    for channel in channels:
        if journal and not journal.reserve(channel.name):
            continue
        try:
            channel.send(delivery)
        except DeliveryNotSent:
            if journal:
                journal.complete(channel.name, delivered=False)
            raise
        if journal:
            journal.complete(channel.name, delivered=True)
        log.info("Sent via %s (%s)", channel.name, "link" if delivery.link else "full episode")
    if not journal or not any(row["date"] == today.isoformat() for row in history.episodes):
        history.record(today, [p.ref for p in delivery.photos], delivery.ep.title)
        history.save()


def _persist_rotated_token(source: PhotoSource) -> None:
    token = getattr(source, "rotated_refresh_token", None)
    path = os.getenv("PHOTOSTORY_TOKEN_OUT")
    if token and path:
        Path(path).write_text(token)
        os.chmod(path, 0o600)


def cmd_run(args) -> int:
    cfg = load_config(args.config)
    if args.source_path:
        cfg.source.type, cfg.source.path = "local", args.source_path
    if cfg.review_required and args.review_file is None:
        print("Photo approval required: create a local review and pass --review-file.", file=sys.stderr)
        return 2
    secrets = Secrets.from_env()
    source = make_source(cfg, secrets)
    _persist_rotated_token(source)  # persist early: the old token may already be spent

    client = None
    if not args.fake_llm:
        if not secrets.anthropic_api_key:
            print("ANTHROPIC_API_KEY is not set (use --fake-llm to test without it).", file=sys.stderr)
            return 2
        import anthropic

        client = anthropic.Anthropic(api_key=secrets.anthropic_api_key, max_retries=4)

    channels = [] if (args.dry_run or args.no_email) else make_channels(cfg, secrets)
    publisher = Publisher(cfg, secrets) if (cfg.publish.enabled and not args.dry_run) else None
    rng = random.Random(args.seed)
    res = run_episode(
        cfg, source=source, client=client, channels=channels, today=args.episode_date or date.today(),
        rng=rng, dry_run=args.dry_run, publisher=publisher, review_file=args.review_file,
    )
    print(f"✅ {res.episode.title}\n   {res.out_dir / 'photostory.html'}")
    if res.link and not os.getenv("GITHUB_ACTIONS"):  # CI logs may be public — link goes by email only
        print(f"🔗 {res.link}")
    return 0


def cmd_review(args) -> int:
    cfg = load_config(args.config)
    if args.source_path:
        cfg.source.type, cfg.source.path = "local", args.source_path
    source = make_source(cfg, Secrets.from_env())
    _persist_rotated_token(source)
    today = date.today()
    photos = fetch_photos(source, cfg, today, History(cfg.history_file), random.Random(args.seed), for_review=True)
    write_private(args.out, review_page(photos, today, max_count=cfg.story.photo_count,
                                         focal=(args.focal_x, args.focal_y)))
    print(f"Local review written to {args.out}. Nothing was sent or published.")
    return 0


def cmd_handoff_preview(args) -> int:
    """Describe requirements from only local album metadata; never instantiate a connector."""
    cfg = load_config(args.config)
    cfg.source.type, cfg.source.path = "local", args.source_path
    refs = make_source(cfg, Secrets()).list_photos()
    eligible = len(filter_refs(refs, cfg.source.exclude_patterns, cfg.source.min_side_px))
    check = "Three or more eligible candidates found." if eligible >= 3 else "More eligible photos are needed."
    report = (
        "# Private PhotoStory handoff preview\n\n"
        "Nothing fetched from a remote source, uploaded, emailed, or shared.\n\n"
        f"- Local eligible candidates: {eligible}. {check}\n"
        "- Required: at least three approved photo files for this episode.\n"
        "- Required before delivery: a rendered story and selected cover.\n"
        "- Share link: not generated.\n"
    )
    write_private(args.out, report)
    print("Private handoff preview written. No live link was generated.")
    return 0


def cmd_album_check(args) -> int:
    """Probe only source metadata and filters, never fetch images or deliver."""
    cfg = load_config(args.config)
    if args.source_path:
        cfg.source.type, cfg.source.path = "local", args.source_path
    try:
        source = make_source(cfg, Secrets.from_env())
        # A remote driver's constructor may already have rotated its token.
        _persist_rotated_token(source)
        refs = source.list_photos()
    except Exception as exc:
        # Avoid leaking album names, share links, and provider credentials in logs.
        print(f"Album access failed ({type(exc).__name__}). Check the folder and permissions.",
              file=sys.stderr)
        return 2
    eligible = len(filter_refs(refs, cfg.source.exclude_patterns, cfg.source.min_side_px))
    print(f"Album access OK: {len(refs)} images found, {eligible} eligible, "
          f"{len(refs) - eligible} skipped by filters.")
    print("Metadata only. Actual downloads or image decoding may still fail.")
    if eligible < 3:
        print("Not enough eligible photos for an episode.", file=sys.stderr)
        return 1
    return 0


def cmd_list(args) -> int:
    cfg = load_config(args.config)
    source = make_source(cfg, Secrets.from_env())
    _persist_rotated_token(source)
    refs = source.list_photos()
    usable = filter_refs(refs, cfg.source.exclude_patterns, cfg.source.min_side_px)
    print(f"{len(refs)} images found, {len(usable)} usable after filters.")
    for r in usable[:10]:
        print(f"  {r.taken_at.date() if r.taken_at else '????-??-??'}  {r.name}")
    return 0


def cmd_login(args) -> int:
    from .sources.onedrive import device_code_login

    client_id = args.client_id or os.getenv("MS_CLIENT_ID")
    if not client_id:
        print("Pass --client-id or set MS_CLIENT_ID.", file=sys.stderr)
        return 2
    tokens = device_code_login(client_id, tenant=args.tenant)
    Path(args.out).write_text(tokens["refresh_token"])
    os.chmod(args.out, 0o600)
    print(f"\n✅ Signed in. Refresh token saved to {args.out}.")
    print(f"   Store it as a GitHub secret:  gh secret set MS_REFRESH_TOKEN < {args.out}  — then delete the file.")
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    p = argparse.ArgumentParser(prog="photostory", description="Weekly family PhotoStory agent")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="Pick photos, write the episode, send it")
    r.add_argument("--config", default="config.yaml")
    r.add_argument("--dry-run", action="store_true", help="Write files to out/ only; don't send or update history")
    r.add_argument("--no-email", action="store_true", help="Publish the page and print the link, but don't email")
    r.add_argument("--fake-llm", action="store_true", help="Use a canned episode instead of calling Claude")
    r.add_argument("--source-path", help="Use a local folder instead of the configured source")
    r.add_argument("--seed", type=int, default=None)
    r.add_argument("--review-file", type=Path, help="Use only photos explicitly approved in this local review")
    r.add_argument("--episode-date", type=date.fromisoformat, help="Retry the same dated episode")
    r.set_defaults(fn=cmd_run)

    review = sub.add_parser("review", help="Create a private local photo approval page")
    review.add_argument("--config", default="config.yaml")
    review.add_argument("--source-path", help="Use a local folder instead of the configured source")
    review.add_argument("--seed", type=int, default=None)
    review.add_argument("--out", type=Path, required=True)
    review.add_argument("--focal-x", type=float, default=0.5)
    review.add_argument("--focal-y", type=float, default=0.5)
    review.set_defaults(fn=cmd_review)

    handoff = sub.add_parser("handoff-preview", help="Write a private no-network handoff requirements list")
    handoff.add_argument("--config", default="config.yaml")
    handoff.add_argument("--source-path", required=True, help="Local album folder only")
    handoff.add_argument("--out", type=Path, required=True)
    handoff.set_defaults(fn=cmd_handoff_preview)

    ls = sub.add_parser("list", help="Check the photo source and show what it finds")
    ls.add_argument("--config", default="config.yaml")
    ls.set_defaults(fn=cmd_list)

    album = sub.add_parser("album-check", help="Count eligible and skipped photos without downloads or delivery")
    album.add_argument("--config", default="config.yaml")
    album.add_argument("--source-path", help="Use a local folder instead of the configured source")
    album.set_defaults(fn=cmd_album_check)

    lg = sub.add_parser("onedrive-login", help="One-time Microsoft sign-in to get a refresh token")
    lg.add_argument("--client-id")
    lg.add_argument("--tenant", default="consumers")
    lg.add_argument("--out", default="onedrive.token")
    lg.set_defaults(fn=cmd_login)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
