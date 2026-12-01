# API Providers — free/student-first notes

Checked during implementation on 2026-12-01 (Africa/Cairo). Provider terms, quotas, and model availability change; re-check the linked pages before production use. The app core does not depend on any paid API.

## Default local stack (no API key)

| Capability | Implementation | Cost | Notes |
|---|---|---:|---|
| Script generation | Local Arabic/English templates in `app.py` | $0 | Works offline; optional Gemini adapter can improve scripts when a key is configured. |
| Scene visuals | Pillow-generated 1080×1920 cards/motifs | $0 | Original generated visuals; optional stock/AI image adapters can replace backgrounds. |
| Narration | `edge-tts` preferred; free `gTTS` fallback (used in this environment because the VM proxy breaks edge-tts TLS); espeak/silent last resort | $0 | edge-tts uses Microsoft Edge read-aloud voices over the network and needs no paid key in this app, but it is not a contractual SLA. For a commercial SLA, use a licensed TTS provider or self-hosted model. |
| Rendering | ffmpeg/ffprobe | $0 | Produces H.264/AAC vertical MP4 and verifies streams/dimensions. |
| Database | SQLite | $0 | Suitable for single-server deployment; move to Postgres for multi-instance scale. |

## Optional providers

### Gemini API (script adapter)

- Status in app: optional. Set `GEMINI_API_KEY` and optionally `GEMINI_MODEL`.
- Verified claim: Google's pricing page describes a Free tier with limited access to certain models, free input/output tokens, and Google AI Studio access; paid tiers have higher limits. Exact per-project rate limits should be checked in AI Studio for the account/project.
- Source: https://ai.google.dev/pricing?utm_campaign=The+Batch&utm_source=hs_email&utm_medium=email&_hsenc=p2ANqtz-8baxsuDj7XEdkVDTZ46njhSqAciqrdzK_Y_ot83ea89O-u-BzlW3dluRUz-a_tBxm9XcOQ
- Caution: free-tier content/data-use terms and model availability can differ from paid tiers. Do not send sensitive user data to a free tier without reviewing current terms.

### Pexels / Pixabay stock media

- Status in app: optional image background adapters. Set `IMAGE_PROVIDER=pexels` + `PEXELS_API_KEY`, or `IMAGE_PROVIDER=pixabay` + `PIXABAY_API_KEY`.
- Verified claim: search results summarizing provider docs report Pexels defaults of 200 requests/hour and 20,000/month, and Pixabay defaults of 100 requests/60 seconds; both are free APIs with usage/attribution/caching rules. One October 2026 summary also reported Pexels new-key issuance paused at read time, so availability must be rechecked.
- Sources: https://apiserpent.com/blog/free-image-search-api and https://www.cloudspress.com/best-free-image-apis-for-testing-unsplash-vs-pexels-vs-pixabay/
- Caution: follow each provider's license, attribution, hotlinking/caching, and API terms. The app downloads selected media into rendered output rather than hotlinking in the final MP4.

### Pollinations image adapter

- Status in app: experimental optional adapter. Set `IMAGE_PROVIDER=pollinations` + `POLLINATIONS_API_KEY`.
- Verified claim: current third-party summaries conflict with older “keyless unlimited” tutorials. Recent summaries describe key/Pollen-based access, Quest Pollen as a no-card route, and paid-only models; treat any “free unlimited” claim as unverified unless the live Pollinations docs/catalog confirm it for the chosen model.
- Sources: https://grabaicredits.com/en/deals/pollinations-ai-free-api and https://agentdeals.dev/vendor/pollinations-ai
- Caution: check the live model catalog, price, rate limits, commercial-use terms, and data policy before production use.

### Stripe payments

- Status in app: Stripe-ready. Set `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`, and `STRIPE_PRICE_*`; webhook endpoint is `/webhooks/stripe`.
- Verified claim: Stripe docs describe Checkout subscription flows where the app creates a Checkout Session, redirects to Stripe-hosted payment pages, and provisions access from subscription/webhook events such as `checkout.session.completed` and `invoice.paid`.
- Sources: https://docs.stripe.com/payments/checkout/build-subscriptions and https://docs.stripe.com/billing/subscriptions/build-subscriptions
- Needed from Ahmed: Stripe account, business/tax/payout verification, products/prices, live keys, webhook endpoint on a public HTTPS domain.

### Lemon Squeezy / merchant of record

- Status in app: env placeholders only; not the default payment path.
- Verified claim: comparisons read in 2026 describe Lemon Squeezy as merchant of record with published starting fees around 5% + 50¢ plus extras, but one November 2026 summary claims new sign-ups closed and migration toward Stripe Managed Payments. Treat new-account availability as unverified until checked directly with the provider.
- Sources: https://shipsafestack.com/compare/stripe-vs-lemon-squeezy-vs-paddle and https://scratchdb.com/compare/stripe-vs-lemonsqueezy/
- Recommendation: use Stripe first unless a merchant-of-record provider confirms Egypt/business eligibility and current onboarding.

## Social posting requirements

### YouTube

- Verified claim: YouTube `videos.insert` uploads require OAuth authorization with upload-capable scopes; Google documents quota buckets/limits and audit/quota-extension processes.
- Sources: https://developers.google.com/youtube/data/reference/rest/v3/videos/insert and https://developers.google.com/youtube/v3/guides/quota_and_compliance_audits
- Needed: Google Cloud project, YouTube Data API enabled, OAuth consent/client, user channel authorization, quota/audit if required.

### TikTok

- Verified claim: TikTok's Content Sharing Guidelines state unaudited Direct Post clients are restricted to private/self-only posting with user caps; public posting requires audit/compliance and approved scopes.
- Source: https://developers.tiktok.com/docs/en/content-sharing-guidelines
- Needed: TikTok developer app, Content Posting API product, scope approval, user OAuth, audit for public posts, required posting UX.

### Instagram / Facebook / X

- Status in app: account records + export queue only until app credentials/tokens/approvals exist.
- Needed: Meta app review and Page/IG professional permissions for Instagram/Facebook; X developer app and media-upload permissions for X. These are platform approvals, not something the local app can grant itself.

## Student/free strategy used here

1. Local-first core: no paid API required to register, subscribe locally, render, download, schedule, or export.
2. Free optional upgrades: Gemini free tier for scripts, Pexels/Pixabay free keys for stock backgrounds, edge-tts for narration.
3. Paid only when Ahmed chooses: Stripe for real subscriptions; licensed TTS/video models if he wants premium voices/avatars/3D generation beyond local templates.
