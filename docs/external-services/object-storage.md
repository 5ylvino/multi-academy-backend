# Private files (S3-compatible storage)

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

**Where the keys go:** the API's settings (`MASMS_*`): `.env` locally, the host's secret manager in production, never git. Restart the API and the worker after changing one. The full commented list is in [.env.example](../../.env.example); what production refuses to start without is in [production-env.md](../production-env.md).

**How to get them:** with Neon Object Storage, `neon env pull` writes the `AWS_*` values. Any
other S3-compatible store (AWS S3, Cloudflare R2, Backblaze B2) works the same way. Create a key
limited to the one bucket.

**Good to know:** keep the bucket private. Files are served only through the API, which checks who
may see each one. Back the bucket up or turn on versioning. Losing it loses the uploaded receipts.

---

All external services: [index](./README.md).
