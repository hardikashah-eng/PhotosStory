# 📸 Thursday PhotoStory

Every Thursday morning an agent picks **10 random family photos** (from OneDrive or a folder), and Claude turns them into a little show:

- 😂 **Funny, family-friendly captions** for each photo
- 📖 **An imaginary story** that weaves all 10 photos into one adventure
- 🧠 **A family quiz** (interactive in the browser, answer key in the email)
- 🎤 **An original silly sing-along song** with a shout-along chorus

Each week the episode is published as its own **web page with an unlisted link**. You get one short email with **📖 Open** and **💬 Share on WhatsApp** buttons. On your phone, tap Share and pick your family groups. The link shows a preview with the cover photo and title.
(If publishing is off or fails, the full episode is emailed instead, with photos inline and an interactive `photostory.html` attached.)

```
OneDrive / folder ──► pick 10 (varied months, no repeats for 6 months)
                  ──► Claude (vision) → captions · story · quiz · song   [validated, auto-fixed]
                  ──► render (interactive page + email)  ──► email to family
                  ──► remember what was used (hashed ids only)
```

## 📱 WhatsApp pack

An `.html` file arrives in WhatsApp as a "document", so every episode also comes as formats that play right in the chat. They're attached to the weekly email and saved under `out/<date>/whatsapp/`:

| File | How to use it in WhatsApp |
|---|---|
| `photostory.mp4` | ~60 s slideshow (slow zoom, captions, dip-to-black cuts), ~5 MB. Send as a video. |
| `cards/*.jpg` | 1080×1350 story cards: title, one per chapter, ending + quiz teaser, song. Select them all and send as one album. |
| `polls.txt` | The quiz as WhatsApp polls (📎 → Poll), plus an answer-reveal message for the next day. |

Rendering uses headless Chromium (for emoji and typography) and ffmpeg:

```bash
pip install ".[share]" && python -m playwright install chromium   # plus ffmpeg on PATH
```

The GitHub workflow installs both. If either is missing, the episode still goes out without the pack. To use an existing Chrome instead, set `PHOTOSTORY_CHROME=/path/to/chrome`. Configure it under `whatsapp:` in `config.yaml`.

## Privacy by design

This repo can be public, but **your photos and family details never go into it**:

- Photos are downloaded at run time, resized, and **EXIF/GPS is stripped** before anything is sent to Claude or emailed.
- `out/` (rendered episodes) is git-ignored. Workflow artifacts are only uploaded if the repo is **private**.
- `state/history.json` holds truncated SHA-256 hashes of photo ids — no names, no ids.
- Recipients, family name and character list can live in **secrets** (`EMAIL_TO`, `PHOTOSTORY_FAMILY_NAME`, `PHOTOSTORY_CHARACTERS`) instead of `config.yaml`.
- OneDrive access is **read-only** (`Files.Read`).
- The prompt forbids jokes about bodies, looks, age, ethnicity etc., guessing names, or mentioning locations.

> Still recommended: make the repo private (Settings → General → Danger zone → Change visibility).

## Setup (≈15 minutes, once)

### 1. Try it locally first (no accounts needed)

```bash
pip install -e ".[dev,heic]"
photostory run --source-path ~/Pictures --fake-llm --dry-run   # canned text, real photos
photostory run --no-email                                        # publish and just print the link
open out/*/photostory.html
pytest -q
```

Add `ANTHROPIC_API_KEY=...` and drop `--fake-llm` to see a real episode.

### 2. Connect OneDrive

1. Go to **portal.azure.com → App registrations → New registration**
   - Name: `PhotoStory`
   - Supported accounts: **Personal Microsoft accounts only** (or "any org + personal" for work OneDrive; then set `source.tenant: common`)
   - Redirect URI: leave empty
2. In the app: **Authentication → Advanced settings → Allow public client flows = Yes** → Save.
3. **API permissions → Add → Microsoft Graph → Delegated → `Files.Read`** (and `offline_access`).
4. Copy the **Application (client) ID**, then sign in once:

```bash
photostory onedrive-login --client-id <CLIENT_ID>
# open microsoft.com/devicelogin, enter the code, approve
gh secret set MS_CLIENT_ID --body <CLIENT_ID>
gh secret set MS_REFRESH_TOKEN < onedrive.token && rm onedrive.token
```

