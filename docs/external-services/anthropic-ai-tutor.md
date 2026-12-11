# Anthropic (Claude) for the AI tutor

Students, and parents for their child, study a topic with Claude: explanations, practice questions marked by the server, and exam prep. Mastery per topic feeds back into later sessions.

| Setting | Value |
| --- | --- |
| `MASMS_AI_TUTOR_PROVIDER` | `anthropic` to turn it on; `none` (default) keeps it off and the rest of the app runs |
| `MASMS_ANTHROPIC_API_KEY` | `sk-ant-...` (`ANTHROPIC_API_KEY` is read too) |
| `MASMS_AI_TUTOR_MODEL` | Default `claude-opus-5-5` |
| `MASMS_AI_TUTOR_EFFORT` | `low`, `medium` (default) or `high`; higher is more thorough and costs more |
| `MASMS_AI_TUTOR_TIMEOUT_SECONDS` | Default 60 |

**Where the keys go:** the API's settings (`MASMS_*`): `.env` locally, the host's secret manager in production, never git. Restart the API and the worker after changing one. The full commented list is in [.env.example](../../.env.example); what production refuses to start without is in [production-env.md](../production-env.md).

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

---

All external services: [index](./README.md).
