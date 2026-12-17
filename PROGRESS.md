# PROGRESS.md

The handover file for this repository. **Read it first in every session, and update it at the end
of every task** (what changed, what's next, any new decision). Keep it short and current: replace
stale lines rather than appending history forever. Detailed history lives in git and in PR #1.

Last updated: 17 Dec 2026. Bulk import of students (with their parents), staff and parents from a school's own Excel or CSV (migration `0048`, branch `feat/people-import`): any column layout is mapped, every row is checked and can be fixed before anything is saved, duplicates are caught, and parents are invited once and linked to all their children. Earlier, 13 Dec 2026: Self-hosted over-the-air updates for the mobile app (migration `0047`, branch `feat/app-updates`): the mobile repo's CI publishes signed manifests to `/api/v1/app-updates` and phones fetch them from this API, no EAS (guide: `docs/app-updates.md`). Earlier the same day: push notifications for the new mobile app (migration `0046`, branch `feat/push-notifications`): phones register with `PUT /api/v1/me/push-devices`, and the worker sends inbox notices and live announcements through Expo, only while the sign-in that registered the phone is live. Earlier the same day: readiness and startup now say when the database is behind the code (migration `0045`, branch `fix/schema-behind-check`): the console's Search and social page failed with a 500 on a local database still at `0043`, because a website row from before `0044` couldn't be read. Earlier, 10 Dec 2026: Role-testing fixes (branch `fix/role-testing-bugs`): `GET /api/v1/users/lookup` lets each role search only the people its work needs (gate, clinic, safeguarding, messages, fees), safeguarding cases follow section limits, and Store items with no reorder level are never "low". Earlier, 1 Dec 2026: PR #1 is merged to `main` after a production review; the frontend
(web client PRs #10 and #11) is merged too. Enquiries (the website's "Book a demo" form) added. SEO for the school app's sign-in and register pages is managed in the owner console; each page is served by `GET /api/v1/school-app/pages/{slug}` as `{ data, seo }` (migrations `0043` and `0044`; the website's SEO was dropped). `.env.example` now lists every
setting with a comment and works as is for a local run; migrations read `MASMS_MIGRATION_DATABASE_URL`
from `.env` too. **The repo is now platform-api only, at the root** (moved out of `platform-api/` with
`git mv`, history kept): the seven old services, their docs,
compose files and the Contabo deploy workflow were removed; their last version is the
`legacy-final` branch (commit 95e4312).
Production variables checklist: `docs/production-env.md`. Database URLs pasted from Neon
(`sslmode`, `channel_binding`, `postgresql://`) are converted for asyncpg in settings. `MASMS_JWT_PRIVATE_KEY_PEM` accepts empty (unset), multi-line,
`\n`-escaped or base64 forms and fails with a clear message; `cli generate-jwt-key` prints one.
Next: hosting platform-api (owner's decision). **Production deploys are off** (see section 5).

---

## 1. What the project is

**MA-SMS** (Multi-Academy School Management System): a multi-tenant SaaS for schools, mainly in
Nigeria. Two sides:

- **School app**: staff, students and parents of each school (academics, attendance, fees, ...).
- **Owner console** (`managerial-platform`): the platform owner's staff manage schools, plans,
  feature flags, providers and incidents.

We **rebuilt** it as **one FastAPI server**, the only code in this repo (it lived in
`platform-api/` until 1 Dec 2026, then moved to the root). The
seven old services (NestJS `web-server/` and six FastAPI services) were removed on 1 Dec 2026;
the `legacy-final` branch keeps them for reference. Order of work:

1. Backend (this repository), feature by feature. **In progress.**
2. Owner console frontend (`managerial-platform/`). Not started.
3. School frontend (`school/`). Not started.

Targets: US professional standard, built to scale to 50M users, strong security and UX, production
ready. **Mobile app (from 13 Dec 2026):** a phone-first Expo app for parents, students and
teachers lives in its own repository (`multi-academy-mobile-app`) and uses this API with bearer
tokens. This API sends its push notifications (see section 5). Heavy admin stays on the web.

The old services stay in the repo and keep running until each frontend has switched to
`/api/v1`. Do not build new features in them.

## 2. Stack

| Area | Choice |
| --- | --- |
| Language and framework | Python 3.12, FastAPI, Pydantic v2, pydantic-settings |
| Database | PostgreSQL 16, one shared database, row-level security per school |
| Data access | SQLAlchemy 2 async + asyncpg, Alembic migrations |
| Cache, rate limits, jobs | Redis (arq planned for background jobs) |
| File storage | **Neon Object Storage** (S3-compatible), credentials in `.env` |
| Auth | Argon2 passwords, JWT access tokens + rotating refresh sessions, TOTP MFA |
| Tooling | uv, ruff (lint + format), mypy --strict, import-linter, pytest + httpx |
| Packaging | One Docker image, several process roles (`api`, `worker`, `migrate`) |
| CI | GitHub Actions, `.github/workflows/ci.yml`, job "Platform API (lint, types, layers, tests)" |
| AI | Claude (`claude-opus-5-5`) through the official `anthropic` SDK behind a `TutorModel` port; YouTube Data API behind `VideoSearch` |
| Frontends (later) | Next.js 16, one repo with `school/` and `managerial-platform/` sharing no code |
| Hosting | **Not decided.** The owner decides during Phase 5. Keep everything container-based and provider-neutral |

## 3. Code layout (repository root)

```
.
  app/
    domain/          pure business rules, no framework imports
    use_cases/       one class per action; ports (interfaces) in use_cases/shared/ports.py
    infrastructure/  adapters: Postgres, Redis, JWT, Argon2, SMTP, storage, outbox, container
    presentation/    FastAPI routes (http/v1/<feature>/), CLI, workers
  tests/             unit (no I/O) and integration (real Postgres and Redis)
```

Each layer has one folder per feature: `shared`, `identity`, `tenancy`, `platform`, `academics`,
`attendance`, `finance`. Open the same feature name in each layer. import-linter enforces the
layer rules (see `AGENTS.md` and `README.md`).

## 4. What's done

Built on branch `rebuild/platform-api` in PR #1
(https://github.com/5ylvino/multi-academy-backend/pull/1), merged to `main` on 1 Dec 2026 with a
merge commit, so the commit ids below are still on `main`. platform-api is not deployed anywhere.

| Commit | Feature |
| --- | --- |
| `621de4f` | Phase 0 and 1: foundation (layers, settings, async UoW, RLS tenant guard, error model, logging, health checks, Docker, CI, layer contracts), identity (two login realms, RBAC), tenancy (school signup and provisioning, plans), platform (feature flags, provider vault, blocks, bootstrap endpoint) |
| `bed74e6` | Phase 2a: staff and student invites, user listing, academic sessions and terms, classes, subjects, enrolment |
| `962f021` | Owner-console MFA: authenticator app, 10 recovery codes, AES-256-GCM encrypted seeds, admin and CLI reset |
| `cea3ba6` | Attendance: class registers, audited corrections, summaries, staff check-in |
| `524a6a2` | School fees: fee catalog, repeatable term billing runs, invoices, scholarships, idempotent manual payments, automatic credit settlement, voids, reversals, two-person refunds, statements, append-only double-entry ledger |
| `ae80f3c` | Parent-to-child links, optional online payments (off by default), proof-of-payment upload with bursar review, object storage (local + S3/Neon), request body size limit |
| `6678788` | Refactor: code moved from `src/masms/` to `app/` |
| `ce575ff` | Online payments with Paystack: school connects its own account (keys checked, secret encrypted), parents pay for linked children, credited only after Paystack confirms (webhook, return or reconciliation), every path idempotent; outage, late payment, wrong currency and disconnect handled; switchable provider port |
| `cec2ab0` | Computer-based tests: a question bank per subject (single and multiple choice, true or false, numeric, short text, all marked by the server), exams drafted by teachers for the subjects they teach and opened by leaders (teachers open their own practice quizzes), questions frozen on opening, per-student shuffling, a server-kept clock with a worker that submits timed-out attempts, autosave, three results policies, results with item analysis, notices to students and parents, database guards on published papers and submitted attempts, and a per-section `cbt` switch |
| `6f1cf13` | PDF documents: report cards (preview stamp before release), fee statements and payment receipts made by the worker from a snapshot taken through the same visibility checks as the screens, deduplicated per person, kept a week then purged, downloadable only by the person who asked, every request audited; school letterhead (address, contacts, motto) and crest printed on every page; DejaVu Sans embedded for Nigerian names and the naira sign |
| `bcb0480` | Home dashboards: `GET /api/v1/portal/home` returns the cards that fit each person in one call, cached 30 seconds: children (class, today's mark, term attendance, fees due, latest report card, bus, exeat) for parents and students, classes and draft score sheets for teachers, term fee totals and money collected for finance staff, and roll, registers and attendance for leaders (section heads see their section only) |
| `7f0f313` | Planning: class timetables per term (overlaps and teacher double-booking refused by the app and by GiST exclusion constraints; teacher defaults to the subject's teacher), each teacher's week and each student's or child's week; a school calendar (whole-school or per-level events, all-day or timed, cancel instead of delete, term dates included, each person sees their levels); weekly lesson notes (teachers draft and submit, section leaders approve or return with a comment and the teacher is told, families read approved notes only); end-of-session promotion (session average from released report cards against a pass mark, promote, repeat, graduate or leave, enrolment into the next session with class capacity checked, decisions can be redone) |
| `e6afd4f` | School library: catalogue with ISBN check digits, copies with automatic or school barcodes (accession codes), lending by scanning with per-school loan period and limits for students and staff, no borrowing while a book is overdue, renewals (twice, borrowers may renew their own), returns, lost and withdrawn copies, a librarian's overdue list, borrowers' and parents' loan views, weekly overdue reminders to the student and parents from the worker; new `library:manage` and `library:read` permissions |
| `a72c291` | Consent slips: leaders draft slips (trip, event, medical, media, other) for classes of one level in their section and send them, which fixes one reply per current student and tells the parents; parents agree or decline for their own child with a note and may change it until the reply-by time; students see theirs; leaders see every answer and class teachers their class's; reminders to parents who haven't answered (once a day); close and cancel (parents told); every answer and change audited |
| `6ed5c10` | Hardening: owner-console tables (`platform_users`, `platform_mfa_factors`) moved to their own `console` schema; a separate `masms_console` database role is the only one that can lift school isolation (the app role is refused even with the bypass setting); the audit trail shows staff names to schools through a narrow view; production refuses to start without a distinct console database URL |
| `7a6efe7` | Final backend pass: one answer (422 `no_current_term`) wherever a screen needs the current term, a test for it, and the import command's help brought up to date; see section 5 for what the pass checked |
| `6244876` | Oldest old-system layouts (Phase 5c, finished): the import is tested end to end on a database exactly as the old InitTenant migration left it (people only, no academic or fee tables) and as Phase 1 left it (per-subject results, payments not linked to invoices, no advance credits or later columns), dry run, commit and re-run; active scholarships and completed refunds, which the old system kept beside invoices without netting, are read and listed per student in the `fee_balances` notes (set the scholarship up here; check the balance) while balances still match the old debtors list; runbook and README say what the bursar does with them |
| `ad1772c` | Old results, fee balances and the cutover runbook (Phase 5c): `legacy-import` also brings approved report cards (from generated results, or grouped per-subject results in older databases), frozen and released here in the same shape as cards released here, marked `imported`, with positions and class figures worked out across the class, so old terms count towards cumulative results and promotion (cards never approved there are listed, not brought; a class and term that already has results here is never overwritten); and each student's balance at cutover (open invoices less what was paid against each, less advance credit) as one "brought forward" invoice or as credit, posted against a new `opening_balances` ledger account (new invoice kind `opening`, payment method `opening_balance`) so it never counts as this year's income or cash, voids and reversals go back the same way, nobody is notified, and the report gives totals to reconcile; report card PDFs print imported cards with a note; `docs/cutover-runbook.md`. Old layouts covered by tests: current (generated results, payments linked to invoices, advance credits) and oldest (per-subject results only, payments not linked to invoices, missing later columns and link tables). Refunds and scholarships are not netted into balances (the old system didn't either; see the next row) |
| `d956c8d` | Import from the old system (Phase 5b): `legacy-import --school <slug> [--commit]` reads one old school database in a single read-only snapshot (connection string from `MASMS_LEGACY_DSN` or a prompt, never an argument; tolerates databases that predate later old-system columns or tables) and brings over people (matched by email to accounts already here; old scrypt passwords kept, others invited; archived people disabled; old role names mapped and unknown ones reported; admission number, gender and phone into the record; section staff placed by their old school level), sessions and terms (current term set), classes, subjects with their classes and teachers, class lists into the current session, parent links and attendance (streamed in batches); a dry run by default that checks everything then rolls back; the whole run is one transaction; a per-school old-to-new id map (`legacy_id_map`, RLS, insert-only) makes re-runs skip what came over; a JSON report with counts, rejects and notes; audited as `migration.school_imported` |
| `19559d5` | People records (Phase 5a): admission number (unique per school, typed or issued as `<year>/<number>`), gender, date of birth, phone (made international) and address per person; students may have no email and sign in with their admission number (the database refuses anyone else without an email; a student needs one before a staff or parent role); staff add students directly with a one-time password and reset students' passwords (sessions end at once); students' email can be added or changed later; user search finds admission numbers; old-system scrypt passwords verify and are replaced with Argon2id at first sign-in; email-sending paths skip people without an email |
| `c3c68a0` | School insights (Phase 4c): students who need attention, for class teachers (their classes) and leaders (their part of the school), flagged by plain rules with the reasons (attendance this term under 90% or 75% with excused days left out, three or more absences in two weeks, average or subjects in the fail band of the school's own grading scale on the latest released card, average down ten points), high or medium, flag `insights.at_risk` on by default; AI drafts of report card comments for the class teacher or the head (live card figures and first names only go to the model, batched and in parallel, nothing saved: the teacher edits and saves through the comment route, refused once results are released, 30 an hour per person, every run audited with tokens), flag `ai.report_comments` off by default |
| `217c964` | Teacher tutors and recommendations (Phase 4b): teachers publish a tutor profile (subjects, levels, specialisations, hourly fee, in person or online) that a leader lists or takes down with a reason; students, and parents for their own child, book 30 to 180 minute sessions 1 hour to 60 days ahead (fee pro-rated), the tutor accepts or declines, either side cancels before the start, the tutor records attended or missed and the family rates 1 to 5; a tutor can't hold two overlapping accepted sessions (app check plus GiST exclusion constraint); the worker expires unanswered requests and reminds both sides a day ahead; every step notifies the other side and is audited; teacher recommendations for a learner, subject and topic ranked by teaching their class or level, matching specialisations, effectiveness (their classes' approved results against other classes in the last three terms) and ratings, each with plain reasons; plan flag `tutoring.teachers`; new `tutoring:offer` and `tutoring:book` permissions |
| `cb76c3d` | AI tutor (Phase 4a): students, and parents for their child, study a topic from their class's subjects with Claude (explain, practise or exam prep); practice questions marked by the server move a mastery score per topic and feed weak areas back into the tutor; every session comes with two to five YouTube lessons in watching order with how-to-use notes (chosen only from real search results, shared across schools for 30 days); daily allowance per learner set by the school; usage and tokens per school; teachers see their students' progress; plan flag `ai.tutor` plus a per-section "AI tutor" feature |
| `a1761ee` | Account security: two-step verification for school users (required for director, school admin, bursar and IT admin at sign-in, email verification and invite acceptance; optional for everyone else; reset by an admin), forgotten-password links for both realms (single use, 30 minutes, newest only, no account probing), change password, signed-in devices with sign-out of one or all others, revoked sessions refused at once through a Redis deny list, and school account care (change name, roles, capabilities and sections, close and reopen accounts, resend invites); role changes sign the person out |
| `d8b160c` | Sections: the staff check-in register and the list of sent announcements show section leaders only their own section |
| `e2017b6` | School sections: nursery, primary and secondary as sections chosen at sign-up (nursery with primary or apart, or any grouping), each level in exactly one section (DB key), heads and staff assigned to sections with role fit checks, everyone outside the whole-school leaders sees and acts only in their own sections (classes, subjects, enrolment, rosters, people lists, attendance, gradebook, results, announcements, fees, clinic, gate, transport, boarding), the owner chooses per role whether service staff work per section, features switched on or off per section, re-arranging sections moves staff and no data, bootstrap carries sections; backfill for existing schools |
| `58cfd35` | Results and report cards: broadsheet with totals, cumulative scores from earlier released terms, grades, competition-ranked positions and class statistics; class teacher and head comments; release once every subject is approved, freezing each card, telling students and guardians in-app and guardians by email; families see only released cards; withdraw with a reason, then release a new version; marks and comments locked while results are out |
| `0182ef1` | Assessment and gradebook: a scheme per school level (parts adding to 100, fixed once the term has marks), a grading scale covering 0 to 100, score sheets per class, subject and term with batch autosave, exemptions for students not taking a subject, submit, recall, two-person approval (DB-enforced), send back and reopen with reasons, marks frozen by trigger outside draft, every mark change logged |
| `6a9bdd3` | Boarding: hostels with a warden and rooms with beds, boarders allocated without overfilling a room or bed, a roll call showing who is away, exeats asked for by guardians (or staff) and decided by someone else (DB-enforced), one open exeat per boarder, signed out and back in with guardians told at each step, overdue list |
| `09b0adf` | Transport: bus routes with a driver, seats and ordered stops, students assigned with seat checks under a lock, a driver-only manifest in pickup order, boarding, drop-off and absence recorded append-only with guardians told each time, guardians see their child's route, today's trips and history |
| `3135538` | Clinic and gate: health records kept by guardians and the nurse (teachers see only the shared alert), clinic visits with outcomes, inbox notice to guardians and an email when sent home or referred; authorised collectors (every day or one day), gate release decisions recorded append-only with guardians told, refusals recorded; visitor book with fire register; medical text encrypted, staff record views logged |
| `1945470` | Safeguarding: staff record concerns (reporter sees only their own), leads work cases with a chronology (notes, parent contact, referrals, case lead, close and reopen), inbox notice and urgent email to leads without details, encrypted text, column-level grants, every case opening logged |
| `6a1401e` | Communication: announcements to roles and classes (scheduled, pinned, end dates, read receipts, withdrawal), urgent alerts emailed to the whole audience, parent and staff conversations with safeguarding rules (append-only messages, no students, parents only about their own children, logged leader review), notification inbox with badge counts |
| `134d55e` | Payroll: per-school tax and pension settings (Nigeria 2026 defaults), staff pay profiles with encrypted account numbers, monthly runs prepared by one person and approved by another (DB-enforced), payslips frozen by trigger after approval, ledger accrual, payment and reversal, bank schedule CSV, payslip-ready emails, staff self-service payslips |
| `b3eb2c2` | Inventory: stock items with units, SKU, reorder levels and location; append-only movements (receive with cost, issue to a person, return, write-off, count adjustment) with balance after each; never below zero; low-stock flag and event; store summary with value |
| `a6ae592` | Budgets and expenses: school expense categories, a budget per category per term, expenses recorded by one person and approved by another (DB-enforced), posted to the ledger, over-budget approval needs a note, voids reverse, receipts attached, budget-against-actual report |
| `39f1562` | Platform billing: plan prices (base + per student, per term by default), a subscription per school, invoices issued a week ahead, reminders, 14-day grace then suspension, payment (platform Paystack account, recorded bank transfer, or waiver) reinstates only billing suspensions; emailed pay link that works while suspended; console list/record/void/change plan/run; worker every 15 minutes |
| R1 (domain redesign) | Levels and terms are data, not the old system's enums: each school keeps an ordered list of levels (`grade_levels`: code, name, order, ISCED stage, section) set from a preset at sign-up (`structure`: `nigeria` by default, `british`, `american`; `levels` narrows it, `sections` groups it), edited later (add, rename, re-order, retire, restore; audited); every table that held a band now holds a level code with a foreign key; sections group levels and role fit (principal/head teacher) follows the stage; terms are numbered by date in their session with default names ("First Term") or the school's own; fee items name terms by number; promotion follows the level order (next level and its classes on the sheet, graduate in the last level, `not_a_later_level`, `not_the_same_level`); the legacy importer maps old bands and class names onto the school's levels ("JSS 1A" to JSS 1, "Pry 4" to Primary 4) and splits an old subject into one per level of its classes |
| `5f285a9` | Audit trail: every change recorded with who, what, field changes, request id, IP and device; append-only and RLS-protected; search, CSV export and plain-English labels for school leaders and owner staff; tests that fail when a new use case forgets to audit |
| R2 (domain redesign) | Electives and subject combinations: subjects are core or elective (`PATCH /academics/subjects/{id}`); combinations name elective codes so one serves every senior level; per-session choices per student (combination plus extra electives) drive score sheets (`not_taking_subject`), CBT visibility, entry and notices, timetable elective blocks (parallel periods; core never overlaps) and each student's own week; promotion carries the combination to the next class's electives; timetable periods take validated meeting links (Zoom, Meet, Teams, Jitsi, Whereby) |
| R3 (domain redesign) | Results settings per school (cumulative grading, class and subject positions printed or not, promotion pass mark used when the sheet gives none); affective and psychomotor traits (national defaults, editable, retired not deleted, domain fixed) rated 1-5 by the class teacher each term, frozen on the card at release and printed; academic record per student (released cards plus historical results from a previous school or earlier system, entered by leaders, voided with a reason, families see current ones) |
| R4 (domain redesign) | Morning and afternoon registers (school setting: one or two a day; one mark per student per session; totals count sessions as report cards do); same-day absence notices to guardians; the class teacher told once when a student reaches the school's run of absences (excused breaks the run); low-attendance percentage flags summaries; register settings audited |
| R5 (domain redesign) | Instalment plans (2 to 6 parts adding to 100%, due a set number of days after the term starts; a billing run can apply one; parts settle in order and show what is due now); family discounts (second child, third and later children, staff children; a family is students sharing a guardian, the most senior child pays in full, a child gets the better of family and staff discount, scholarships still apply); balance brought forward as its own invoice kind (`balance_forward`, account `balances_forward`, credit method `credit_forward`) replacing the old "opening" names; all settings audited |
| R6 (domain redesign) | Admission-number pattern per school (prefix, full/short/no year, separator, 3-6 digits, yearly or running sequence, continue from a number in use; year is the session's start year; hand-typed matches skipped); guardian consent records for optional processing of a child's data (NDPA 2023: AI tutor blocked with `guardian_consent_required` until a guardian agrees in the app or the school records a paper form; adults decide for themselves; withdrawal kept as history and can erase tutor conversations); retention settings (tutor conversations, read notifications) purged hourly by the worker; all audited |
| R7 (domain redesign) | External examinations: exam bodies (WAEC, NECO, NABTEB, JAMB, BECE at first use, others by code), sittings with grading scheme (A1-F9, BECE A/C/P/F, scores out of 100), eligible levels, subjects per candidate and the credits that count; entries limited to subjects the student takes, unique candidate numbers, close and reopen registration; all-or-nothing results import by candidate number and subject code; headline figure (credits including English and Mathematics) and per-subject credits; students and guardians see their own. Insights now use the school's low-attendance percentage, absence run and pass mark, count sessions with two registers a day, and flag subjects below the pass mark from marks entered before release. New permission `external_exams:manage` |
| R8 (domain redesign, importer) | The importer maps only into the new model: approved old report cards become historical results on the academic record (school, session, term and level labels, scores and grades, attendance in the note), linked to the term and subjects here; the cumulative average reads those linked lines for earlier terms with no released card, so a mid-session move keeps it whole. Live report cards lose the `imported` flag and the "brought over" note; typed-in historical records never count |
| Late fees | Per school, off by default: a flat amount or a percentage of the overdue amount (5% by default, 0.01% to 25%, optional cap) after grace days (7 by default, 0 to 90; a fee due on the 14th with 7 days' grace is late from the 22nd). Charged once per overdue invoice (term, ad hoc or balance forward; instalments count only parts already due) as its own `late_fee` invoice naming the source, due at once, posted to `late_fee_income`, with the student's credit applied and the student and guardians notified. Waived by voiding the fee invoice; a database index allows one per invoice ever, so a waived fee never returns and parallel workers can't double-charge. Hourly worker step plus `POST /finance/late-fees/run`; rules at `/finance/late-fee-rules` (`fees:view` to read, `fees:manage` to change); automatic charges are issued under whoever last saved the rules; all audited |
| Enquiries | The public website's demo and contact form: `POST /api/v1/enquiries` (no account; 5 an hour per address, 3 a day per email; a hidden `website` honeypot quietly drops bots with a normal-looking answer) stores the request with a `REQ-000042` reference and emails a confirmation to the person and, when `MASMS_SALES_INBOX_EMAIL` is set, a heads-up to the sales inbox (the outbox event carries only the id). The console works them under `tickets:read` / `tickets:write`: list with status, type and search filters, counts, open, and update status (new, contacted, closed; never back to new) and an internal note, all audited. Table `enquiries` is platform-level with row security: anyone may insert, only platform scope may read or change, the app role can't delete. Replaces the old control server's `/v1/public/contact` |
| SEO content | Search and social metadata for the school app's public pages (app.mas.ng `/register` and `/sign-in`, the only pages reachable signed out), edited in the owner console. Settings (one row: product and short name, tagline, default description and keywords, locale, X handle, default social image and alt text, the organisation for structured data, application category and OS, Google and Bing verification tokens, and a switch that hides the pages from search engines) and pages (one per public path: full title, description, keywords, canonical address, Open Graph and X card text and image, index and follow, sitemap listing, change frequency and priority); any other path is refused (`field: path`). `GET /api/v1/school-app/pages/{slug}` (no account; `register` or `sign-in`) answers `{ data, seo }`: `data` has `slug`, `path`, `url` and (register) `trialDays`; `seo` (camelCase) has `metaTitle`, `metaDescription`, `keywords`, `canonicalUrl` (absolute, from `MASMS_SCHOOL_APP_URL`), `ogTitle`, `ogDescription`, `ogImage` (absolute or null), `ogImageAlt`, `ogSiteName`, `ogLocale`, `twitterCard`, `twitterTitle`, `twitterDescription`, `twitterSite`, `noIndex`, `noFollow`, `verification` and `schema`, schema.org JSON-LD (`@graph` of Organization, SoftwareApplication with `installUrl` on `/register`, WebPage) built on the server from validated settings, so editors can't publish broken markup. Fallbacks are applied (description and keywords from the settings, social text from the title and description, everything `noIndex` when the switch is off); `404` means the page has no settings and should stay out of search. `GET /api/v1/school-app/pages` lists what robots.txt and the sitemap need. Both are cached together in Redis for 5 minutes and dropped on every change, with an `ETag` (`304` on `If-None-Match`) and `Cache-Control: public, s-maxage=300, stale-while-revalidate, stale-if-error`. The console reads with `seo:read` (every read-only role) and changes with `seo:write` (owner only): `GET /platform/seo`, `PUT /platform/seo/site`, `POST /platform/seo/pages`, `PUT` and `DELETE /platform/seo/pages/{id}`; every save carries the `version` it was loaded at and a newer one answers 409 `stale_version`; addresses must be https or a path on the school app (no credentials, odd ports or other schemes). Both tables are platform-level: anyone may read, only platform scope may write. Seeded with the school app's register and sign-in pages, keywords led by "school app"; audited as `seo.site_updated`, `seo.page_created`, `seo.page_updated`, `seo.page_deleted` |
| R8 (domain redesign, end to end) | `tests/e2e/smoke.py`: against a real API process and outbox worker, registers a school (verification code from the worker's email log, authenticator enrolment), runs a path through the redesigned settings (admission pattern, issued number, retention, two registers a day, discounts, an instalment plan, exam bodies, levels), then calls all 416 operations in the OpenAPI document with schema-filled parameters. Last run: 395 calls (21 that would end the session skipped), no 5xx, every error a problem document with a code |

**Migrations** (`app/infrastructure/persistence/migrations/versions/`), head is `0043`:

1. `0001` foundation, identity, tenancy, platform
2. `0002` school users, invites, academics
3. `0003` platform MFA
4. `0004` attendance
5. `0005` school fees (ledger tables append-only, balance trigger)
6. `0006` guardians and payment proofs
7. `0007` audit trail (request columns, RLS, append-only triggers, search indexes)
8. `0008` online payments (gateway accounts, checkouts; RLS)
9. `0009` platform billing (plan prices, subscriptions, platform invoices and checkout references;
   RLS; invoice number sequence)
10. `0010` budgets and expenses (categories, budgets, expenses; RLS; two-person CHECK)
11. `0011` inventory (items, append-only movements; RLS)
12. `0012` payroll (settings, profiles, runs, payslips; RLS; two-person CHECK; one open run per
    month; frozen-payslip trigger)
13. `0013` communication (announcements, reads, conversations, participants, append-only
    messages, notifications; RLS)
14. `0014` safeguarding (concerns, chronology; RLS; no deletes; column-level update grant)
15. `0015` clinic and gate (health records, visits, collectors, append-only releases, visitor
    book; RLS)
16. `0016` transport (routes, retired-not-deleted stops, assignments checked against the
    route's stops by foreign key, append-only boardings; RLS)
17. `0017` hostel (hostels, rooms, allocations with one boarder per bed, exeats with a
    two-person CHECK and one open exeat per boarder; RLS; no deletes of exeats)
18. `0018` assessment gradebook (scheme parts, grade bands, score sheets with a two-person
    CHECK, marks and exemptions frozen by trigger outside draft; RLS)
19. `0019` assessment results (report card comments, releases per class and term, frozen
    report cards; RLS; no deletes)
20. `0020` academic sections (sections, one section per level by primary key, section staff,
    per-section roles, per-section features; RLS; backfill from each school's levels)
21. `0021` school MFA factors (encrypted authenticator seeds and recovery code hashes per
    school user; RLS)
22. `0022` documents (PDF requests with their snapshot, status and stored file; RLS) and school
    letterheads (address, contacts, motto, crest; RLS)
23. `0023` computer-based tests (question bank, exams, frozen exam questions, attempts; RLS; no
    deletes of questions, exams or attempts; triggers refuse changes to a published paper or a
    submitted attempt; the `cbt` section feature switched on for every section)
24. `0024` timetables, calendar events, lesson notes and promotion decisions (RLS; btree_gist
    exclusion constraints stop overlapping periods in a class and a teacher in two classes at
    once; no deletes of events, notes or decisions)
25. `0025` school library (lending rules and accession counter, books, copies, loans; RLS; one
    open loan per copy by a partial unique index; no deletes)
26. `0026` consent slips and replies (RLS; one reply per student per slip; no deletes)
27. `0027` `console` schema for owner-console tables; `masms_rls_bypass()` honours the bypass only
    for members of `masms_console` (or the owner); `platform_staff_names` view for the app role
28. `0028` AI tutor (settings, sessions, append-only turns, practice questions, mastery, daily
    usage; RLS) and shared video guides (no RLS, no personal data); `ai_tutor` section feature for
    primary and secondary; `ai.tutor` flag, off by default
29. `0029` tutor profiles and bookings (RLS; GiST exclusion so a tutor's accepted sessions can't
    overlap); `tutoring.teachers` flag, off by default
30. `0030` flags `insights.at_risk` (on by default) and `ai.report_comments` (off by default)
31. `0031` people records (RLS; unique admission number per school) and admission counters;
    `school_users.email` nullable for students only (check constraint)
32. `0032` legacy id map
33. `0033` grade levels (RLS; ordinal unique and deferrable; FK from every table that holds a
    level), `academic_section_levels` and `tenants.school_levels` dropped, terms numbered
    (`academic_terms.number`, unique per session, deferrable), `finance_fee_items.term_numbers`
34. `0034` `academic_subjects.elective`, combinations, student combinations and subject choices
    (RLS), `timetable_periods.parallel` and `meeting_url` (checks), class overlap exclusion now
    `WHERE NOT parallel`
35. `0035` results settings, rated traits, ratings and historical results (RLS; the app deletes
    only ratings)
36. `0036` register period on student marks (unique per student, day and period) and register
    settings (RLS)
37. `0037` invoice instalments (JSONB), instalment plans and discount rules (RLS); the old
    "opening" invoice kind, payment method, journal account and legacy id kind renamed in place
38. `0038` admission settings, guardian consents and retention settings (RLS); the app role may
    delete tutor sessions and notifications (retention and erasure)
39. `0039` external exam bodies, sittings, entries and results (RLS, nothing deletable)
40. `0040` historical results linked to a term (one live record per student and term)
41. `0041` late fee rules (RLS) and `finance_invoices.late_fee_for` (one late fee per invoice)
42. `0042` `enquiries` (platform-level; insert for anyone, read and update in platform scope only) and `enquiry_number_seq`
43. `0043` `seo_site_settings` (one row) and `seo_pages` (platform-level; anyone reads, platform scope writes), seeded with the landing page's metadata and the school app's register and sign-in pages; pages are unique per (`app`, `path`)
44. `0044` SEO for the school app only: drops the website's rows, `seo_pages.faq` and `seo_site_settings.robots_rules`, and limits `seo_pages.app` to `school_app`
45. `0045` `schema_revision()`: a security-definer function that returns the applied migration, so `/health/ready` reports `schema: behind: …` (503) and startup logs `schema_behind` when migrations haven't been run
46. `0046` push notifications: `communication_push_devices` (Expo token per school, tied to the
    sign-in that registered it) and `communication_push_tickets` (receipts to check), both RLS;
    `communication_announcements.pushed_at` (existing rows set, so nothing old is sent)
47. `0047` app updates: `app_updates` (signed manifests and rollbacks, stored verbatim) and
    `app_update_assets` (content-addressed files); platform-level, no RLS; the app role may only
    select and insert
48. `0048` `people_imports` (RLS): one row per saved spreadsheet import, keyed by the browser's `import_id` so a retried save is refused instead of creating everyone twice; the app role may only select and insert

**Quality at last run (17 Dec 2026, `feat/people-import`):** 1089 tests pass, coverage 90%,
ruff, mypy --strict and the 5 import-linter contracts clean; migrations up, down to base and up
again, `alembic check` clean.

**Not verified:** the Docker image was not rebuilt after the `app/` move (no Docker in the cloud
session). Build it once locally: `docker compose up --build`.

## 5. In progress and next

**Bulk import from spreadsheets (17 Dec 2026, branch `feat/people-import`):** `/api/v1/people/imports` lets a school bring in students, staff or parents from its own sheet. `GET /fields?kind=` lists what can be imported; `GET /template?kind=&format=xlsx|csv` downloads a template (the Excel one has a "How to fill this in" sheet); `POST /read` (multipart, 5 MB, `.xlsx` or CSV; old `.xls` and `.ods` are refused with a clear code) finds the header row, returns the columns, samples and a suggested mapping (by header words, then by the values: emails, phones, dates, genders); `POST /preview` checks up to 2000 mapped rows and returns each row's errors, warnings and what will happen, saving nothing; `POST /people/imports` saves them in one transaction (201) and returns the students' one-time passwords once; `GET /people/imports` lists recent imports. Only real gaps are errors: a name for everyone, an email for staff and parents, duplicate or taken emails and admission numbers, an unknown or full class. Everything else (an unreadable date, a parent without an email, a possible duplicate by name and birthday) is a warning and the value is left out. Student rows may carry father, mother and guardian columns: parents are matched by email to existing accounts or invited once per file, so siblings share one parent. A parents-only sheet links to children by admission number or a unique exact name. Staff get the same invitation as `POST /people/invites`, with roles read from words like "class teacher" or "bursar"; privileged roles need `roles:assign`. Spreadsheets are read with openpyxl in read-only mode (defusedxml installed, zip-bomb check), and cells starting with `= + - @` are escaped in downloads. Code: `app/domain/identity/people_import.py` (matching and cell readers, pure), `app/use_cases/identity/people_import.py`, `app/infrastructure/spreadsheets/`. Web client: `/people/import` on branch `feat/people-import` there. Next: review and merge together with the web client PR; later, imports for classes, subjects and opening fee balances.

**Mobile app updates over the air (13 Dec 2026, branch `feat/app-updates`):** this API serves the
Expo Updates protocol (v1) itself, so there is no EAS Update. `GET /app-updates/manifest` (public)
serves the newest signed manifest or rollback directive for a platform and runtime version as
`multipart/mixed` (JSON with an `expo-signature` header for JSON-only clients; 204 when there's
nothing or the phone runs it already); `GET /app-updates/assets/{sha256}` serves files from the
object store (`app-updates/<sha256>`, immutable). Publishing (`/assets/check`, `PUT /assets/{sha256}`
up to 50 MB, `POST /app-updates`, `GET /app-updates`) needs `Authorization: Bearer
MASMS_APP_UPDATES_PUBLISH_TOKEN`; the server checks every signature against
`MASMS_APP_UPDATES_CERTIFICATE_PEM` before storing it and refuses manifests whose files aren't
uploaded or whose asset URLs don't point at `/app-updates/assets/<their hash>`. Both settings
unset means publishing answers 403 `updates_not_set_up`. Guide: `docs/app-updates.md`. Next
(owner): generate the signing key in the mobile repo, set both settings on the server and the
four GitHub secrets in the mobile repo.

**Push notifications for the mobile app (13 Dec 2026, branch `feat/push-notifications`):**
`PUT /api/v1/me/push-devices` registers a phone's Expo token for the signed-in person and the
sign-in (session family) that made the call; `DELETE /me/push-devices/{id}` removes it. Every
`notify()` is recorded by the communication repository and the unit of work publishes one
`communication.notified` event per school at commit (ids only, never the wording); the handler
reads the notices, skips read ones and ones over a day old, applies the lock-screen rules
(`app/domain/communication/push.py`) and sends with the unread count as badge. The worker claims
live announcements every minute (`pushed_at`, `FOR UPDATE SKIP LOCKED`, more than a day late
ones are marked without sending) and publishes `communication.announcement_live`. Receipts every
15 minutes drop phones Expo reports gone; phones unseen for 120 days are purged. Provider:
`MASMS_PUSH_PROVIDER=expo` (default `none`), optional `MASMS_EXPO_ACCESS_TOKEN`; guide in
`docs/external-services/expo-push.md`. Next: set up the EAS project and APNs/FCM credentials
(owner), then turn it on in production.

**Environment settings (10 Dec 2026):** every `Settings` field (69) is in `.env.example` with a
comment; the top of the file now has the production checklist, and `[prod]` marks every value the
production guard checks. Production refuses to start while `MASMS_PLATFORM_BANK_TRANSFER_DETAILS`
still holds the example placeholder. `tests/unit/infrastructure/test_settings.py` builds settings
with `_env_file=None`, so a developer's own `.env` can't change its result.

**External services guides (10 Dec 2026):** one guide per outside service in
[docs/external-services/](docs/external-services/README.md) (owner's choice: one file per API, not
one combined file): `paystack.md` (each school's account and the platform's), `email-smtp.md`,
`object-storage.md`, `anthropic-ai-tutor.md`, `youtube-video-picks.md` and
`search-verification.md`. Each gives the key, where it goes, how to get it, what to check after
and what to watch. The index has the overview table, the self-generated secrets, hosting and the
launch and review checklist. A new provider gets its own file and a row in the index.

**Pay by transfer (10 Dec 2026, branch `fix/role-testing-bugs`):** `GET /students/{id}/statement`
also returns the school's `bank_accounts`, `payment_instructions` and `payment_proofs` (whether
receipts may be uploaded), so a family sees how to pay by transfer when online payment is off. The
statement was already limited to the child's own family and staff with `invoices:read`, and these
are the details the school publishes for parents. Covered in
`tests/integration/test_online_payments.py::test_online_payments_must_be_switched_on`.

**Deploys are off (owner, 1 Dec 2026).** The old "Build and deploy production" workflow (old
services to the Contabo VPS) was first disabled, then deleted with the old services; it is on the
`legacy-final` branch. There is no deploy workflow now. Add one for platform-api only when the
owner picks hosting. CI (`.github/workflows/ci.yml`) runs only the platform-api job. Removing the
code does not stop anything still running on the VPS.

**Role testing (10 Dec 2026, branch `fix/role-testing-bugs`):** every school role was signed in and
probed. The backend kept data in scope everywhere, with two gaps now fixed: name search for pickers
(`GET /users/lookup`, before this only `users:read` could search, so guards, nurses, drivers,
teachers and the bursar couldn't pick a student) and safeguarding cases, counts and case pages now
limited to a section lead's sections. (The `clinic:manage` question is decided below.)
Second round, same branch: parents may look up active staff as message contacts (`kind=contact`,
staff roles only); `GET /students/{id}/statement` returns `online_payments` (on and a gateway
connected) so the app hides "Pay online" otherwise; `GET /invoices?status=owing` lists issued and
part-paid invoices together; staff check-in history and day registers start from the day a person
joined; a new term that covers today becomes current when there is none; the fee statement PDF's
reference is the day it was printed.
Third round, same branch (every one of the 16 roles signed in on a private seeded copy and did its
everyday tasks): a second clinic visit for a student with one open answers 409 `already_in_clinic`
with the open visit's id; `administrative_staff` no longer holds `cbt:manage` and `cbt:read`
(the office has no part in tests and the grants did nothing); a person who joins after the day's
check-in window closed starts on the next day (`AttendanceSettings.first_day`), so they aren't
marked absent for it. Owner decisions (10 Dec 2026): `clinic:manage` (clinic records and the
nurse's private notes) is for the nurse and the director only, so `school_admin` and
`administrative_staff` keep `clinic:read` (medical alert) and a school grants `clinic:manage` to a
named person as a custom capability; `assistant_head_teacher` gets announcements (read, create,
`school_wide`, which reaches only their own sections), `notifications:view`,
`correspondence:manage`, and read-only `lesson_notes:read`, `timetable:read`,
`student_attendance:read` and `student_attendance:view_all` (section-limited).

**Findings re-check (10 Dec 2026, `fix/role-testing-bugs`):** `POST /api/v1/schools/{slug}/invites/preview`
(public, token in the body, rate-limited 60 per 10 minutes per IP) returns the school's name, the
invitee's name and roles and a `state` of `pending`, `used` or `expired`, so the invitation page
can greet the person (`PreviewInvite`, `Invitation.state`). Everyone expected to check in can:
`it_admin`, `administrative_staff`, `driver`, `guard` and `nurse` hold `staff_attendance:create`
and `staff_attendance:read`. Every role an announcement can reach can read it: `it_admin` gets
`announcements:read` and `notifications:view`, `bursar` `announcements:read`, and
`administrative_staff` `notifications:view` (test: `test_everyone_an_announcement_can_reach_can_read_it`).
Students and parents no longer hold `assignments:read` (no page used it). A parent can read their
own children's attendance summary (`GET /attendance/students/{id}/summary`), and no other child's.

In progress: finishing the backend (owner, 28 Nov 2026: "Do not stop until when you're done
100% on the back end"). Order of work:

1. **Phase 3 is done:** account security, school MFA, the home dashboards, PDF documents,
   computer-based tests, timetables, the school calendar, lesson notes, end-of-session promotion,
   the library and consent slips.
2. **Hardening pass is done:** console tables in their own schema and database role.
3. **Phase 4** (growth). AI tutor requirements from the owner (27 Nov 2026), see section 8.
   - 4a **done**: the AI tutor (sessions, practice and mastery, video picks, allowances).
   - 4b **done**: teachers as tutors, bookings, and recommending teachers to a learner.
   - 4c **done**: school intelligence (report card comment drafts for teacher review, students at risk
     from attendance and results).
4. **Phase 5**: data migration from the old per-school databases, cutover, hosting decision.
   - 5a **done**: people records, students without email, old-system passwords.
   - 5b **done**: `legacy-import` reads one old school database (dry run first), keeps an
     old-to-new id map so it can be re-run, and reports counts and rejects.
   - 5c **done**: old report cards, fee balances brought forward, and the cutover runbook
     (`docs/cutover-runbook.md`). Hosting stays the owner's decision.
5. **Final pass (owner's ask):** walk every flow end to end and make each one smooth.
   - Backend pass **done** (30 Nov 2026): migrations up, down to base and up again on an empty
     database with no model drift (`alembic check`); API and outbox worker boot healthy; against
     the running server, a new school signs up, verifies by emailed code and sets up two-step
     sign-in, then every school GET route (103, filled with a real term, class, subject and
     student) answers without a server error (403s only for plan features that are off by
     default and student-only screens; 422s only where a query parameter is required); the real
     `legacy-import` command, dry run then commit, brings a Phase 1 old database over and an
     imported student signs in with their old password. Fixed: screens that need the current
     term now all answer 422 `no_current_term` (budgets said 404, insights and tutor 409), with a
     test; the CLI help now lists report cards and fee balances.
   - Repeat the pass per screen once each frontend is wired to `/api/v1`.
6. **Domain redesign (owner, 30 Nov 2026):** drop everything that copied the old system's layout
   and design on merit, for Nigerian schools at a top software-quality bar ("US standard" means
   quality, not a US school model). Audit, target model and order of work:
   `docs/domain-redesign.md`.
   - R1 **done**: levels and terms as data, sections over levels, promotion by level.
   - R2 **done**: electives, subject combinations and choices; elective timetable blocks;
     meeting links on periods.
   - R3 **done**: results settings, conduct and skills ratings, academic record with
     historical results.
   - R4 **done**: morning and afternoon registers, absence alerts, low-attendance threshold.
   - R5 **done**: instalment plans, family and staff-child discounts, balance brought forward,
     and late fees (owner chose: configurable per school, off by default).
   - R6 **done**: admission-number pattern, guardian consent for the AI tutor (NDPA), retention.
   - R7 **done**: external examinations; insights on the school's thresholds and live marks.
   - R8 **done**: importer maps only into the new model; end-to-end smoke pass against a running
     server (no 5xx across every operation).
7. Frontends: owner console, then school app.

Follow-ups noted:

- Sections: the owner console and school app must use `whole_school`, `my_section_ids` and
  each section's `features` from the bootstrap.
- Profile images on the same `ObjectStore` port.
- Tenant data-purge job (finance records block casual deletes by design).
- Malware scanning of uploaded files.
- Online payments: optional "pass the Paystack fee to the parent" setting; email receipts on
  `finance.online_payment_received`; a staff screen to resolve `needs_review` checkouts.
- Safeguarding: body maps and file attachments (photos of injuries) on the encrypted store;
  retention review (records kept until the child is 25 by default); handover of a child's file
  when they change school.
- Clinic: immunisation history, consent forms for medicine, a daily clinic log export, stock of
  clinic medicines linked to inventory.
- Gate: photo of each authorised adult, a one-time pickup code sent to the guardian, QR visitor
  badges.
- Transport: live bus location from the driver's phone, transport fees billed per term from
  the assignment, an attendant role on the bus, SMS to parents for "not at the stop".
- Boarding: a worker alert to the warden and guardians when a boarder becomes overdue, nightly
  roll-call records, matching hostel type to the student's sex once the profile holds it,
  boarding fees billed from the allocation.
- Results: affective and psychomotor ratings (punctuality, neatness, sports) on the card;
  end-of-session promotion from the third term's results; a check that report card emails aren't sent twice if a send
  fails part way.
- CBT: copy a test's scores into a gradebook component (for example a CA test); images and
  formulas in questions (on the `ObjectStore`); bulk import of questions from a spreadsheet;
  recording when a student leaves the exam page; question pools (draw N at random per student).
- Communication: web push and SMS for urgent alerts (email only today); attachments on
  messages; read receipts per person for urgent alerts in the console.
- Payroll: remitting PAYE and pension to the authorities (payable accounts are ready; a
  "remit" step would move them to the bank), PDF payslips, arrears and one-off bonuses in a run,
  pension fund administrator per staff member.
- AI tutor: stream replies (server-sent events) so long answers appear as they're written;
  flag messages that suggest a child is at risk to the safeguarding lead; images and formulas in
  questions; a weekly progress note to parents; independent learners through a platform-owned
  tenant for the standalone app.
- Insights: a weekly note to class teachers when a student newly needs attention; add CBT and
  AI tutor signals (weak topics) once schools use them.
- Teacher tutoring: take the fee through the payment provider and pay the teacher out (today the
  fee is recorded and settled with the school); a tutor's weekly availability slots; video links
  for online sessions.
- Platform billing: VAT on invoices and a PDF invoice; prorating a mid-period plan change
  (today the new price applies from the next invoice; void and re-issue to change an open one);
  a school-facing page at `<school app>/billing/pay` that calls the pay-link endpoints.

The full plan is the Claude Doc "MA-SMS Rebuild Plan"
(https://claude.ai/artifact/TDUPMqWLN8wLAyphiSmjno). Keep its progress log in step with this file.

## 6. Decisions and why

| Decision | Why |
| --- | --- |
| Spreadsheet import is stateless: read, then preview, then save, with the rows sent each time | Nothing half-imported is stored on the server, edits in the browser are re-checked by the same code that saves, and the save checks everything again inside its transaction, so a row that changed in between can't slip through |
| Only missing names, missing staff or parent emails and real clashes stop an import | Every school's sheet has different columns and gaps. Blocking on optional details would make most real lists unusable, so anything we can't read is left blank with a warning that says so |
| An import is saved once per `import_id` (409 `import_already_saved` on a repeat) | A double click or a retry after a timeout would otherwise create every student and invitation twice |
| Students from an import get a one-time password shown once; parents and staff get the usual email invitation | Most students have no email. Showing the passwords once, for printing slips, means they are never stored readable |
| Mobile app updates are served by this API (Expo Updates protocol), signed in the mobile repo's CI; the server only checks signatures | No EAS Update cost or account limits. The private key never reaches the server, so a leaked publish token or a broken-into server can't make phones run code; the server serves the manifest byte for byte as signed and, holding no key, answers "nothing new" with 204 instead of a signed directive |
| Push goes through Expo's push service, and a phone's registration is tied to the sign-in that made it | The API holds no Apple or Google keys (they stay in the EAS project). Tying it to the session family means signing out, a password change or a school signing someone out stops pushes at once, even if the app never unregistered |
| Push events carry notice ids, not text; health, safeguarding, message and payslip content never reaches a lock screen | The outbox never stores personal wording, and a phone left on a desk doesn't disclose a child's clinic visit or a private message |
| Report cards are frozen JSON snapshots taken at release, versioned, never deleted | What a family was shown stays exactly as shown, even if scales, names or marks change later. A correction is a withdrawal with a reason and a new version, so the history is auditable |
| One FastAPI codebase, one image, several process roles | One deploy and one codebase, while each role still scales on its own |
| Four clean-architecture layers in `app/` (not `src/<pkg>`) | Owner's chosen layout. Business rules stay testable without a database or framework |
| One shared Postgres with `tenant_id` first in every school table's key and RLS (`tenant_isolation`, `masms_current_tenant()`) | Same isolation as a database per school at much lower cost. Ready to shard by tenant later. Tests prove one school can't read another's rows |
| App connects as non-superuser `masms_app`; migrations run as the owner role | Superusers bypass RLS |
| Tenant set per transaction with `set_config(..., true)` | Safe behind PgBouncer in transaction mode |
| Money as integer minor units with an ISO currency | No rounding errors |
| Double-entry ledger, append-only (UPDATE/DELETE revoked), balance checked by a deferred DB trigger | Money can't be edited or lost, and every entry balances |
| Idempotency keys on payments; per-student advisory lock when settling | No double charges, even under concurrent requests |
| Refunds need two people (domain rule + DB CHECK) | Fraud control |
| **Online payment is optional per school, off by default** | Many existing schools collect fees by bank transfer or cash and don't want the payment platform |
| **Proof of payment**: parent uploads a receipt, a different staff member approves or rejects it; approval records the payment | Brings outside payments into the ledger with review and an audit trail |
| Uploads checked by magic bytes (PDF, PNG, JPEG, WebP), 5 MB max, duplicates refused, served as attachments with `CSP: sandbox` | Upload safety |
| **Neon Object Storage** for receipts, profile images and other files; standard `AWS_*` env names; production requires the `s3` store | Owner's choice. Neon storage regions: us-east-1, us-east-2, eu-central-1, ap-southeast-1 (eu-central-1 is closest to Lagos) |
| Custom SigV4 signer instead of boto3 | Small, async-friendly, tested against AWS's published vectors |
| Parents see and pay only for children linked to them (max 6 guardians per child) | Privacy and correct billing |
| TOTP MFA mandatory for every owner-console account; passkeys next | A stolen password must not be enough to suspend schools |
| Students sign in with school + admission number + password | Young pupils often have no email |
| Staff check-in: device passkey inside a geofence, fallback rotating hashed single-use code | Replaces a shared manual code that was easy to abuse |
| Dev keys derived from the pepper; production refuses to start without real keys or with MFA off | Tokens work across workers in dev; production can't run insecurely by accident |
| Postgres trigram indexes for name search | Good enough at scale without a separate search engine, unless load tests say otherwise |
| **Audit trail written in the same transaction as each change**; append-only for every role (grants + triggers), RLS per school, 7-year retention floor | Owner asked for data auditing. Same-transaction writes mean the log is never ahead of or behind the data |
| A test fails if a use case commits without an audit entry or an explicit `# audit: not needed.` note | Keeps the trail complete as features are added |
| Failed sign-ins recorded only for real accounts | Unknown emails would let anyone flood the trail; the rate limiter and access log cover them |
| Opening a payment receipt and downloading the log are recorded | Both expose personal or financial data |
| **Paystack first; payment providers behind one gateway port** | Owner's choice, and they may switch providers later |
| **Each school connects its own Paystack account** (school is the merchant) | Fees settle to the school's bank; the platform never holds school money, which avoids acting as a payment intermediary |
| Online payment credited only after the provider's verify API confirms it; webhooks only say what to check | A webhook body can't be trusted for amounts; confirmation is repeatable and idempotent |
| Paying online is for parents (`payments:process`), up to the amount owed | Students are usually minors; caps stop accidental overpayment |
| Production refuses `sk_test_` keys and a non-https public API URL | Test keys can't take real money; webhooks must use TLS |
| Expenses need a second person to approve, and over-budget approval needs a written reason | Same fraud control as refunds; overspending stays a recorded decision |
| New permission `expenses:approve` for director, school admin, principal, head teacher | Bursars and admin staff record; leaders approve |
| **Platform billing per term by default** (interval 1, 3, 4, 6 or 12 months), price = base + per active student | Matches how schools budget; per-student pricing scales with school size |
| Invoice a week ahead, due when the period starts, 14-day grace, then suspend; reminders every 3 days for 30 days | Gives schools time to pay without the platform carrying unpaid use indefinitely |
| A payment lifts only suspensions whose reason starts `Unpaid platform invoice` | A school suspended for abuse or a dispute must not come back by paying |
| Emailed pay link with an HMAC token of the invoice id (no stored secret, no sign-in) | A suspended school can't sign in but must be able to pay |
| Platform payments use the platform's own Paystack account, set by env; production needs keys or bank transfer details | Separate from school fees, where each school is the merchant |
| Every checkout reference kept (`platform_invoice_checkouts`) | A payment finished on an older payment page still finds its invoice |
| Invoice numbers from a Postgres sequence (gaps possible on rollback) | Low volume, no contention; numbers stay unique and ordered |
| Payroll statutory rules are school settings with country defaults, not code | Tax law changes (Nigeria changed it for 2026) and differs by country |
| Pay run approval is its own permission `pay_runs:approve` (director, principal, head teacher) | `payroll:manage` would otherwise imply `payroll:approve`, letting the bursar approve their own work |
| Payslips frozen by a DB trigger once a run leaves draft; mistakes fixed in the next run | Pay records must not change after approval, whoever is connected |
| Payslip emails carry no amounts | Pay is private and email is not |
| Announcement audiences resolved when the feed is read, not copied per person | No fan-out of rows per announcement; people who join a class later see what is current |
| Messages never edited or deleted; no staff-to-student private conversations; leader reviews logged | Safeguarding: a full, honest record and no hidden one-to-one contact with children |
| New permissions on their own resources (`announcements:school_wide`, `conversations:oversee`) | `<resource>:manage` grants every action on that resource, so a new power gets its own resource |
| Safeguarding text encrypted in the app, not only at the disk | A database dump or a support query must never expose a child's disclosure |
| `safeguarding:manage` is grantable, not role-only | Each school names its own designated safeguarding lead, who may hold any role |
| Hosting left open until Phase 5 | Owner's call. One VPS can't carry the target load, so it needs a real sizing exercise |
| One-day collectors and append-only gate releases | A school must be able to show who took a child home and on whose authority; one-off entries cover the common "my driver collects today" case without leaving a standing permission behind |
| Score sheets need a second person to approve | Results decide promotions and admissions; the teacher who enters marks never signs them off, and the database refuses it too |
| The scheme is fixed once a term has marks | Every mark in a term is out of the same parts, so totals and positions compare like with like |
| Drivers see only the routes they drive | A manifest holds children's names and where they wait for the bus; a driver needs their own run and nothing else |
| School MFA required for director, school admin, bursar and IT admin, optional for others | Those roles hold money, everyone's records or the settings; forcing it on teachers and parents would add friction without matching risk |
| Revoked sessions go on a Redis deny list checked on every request | Access tokens are verified without a database read for speed; the deny list makes sign-out, resets and role changes take effect at once for one cache read |
| Reset links live in Redis, keyed by HMAC, tied to a fingerprint of the password hash | Single use and short-lived; any password change kills older links without a table to clean up |
| Role and access changes sign the person out | Tokens carry roles; signing out makes the new rights apply now and forces MFA set-up when the new role needs it |
| Sections follow levels; classes, subjects and students carry only their level | Re-arranging sections never moves data, and a level can never sit in two sections (primary key on tenant and level) |
| Whole-school roles are the director, school admin and IT admin; an unassigned head or teacher sees nothing | Fail closed: a missing assignment must never show another section's children |
| The owner picks per role whether service staff work per section | Small schools share one bursar or nurse; large ones run each section apart. Both are normal in Nigeria |
| Features switched per section, checked in the use case | Nursery, primary and secondary run different activities; the server refuses a switched-off feature, not only the app |
| Teachers see only the clinic alert, not the record | Least privilege for health data: a teacher needs to know about the peanut allergy, not the diagnosis history |
| PDFs are made by the worker from a snapshot taken at request time | The request runs the screen's own visibility checks, so a PDF can never show more than the screen; rendering is CPU work that must not slow the API |
| Only the person who asked can open a PDF, and copies expire after a week | A PDF holds grades or money; short-lived per-person copies limit what leaks if a link or id is shared |
| CBT papers are frozen copies of bank questions | Teachers keep improving the bank; a paper students have sat must never change underneath their marks |
| `cbt:publish` is checked as granted, not implied by `cbt:manage` | Teachers hold `cbt:manage` for their own questions and drafts; only leaders open tests and exams, so the usual "manage implies everything" rule can't apply here |
| Timetable clashes are refused twice: in the use case and by exclusion constraints | The use case gives a clear message naming the other class; the constraint holds when two leaders save at the same moment |
| Lesson-note drafts are private to their author; families never see review comments | A draft is work in progress; the review is a staff-room conversation |
| Promotion suggests, a leader decides | The session average (mean of released term averages) against the school's pass mark is a hint; schools weigh conduct, attendance and resits too |
| Library work goes by the copy's accession code, not the book | Librarians scan the copy in hand; one book has many copies, and the loan, the loss or the withdrawal belongs to that copy |
| Library permissions are their own (`library:manage`), held by the school admin and admin staff | Many schools give the library to a teacher: grant that person `library:manage` as a custom capability, with no new role |
| A consent slip's students are fixed when it is sent | The trip list must not change under the school's feet when a student joins or leaves the class; a new student gets a new slip |
| Only `masms_console` can lift school isolation; console tables live in schema `console` | A bug or injection in the school API (role `masms_app`) can't read across schools or touch owner-console accounts, even if it sets the bypass setting; owner-console requests and the outbox use the console role |
| The tutor model is a port; Claude is the adapter | The owner wants a switchable provider for everything external; tests use a scripted model, and a deployment with no key still runs |
| Model calls happen outside database transactions, with a claim on the session | A reply can take many seconds; holding a pooled connection that long would starve the API at scale, and the claim stops double taps from spending twice |
| Video guides are shared across schools, keyed by grade, subject and topic | One search and one model call a month per topic instead of per learner; guides hold only public videos, so sharing leaks nothing |
| The model picks videos only from real search results (an enum in the output schema, checked again in code) | A model can invent plausible video ids; this makes every recommendation a real, safe-searched, embeddable video |
| Practice answers are marked by the server | The right answer is stored when the question is written; a learner can't argue the model into marking them right, and mastery stays trustworthy |
| Tutoring code never reads school tables directly from the domain; learners are ids | The future standalone tutoring app can supply learners from a platform-owned tenant without changing the tutor |
| Teacher effectiveness is the gap between a teacher's classes and other classes of the same subject in the same term, from approved score sheets only | Raw averages reward teachers of strong classes; comparing within a term and subject is fairer, and only approved marks count |
| A tutor profile needs a leader's approval before families see it, and goes back to review when changed after a takedown | The school stays answerable for who tutors its students and what they charge |
| Accepted tutoring sessions can't overlap, enforced by a GiST exclusion constraint as well as the app | Two accepts at the same instant can't both pass an app-only check |
| Students who need attention are flagged by rules a teacher can check, not by a predictive model | Every flag comes with its reason and the figures behind it, so a teacher can trust it, explain it to a parent and act; no student is labelled by an opaque score |
| AI comment drafts are never saved; the teacher saves the comment | Every word a family reads was chosen by a person at the school; the model sees first names and figures only |
| Students may have no email; they sign in with their admission number | Many Nigerian pupils have no email address. Everyone else still needs one (database check), because invitations, resets and alerts go by email |
| One-time passwords for students are shown once and never stored in clear | The school prints or reads them to the student; a lost one is reset, not recovered |
| Old-system password hashes are kept and upgraded at sign-in | Nobody has to reset their password at cutover; each hash becomes Argon2id the first time it's used |
| The server keeps the exam clock | A student's device clock can't be trusted; deadlines, the grace period and auto-submission are all decided on the server |
| Levels are each school's own ordered list, with an ISCED stage, from a preset (Nigerian by default) | The old three bands had no class levels, so promotion, fees and exam entries couldn't be per level; stages let features reason about age bands without hard-coding any country's names |
| Level codes never change; levels are retired, not deleted | Classes, subjects, fees, schemes and history refer to them by code |
| Terms are numbered by date, not named by an enum | Three terms stay the Nigerian default, but a school with another calendar works without code changes |
| Combinations name elective subject codes, not subject ids | Each level has its own subjects, so one "Science" combination serves SS 1 to SS 3 and follows a student through promotion |
| Elective choices are per student per session, not per enrolment | A student who changes arm mid-session keeps their electives; a new session starts from the carried combination |
| Elective periods may run in parallel in one class; the database exclusion covers only core periods | Nigerian SS classes split into electives at the same time; the app refuses a core period overlapping an elective, and teacher double-booking stays excluded in the database for every period |
| Meeting links only to known services (Zoom, Meet, Teams, Jitsi, Whereby), https, no credentials or odd ports | A timetable reaches every student, so it must not become a way to send arbitrary links |
| Historical results sit beside released report cards, never inside them | A released card is this school's own computed result; a copy of another school's document has different columns and no marks behind it, so mixing them would put holes in the live card |
| Ratings and positions follow the school's settings at release time and then freeze | What a family saw stays as shown even if the settings change later |
| Attendance totals count register sessions, not days | Nigerian report cards state "times present" out of "times school opened", and a school with two registers a day counts both |
| Absence alerts go to guardians at once; the class teacher hears once per run of absences | Parents can act the same day; teachers aren't flooded, and an excused absence (the school already knows why) breaks the run |
| The legacy importer only maps old data into this model | The owner's rule: the new design is chosen on merit and the old system never shapes it |
| School app SEO lives in platform-api, the pages render it | The owner edits titles, descriptions, social cards and indexing in the console without a deploy; the pages keep their built-in defaults, so they still render correctly while the API is down or not hosted |
| Each public page's endpoint returns `{ data, seo }` with the SEO resolved on the server | Sylvester chose the embedded-SEO shape (camelCase, as in his sample): the page gets its content and its metadata in one call, and resolving fallbacks, absolute addresses and JSON-LD on the server keeps every client consistent. All answers are built and cached together, so one save refreshes every page |
| SEO saves carry the version they were loaded at | Two people editing the same page would otherwise overwrite each other without knowing |
| SEO image and canonical addresses are https or a path on the site | They are printed into every public page; refusing other schemes, credentials and odd ports stops them being used to point visitors or crawlers somewhere unsafe |
| The API checks it isn't running against an older schema | An unapplied migration showed up as a generic 500 on whichever page first touched it (the console's SEO page on a database at `0043`). The runtime roles still can't read `alembic_version`; `schema_revision()` exposes only the revision. A database *ahead* of the code is fine, so a release can migrate before the old code is replaced |
| SEO covers only the school app's signed-out pages | Sylvester asked for SEO focused only on the school app, so the website's SEO, robots rules and FAQ were removed (migration 0044). Only `/register` and `/sign-in` are public; everything behind sign-in must never be indexed, so the API refuses other school app paths rather than trusting the console |
| `seo:write` is held by the owner role only | Search settings change how the company appears on Google; other console roles get read access through their read-only set |
| Pickers search through `GET /users/lookup`, not the directory | The directory returns emails and phone numbers and needs `users:read`. A picker needs only a name, so each role may search the kinds of people its own work involves (a guard finds students, a teacher finds parents to write to), within its sections, 20 at most, with a search term of 2 or more characters |
| Safeguarding cases follow section limits | A section lead must only see concerns about students in their sections; whole-school roles still see every case |
| Parents look up staff only, active only | A parent needs to write to the school, not search other families or students; invited staff who never joined can't read a message |
| `status=owing` is a list filter, not an invoice status | The bursar's daily question is "who still owes", which spans issued and part-paid; a stored status would duplicate what the amounts already say |
| Check-in history starts on the day a person joined | Otherwise a new teacher shows as absent for every day before they had an account |
| A reorder level of 0 means "don't watch this item" | Otherwise every new item with no level set showed as running low once it ran out |
| DejaVu Sans embedded in the image | The standard PDF fonts can't print Ọ, Ṣ, Ẹ or ₦, which appear in most Nigerian names and every fee document |

## 7. Conventions

**Git and GitHub**

- Commits are authored as **Sylvester Ekweozor `<61919575+5ylvino@users.noreply.github.com>`**:
  `git -c user.name="Sylvester Ekweozor" -c user.email="61919575+5ylvino@users.noreply.github.com" commit ...`
- **Never** add "Generated with Claude Code", a claude.ai session link, a "Co-Authored-By: Claude"
  line, or any similar attribution to commits, PR descriptions or PR comments.
- Conventional commit subjects, scoped: `feat(platform-api): ...`, `refactor(platform-api): ...`.
- Work on `rebuild/platform-api`; push to draft PR #1. Never merge or approve a PR unless the owner
  asks.
- Never commit secrets. `.env` is ignored; update `.env.example` when settings change.

**Code**

- New code goes in the matching feature folder of the right layer. `domain` imports nothing from
  frameworks or other layers; domain features don't import each other.
- Wire adapters only in `app/infrastructure/container.py`.
- Every school-owned table: `tenant_id` first in the primary key, listed in
  `TENANT_SCOPED_TABLES`, RLS policy and grants in its migration.
- Use cases check permissions with `principal.require(...)`. Never trust the client.
- Each feature ships with its migration, unit and integration tests, and README API notes in the
  same commit.
- Before and after every change, from the repository root:
  `uv run ruff format . && uv run ruff check . && uv run mypy && uv run lint-imports && uv run pytest --cov`
- Integration tests need Postgres and Redis; see `README.md` ("Checks") for the
  `TEST_*` variables.

**Working style**

- Approach every task production-ready, with the best approach. In-code decisions are ours to
  make; product and hosting decisions are the owner's.
- After every task: update this file (sections 4, 5 and 6), and the plan doc's progress log.

## 8. Feature requirements captured from the owner

Everything the owner has asked for, in their terms. Keep this list complete: add to it whenever
the owner states a requirement, and mark each item's status.

**Overall direction (standing)**

- One FastAPI clean-architecture backend in `app/`, multi-tenant Postgres with RLS,
  built to a US production standard for 50 million users, with top security and UX. Web only.
- Order: finish the backend 100% first, then the owner console (`managerial-platform/`), then
  the school app (`school/`).
- Every action that changes data is audited (data auditing). Status: done for every feature so
  far; the audit coverage test enforces it.
- Online payments behind a switchable provider; Paystack first. Status: done.
- Files on Neon Object Storage. Status: done (`ObjectStore` port).
- A final pass at the end: walk every flow end to end and make it "extremely perfectly
  seamless with no difficulty". Status: planned (section 5).
- "Continue with your tasks. Do not stop until when you're done 100% on the back end"
  (28 Nov 2026). Status: in progress (section 5 lists the order).
- Keep this file updated after every task. Never merge or approve PR #1 without the owner's
  own ask. Commits authored as the owner, with no Claude attribution anywhere (section 7).

**School sections: nursery, primary and secondary (28 Nov 2026)**

The owner's requirements, as stated:

1. A school may offer any combination of levels: only nursery, only primary, nursery and
   primary, only secondary, or all three. The owner chooses at sign-up.
2. Each part of the school is led by its own academic head(s): secondary by the principal and
   vice principal; primary by the head teacher (headmaster), who in most schools also leads
   nursery.
3. Nursery can either be merged with primary under the headmaster, or stand on its own with its
   own head and academic management. The owner chooses at sign-up and can change it later.
4. The parts of one school must stay separate: students, classes, teachers, subjects,
   attendance, marks, results and everything else belong to their section. Nothing is mixed,
   even though they share one school name.
5. A head or staff member added to a section sees and handles only that section. A headmaster
   sees nursery and primary only, never secondary; the same applies down to every other staff
   member in a section.
6. Service staff (bursar, nurse, gate, transport and other staff): the **owner decides during
   onboarding** whether each of these works for the whole school or per section.
7. **Features are segregated per level as well as data**: nursery, primary and secondary run
   different activities, so each section has its own set of features switched on or off.
8. Restructure anything needed to capture this properly, using the best approach.

How the backend captures it (done, see the sections commit in section 4):

- **Sections**: each offered level belongs to exactly one section (the database key enforces
  it). The default puts nursery with primary and secondary alone; sign-up can choose nursery on
  its own, or any explicit arrangement. Sections can be split, merged and renamed later; classes,
  subjects and students follow their level, and staff of a removed section move to the
  sections that take over its levels. Existing schools were given sections by migration `0020`.
- **Staff in sections**: heads and teachers must be assigned to a section (a school with one
  section assigns them itself). Principal and vice principal only in a section with secondary;
  head teacher and assistant head teacher only in one with nursery or primary.
- **Scope**: the director, school admin and IT admin see the whole school. Section staff see
  only their sections' levels in classes, subjects, enrolment, attendance, the gradebook,
  results and staff lists. A teacher always reaches the classes they teach.
- **Service staff (item 6)**: at sign-up (`per_section_roles`) or later
  (`/academics/sections/staff-coverage`) the owner names which of bursar, nurse, guard, driver
  and administrative staff work per section. Those staff are then assigned to sections and see
  only their sections' students in fees, clinic, gate, transport and boarding; the rest serve
  the whole school.
- **Features (item 7)**: each section switches attendance, gradebook, report cards, clinic,
  gate, transport and boarding on or off. Boarding starts on only in sections with secondary.
  The bootstrap returns each section's features so the app shows only what a section uses.
- Announcements from a head reach only their own section's classes, and the list of sent
  announcements and the staff check-in register show a head only their own section.
- Heads can now read their section's students and people list (`students:read`, `users:read`),
  and the assistant head teacher can approve results so a primary section can run two-person
  approval without the principal.

**AI tutor (Phase 4)**

- Tutors a student the way a good human tutor would: explains topics, checks understanding,
  practises questions, tracks weak areas and prepares the student to pass exams.
- **Always recommends videos** (mostly YouTube) for each class, subject and topic, with several
  options to choose from, and says how to use them (what to watch first, what to focus on).
  The AI finds the videos on the internet itself.
- **Recommends teachers** to a student, based on what we know about each teacher: subjects they
  handle, area of specialisation, and how effective they are.
- Design it to serve a **future standalone tutoring app** for parents and students who don't
  belong to any school. Not built now, but the tutoring backend must not assume a school: keep
  tutoring accounts, sessions and content independent of `tenant_id` where it matters.
- Quality bar: "perfection" in recommendations; they must be relevant to the student's class,
  subject and topic.
- Status: tutoring, practice, weak-area tracking and video recommendations **done** (Phase 4a).
  Teacher tutoring, bookings and teacher recommendations **done** (Phase 4b).