Pick the folder in `config.yaml` → `source.path`:
`special:cameraroll` (phone uploads), `special:photos`, or a path like `Pictures/Family`. Check what it sees with `photostory list`.

**Keeping the token alive:** Microsoft rotates refresh tokens. Create a fine-grained PAT (this repo only, *Secrets: Read and write*) and save it as `GH_SECRETS_PAT` — the workflow then stores the newest token after each run. Without it, re-run `onedrive-login` roughly every 90 days.

### 3. Weekly page link (Cloudflare R2, free tier)

1. Cloudflare dashboard → **R2** → **Create bucket** → name it `photostory`.
2. Bucket → **Settings → Public access → R2.dev subdomain → Allow**. Copy the `https://pub-….r2.dev` URL.
   *(Skip this step if you want links that **expire after 7 days** and a bucket with nothing public at all.)*
3. R2 → **Manage API tokens → Create API token**: *Object Read & Write*, limited to this bucket. Copy the Access Key ID, the Secret, and the S3 endpoint (`https://<account-id>.r2.cloudflarestorage.com`).
4. Optional: bucket → **Settings → Object lifecycle rules** → delete objects after e.g. 60 days.

```bash
gh secret set S3_BUCKET --body photostory
gh secret set S3_ENDPOINT_URL --body https://<account-id>.r2.cloudflarestorage.com
gh secret set S3_ACCESS_KEY_ID --body <key id>
gh secret set S3_SECRET_ACCESS_KEY --body <secret>
gh secret set PUBLISH_BASE_URL --body https://pub-xxxx.r2.dev   # omit for 7-day expiring links
```

How private is it? Each episode is stored under a random 128-bit folder name, so it can't be guessed or listed, and the page tells search engines not to index it. As with a Google Photos "anyone with the link" share, anyone you forward the link to can open it. The link is only ever sent by email. It is never written to the Actions log, because logs of public repos are public. Any S3-compatible store also works (AWS S3, Backblaze B2); set `publish.region` to match.

### 4. Email (Gmail example)

Turn on 2-Step Verification, create an **App password** (myaccount.google.com/apppasswords), then:

```bash
gh secret set SMTP_USERNAME --body you@gmail.com
gh secret set SMTP_PASSWORD --body "<16-char app password>"
gh secret set EMAIL_TO --body "you@gmail.com,partner@example.com"
```

### 5. Claude + personalisation

```bash
gh secret set ANTHROPIC_API_KEY --body sk-ant-...
gh secret set PHOTOSTORY_FAMILY_NAME --body "The Shah Family"
gh secret set PHOTOSTORY_CHARACTERS --body "Dad, the snack detective; Mom, captain of everything; Biscuit the dog"
```

Or put an entire private config in the `PHOTOSTORY_CONFIG_YAML` secret.

### 6. Run it

**Actions → Thursday PhotoStory → Run workflow** (tick *dry run* first). After that it runs on its own every **Thursday at 8:17am Pacific** (9:17am during daylight time — GitHub cron is UTC). The weekly history commit also keeps GitHub from pausing the schedule for inactivity.

## Secrets reference

