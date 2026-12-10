# External services and their credentials

Every feature that talks to an outside service, the key it needs, where the key goes, how to get
it, and what to watch before and after switching it on. Each section names the exact settings; the
full commented list is in [.env.example](../.env.example), and what production refuses to start
without is in [production-env.md](./production-env.md).

Where keys go:

- **Backend settings** (`MASMS_*`) go in the API's `.env` locally, and in the host's secret
  manager in production. Never in git. Restart the API and the worker after changing one.
- **In-app keys** are typed into the app by a school or the owner. They are checked with the
  provider first, stored encrypted with `MASMS_DATA_KEYS`, and never shown again.
- **Web client settings** go in Vercel's project settings. `NEXT_PUBLIC_*` values are baked in at
  build time, so redeploy after changing one.

| Feature | Service | Who sets it up | Where | Required? |
| --- | --- | --- | --- | --- |
| [School fee payments online](#1-school-fee-payments-online-paystack-one-account-per-school) | Paystack | Each school's bursar | In the app | Optional per school |
| [Schools paying for their plan](#2-schools-paying-for-their-plan-paystack-platform-account) | Paystack | Platform owner | Backend settings | Paystack or bank details, in production |
| [Email](#3-email-smtp) | Any SMTP provider | Platform owner | Backend settings | Yes, in production |
| [Private files](#4-private-files-s3-compatible-storage) | Neon Object Storage or any S3 store | Platform owner | Backend settings | Yes, in production |
| [AI tutor](#5-ai-tutor-anthropic-claude) | Anthropic (Claude) | Platform owner | Backend settings | Optional |
| [Video picks for the tutor](#6-video-picks-for-the-tutor-youtube-data-api) | YouTube Data API v3 | Platform owner | Backend settings | Optional |
| [Search engine verification](#7-search-engine-verification-google-and-bing) | Google Search Console, Bing Webmaster Tools | Platform owner | Owner console, Vercel | Optional |
| [Hosting](#8-hosting-database-redis-and-the-web-client) | Postgres, Redis, Vercel | Platform owner | Backend settings, Vercel | Yes |

Nothing else calls an outside API. SMS, WhatsApp and push notifications are not built.

---

## 1. School fee payments online (Paystack, one account per school)

Parents pay a child's fees by card, bank or USSD on Paystack. The money goes straight into the
**school's own** Paystack account, never through the platform's.

**Keys:** the school's Paystack **public key** (`pk_live_...`) and **secret key** (`sk_live_...`).

**How to get them**

1. The school opens a Paystack business account at paystack.com and completes Paystack's
   business verification (company documents and a settlement bank account). Live keys only work
   after Paystack activates the account.
2. In the Paystack dashboard: **Settings → API Keys & Webhooks**. Copy the live public and secret
   keys.

**Where they go:** in the school app, **Settings → Fees and payments → Online payments**. Only a
role with `fees:manage` (the bursar) can connect, replace or disconnect it.

**After connecting**

1. Copy the **webhook URL** the app shows on that card (it looks like
   `https://<api>/api/v1/webhooks/payments/paystack/<school id>`). Paste it into Paystack's
   **Webhook URL** field on the same API Keys & Webhooks page and save. Without it, a payment
   still shows when the parent comes back to the app, but not if they close the tab before that.
2. Switch on **Online payments** in the same settings page. Parents see "Pay online" only when
   it's on and a gateway is connected; otherwise they see "Pay by transfer" with the bank accounts
   set on that page.
3. Make one small real payment and check the receipt appears on the child's account.

**Good to know**

- Test keys (`sk_test_...`) are accepted only while `MASMS_PAYMENTS_ALLOW_TEST_KEYS=true`.
  Production refuses to start with it on, so schools must connect live keys there.
- Paystack signs each webhook with the school's secret key. The API checks the signature, then
  asks Paystack for the payment before crediting anything, so a forged call can't credit money.
- Paystack charges the school its own transaction fee. The platform takes nothing.
- **Rotating a key:** if the school rolls its secret key in Paystack, it must connect again with
  the new keys at once. Until then, checkouts fail and webhooks are rejected.
- **Disconnecting** stops new online payments at once. Payments already started still complete.
- Other settings: `MASMS_PAYMENT_CALLBACK_URL` (where Paystack returns the parent; default
  `<school app>/fees/payments/return`) and `MASMS_PAYSTACK_BASE_URL` (leave it as is).

## 2. Schools paying for their plan (Paystack, platform account)

Schools pay the platform for their subscription by Paystack, by bank transfer, or both.

**Keys:** the **platform's** Paystack live public and secret keys. This is a different Paystack
account from any school's.

| Setting | Value |
| --- | --- |
| `MASMS_PLATFORM_PAYSTACK_PUBLIC_KEY` | `pk_live_...` |
| `MASMS_PLATFORM_PAYSTACK_SECRET_KEY` | `sk_live_...` |
| `MASMS_PLATFORM_BANK_TRANSFER_DETAILS` | e.g. `GTBank, 0123456789, MA-SMS Ltd`, shown on the Subscription page, invoices and emails |
| `MASMS_PLATFORM_PAY_PAGE_URL` | Optional. Pay-link page; default `<school app>/billing/pay` |

**How to get them:** the platform company's verified Paystack account, **Settings → API Keys &
Webhooks**.

**After setting them**

1. In the same Paystack page, set the webhook URL to
   `<MASMS_PUBLIC_API_URL>/api/v1/webhooks/platform-billing/paystack`.
2. Restart the API and worker, then open a school's Subscription page and check the pay button.

**Good to know**

- Production refuses to start unless it has Paystack keys, real bank details, or both. Both keys
  must be set or neither, and the secret must be a live key.
- The example bank details in `.env.example` are a placeholder. Production refuses to start while
  they are unchanged.
- Rotating the platform secret key: update the setting and restart at once. Webhooks signed with
  the old key are rejected.

## 3. Email (SMTP)

Invites, password resets, verification codes, receipts, reminders and the sales inbox heads-up are
all sent by email.

| Setting | Value |
| --- | --- |
| `MASMS_EMAIL_PROVIDER` | `smtp` (`log` only prints emails; production refuses to start with it) |
| `MASMS_SMTP_HOST`, `MASMS_SMTP_PORT` | From the provider, usually port 587 |
| `MASMS_SMTP_USERNAME`, `MASMS_SMTP_PASSWORD` | The SMTP login the provider issues (often a separate SMTP key, not the account password) |
| `MASMS_SMTP_STARTTLS` | `true` (default) |
| `MASMS_EMAIL_FROM_ADDRESS`, `MASMS_EMAIL_FROM_NAME` | e.g. `no-reply@mas.ng`, `MA-SMS` |
| `MASMS_SALES_INBOX_EMAIL` | Optional. Where "Book a demo" requests are emailed |

**How to get them:** any transactional email provider with SMTP (for example Amazon SES, Brevo,
Postmark, Mailgun or Zoho). Create an SMTP credential in its dashboard.

**Before going live:** verify the sending domain (`mas.ng`) with the provider and add the DNS
records it gives you (SPF, DKIM and a DMARC record). Without them, invites and password resets go
to spam or are refused. Send yourself an invite and a password reset to check.

**Good to know:** watch the provider's bounce and complaint rates; a high rate can get sending
suspended. Rotating the SMTP password: create the new one, update the setting, restart, then
delete the old one.

## 4. Private files (S3-compatible storage)

Payment receipts parents upload, photos and generated documents.

| Setting | Value |
| --- | --- |
| `MASMS_OBJECT_STORE` | `s3` (`local` writes to a folder; production refuses to start with it) |
| `AWS_ENDPOINT_URL_S3` | The store's endpoint |
| `AWS_REGION` | e.g. `us-east-2` |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Access keys for the bucket |
| `MASMS_OBJECT_STORE_BUCKET` | Default `masms-private` |

The `MASMS_OBJECT_STORE_ENDPOINT`, `MASMS_OBJECT_STORE_REGION`,
`MASMS_OBJECT_STORE_ACCESS_KEY_ID` and `MASMS_OBJECT_STORE_SECRET_ACCESS_KEY` names work too.

**How to get them:** with Neon Object Storage, `neon env pull` writes the `AWS_*` values. Any
other S3-compatible store (AWS S3, Cloudflare R2, Backblaze B2) works the same way. Create a key
limited to the one bucket.

**Good to know:** keep the bucket private. Files are served only through the API, which checks who
may see each one. Back the bucket up or turn on versioning. Losing it loses the uploaded receipts.

## 5. AI tutor (Anthropic Claude)

Students, and parents for their child, study a topic with Claude: explanations, practice questions
marked by the server, and exam prep. Mastery per topic feeds back into later sessions.

| Setting | Value |
| --- | --- |
| `MASMS_AI_TUTOR_PROVIDER` | `anthropic` to turn it on; `none` (default) keeps it off and the rest of the app runs |
| `MASMS_ANTHROPIC_API_KEY` | `sk-ant-...` (`ANTHROPIC_API_KEY` is read too) |
| `MASMS_AI_TUTOR_MODEL` | Default `claude-opus-5-5` |
| `MASMS_AI_TUTOR_EFFORT` | `low`, `medium` (default) or `high`; higher is more thorough and costs more |
| `MASMS_AI_TUTOR_TIMEOUT_SECONDS` | Default 60 |

**How to get the key**

1. Sign in at console.anthropic.com with the company account.
2. **Billing:** add a payment method and credits. API use is billed per token, separately from any
   Claude.ai subscription.
3. **API keys → Create key.** Name it after the environment (`masms-production`). Copy it once.
4. Set a **monthly spend limit** under the organisation's limits so a busy month can't run up an
   unexpected bill.

**Before a learner can use it** (all of these, as well as the key)

1. The school's plan has the `ai.tutor` feature, switched on in the owner console.
2. The school switches on the "AI tutor" feature for the section (primary or secondary).
3. For a child, a guardian has given consent in the app, or the school has recorded a paper form
   (NDPA 2023). Without it the tutor answers `guardian_consent_required`.
4. The school sets a daily allowance per learner in **AI tutor → Settings and usage**.

**After switching it on:** sign in as a student, start a session and answer a practice question.
The next day, compare the school's usage (**AI tutor → Settings and usage**, for leaders with
`tutor:manage`) with the Anthropic console's usage page.

**Good to know**

- Cost grows with use. Watch the Anthropic console's usage page and each school's tutor usage, and
  set school allowances to match the plan price.
- If the key is wrong or revoked, the tutor tells learners it is unavailable for now and the API logs
  `tutor_model_credentials_rejected`. Rate limits log `tutor_model_rate_limited`; the SDK already
  retries twice.
- Retention: tutor conversations are purged on the school's retention setting, and erased when a
  guardian withdraws consent and asks for it.
- Claude sits behind a swappable `TutorModel` port, so another provider can be added later without
  changing the tutor.
- Future: newer Claude models come out regularly. Changing `MASMS_AI_TUTOR_MODEL` is enough; try it
  on staging first.

## 6. Video picks for the tutor (YouTube Data API)

Each tutor session suggests two to five YouTube lessons, chosen only from real search results
(public, embeddable, 1 to 60 minutes, strict safe search).

| Setting | Value |
| --- | --- |
| `MASMS_VIDEO_SEARCH_PROVIDER` | `youtube` to turn it on; `none` (default) skips video picks |
| `MASMS_YOUTUBE_API_KEY` | A Google API key |
| `MASMS_VIDEO_REGION` | Country the videos are watched in, default `NG` |

**How to get the key**

1. Sign in at console.cloud.google.com and create a project (e.g. `masms`).
2. **APIs & Services → Library → YouTube Data API v3 → Enable.**
3. **APIs & Services → Credentials → Create credentials → API key.**
4. **Restrict the key:** under API restrictions choose YouTube Data API v3 only. If the API has a
   fixed outbound address, also restrict it to that IP.

**Good to know**

- It's free within Google's daily quota (10,000 units by default). Each topic search costs about
  101 units (`search.list` 100, `videos.list` 1), so roughly 95 new topics a day. Picks are
  shared by every school and kept for 30 days per grade, subject and topic, so repeat topics
  cost nothing.
- When the quota runs out, or the key is wrong, sessions still work without videos, and the API
  logs `video_search_failed`. If schools grow, ask Google for more quota in the Cloud Console
  (**IAM & Admin → Quotas**); it's free but needs a short form.
- Google may audit projects that use the API; keep the project's contact details current.

## 7. Search engine verification (Google and Bing)

Proves ownership of the sites so you can submit sitemaps and see search data. These are
verification codes, not secret keys.

- **School app (`app.mas.ng`):** in the owner console, **Search and social → settings**, paste the
  Google and Bing verification codes (the `content` value of the meta tag each tool gives you).
  Then submit `https://app.mas.ng/sitemap.xml` in Google Search Console and Bing Webmaster Tools.
- **Landing page (`mas.ng`):** set `NEXT_PUBLIC_GOOGLE_SITE_VERIFICATION` in Vercel and redeploy.

Do this only after the API is hosted and `MASMS_SCHOOL_APP_URL=https://app.mas.ng` is set, since
the canonical addresses come from it.

## 8. Hosting: database, Redis and the web client

Not features, but they hold credentials too.

- **PostgreSQL** (`MASMS_DATABASE_URL`, `MASMS_CONSOLE_DATABASE_URL`,
  `MASMS_MIGRATION_DATABASE_URL`): three roles from `deploy/postgres/init.sql`. On Neon, paste the
  URLs as Neon gives them. Keep the database in the same region as the API.
- **Redis** (`MASMS_REDIS_URL`): any managed Redis; use `rediss://` where TLS is offered.
- **Web client on Vercel:** `PLATFORM_API_URL` (the API's address), `NEXT_PUBLIC_SCHOOL_APP_URL`,
  `NEXT_PUBLIC_SITE_URL`, and `SCHOOL_HOSTS`/`CONSOLE_HOSTS` if the host names differ. See the
  client's `.env.example`.
- **Platform secrets you generate yourself** (no outside service): `MASMS_JWT_PRIVATE_KEY_PEM`,
  `MASMS_SECRET_PEPPER` and `MASMS_DATA_KEYS`. The commands are in `.env.example`. Keep a copy in
  a password manager: losing `MASMS_DATA_KEYS` makes the stored school Paystack keys and MFA seeds
  unreadable, so every school would have to reconnect Paystack and every user set up MFA again.

---

## Checklist

Before launch:

- [ ] Email domain verified (SPF, DKIM, DMARC) and an invite received
- [ ] Object storage bucket private, with backups or versioning
- [ ] Platform Paystack live keys or real bank details set, webhook URL saved in Paystack
- [ ] `MASMS_PAYMENTS_ALLOW_TEST_KEYS=false`
- [ ] Platform secrets generated and kept in a password manager

When turning on optional features:

- [ ] AI tutor: Anthropic key, spend limit, plan feature, section feature, guardian consent
- [ ] Video picks: YouTube key restricted to the YouTube Data API
- [ ] Each school: Paystack connected, webhook URL pasted into Paystack, online payments switched on, one test payment

Every few months:

- [ ] Check Anthropic spend against plan prices and adjust allowances
- [ ] Check YouTube quota use
- [ ] Rotate keys when someone with access leaves: Anthropic, YouTube, SMTP, storage and the
      platform's Paystack keys
