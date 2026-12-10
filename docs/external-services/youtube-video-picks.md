# YouTube Data API for the tutor's video picks

Each tutor session suggests two to five YouTube lessons, chosen only from real search results (public, embeddable, 1 to 60 minutes, strict safe search). Needs the [AI tutor](./anthropic-ai-tutor.md) to be on.

| Setting | Value |
| --- | --- |
| `MASMS_VIDEO_SEARCH_PROVIDER` | `youtube` to turn it on; `none` (default) skips video picks |
| `MASMS_YOUTUBE_API_KEY` | A Google API key |
| `MASMS_VIDEO_REGION` | Country the videos are watched in, default `NG` |

**Where the keys go:** the API's settings (`MASMS_*`): `.env` locally, the host's secret manager in production, never git. Restart the API and the worker after changing one. The full commented list is in [.env.example](../../.env.example); what production refuses to start without is in [production-env.md](../production-env.md).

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

---

All external services: [index](./README.md).
