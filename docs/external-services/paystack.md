# Paystack

Paystack takes card, bank and USSD payments in Nigeria. MA-SMS uses it in two separate ways, with two kinds of account:

1. [School fee payments](#1-school-fee-payments): each school connects **its own** Paystack account in the app, and parents' money goes straight to the school.
2. [Plan payments](#2-plan-payments): schools pay the platform for their plan through the **platform's** Paystack account, set in the API's settings.

Never use the same Paystack account for both.

## 1. School fee payments

Parents pay a child's fees by card, bank or USSD on Paystack. The money goes straight into the
**school's own** Paystack account, never through the platform's.

**Keys:** the school's Paystack **public key** (`pk_live_...`) and **secret key** (`sk_live_...`).

**How to get them**

1. The school opens a Paystack business account at paystack.com and completes Paystack's
   business verification (company documents and a settlement bank account). Live keys only work
   after Paystack activates the account.
2. In the Paystack dashboard: **Settings → API Keys & Webhooks**. Copy the live public and secret
   keys.

**Where the keys go:** typed into the app. They are checked with Paystack first, stored encrypted with `MASMS_DATA_KEYS`, and never shown again.

In the school app: **Settings → Fees and payments → Online payments**. Only a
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

## 2. Plan payments

Schools pay the platform for their subscription by Paystack, by bank transfer, or both.

**Keys:** the **platform's** Paystack live public and secret keys. This is a different Paystack
account from any school's.

| Setting | Value |
| --- | --- |
| `MASMS_PLATFORM_PAYSTACK_PUBLIC_KEY` | `pk_live_...` |
| `MASMS_PLATFORM_PAYSTACK_SECRET_KEY` | `sk_live_...` |
| `MASMS_PLATFORM_BANK_TRANSFER_DETAILS` | e.g. `GTBank, 0123456789, MA-SMS Ltd`, shown on the Subscription page, invoices and emails |
| `MASMS_PLATFORM_PAY_PAGE_URL` | Optional. Pay-link page; default `<school app>/billing/pay` |

**Where the keys go:** the API's settings (`MASMS_*`): `.env` locally, the host's secret manager in production, never git. Restart the API and the worker after changing one. The full commented list is in [.env.example](../../.env.example); what production refuses to start without is in [production-env.md](../production-env.md).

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

---

All external services: [index](./README.md).