| Secret | Required | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | ✅ | Claude API |
| `MS_CLIENT_ID`, `MS_REFRESH_TOKEN` | OneDrive | Read-only photo access |
| `GH_SECRETS_PAT` | recommended | Saves rotated OneDrive token |
| `S3_BUCKET`, `S3_ENDPOINT_URL`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | link mode | Hosts the weekly page |
| `PUBLISH_BASE_URL` | optional | Permanent unlisted links (otherwise 7-day signed links) |
| `SMTP_USERNAME`, `SMTP_PASSWORD`, `EMAIL_TO` | email | Delivery (set `EMAIL_TO` to just you if you'll do the sharing) |
| `PHOTOSTORY_FAMILY_NAME`, `PHOTOSTORY_CHARACTERS`, `PHOTOSTORY_SOURCE_PATH` | optional | Keep personal details out of the repo |
| `PHOTOSTORY_CONFIG_YAML` | optional | Whole config as a secret |

## Config highlights (`config.yaml`)

- `story.photo_count` (10), `story.quiz_questions` (5), `story.language`, `story.audience`
- `story.themes` — rotating premises (secret mission, time-travel mix-up, dramatic owl documentary…)
- `story.avoid_repeat_days` — don't reuse a photo for this long (180)
- `source.exclude_patterns` — skip screenshots etc.; `source.min_side_px` skips tiny images
- `llm.model` — defaults to `claude-sonnet-5-5`

## How it works

| Module | Job |
|---|---|
| `sources/onedrive.py` | Graph API: token refresh + rotation, recursive paged folder walk, server-side JPEG thumbnails (handles HEIC), 429 back-off |
| `sources/local.py` | Folder source with EXIF dates |
| `selector.py` | Spreads picks across months, avoids recent repeats, tops up with least-recently-used |
| `generator.py` | One vision call with a forced `publish_episode` tool (schema = Pydantic model); validates coverage/quiz, sends problems back for a fix-up turn; shuffles quiz answers |
| `render.py` + `templates/` | Storybook-style interactive page and an email-safe version with CID images |
| `publish.py` | Uploads page + cover to S3/R2 under a random folder; public-unlisted or signed links |
| `deliver.py` | Pluggable channels: link email with WhatsApp share button, or full email |

## Roadmap ideas

- 📱 WhatsApp delivery channel (official Groups API is limited to bot-created groups of ≤8; posting into existing groups needs an unofficial bridge)
- 🔊 Read-aloud audio of the story / sung version of the song
- 🗳️ Family votes on next week's theme by replying to the email

### Review photos before publishing

Optional configuration: set `review_required: true` at the top level to block generation unless a review was supplied.
Create a private local approval page, open it, select the photos to include, and download the approval file:

```bash
photostory review --source-path ~/Pictures --out out/photo-review.html
photostory run --source-path ~/Pictures --review-file ~/Downloads/photo-approval-YYYY-MM-DD.json --fake-llm --dry-run
```

Remove the test flags only when ready to generate and deliver. Approval is tied to the local episode date and the
exact normalized image bytes. Missing, changed, or filtered photos fail closed. Never upload the review HTML: it
contains the full shortlisted pool (up to the episode count plus five), including unapproved alternatives. Review-required runs need an approval file per episode;
the default schedule does not generate or substitute approval automatically.
### Retry a weekly delivery without sending it twice

On a runner with a **persistent private volume**, set `delivery_journal: /private/photostory.sqlite3`
in private configuration. Keep one journal per intended weekly edition. Before the first send, the runner
stages the exact episode and its destination identities. A retry with the same date
(`photostory run --episode-date YYYY-MM-DD`) reuses that copy and skips recipients' completed channel.
An SMTP connection/login failure can be retried; a timeout after submission starts cannot safely be
distinguished from success and blocks automatic repeat. Verify the mailbox or SMTP logs before any
manual recovery; a Message-ID is not a provider idempotency key.

The database contains photos, approved content and links. Treat it and its restored attachments as
private; never commit them, put them in public CI artifacts, or attach them to requests for support.
GitHub-hosted runners have ephemeral filesystems: this safeguard requires private persisted state
(e.g. a volume on a self-hosted runner) and is off by default. It does not guarantee exactly-once
delivery across external provider failures. If an uncompleted link delivery is retried long after the
original date, verify its expiration before proceeding.

### Album preflight and share-link expiration

`photostory album-check --source-path ~/Pictures` counts eligible and filtered
photo references without downloading images, generating an episode, or sending
anything. A missing/inaccessible source fails separately from a readable album
with too few eligible photos. An eligibility count does not guarantee decoding.

Caption inputs are locked to the ordered photo IDs and normalized image bytes
before generation; export stops if that ordering or those bytes change. This
checks wiring, not whether a caption describes the image accurately.

For automatically expiring links, use the private presigned mode and keep the
origin private. Both page and cover links expire. An unlisted public URL does
not expire automatically. To remove an episode early, the storage operator
needs both exact object keys from the same publish plan. The `Publisher.unpublish`
helper removes the page and cover and is safe to retry with that plan if either
deletion fails. Test the procedure against a mock host first; origin removal
does not recall previously downloaded or forwarded copies.

### Small albums and offline handoff

`photostory review --source-path ./album --out ./review.html --focal-x 0.7 --focal-y 0.4`
creates a private review even when fewer than three photos are usable. The optional focal coordinates
run left to right and top to bottom from 0 to 1 and affect landscape and portrait cover previews only.
Reviewing two photos does not create an approval or relax the three-photo publish minimum.

`photostory handoff-preview --source-path ./album --out ./handoff.md` lists what is needed from
a local album without reading service credentials, creating a link, or contacting any service.
