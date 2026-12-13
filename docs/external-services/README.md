# External services

Every outside service MA-SMS calls has its own guide here: the key it needs, where the key goes,
how to get it, what to check after, and what to watch over time.
The web client has its own guides for the parts it touches (Paystack checkout, YouTube
thumbnails, Google verification, Vercel) in the client repository's `docs/external-services/`.

| Service | Used for | Who sets it up | Where the keys go | Required? | Guide |
| --- | --- | --- | --- | --- | --- |
| Paystack (each school's account) | Parents paying fees online | Each school's bursar | In the school app | Optional per school | [paystack.md](./paystack.md#1-school-fee-payments) |
| Paystack (platform account) | Schools paying for their plan | Platform owner | API settings | Paystack or bank details, in production | [paystack.md](./paystack.md#2-plan-payments) |
| SMTP email provider | Invites, resets, receipts, reminders | Platform owner | API settings | Yes, in production | [email-smtp.md](./email-smtp.md) |
| S3-compatible storage | Uploaded receipts, photos, documents | Platform owner | API settings | Yes, in production | [object-storage.md](./object-storage.md) |
| Anthropic (Claude) | AI tutor | Platform owner | API settings | Optional | [anthropic-ai-tutor.md](./anthropic-ai-tutor.md) |
| YouTube Data API v3 | Video picks in the AI tutor | Platform owner | API settings | Optional | [youtube-video-picks.md](./youtube-video-picks.md) |
| Expo push service | Push notifications to the mobile app | Platform owner | API settings + EAS project | Optional | [expo-push.md](./expo-push.md) |
| Google Search Console, Bing Webmaster Tools | Search engine verification | Platform owner | Owner console, Vercel | Optional | [search-verification.md](./search-verification.md) |

Mobile app updates are served by this API itself, not an outside service: see
[../app-updates.md](../app-updates.md).

Nothing else calls an outside API. SMS, WhatsApp and push notifications are not built. When one is
added, give it its own guide here and a row in this table.

## Where keys go

- **API settings** (`MASMS_*`) go in the API's `.env` locally, and in the host's secret manager in
  production. Never in git. Restart the API and the worker after changing one. The full
  commented list is in [.env.example](../../.env.example), and what production refuses to start
  without is in [production-env.md](../production-env.md).
- **In-app keys** are typed into the app by a school or the owner. They are checked with the
  provider first, stored encrypted with `MASMS_DATA_KEYS`, and never shown again.
- **Web client settings** go in Vercel's project settings. `NEXT_PUBLIC_*` values are baked in at
  build time, so redeploy after changing one.

## Secrets you generate yourself

`MASMS_JWT_PRIVATE_KEY_PEM`, `MASMS_SECRET_PEPPER` and `MASMS_DATA_KEYS` come from no outside
service; the commands that make them are in `.env.example`. Keep a copy in a password manager:
losing `MASMS_DATA_KEYS` makes the stored school Paystack keys and MFA seeds unreadable, so every
school would have to reconnect Paystack and every user set up MFA again.

## Hosting

Not features, but they hold credentials too.

- **PostgreSQL** (`MASMS_DATABASE_URL`, `MASMS_CONSOLE_DATABASE_URL`,
  `MASMS_MIGRATION_DATABASE_URL`): three roles from `deploy/postgres/init.sql`. On Neon, paste the
  URLs as Neon gives them. Keep the database in the same region as the API.
- **Redis** (`MASMS_REDIS_URL`): any managed Redis; use `rediss://` where TLS is offered.
- **Web client on Vercel:** `PLATFORM_API_URL` (the API's address), `NEXT_PUBLIC_SCHOOL_APP_URL`,
  `NEXT_PUBLIC_SITE_URL`, and `SCHOOL_HOSTS`/`CONSOLE_HOSTS` if the host names differ. See the
  client's `.env.example`.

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
