# Google and Bing site verification

Proves ownership of the sites so you can submit sitemaps and see search data.

- **School app (`app.mas.ng`):** in the owner console, **Search and social → settings**, paste the
  Google and Bing verification codes (the `content` value of the meta tag each tool gives you).
  Then submit `https://app.mas.ng/sitemap.xml` in Google Search Console and Bing Webmaster Tools.
- **Landing page (`mas.ng`):** set `NEXT_PUBLIC_GOOGLE_SITE_VERIFICATION` in Vercel and redeploy.

Do this only after the API is hosted and `MASMS_SCHOOL_APP_URL=https://app.mas.ng` is set, since
the canonical addresses come from it.

---

All external services: [index](./README.md).
