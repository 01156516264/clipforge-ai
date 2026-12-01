# ClipForge AI — Original AI Short-Video SaaS

ClipForge AI is an original, Arabic-first implementation of an AI short-video workflow: idea/script → scenes → narration → burned-in captions → vertical MP4 → library → automation/export queue. It does **not** copy Autoclips' proprietary code, assets, branding, or text.

## What works locally now

- Auth: register/login/logout, PBKDF2 password hashing, DB-backed sessions, CSRF protection, `admin`/`user` roles.
- Plans and credits: Free, Essential (5,000), Pro (12,000), Advanced (30,000), Enterprise (75,000), Ultra (165,000); credits ledger; plan gating for duration, social accounts, automation, 3D studio, and platforms.
- Billing: local mock checkout activates plans immediately for testing; Stripe Checkout + webhook code path activates when Stripe env vars and Price IDs are configured.
- Studio: Arabic/English; Character Explainer, Faceless Cinematic Story, 3D Animation Studio, Talking Objects, Fruit AI Stories; categories include True Crime, Science, History, Mystery, Nature, Viral, Business, Education.
- Rendering: local Pillow scene cards + edge-tts narration (free gTTS fallback) + ffmpeg 1080×1920 MP4, burned-in captions, SRT, script download, thumbnail, optional generated background tone, job queue/status/progress, refunds on render failure.
- Library: project detail, metadata editing, regenerate, delete, MP4/SRT/script downloads.
- Automation/social: schedules, connected-account records for YouTube/TikTok/Instagram/Facebook/X, export/post queue. External posting is **not faked**: without OAuth app credentials, user tokens, and platform approvals, queue items are marked `export_ready` with the exact missing requirements.
- Admin: users, plan changes, credit adjustments, activate/disable, jobs, recorded revenue, provider health.

## Run locally

```bash
cd ~/workspace/autoclips-clone
cp .env.example .env
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
./scripts/start.sh
```

Open: http://localhost:4180

Seeded admin (change immediately in `.env` before any public deployment):

- Email: `admin@clipforge.local`
- Password: `ChangeMe123!`

Health check:

```bash
curl http://localhost:4180/health
```

## Docker / always-on deployment

```bash
cp .env.example .env
# edit .env: ADMIN_PASSWORD, APP_BASE_URL, COOKIE_SECURE=1 behind HTTPS, provider keys if any
docker compose up -d --build
curl http://localhost:4180/health
```

For a VM/systemd deployment, copy the project to `/opt/clipforge-ai`, create the `clipforge` user, install the venv, then use `deploy/clipforge.service`. Put Nginx/Caddy/Traefik in front for HTTPS and set `APP_BASE_URL=https://your-domain.example` and `COOKIE_SECURE=1`.

Public always-on hosting still requires your own server/VPS or PaaS account, domain/DNS, HTTPS, backups, and monitoring. This repository is deploy-ready; it is not already publicly hosted.

## Real payments

Local checkout is mock/test activation. For real card payments:

1. Create a Stripe account and complete business/tax/payout verification.
2. Create products/prices for Essential/Pro/Advanced/Enterprise/Ultra.
3. Set `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, and `STRIPE_PRICE_*` in `.env`.
4. Point the Stripe webhook to `https://your-domain.example/webhooks/stripe`.
5. Test in Stripe test mode before live mode.

Lemon Squeezy/merchant-of-record variables are placeholders only; verify current availability and terms before relying on them.

## Real social posting

The app stores account records and an export/post queue. Real posting requires platform developer apps, OAuth user grants, scopes, app review/audits, quota, and policy compliance:

- YouTube: Google Cloud project, YouTube Data API enabled, OAuth upload scope, quota/audit if needed.
- TikTok: TikTok developer app, Content Posting API product, `video.publish`/`video.upload` scope approval, and audit for public Direct Post.
- Instagram/Facebook: Meta app, app review, professional/creator accounts, Page/IG permissions.
- X: X developer app with media upload permissions.

Until those exist, download the MP4/SRT and post manually, or treat queue items as export-ready tasks.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## Data and files

- SQLite: `data/clipforge.sqlite3`
- Rendered media: `media/project_<id>/final.mp4`, `captions.srt`, `script.txt`, scene images/audio
- Back up both `data/` and `media/` in production.

See `docs/API_PROVIDERS.md` for free/student-first provider notes and sources.

## Current VM note

In the development VM used for verification, port 4180 was already occupied by a pre-existing Node `autoclips-clone` systemd service in this same directory, so ClipForge was verified on port 4181. The Python app still defaults to port 4180 via `scripts/start.sh`; to make ClipForge the 4180 service, stop/replace that Node service first, then run `./scripts/start.sh` or deploy with Docker/systemd.
