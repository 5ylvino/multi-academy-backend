# Email (SMTP)

Invites, password resets, verification codes, receipts, reminders and the sales inbox heads-up are all sent by email.

| Setting | Value |
| --- | --- |
| `MASMS_EMAIL_PROVIDER` | `smtp` (`log` only prints emails; production refuses to start with it) |
| `MASMS_SMTP_HOST`, `MASMS_SMTP_PORT` | From the provider, usually port 587 |
| `MASMS_SMTP_USERNAME`, `MASMS_SMTP_PASSWORD` | The SMTP login the provider issues (often a separate SMTP key, not the account password) |
| `MASMS_SMTP_STARTTLS` | `true` (default) |
| `MASMS_EMAIL_FROM_ADDRESS`, `MASMS_EMAIL_FROM_NAME` | e.g. `no-reply@mas.ng`, `MA-SMS` |
| `MASMS_SALES_INBOX_EMAIL` | Optional. Where "Book a demo" requests are emailed |

**Where the keys go:** the API's settings (`MASMS_*`): `.env` locally, the host's secret manager in production, never git. Restart the API and the worker after changing one. The full commented list is in [.env.example](../../.env.example); what production refuses to start without is in [production-env.md](../production-env.md).

**How to get them:** any transactional email provider with SMTP (for example Amazon SES, Brevo,
Postmark, Mailgun or Zoho). Create an SMTP credential in its dashboard.

**Before going live:** verify the sending domain (`mas.ng`) with the provider and add the DNS
records it gives you (SPF, DKIM and a DMARC record). Without them, invites and password resets go
to spam or are refused. Send yourself an invite and a password reset to check.

**Good to know:** watch the provider's bounce and complaint rates; a high rate can get sending
suspended. Rotating the SMTP password: create the new one, update the setting, restart, then
delete the old one.

---

All external services: [index](./README.md).
