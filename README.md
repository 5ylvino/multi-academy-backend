# Multi-Academy backend (MA-SMS Platform API)

One FastAPI server for the Multi-Academy School Management System, and the only code in this
repository. It replaced the NestJS `web-server` and six Python services, whose last version is on
the `legacy-final` branch. Project state, decisions and next steps: [PROGRESS.md](./PROGRESS.md).

## Architecture

Clean architecture in four layers. Dependencies point inward only, and CI enforces it
(`uv run lint-imports`).

```text
.
  app/
    domain/          business rules: entities, value objects, events, repository ports
    use_cases/       one class per action; ports for hashing, tokens, cache, email, unit of work
    infrastructure/  adapters: PostgreSQL (SQLAlchemy), Redis, JWT, Argon2, SMTP, outbox, container
    presentation/    HTTP API (FastAPI), background workers, admin CLI
  tests/             unit (no I/O) and integration (real PostgreSQL and Redis)
```

Inside each layer there is one folder per feature (`identity`, `tenancy`, `platform`, ...).
To work on a feature, open the same name in each layer.

| Rule | Checked by |
| --- | --- |
| `domain` imports no framework and no other layer | import-linter |
| `use_cases` imports only `domain` | import-linter |
| `presentation` reaches adapters only through `infrastructure.container` | import-linter |
| Domain features don't import each other | import-linter |

## Multi-tenancy

One PostgreSQL database. Every school-owned table has `tenant_id` in its primary key and is
protected by row-level security (`tenant_isolation` policy). The unit of work sets
`app.tenant_id` with `set_config(..., true)` at the start of each transaction, which is safe
behind PgBouncer in transaction mode. The app must connect as a **non-superuser** role
(`masms_app`), because superusers bypass RLS. Migrations run as the owner role.

Database roles (created by `deploy/postgres/init.sql`; set the same up on any host):

| Role | Used by | Can |
| --- | --- | --- |
| `masms_owner` | migrations | owns every table |
| `masms_app` | school API (`MASMS_DATABASE_URL`) | one school's rows per transaction; no access to schema `console`; reads owner-staff names only through the `platform_staff_names` view |
| `masms_console` | owner-console requests and the outbox relay (`MASMS_CONSOLE_DATABASE_URL`) | member of `masms_app`, plus the `console` schema; the only role whose `app.rls_bypass` setting is honoured |

Both app roles are `NOSUPERUSER NOBYPASSRLS`. Production refuses to start unless
`MASMS_CONSOLE_DATABASE_URL` is set and differs from `MASMS_DATABASE_URL`. After creating the
roles, run `GRANT masms_app TO masms_console` once as a superuser (migrations can't grant role
membership).

## Run locally

Run every command from the repository root. You need Docker, [uv](https://docs.astral.sh/uv/)
and Python 3.12 or 3.13 (uv installs it if missing).

```bash
uv sync
cp .env.example .env                               # works as is for local runs
docker compose up -d postgres redis
uv run alembic upgrade head                        # uses MASMS_MIGRATION_DATABASE_URL
uv run python -m app.presentation.http             # API on :8000, docs at /docs
uv run python -m app.presentation.workers.outbox   # second terminal: prints emails locally
uv run python -m app.presentation.cli create-platform-user --email you@mas.ng --name "You" --role owner
```

Every setting is listed with a comment in [.env.example](./.env.example). Values marked
`[prod]` are required in production, and the checklist at the top of that file lists them.
Production and staging refuse to start while any of them is unsafe, including the example
placeholder in `MASMS_PLATFORM_BANK_TRANSFER_DETAILS`.
Outside services (Paystack, email, storage, Claude for the AI tutor, YouTube) and how to get
each key have one guide per service in [docs/external-services/](docs/external-services/README.md).

Or everything in containers: `docker compose up --build`.

## Process roles (same image)

| Role | Command | Scale on |
| --- | --- | --- |
| api | default `CMD` (uvicorn) | CPU and p95 latency |
| worker | `python -m app.presentation.workers.outbox` | outbox backlog |
| migrate | `alembic upgrade head` | runs once per release |

## Checks

```bash
uv run ruff format --check app tests && uv run ruff check app tests
uv run mypy
uv run lint-imports
# Integration tests need Postgres + Redis:
TEST_DATABASE_URL=postgresql+asyncpg://masms_app:app@localhost:5432/masms_test \
TEST_MIGRATION_DATABASE_URL=postgresql+asyncpg://masms_owner:owner@localhost:5432/masms_test \
TEST_CONSOLE_DATABASE_URL=postgresql+asyncpg://masms_console:console@localhost:5432/masms_test \
TEST_REDIS_URL=redis://localhost:6379/15 uv run pytest --cov
```

End-to-end smoke pass against a running server (use a throwaway database; run the worker with
`MASMS_LOG_JSON=true MASMS_EMAIL_PROVIDER=log` and its output in a file):

```bash
uv run python -m tests.e2e.smoke --base-url http://localhost:8000 --mail-log worker.log
```

It registers a school as a person would (verification email from the worker log, authenticator
enrolment), runs a short path through the redesigned settings, then calls every operation in the
OpenAPI document as the director with parameters filled from their schemas. It fails on any 5xx,
on an error without a `code`, or if the director's session stops working.

## API v1 (so far)

| Method | Path | Who |
| --- | --- | --- |
| POST | `/api/v1/schools` | public: register a school |
| POST | `/api/v1/schools/{slug}/verify` | public: verify email, start trial, sign in |
| POST | `/api/v1/schools/{slug}/verification/resend` | public |
| POST | `/api/v1/auth/sign-in`, `/refresh`, `/sign-out` | school users: `email` or, for students, `admission_no` (one of the two), with `password` and `school` |
| GET | `/api/v1/auth/me`, `/api/v1/bootstrap` | school users |
| POST | `/api/v1/platform/auth/sign-in` | platform staff: password step, returns an MFA challenge |
| POST | `/api/v1/platform/auth/mfa/enrolment`, `/mfa/enrolment/confirm` | first sign-in: set up the authenticator app |
| POST | `/api/v1/platform/auth/mfa/verify` | finish sign-in with an app or recovery code |
| POST | `/api/v1/platform/auth/refresh`, `/sign-out` | platform staff |
| GET | `/api/v1/platform/auth/me` | platform staff |
| POST | `/api/v1/platform/auth/mfa/recovery-codes` | platform staff, with a live app code |
| POST | `/api/v1/platform/users/{id}/mfa/reset` | `platform_users:write` (not for yourself) |
| GET | `/api/v1/platform/tenants`, `/{id}` | `tenants:read` |
| POST | `/api/v1/platform/tenants/{id}/status` | `tenants:write` |
| GET/PUT | `/api/v1/platform/flags`, `/flags/{key}` | `flags:read` / `flags:write` |
| PUT | `/api/v1/platform/tenants/{id}/flags/{key}` | `flags:write` |
| GET/PUT | `/api/v1/platform/plans`, `/plans/{code}` | `plans:read` / `plans:write` |
| POST | `/api/v1/users` | `users:create` (+ `roles:assign` for leadership roles) |
| GET | `/api/v1/users?role=&q=&cursor=&limit=` | `users:read` |
| GET | `/api/v1/users/lookup?kind=&q=&role=&active=&limit=` | name search for pickers: `student` needs `students:read`; `parent` needs `correspondence:manage` or `students:update`; `staff` needs a staff role; `contact` (staff and parents) needs a staff role and `correspondence:manage`, and a parent with `correspondence:manage` may look up active staff only; `users:read` allows every kind. No contact details, at most 20, limited to the caller's sections |
| POST | `/api/v1/schools/{slug}/invites/preview` | public: invite token → school name, invitee's name and roles, `state` (`pending`, `used`, `expired`) |
| POST | `/api/v1/schools/{slug}/invites/accept` | public: invite token + new password |
| GET | `/api/v1/academics/sections`, `/sections/mine` | school users: the sections you can see, and your own |
| PUT | `/api/v1/academics/sections` | `grade_levels:manage`: re-arrange which levels form each section |
| GET/PUT | `/api/v1/academics/sections/staff-coverage` | school users / `grade_levels:manage`: which service roles work per section |
| PUT | `/api/v1/academics/sections/{id}/features` | `grade_levels:manage`: features a section uses |
| PUT | `/api/v1/users/{id}/sections` | `staff:update`: the sections a staff member works in |
| GET | `/api/v1/grade-levels?include_retired=` | school users: the school's levels in order |
| POST | `/api/v1/grade-levels` | `grade_levels:manage`: add a level to a section, after another level |
| PATCH | `/api/v1/grade-levels/{code}` | `grade_levels:manage`: rename a level or change its stage |
| PUT | `/api/v1/grade-levels/order` | `grade_levels:manage`: re-order the active levels (promotion follows the order) |
| POST | `/api/v1/grade-levels/{code}/retire`, `/restore` | `grade_levels:manage`: stop using a level with no active classes, or bring it back |
| GET/POST | `/api/v1/academics/sessions` | `dashboards:view` / `academic_sessions:manage` |
| POST | `/api/v1/academics/sessions/{id}/terms`, `/terms/{id}/current` | `academic_terms:manage`: terms are numbered by date (1, 2, 3) and named "First Term"... unless the school names them |
| GET/POST/PATCH | `/api/v1/academics/classes`, `/classes/{id}` | `classes:read` / `:create` / `:update` |
| PUT/DELETE | `/api/v1/academics/classes/{id}/subjects/{subject_id}` | `classes:update` |
| GET/POST | `/api/v1/academics/subjects` | `subjects:read` / `subjects:create` |
| POST | `/api/v1/academics/enrolments` | `students:update` |
| GET | `/api/v1/academics/classes/{id}/roster` | `students:read` |
| GET/PATCH | `/api/v1/attendance/register-settings` | `student_attendance:read` / `organization_settings:configure` |
| GET/POST | `/api/v1/attendance/classes/{id}/register?date=&period=` | `student_attendance:read` / `:create`, and teaching the class |
| POST | `/api/v1/attendance/classes/{id}/corrections` | `student_attendance:update` (reason required, audited) |
| GET | `/api/v1/attendance/students/{id}/summary?from=&to=` | the student, their teachers, or `student_attendance:view_all` |
| GET/PUT | `/api/v1/attendance/staff/settings` | `organization_settings:configure` |
| GET | `/api/v1/attendance/staff/kiosk-code` | `staff_attendance:view_all` (the gate screen) |
| POST | `/api/v1/attendance/staff/check-in` | `staff_attendance:create` |
| GET | `/api/v1/attendance/staff/register?date=`, `/staff/me` | `staff_attendance:view_all` / own history |
| GET/PUT | `/api/v1/finance/settings` | `fees:view` / `fees:manage`: currency, due days, how parents pay (online off by default, receipt uploads on), school bank accounts |
| GET/POST/PUT | `/api/v1/finance/fee-items`, `/{id}`, `/{id}/retire`, `/{id}/restore` | `fee_structures:read` / `:create` / `:update` / `:delete` |
| GET/POST | `/api/v1/finance/scholarships`, `/{id}/revoke` | `scholarships:manage` |
| POST | `/api/v1/finance/billing-runs` | `invoices:create` (safe to repeat: one live term invoice per student) |
| GET/POST | `/api/v1/finance/invoices`, `/invoices/{id}` | `invoices:read` / `invoices:create`; students see their own. `?status=owing` lists issued and part-paid together |
| POST | `/api/v1/finance/invoices/{id}/void` | `fees:manage` (reason required; paid money becomes credit) |
| POST | `/api/v1/finance/payments` | `payments:process` + `fees:manage`, `Idempotency-Key` header required |
| GET | `/api/v1/finance/payments`, `/payments/{id}` | `payments:view`; students see their own |
| POST | `/api/v1/finance/payments/{id}/reverse` | `fees:manage` (bounced cheque, duplicate entry) |
| POST | `/api/v1/finance/payments/{id}/refunds` | `refunds:process` (holds the credit) |
| GET/POST | `/api/v1/finance/refunds`, `/{id}/approve`, `/{id}/reject` | `refunds:process`, and not the person who asked |
| GET | `/api/v1/finance/students/{id}/statement` | `invoices:read`, or the student. `online_payments` is true when online payment is on and a gateway is connected. Also returns the school's `bank_accounts`, `payment_instructions` and `payment_proofs` (whether families may upload a transfer receipt), so families can pay by transfer |
| GET | `/api/v1/finance/ledger/trial-balance` | `fees:manage` |
| POST | `/api/v1/finance/payment-proofs` (multipart) | linked parent with `payments:process`, or `fees:manage` |
| GET | `/api/v1/finance/payment-proofs`, `/{id}`, `/{id}/file` | `payments:view`; parents see their children's, uploaders their own |
| POST | `/api/v1/finance/payment-proofs/{id}/approve`, `/reject` | `payments:process` + `fees:manage`, not the uploader |
| POST | `/api/v1/finance/payment-proofs/{id}/withdraw` | the uploader, while waiting for review |
| GET/POST/DELETE | `/api/v1/users/{student_id}/guardians`, `/{parent_id}` | `students:read` / `students:update` |
| GET | `/api/v1/me/children` | parents |
| GET/PUT/DELETE | `/api/v1/finance/payment-gateway` | `fees:manage`: connect the school's Paystack account |
| POST/GET | `/api/v1/finance/checkouts`, `/{id}` | parents pay for linked children; staff with `payments:view` see all |
| POST | `/api/v1/finance/checkouts/{id}/confirm` | the payer, on return from the payment page |
| POST | `/api/v1/webhooks/payments/{provider}/{school_id}` | the provider (signature checked) |
| GET/POST/PATCH | `/api/v1/finance/expense-categories`, `/{id}` | `budgets:read` / `budgets:manage` |
| GET/PUT | `/api/v1/finance/budgets` | `budgets:read` (budget against actual) / `budgets:manage` |
| POST/GET | `/api/v1/finance/expenses`, `/{id}`, `/{id}/receipt` | `budgets:manage` records, `budgets:read` views |
| POST | `/api/v1/finance/expenses/{id}/approve`, `/reject`, `/void` | `expenses:approve` (not the recorder); recorder may cancel while pending |
| GET/POST/PUT | `/api/v1/inventory/items`, `/{id}`, `/summary` | `inventory:read` / `inventory:manage` |
| POST/GET | `/api/v1/inventory/items/{id}/movements`, `/api/v1/inventory/movements` | `inventory:manage` / `inventory:read` |
| GET/PUT | `/api/v1/payroll/settings`, `/payroll/profiles`, `/profiles/{staff_id}` | `payroll:read` / `payroll:manage` |
| GET/POST | `/api/v1/payroll/runs`, `/{id}`, `/{id}/refresh`, `/{id}/paid`, `/{id}/bank-schedule.csv` | `payroll:read` / `payroll:manage` |
| POST | `/api/v1/payroll/runs/{id}/approve` | `pay_runs:approve` (not the preparer); also needed to cancel an approved run |
| POST | `/api/v1/payroll/runs/{id}/void` | `payroll:manage` for drafts |
| GET | `/api/v1/payroll/my-payslips` | any staff member, their own approved and paid payslips |
| GET | `/api/v1/announcements`, `/{id}` | anyone in the audience (opening records the read) |
| POST/PUT | `/api/v1/announcements`, `/{id}`, `/{id}/withdraw`; GET `/announcements/manage` | `announcements:create` (teachers: their classes only; `announcements:school_wide` for everyone); urgent needs `emergency:send` |
| GET/POST | `/api/v1/conversations`, `/{id}`, `/{id}/messages` | participants; `correspondence:manage` to start; `conversations:oversee` to review |
| GET/POST | `/api/v1/notifications`, `/unread`, `/read` | the signed-in person |
| PUT, DELETE | `/api/v1/me/push-devices`, `/{id}` | the signed-in person (school realm): the mobile app registers its Expo push token |
| GET | `/api/v1/app-updates/manifest`, `/app-updates/assets/{sha256}` | public: the mobile app's over-the-air updates (Expo Updates protocol 1) |
| GET/POST/PUT | `/api/v1/app-updates`, `/assets/check`, `/assets/{sha256}` | the publish token (the mobile repository's CI) |
| POST | `/api/v1/safeguarding/concerns`; GET `/safeguarding/my-reports` | `safeguarding:report` (every staff role) |
| GET/POST | `/api/v1/safeguarding/concerns`, `/{id}`, `/{id}/notes`, `/referrals`, `/lead`, `/status`, `/counts` | `safeguarding:manage` (safeguarding leads) |
| GET/PUT | `/api/v1/clinic/students/{id}/record` | the student, their guardians, or `clinic:manage` (nurse); staff views are logged |
| GET | `/api/v1/clinic/students/{id}/alert` | staff with `clinic:read`: allergies and the shared note only |
| GET/POST/PATCH | `/api/v1/clinic/visits`, `/{id}`, `/{id}/close` | `clinic:manage`; guardians list their child's visits. POST answers 409 `already_in_clinic` (with `details.visit_id`) while the student has an open visit |
| GET/POST/DELETE | `/api/v1/gate/students/{id}/collectors`, `/gate/collectors/{id}` | the student's guardians or `students:update` (office) |
| GET/PUT | `/api/v1/assessment/schemes/{level}`, `/assessment/scales/{level}` | GET: `results:read`; PUT: `grading:manage` |
| GET/PUT | `/api/v1/assessment/sheet`, `/sheet/marks`, `/sheet/exemptions` | the subject's teacher (`results:create`) or `results:approve`; the class teacher and `results:view_all` can read |
| POST | `/api/v1/assessment/sheets/{id}/submit`, `/recall`, `/approve`, `/send-back`, `/reopen` | teacher submits and recalls; `results:approve` decides (never their own) |
| GET | `/api/v1/assessment/terms/{id}/classes/{id}/sheets`, `/my-sheets`, `/awaiting-approval` | class teacher and leaders; the teacher; approvers |
| GET | `/api/v1/assessment/terms/{id}/classes/{id}/broadsheet` | the class teacher, `results:view_all` or `results:approve` |
| POST | `/api/v1/assessment/terms/{id}/classes/{id}/release`, `/withdraw` | `results:approve` |
| GET | `/api/v1/assessment/students/{id}/report-cards`, `/report-cards/{term_id}` | the student and guardians (released only); class teacher and leaders (live preview before release) |
| PUT | `/api/v1/assessment/students/{id}/report-cards/{term_id}/comments` | class teacher's comment: the class teacher; head's comment: `results:approve` |
| GET/POST/PUT | `/api/v1/transport/routes`, `/{id}`, `/{id}/stops`; PUT/DELETE `/transport/stops/{id}` | `transport:manage` (office); `transport:read` staff can list |
| PUT/DELETE | `/api/v1/transport/students/{id}` | `transport:manage`: put a student on a route and stop |
| GET/POST | `/api/v1/transport/routes/{id}/manifest`, `/{id}/boardings` | the route's driver (`transport:board`) or the office; staff with `transport:read` see manifests |
| GET | `/api/v1/transport/students/{id}`, `/{id}/boardings` | the student, their guardians, or `transport:read` staff |
| GET/POST/PUT | `/api/v1/hostels`, `/{id}`, `/{id}/rooms`, `/rooms/{id}`, `/{id}/residents` | `hostel:manage` (boarding staff) |
| GET/PUT/DELETE | `/api/v1/hostels/boarders/{id}` | GET: the boarder, their guardians or `hostel:manage`; PUT/DELETE: `hostel:manage` |
| POST/GET | `/api/v1/hostels/boarders/{id}/exeats`, `/hostels/exeats` | a guardian or `hostel:manage` asks; guardians list their child's; staff see all, `?overdue=true` |
| POST | `/api/v1/hostels/exeats/{id}/approve`, `/reject`, `/cancel`, `/sign-out`, `/sign-in` | `hostel:manage` (not the person who asked); the asker may cancel |
| GET/POST | `/api/v1/gate/students/{id}/pickup`, `/gate/releases`; `/gate/visits`, `/{id}/sign-out` | `gate:manage` (guard, office); `gate:read` for leaders; guardians see their child's releases |
| GET | `/api/v1/subscription`, `/subscription/invoices` | `organization:view`: the school's plan and platform invoices |
| POST | `/api/v1/subscription/invoices/{id}/pay`, `/confirm` | `organization:update` / `organization:view` |
| GET/POST | `/api/v1/platform-invoices/{id}`, `/pay`, `/confirm` `?token=` | anyone with the emailed pay link (works while suspended) |
| GET | `/api/v1/platform/billing/invoices`, `/schools/{id}` | `billing:read` / `subscriptions:read` |
| POST | `/api/v1/platform/billing/invoices/{id}/payments`, `/void` | `billing:write`: record a bank transfer, waive, cancel |
| PUT | `/api/v1/platform/billing/schools/{id}/plan` | `subscriptions:write` |
| POST | `/api/v1/platform/billing/run` | `billing:write`: run the billing cycle now |
| POST | `/api/v1/webhooks/platform-billing/paystack` | the platform's Paystack account (signature checked) |
| GET | `/api/v1/audit-events`, `/export` (CSV), `/actions` | `audit_logs:view` (director, IT admin) |
| GET | `/api/v1/platform/audit-events`, `/export` (CSV), `/actions` | `audit:read` |
| GET | `/health/live`, `/health/ready`, `/metrics` | infrastructure |

Errors are RFC 9457 problem documents with a stable `code` and the `request_id`.

## School fees

- Money is integer minor units (kobo, cents) with an ISO 4217 currency. No floats anywhere.
- Every payment becomes credit first; credit settles open invoices, oldest due date first.
  Leftover credit pays the next invoice automatically or can be refunded.
- Invoices are never edited. Void with a reason and issue a new one.
- Refunds need two people. The database also refuses an approver who is the requester.
- Every movement posts a balanced double-entry journal entry. Journal tables are append-only for
  the app role, and a deferred trigger rejects any entry that doesn't sum to zero.
- Money changes for one student are serialised with a transaction-scoped advisory lock.
- Paying through the platform is optional. Online payments stay off until the school connects a
  gateway and turns them on. Parents can always be shown the school's bank accounts instead.
- Proof of payment: a parent uploads the bank receipt (PDF, PNG, JPEG or WebP up to 5 MB, type
  checked from the file's bytes). Nothing is credited until the bursar approves it, which records
  an ordinary payment. The same bank reference or the same file can't be claimed twice. Files are
  private, served only as downloads, and checked against their stored SHA-256.
- Parents see and pay only for children the school has linked to them.
- Instalment plans (`/finance/instalment-plans`): 2 to 6 parts that add up to 100%, each due a
  set number of days after the term starts (for example 60% at resumption, 40% by mid-term). A
  billing run with `instalment_plan_id` gives each invoice its schedule; the invoice is due on the
  last part, payments settle the parts in order, and each part shows what is paid. Plans are
  retired, not deleted.
- Family discounts (`/finance/discount-rules`): second child, third and later children, and staff
  children, each 0% to 50%. A family is the students who share a guardian; the most senior child
  (by level) pays in full. A child gets the better of the family and staff discounts, and
  scholarships still apply on top.
- Balance brought forward (`POST /finance/invoices/balance-forward`): arrears from before the
  school used this system, as their own invoice kind.
- Late fees (`/finance/late-fee-rules`): off until a school turns them on. A flat amount, or a
  percentage of what is overdue (5% by default, at most 25%, optional cap), after a number of
  grace days (7 by default). A fee due on the 14th with 7 days' grace is late from the 22nd; with
  instalments only the parts already due count. Each overdue invoice gets one late fee, as its own
  `late_fee` invoice due at once (the original never changes), booked to `late_fee_income`; the
  student and guardians are notified. The worker charges hourly, and `POST /finance/late-fees/run`
  charges now. To waive a fee, void its invoice with a reason: it is never charged again.

## Budgets and expenses

- Each school has expense categories (a starting set is created on first use; rename, add and
  retire freely). A budget is the planned spend for one category in one term.
- An expense (number `EXP-<year>-<seq>`) records who was paid, what for, when, how and the
  reference (required for transfers, POS and cheques). A receipt file can be attached.
- It counts only after a different person with `expenses:approve` approves it; the database also
  refuses the recorder as approver. Approval posts debit `expenses`, credit `cash` or `bank`.
- Approving past the category's budget answers `409 over_budget` with the numbers, unless the
  approver adds a note saying why. Overspending is always deliberate and on record.
- Voiding an approved expense posts the reversing entry. Rejected and cancelled expenses never
  touch the books. `GET /finance/budgets` shows planned, approved, pending, remaining and percent
  used per category, plus spending in categories with no budget.

## Inventory

- Stock items have a unit, a reorder level, an optional SKU (unique per school), category and
  location. Quantity on hand changes only through movements: receive (with the unit cost paid),
  issue (to a person), return, write off (reason required) and adjust after a stock count
  (enter the counted number; reason required).
- Movements are append-only for the app role and store the balance after each one, so every
  number on the shelf is explained. Stock can't go below zero (also a database CHECK).
- Items at or below their reorder level show as low (`low_only=true`); crossing the level
  raises `inventory.stock_low` once. `/inventory/summary` gives item count, low count and stock
  value at last cost. Filter movements by person to see what someone was issued.

## Payroll

- **Settings** are per school, not code, because tax law changes. Nigerian schools start from the
  Nigeria Tax Act 2025 (from January 2026): annual bands 0% on the first NGN 800,000, then 15%,
  18%, 21%, 23% and 25%; pension 8% staff and 10% school; housing fund off until the school
  enrols (2.5% of basic); rent relief 20% of annual rent up to NGN 500,000; no PAYE at or below
  NGN 70,000 a month. Other countries start with no statutory rules.
- **Pay profile** per staff member: monthly basic, named allowances (each pensionable and taxable
  or not), fixed deductions (loan, cooperative), annual rent, bank, account number and tax ID.
  The account number is AES-GCM encrypted; only the last four digits are ever shown. Saving
  returns a preview payslip; deductions above pay are refused.
- **Monthly run**: `payroll:manage` prepares a draft for this month or next (one open run per
  month, DB-enforced), refreshes it after changes, and a *different* person with
  `pay_runs:approve` approves it (DB CHECK too). Approval freezes the payslips (a trigger refuses
  any change, even by the table owner) and posts the cost: salary expense (gross + employer
  pension) against salaries, PAYE, pension, housing fund and other deductions payable.
- **Paying**: download the bank schedule CSV (full account numbers, every download logged), pay
  through the bank, then mark the run paid with the batch reference. That moves net pay out of
  the bank account in the ledger and emails each staff member that their payslip is ready (no
  amounts in the email). Approvers can cancel an approved, unpaid run; the accrual is reversed.
- `payroll:manage` doesn't imply `pay_runs:approve`: approval is its own resource on purpose,
  since `<resource>:manage` grants every action on that resource.

## Communication

- **Announcements** go to a set of roles and, optionally, classes ("parents and students of
  P3"). Visibility is worked out when the feed is read, from the person's roles and the classes
  they belong to this session (as a student, through a child, or by teaching it). Leaders
  (`announcements:school_wide`) can announce to anyone; teachers only to classes they teach.
  Announcements can be pinned, scheduled up to 120 days ahead and given an end date. Opening one
  records the read; publishers see read counts. Withdrawn ones stay on record with the reason.
- **Urgent** announcements (`emergency:send`) publish at once, can't be scheduled, keep their
  audience once sent, and are emailed to everyone in it by the worker
  (`communication.urgent_announcement`).
- **Conversations**: staff with `correspondence:manage` talk to staff and parents; parents talk
  to staff only, and only about their own children; students can't be added. Messages are
  append-only for the app role (never edited or deleted). Leaders with `conversations:oversee`
  can read any conversation; each review is in the activity log. Rate limits: 20 new
  conversations an hour and 30 messages a minute per person.
- **Inbox**: each new message gives the other participants one notice per conversation (later
  messages refresh it rather than stacking up); opening the conversation clears it.
  `/notifications/unread` gives the badge counts for notices and announcements.
- **Push notifications** (mobile app): the app registers its Expo push token with
  `PUT /me/push-devices` at every start (the same token updates the same row) and removes it with
  `DELETE /me/push-devices/{id}` when signing out. Every inbox notice is pushed to its person's
  phones (`communication.notified`, published by the unit of work for each transaction that adds
  notices), and each announcement once when it goes live (the worker claims due ones every
  minute and publishes `communication.announcement_live`). A phone gets pushes only while the
  sign-in that registered it is live and the account is active. Health and safeguarding notices
  show a neutral line on the lock screen and message notices never show what was written. Expo's
  receipts are checked every 15 minutes and gone phones dropped. Off unless
  `MASMS_PUSH_PROVIDER=expo`; see [docs/external-services/expo-push.md](docs/external-services/expo-push.md).
- **Mobile app updates** (over the air, self-hosted, no EAS): the mobile repository's CI signs
  each update with the app's private key and publishes it here with the publish token; phones
  fetch `GET /app-updates/manifest` on launch and refuse anything not signed by that key. Off
  until `MASMS_APP_UPDATES_CERTIFICATE_PEM` and `MASMS_APP_UPDATES_PUBLISH_TOKEN` are set; see
  [docs/app-updates.md](docs/app-updates.md).

## Safeguarding

- Any member of staff records a concern about a student: category, level (low to urgent), what
  they saw or heard, when, and what they did at the time. They can later see what they reported
  and its status, nothing more. Parents and students never see concerns.
- Safeguarding leads (`safeguarding:manage`: director, principal and head teacher by default;
  grant it to the school's designated lead as a capability) see every case and build its
  chronology: notes, contact with parents, referrals to agencies with their reference, a case
  lead, and closing or reopening with the reason. Filter by student for a child's history.
- Leads get an inbox notice for every concern; urgent ones are also emailed at once
  (`safeguarding.urgent_concern`). Neither carries names or details.
- The account and every chronology entry are AES-GCM encrypted before they reach the database.
  The app role can't delete either table, can only append to the chronology, and can update only
  a concern's status, lead and closed date (column grants). Each time a lead opens a case it is
  logged; the activity log never holds the text. Responses are sent with `Cache-Control: no-store`.

## Clinic

- Each student has one health record: blood group, genotype, allergies, conditions, medicines,
  notes, family doctor, and a short alert the school shares with teachers ("Asthma: inhaler in
  school bag"). Guardians keep it up to date; the nurse can too.
- Teachers see only the alert and allergies (`/alert`). The full record is for the nurse, the
  guardians and the student. Each time staff open a full record it is logged.
- The nurse books a student in, records assessment, treatment, temperature and medicine given,
  then closes the visit with an outcome. Guardians get an inbox notice for every visit. If the
  child is sent home or referred to hospital they are also emailed
  (`operations.clinic_visit_closed`), with no clinical detail.
- Record details and visit notes are AES-GCM encrypted before they reach the database. The
  activity log records which fields changed, never their values.

## Gate

- Guardians (or the office) list the adults who may collect their child: every day until
  removed, or one day only. Removing someone takes effect at once and is kept for the record.
- At pickup the guard opens the student's list for today and records one decision: released to a
  guardian, released to a listed adult, or refused (with the person's name and what happened).
  A listed adult can't collect a child they aren't listed for. Guardians are told either way.
- Release decisions are append-only (the app role can't change or delete them). Guardians see
  their child's history; leaders see the school's last 90 days.
- The visitor book signs visitors in (purpose, the member of staff they're seeing, badge,
  vehicle) and out. `GET /gate/visits?on_site=true` is the fire register.

## Levels and sections

- Each school keeps its own ordered list of levels (`grade_levels`): code (never changes), name,
  order and ISCED stage (`early_childhood`, `primary`, `lower_secondary`, `upper_secondary`).
  At sign-up `structure` picks the starting list: `nigeria` (default: Creche, Nursery 1-2,
  Primary 1-6, JSS 1-3, SS 1-3), `british` (Nursery, Reception, Years 1-13) or `american`
  (Pre-K, Kindergarten, Grades 1-12); `levels` narrows it to what the school teaches, and
  `sections` groups the levels by hand. The default grouping is "Nursery and Primary" and
  "Secondary" (just "Primary" for a school without nursery). Levels are added, renamed,
  re-ordered and retired later through `/grade-levels`.
- Each level belongs to exactly one section (a foreign key on the level). Classes, subjects,
  fee items, schemes, grading scales, CBT questions and exams, consent slips and library books
  carry a level code, checked against the school's list by a foreign key.
- Promotion follows the order: the promotion sheet names the next level and its classes,
  suggests graduation in the last level, refuses promoting into the same or an earlier level
  (`not_a_later_level`) and repeating into another level (`not_the_same_level`).
- Data never mixes. Classes, subjects and students take their section from their level, so
  re-arranging sections moves no data. Heads, teachers and per-section staff see and act only
  inside their own sections; the director, school admin and IT admin see everything. Anything
  outside your section answers `other_section`.
- The owner decides, at sign-up (`per_section_roles`) or later, whether the bursar, nurse, gate,
  driver and administrative staff serve the whole school or work per section.
- Principals and vice principals go only in sections with secondary levels; head teachers and
  their assistants only in sections with early-years or primary levels, judged by each level's
  stage (`role_section_mismatch`). A school with
  one section assigns staff to it automatically; otherwise invites need `section_ids`.
- The staff check-in register and the list of sent announcements show section leaders only
  their own section.
- Each section turns its own features on or off: attendance, gradebook, report cards, clinic,
  gate, transport and boarding. Boarding starts on only where there is secondary. A feature
  that is off answers `section_feature_off`.
- `/api/v1/bootstrap` returns the sections, `whole_school` and `my_section_ids` so the app shows
  each person their own part of the school.

## Student registers

- A school marks the register once a day (morning) or twice (morning and afternoon):
  `registers_per_day` in `/attendance/register-settings`. Each register session is one mark per
  student; totals count sessions, which is how report cards state "times present" out of "times
  school opened". An afternoon register where the school keeps one a day answers
  `afternoon_register_off`.
- Absence alerts: guardians get an inbox notice the same day when their child is marked absent
  (not excused), and the class teacher is told once when a student reaches
  `alert_after_absences` absences in a row (default 3; excused absences break the run).
- `low_attendance_percent` (default 90) flags students below it on their attendance summary
  (`below_threshold`).

## Subjects, electives and combinations

- A subject is **core** (every student in a class takes it) or **elective** (only students who
  choose it). `PATCH /academics/subjects/{id}` renames a subject or switches it.
- A **combination** (`/academics/combinations`) is a named set of elective subject codes, such as
  Science: PHY, CHE, BIO, FMA. Codes, not ids, so one combination serves SS 1 to SS 3; each class
  gets the electives it offers with those codes. Names are unique; combinations are retired, not
  deleted.
- `PUT /academics/classes/{id}/subject-choices` sets one or many students' electives for the
  current session: a combination plus any extra electives. `GET` shows each student's choices.
- Choices drive the rest: score sheets list only the students taking the subject
  (`not_taking_subject` otherwise), CBT exams on an elective are shown to, opened by and notified
  to its takers only, and promotion re-applies a student's combination to the next class.
- Timetables: periods of different electives may run at the same time in one class (an elective
  block); a core period never overlaps them. A student's own week shows only their electives.
  A period may carry a `meeting_url` for a remote lesson: https links to Zoom, Google Meet,
  Microsoft Teams, Jitsi or Whereby only (`meeting_link_not_allowed`), so a timetable can't be
  used to spread other links.

## Assessment and the gradebook

- Each grade level (Primary 3, JSS 1, ...) has a scheme: the parts of a subject's term
  mark (by default note 10, two tests of 15, examination 60), always adding up to 100. Staff with
  `grading:manage` change it; once marks exist for the level in the current term it is fixed
  until next term. Retired parts are kept for past terms.
- Each level has a grading scale (default A 70+, B 60, C 50, D 45, E 40, F below 40). Bands must
  cover 0 to 100 with no gaps or overlaps. Totals round half up before grading (69.5 is an A).
- One score sheet per class, subject and term. The subject teacher enters marks (autosave in
  batches; unchanged marks are skipped; each change is logged with the old and new mark), marks
  students who don't take the subject, and submits when every mark is in. Approvers get an inbox
  notice. A leader approves (never their own submission, enforced in the database too), sends it
  back with a reason, or reopens an approved sheet with a reason; the teacher is told.
- Marks can't change once a sheet leaves draft: the app checks, and a database trigger refuses.

## Results and report cards

- The broadsheet shows each student's would-be report card from the marks as they stand, which
  subjects still block release, and the class average. A subject's total is the sum of its parts;
  in later terms of a session the cumulative score (the average of this and earlier released
  terms' totals) sets the grade. Positions use competition ranking (1, 2, 2, 4); a student who
  doesn't take a subject is left out of it. Every figure rounds half up to two places.
- The class teacher writes a comment per student and a leader writes the head's comment.
- A leader with `results:approve` releases a class once every subject is approved. Each report
  card is frozen at release (scores, positions, attendance, comments, scale, next term's start),
  the student and guardians get an inbox notice, and guardians get an email that links to the
  card without any scores in it.
- Students and guardians only ever see released cards. While results are out, marks can't be
  reopened and comments can't change. Withdrawing (with a reason) hides the cards and allows
  corrections; releasing again publishes the next version. Report cards are never deleted.
- Results settings (`/assessment/settings`, `grading:manage`): cumulative grading in later
  terms, whether cards print the class position and each subject's position, and the pass mark
  the promotion sheet suggests against (defaults: on, on, on, 40).
- Conduct and skills: the class teacher (or a leader) rates each student 1 to 5 (Excellent,
  Very good, Good, Fair, Poor) on the school's affective and psychomotor traits each term
  (`/assessment/ratings`). The national report card traits are the default list; leaders edit
  it at `/assessment/traits` (left-out traits are retired, a trait never changes domain).
  Ratings freeze on the card at release and print on the PDF; while results are out they can't
  change (`results_released`).
- Academic record (`/assessment/students/{id}/record`): every report card released here plus
  earlier results (a previous school, an earlier system) entered by a leader as historical
  records. Historical records are voided with a reason, never deleted; families see current
  ones only.

## Transport

- The office sets up bus routes (code, vehicle plate, seats, driver) with stops in pickup order
  and their morning and afternoon times, then puts each student on a route and stop. Seats are
  checked under a lock, so two people can't overfill a bus. A stop in use can't be removed, a
  route with riders can't be stopped, and seats can't drop below the riders.
- The driver sees only the routes they drive. The manifest lists today's riders in pickup order
  (reversed for the home run) with each child's latest status. The driver records boarded,
  dropped off, or absent (not at the stop); a child marked absent can still board late, and
  events must come in a sensible order.
- Guardians get an inbox notice for every event ("Ada is on the bus to school", "Ada wasn't at
  the bus stop") and can see their child's route, stop, today's trips and 90 days of history.
- Boarding records are append-only for the app role.

## Boarding and exeats

- Boarding staff (`hostel:manage`: director, school admin, head teacher, principal, vice
  principal; grant it to a house master or mistress) set up hostels (boys, girls or mixed, with a
  warden) and rooms with a number of beds, then give each boarder a room and bed. Rooms and beds
  can't be overfilled (checked under a lock, plus a unique bed index). The residents list is the
  roll call and shows who is away.
- A guardian asks for an exeat: why, who collects the child, when they leave and when they're
  back (at most 30 days). Boarding staff can raise one too. Someone other than the asker approves
  or turns it down (with a reason); the database also refuses a self-decision. Only one exeat is
  open per boarder. The hostel signs the boarder out (not after the return time) and back in.
- The warden is told when a family asks. Guardians are told when it is approved or turned down,
  when the child leaves and when they're back (and whether late). `?overdue=true` lists boarders
  still out after their return time. Exeats are never deleted.

## Online payments (Paystack)

Optional for each school and off until it is set up. The school is the merchant: it connects its
own Paystack account, so fees settle straight to the school's bank and the platform never holds
them.

1. The bursar enters the Paystack public and secret keys (`PUT /finance/payment-gateway`). We
   check them with Paystack, store the secret key encrypted (AES-256-GCM), and return the
   webhook URL to paste into Paystack (Settings > API Keys & Webhooks).
2. The bursar turns on `online_payments_enabled` in the finance settings.
3. A parent starts a checkout for a linked child (`POST /finance/checkouts`); the amount
   defaults to everything owed and can't be more. They are sent to Paystack's page.
4. The payment is credited only after Paystack's API confirms it, from any of three paths, all
   safe to repeat: the signed webhook, the parent's return (`/confirm`), or reconciliation.
   It becomes an ordinary `online` payment: receipt number, ledger (gateway clearing account),
   automatic settlement of the oldest invoices, statements and audit trail.

Edge cases handled: a double-click reuses the same page for 30 minutes; a provider outage
returns `502 provider_unavailable` and the parent can simply retry; a payment that arrives after
the checkout closed still counts; a wrong currency is held as `needs_review`; disconnecting stops
new payments but finishes ones already made; forged webhooks get 401.

Reconciliation runs in the worker every 5 minutes (and `python -m app.presentation.cli
reconcile-payments`): pending checkouts older than 5 minutes are checked with Paystack, and
unpaid ones close after 24 hours.

Switching or adding a provider: write one adapter for the `PaymentGateway` port
(`app/use_cases/shared/ports.py`) next to `app/infrastructure/providers/payments/paystack.py`
and register it in `infrastructure/container.py`. Use cases, tables and routes stay the same.

## Platform billing (schools pay for their plan)

A plan's price is `base_price_minor + price_per_student_minor x active students` per period of
`billing_interval_months` (1, 3, 4, 6 or 12; 4 is a term). A plan with both prices at zero is free.

- A new school gets a subscription when it verifies its email. Its first period starts when the
  30-day trial ends. Schools that predate billing get one from the first billing cycle, with a
  week's notice before their first period.
- A week before each period the platform issues an invoice (number `MAS-<year>-<seq>`), due the
  day the period starts, and emails it to the school's contact address. Free plans roll forward
  without invoices. A per-student plan with no active students is settled at zero automatically.
- Unpaid after the due date: the subscription is `past_due` and a reminder goes out every 3 days,
  but the school keeps working for a 14-day grace period. Then the school is suspended with the
  reason `Unpaid platform invoice <number>`.
- Paying (online, or a bank transfer the console records) starts the period, turns a trial into a
  paid account, and lifts at once a suspension that billing made. Suspensions for any other reason
  stay. A waiver needs a note; a void needs a reason and lets the next cycle issue a fresh invoice.
- A suspended school can't sign in, so every invoice email has a private pay link that works
  without signing in. Its token is an HMAC of the invoice id: nothing secret is stored.
- Online payment uses the platform's own Paystack account (`MASMS_PLATFORM_PAYSTACK_*`). Leave it
  unset to take bank transfers only (`MASMS_PLATFORM_BANK_TRANSFER_DETAILS`, shown on invoices).
  The same safeguards as school fees apply: credited only after Paystack's API confirms it, via
  the webhook, the payer's return or reconciliation; every checkout reference is kept, so a
  payment made on an older page still counts; a short payment is flagged, never credited.
- The worker runs the cycle every 15 minutes; `python -m app.presentation.cli run-billing` or
  `POST /platform/billing/run` run it now. Every step is safe to repeat and to run on several
  workers at once (row locks plus a unique index on each school's live invoice per period).

## Audit trail

Every change a person makes is written to `audit_events` in the same transaction as the change,
so the log never shows a rolled-back change and never misses a saved one.

- Each row says who (user, school or console), what (`action`, the target, and for updates each
  changed field's `from` and `to`), when, and from where (request id, client IP, device).
- Also recorded: sign-ins and failed attempts against real accounts, sign-outs, stolen-session
  detection, two-step verification events, opening a payment receipt, and downloading the log.
  Never recorded: passwords, tokens, codes or file contents.
- Append-only. The app role has only SELECT and INSERT, and triggers refuse UPDATE, DELETE and
  TRUNCATE for every role. A retention purge can remove rows older than 7 years, and only with
  `SET LOCAL app.audit_purge = 'on'`.
- Row-level security: a school sees only its own events. Reading the table directly as the owner
  needs `SET app.rls_bypass = 'on'`.
- Search newest first with filters (`actor_id`, `action` or a prefix like `finance.`,
  `target_type`, `target_id`, `since`, `until`) and keyset paging. CSV download is limited to
  10,000 rows per request, is safe to open in Excel, and is itself recorded.
- Each action has a plain-English label and category in `app/use_cases/audit/catalog.py`.
- Two tests keep it complete: every use case that commits must write an audit entry (or carry an
  `# audit: not needed. <reason>` note), and every action must have a label.

## File storage

Receipts and other private files go to Neon Object Storage, which speaks the S3 API. Put the
branch's storage credential in `.env`: `neon env pull` writes `AWS_ENDPOINT_URL_S3`, `AWS_REGION`,
`AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY`, which are read as-is. Set `MASMS_OBJECT_STORE=s3`
and `MASMS_OBJECT_STORE_BUCKET`. Development and tests use a local folder. Production refuses to
start without S3 storage. Requests are signed with SigV4 and the body hash, path-style.

## Owner-console MFA

Every console account must use an authenticator app; there is no session from a password alone.

1. `POST /platform/auth/sign-in` with email and password returns `{next_step, challenge_token}`
   (valid 5 minutes, single use, 5 attempts).
2. `next_step = "enrol"`: call `/mfa/enrolment` to get the secret and `otpauth://` URI (show
   it as a QR code), then `/mfa/enrolment/confirm` with the first code. The reply holds the
   session and 10 recovery codes, shown once.
3. `next_step = "verify"`: call `/mfa/verify` with a 6-digit code or a recovery code.

Seeds are AES-256-GCM encrypted with `MASMS_DATA_KEYS` (rotate by adding a key id and moving
`MASMS_DATA_KEY_ID`). Codes can't be replayed, and wrong codes count toward account lockout.
A lost phone is reset by another admin, or on the server with
`python -m app.presentation.cli reset-platform-mfa --email E`.


## School two-step verification

Required for the director, school admin, bursar and IT admin; optional for everyone else.

- Sign-in, email verification (`/schools/{slug}/verify`) and invite acceptance return either a
  session or `{next_step, challenge_token}`, the same shape as the console. Finish at
  `/api/v1/auth/mfa/verify`, or `/mfa/enrolment` then `/mfa/enrolment/confirm`.
- Anyone else turns it on from settings: `POST /auth/mfa/setup`, then `/auth/mfa/setup/confirm`
  with the first code (returns 10 recovery codes). `POST /auth/mfa/disable` with a code turns it
  off, except for the roles that need it (`mfa_required`).
- `POST /auth/mfa/recovery-codes` replaces the recovery codes (needs a current app code).
- A lost phone: someone with `users:update` calls `POST /users/{id}/mfa/reset` (never for
  themselves). The person is signed out everywhere.
- Someone given a role that needs it is signed out and sets it up at the next sign-in.
- `/auth/me` shows `mfa_enabled` and `mfa_required`.

## Account security (both realms)

The same routes exist under `/api/v1/auth` (school) and `/api/v1/platform/auth` (console).

| Method | Path | What it does |
| --- | --- | --- |
| POST | `/password/forgot` | Emails a reset link (30 minutes, single use, newest link only). Same answer whether or not the account exists |
| POST | `/password/reset` | New password from the link. Lifts any lockout, signs out every device, emails a notice. Two-step verification still applies at the next sign-in |
| POST | `/password` | Change password with the current one. Other devices are signed out |
| GET | `/devices` | Where you're signed in, with `current` |
| DELETE | `/devices/{id}` | Sign one device out |
| POST | `/devices/sign-out-others` | Sign out everywhere else |

Revoked sessions are refused at once: their access tokens go on a deny list in Redis for as
long as they could still be valid (`session_ended`), so sign-out, resets and role changes don't
wait for the 15-minute token to expire. Set `MASMS_CONSOLE_APP_URL` for console reset links.

## Looking after school accounts

| Method | Path | Who |
| --- | --- | --- |
| PATCH | `/api/v1/users/{id}` | `users:update` (+ `roles:assign` to give or take leadership roles): name, roles, capabilities, sections. Access changes sign the person out |
| POST | `/api/v1/users/{id}/deactivate`, `/reactivate` | `users:update`: close the account of someone who has left (records stay), and reopen it |
| POST | `/api/v1/users/{id}/invite` | `users:create`: a fresh invitation link; older links stop working |

Nobody changes their own roles or closes their own account, and the school owner always stays
director.

## Home dashboards (portal)

| Method | Path | Who |
| --- | --- | --- |
| GET | `/api/v1/portal/home` | Any school user: one call that fills the home screen |

The answer holds the cards that fit the person, and `null` for the rest:

- `family` (parents and students): each child's class, today's register mark, term attendance
  rate and days absent, fees still due, latest report card, today's bus and whether the child is
  away on an exeat.
- `teaching` (teachers): the classes they teach or lead, whether today's register is taken and
  how many score sheets are still drafts.
- `finance` (`payments:view`, so bursars and leaders, not families): billed, paid and outstanding
  for the term, overdue invoices, money collected today and this term, payment proofs waiting
  and online payments needing review.
- `school` (`dashboards:view_strategic`): students on roll, registers taken today, attendance
  today by status and staff check-ins. Heads of a section see their section only.

It is cached for 30 seconds per person, so a refresh storm does not hit the database.

## PDF documents and the letterhead

| Method | Path | Who |
| --- | --- | --- |
| POST | `/api/v1/documents/report-cards` | `{term_id, student_id}`: families once released; the class teacher and leaders any time (stamped PREVIEW before release) |
| POST | `/api/v1/documents/fee-statements` | `{student_id}`: the same people who may see the statement |
| POST | `/api/v1/documents/receipts` | `{payment_id}`: the same people who may see the payment |
| GET | `/api/v1/documents/{id}` | The person who asked: `status` is `pending`, `ready` or `failed` |
| GET | `/api/v1/documents/{id}/file` | The person who asked: the PDF, as a download (409 `document_not_ready` until made) |
| GET, PUT | `/api/v1/letterhead` | `organization:view` / `organization:update`: address, phone, email, website, motto |
| GET, PUT, DELETE | `/api/v1/letterhead/crest` | PNG or JPEG up to 1 MB, checked from the file's own bytes |

Asking for a PDF answers 202 at once. The worker lays it out and stores it, usually within a
second or two; the app polls until `ready`. The data is taken when the PDF is asked for, through
the same checks as the screen it comes from, so a PDF never shows more than the person could
already see. Asking again for the same content returns the same file. Files are kept for a week,
then the worker deletes them. Each request is in the audit trail; 30 requests per person per 10
minutes. DejaVu Sans is embedded, so Yoruba, Igbo and Hausa letters and the naira sign print
correctly.

## Computer-based tests (CBT)

| Method | Path | Who |
| --- | --- | --- |
| POST, GET | `/api/v1/cbt/questions` | `cbt:manage`: write questions for subjects you teach (leaders: any subject in their section); search the bank |
| GET, PUT | `/api/v1/cbt/questions/{id}` | Read; change (author or a leader) |
| POST | `/api/v1/cbt/questions/{id}/retire` | Author or a leader. Questions are never deleted |
| POST, GET | `/api/v1/cbt/exams` | Draft a practice quiz, test or exam for one subject and one or more classes; list them |
| GET, PUT | `/api/v1/cbt/exams/{id}` | The paper with answers (the exam's teachers and leaders); change a draft |
| PUT | `/api/v1/cbt/exams/{id}/questions` | Set the questions in order, with optional points per question |
| POST | `/api/v1/cbt/exams/{id}/publish` | Leaders (`cbt:publish`) open tests and exams; a teacher may open their own practice quiz. Freezes the questions and tells the students |
| POST | `/api/v1/cbt/exams/{id}/cancel`, `/close`, `/release` | Cancel before it opens, close an open one early, release results |
| GET | `/api/v1/cbt/exams/{id}/results` | Scores per student, class summary and item analysis (who got each question right, which options were picked) |
| GET | `/api/v1/cbt/my-exams` | Students: their exams; parents pass `student_id` for a child |
| POST | `/api/v1/cbt/exams/{id}/attempts` | Students: start, or resume the open attempt |
| GET | `/api/v1/cbt/attempts/{id}/paper` | The paper in the student's own order, with saved answers and `seconds_left`; never the right answers |
| PUT | `/api/v1/cbt/attempts/{id}/answers` | Save answers as you go (only what changed) |
| POST | `/api/v1/cbt/attempts/{id}/submit` | Submit; the score shows now, after the window closes, or on release, as the exam says |
| GET | `/api/v1/cbt/attempts/{id}` | Review with right answers and explanations once results are visible |

Question kinds: single choice, multiple choice (all or nothing), true or false, numeric (with a
tolerance) and short text (any accepted answer, ignoring case and spacing). All are marked by the
server. The server keeps the clock: an attempt ends at its duration or the exam's close, whichever
comes first, with 30 seconds' grace for the network; the worker submits attempts left open. Tests
and exams allow one attempt; practice quizzes up to ten. Questions and options are shuffled per
student unless turned off. The database refuses changes to a published paper and to a submitted
attempt. Sections can switch the `cbt` feature off.

## Timetables, calendar, lesson notes and promotion

Times are 24-hour `HH:MM` in the school's time zone; days run 1 (Monday) to 7.

| Method | Path | Who and what |
|---|---|---|
| PUT | `/api/v1/timetables/classes/{id}` | `timetable:manage` in the class's section: replace the class's week for a term (`?term_id`, default current). Overlapping periods and a teacher in two classes at once are refused (409) |
| GET | `/api/v1/timetables/classes/{id}` | Staff in the section; the class's students and their parents |
| GET | `/api/v1/timetables/me` | A teacher's week across classes, or a student's (parents pass `student_id`) class week |
| GET | `/api/v1/calendar?from&to&level` | Everyone: events for the levels you follow plus whole-school ones, and term dates (400 days at most) |
| POST, PUT | `/api/v1/calendar/events`, `/{id}` | `calendar:manage`; whole-school events need whole-school scope, level events need each level |
| POST | `/api/v1/calendar/events/{id}/cancel` | Events are cancelled, never deleted |
| POST, GET | `/api/v1/lesson-notes` | Teachers write notes for subjects they teach (one per class, subject, term and week); list (families: approved notes of their class; `mine=true` for your own) |
| GET, PUT | `/api/v1/lesson-notes/{id}` | Read; change a draft or returned note (author only) |
| POST | `/api/v1/lesson-notes/{id}/submit`, `/review` | Submit; `curriculum:manage` in the section approves or returns with a comment (not your own note). The teacher is notified |
| GET | `/api/v1/promotions/classes/{id}?session_id&pass_mark` | `students:update`: each student's session average, a suggestion and any decision |
| POST | `/api/v1/promotions/classes/{id}` | Promote, repeat, graduate or leave, up to 300 at once. Promoting and repeating enrol the student in the next session (capacity checked); sending a student again replaces their decision |

## Library

| Method | Path | Who and what |
|---|---|---|
| GET, PUT | `/api/v1/library/rules` | Loan period (days) and how many books a student or staff member may hold |
| POST, GET | `/api/v1/library/books` | `library:manage` adds a title with copies (automatic `LIB-000001` codes or your own barcodes); everyone with `library:read` searches by title, author, ISBN or code |
| GET, PUT | `/api/v1/library/books/{id}` | Details with each copy's status (borrower names for the library only); change details |
| POST | `/api/v1/library/books/{id}/copies`, `/retire` | Add copies; take a title out of the catalogue |
| POST | `/api/v1/library/copies/{id}/withdraw` | Withdraw a copy with a reason (never deleted) |
| POST | `/api/v1/library/loans` | Lend a copy by its code. Refused while the borrower has an overdue book or holds the most allowed |
| POST | `/api/v1/library/returns` | Take a copy back by its code |
| GET | `/api/v1/library/loans?borrower_id&status&overdue` | The library's loan list |
| GET | `/api/v1/library/my-loans` | Your loans; parents pass `student_id` |
| POST | `/api/v1/library/loans/{id}/renew`, `/lost` | Renew (the borrower or the library, twice, while not overdue); record as lost |

The worker reminds the borrower, and a student's parents, once a week while a book is overdue.

## Consent slips

| Method | Path | Who and what |
|---|---|---|
| POST, GET | `/api/v1/consent/slips` | `consent:manage` drafts a slip for classes of one level in their section; lists slips with answer counts |
| GET, PUT | `/api/v1/consent/slips/{id}` | Every answer for leaders, the class's answers for its class teacher; change a draft |
| POST | `/api/v1/consent/slips/{id}/send` | Asks about each current student of the classes and tells their parents |
| POST | `/api/v1/consent/slips/{id}/remind`, `/close`, `/cancel` | Remind parents who haven't answered (once a day); stop answers; cancel (parents are told) |
| GET | `/api/v1/consent/mine` | A parent's children's slips, or a student's own |
| POST | `/api/v1/consent/slips/{id}/answer` | A parent agrees or declines for their child, with a note; changeable until the reply-by time |


## AI tutor

Needs the `ai.tutor` platform flag (off by default; the owner turns it on per plan or school) and
the "AI tutor" feature on the learner's section (on for primary and secondary sections). Students
use it for themselves; parents for their own child, if the school allows it. A learner under 18
(or with no date of birth on file) needs a guardian's consent first (`guardian_consent_required`,
403); see "Privacy, consent and retention".

| Method | Path | Who and what |
|---|---|---|
| POST | `/api/v1/tutor/sessions` | Start a session on a topic in one of the class's subjects (`explain`, `practise` or `exam_prep`). Returns the tutor's opening and the topic's video picks |
| GET | `/api/v1/tutor/sessions`, `/{id}` | The learner's sessions; one session with every turn and question. The learner, their parents, and staff with `tutor:progress` who reach the student |
| POST | `/api/v1/tutor/sessions/{id}/messages` | Ask the tutor; returns the learner's turn and the reply |
| POST | `/api/v1/tutor/sessions/{id}/questions` | A practice question at the learner's level (the answer stays hidden) |
| POST | `/api/v1/tutor/sessions/{id}/questions/{qid}/answer` | Mark an answer (once), with the worked explanation; moves the topic's mastery score |
| POST | `/api/v1/tutor/sessions/{id}/end` | End a session |
| GET | `/api/v1/tutor/sessions/{id}/videos`, `/api/v1/tutor/videos?subject_id&topic` | Two to five YouTube lessons in watching order, each with how to use it and what to focus on |
| GET | `/api/v1/tutor/progress?learner_id` | Mastery per topic, weak topics, sessions this week, today's allowance |
| GET, PUT | `/api/v1/tutor/settings` | `tutor:manage`: messages per learner per day (5 to 500), whether parents may use it |
| GET | `/api/v1/tutor/usage?days=30` | `tutor:manage`: learners, messages and tokens used |

- The model is Claude (`MASMS_AI_TUTOR_PROVIDER=anthropic`, `MASMS_ANTHROPIC_API_KEY`, model
  `claude-opus-5-5` by default) through the official SDK, with server-side fallback on policy
  declines and the session's system prompt cached. With no provider set, tutor routes answer
  502 `provider_unavailable` and the rest of the app runs.
- Model calls never hold a database connection. A session is claimed for one reply at a time
  (`tutor_busy` on a second tap); a failed call stores nothing and counts nothing.
- Videos come from the YouTube Data API (`MASMS_VIDEO_SEARCH_PROVIDER=youtube`,
  `MASMS_YOUTUBE_API_KEY`): strict safe search, public and embeddable, 1 to 60 minutes. The model
  chooses only among real results (it can't invent a video) and writes the notes. Guides are
  shared by every school for 30 days per grade, subject and topic. With no results, the learner
  gets search phrases instead.
- Practice answers are marked by the server, not the model. Turns are append-only.

## Privacy, consent and retention

The Nigeria Data Protection Act 2023 applies. Running the school rests on the school's own lawful
basis; optional processing of a child's data needs a parent's or guardian's consent.

| Method | Path | Who and what |
|---|---|---|
| GET | `/api/v1/privacy/students/{id}/consents` | Which purposes need consent (`ai_tutor`), which have it, and the full history. The student, their guardians, staff who can see the student's record |
| POST | `/api/v1/privacy/students/{id}/consents` | A guardian agrees in the app; staff with `student_records:update` or `users:update` record a signed paper form (`note` says where it is kept). One active consent per purpose (`consent_exists`) |
| POST | `/api/v1/privacy/students/{id}/consents/{purpose}/withdraw` | Guardian or staff. `erase: true` also deletes the child's AI tutor conversations (mastery summaries stay) |
| GET, PATCH | `/api/v1/privacy/retention` | `organization_settings:configure`: days to keep AI tutor conversations (30 to 2555, default 365) and read notifications (30 to 730, default 180) |

- Consents are records, never flags: who gave it, how, when, and who withdrew it. Withdrawn ones
  stay as history; the app role can't delete them. Adults (18 or over by date of birth) decide for
  themselves.
- The worker deletes records past each school's retention every hour, in batches, across schools.
  Results, attendance, fees, safeguarding, clinic and the audit trail are not on the list.

## Teacher tutoring

Needs the `tutoring.teachers` platform flag (off by default). Fees are recorded per booking
(the profile's hourly fee, pro-rated) and settled with the school; no payment is taken here.

| Method | Path | Who and what |
|---|---|---|
| GET, PUT | `/api/v1/tutor/profile/me` | `tutoring:offer` (teaching staff): my tutor profile (subjects, specialisations, hourly fee in kobo, in person or online). New profiles, and profiles changed after a takedown, wait for review |
| PUT | `/api/v1/tutor/profile/me/availability` | Pause or resume taking bookings |
| GET | `/api/v1/tutor/teachers?status&subject_id` | Families (`tutoring:book`) see listed tutors with ratings; `tutor:manage` sees every profile |
| POST | `/api/v1/tutor/teachers/{user_id}/review` | `tutor:manage`: list a profile, or take it down with a reason (never your own) |
| GET | `/api/v1/tutor/teachers/recommended?subject_id&topic&learner_id` | Up to five teachers for the learner, subject and topic, ranked, each with reasons: teaches the class or level, matching specialisations, effectiveness from approved results over the last three terms, ratings (three or more), taking bookings |
| POST | `/api/v1/tutor/bookings` | Students for themselves, parents for their own child: 30 to 180 minutes in steps of 15, 1 hour to 60 days ahead, at most 10 waiting requests per learner |
| GET | `/api/v1/tutor/bookings?as_tutor&learner_id&status` | My sessions as a tutor, or the learner's (a parent sees all their children's) |
| POST | `/api/v1/tutor/bookings/{id}/decision` | The tutor accepts or declines (with a reason); an overlap with an accepted session answers 409 `tutor_double_booked` |
| POST | `/api/v1/tutor/bookings/{id}/cancel` | Either side, before the start |
| POST | `/api/v1/tutor/bookings/{id}/finish` | The tutor, after the start: attended or missed |
| POST | `/api/v1/tutor/bookings/{id}/rating` | The family, once: 1 to 5 stars with an optional review |

- Every step notifies the other side. The worker expires requests not answered by their start
  time and reminds the tutor and the family a day before an accepted session.

## School insights

| Method | Path | Who and what |
|---|---|---|
| GET | `/api/v1/insights/at-risk?class_id&level&limit` | Flag `insights.at_risk` (on by default). Class teachers see their classes; leaders with `results:view_all` see their part of the school. Students who need attention this term, high first, each with its reasons, judged by the school's own settings: attendance (under the low-attendance percentage, or 15 points under it for high; excused marks left out; after ten marked days; the school's absence run within two weeks), the latest released results (average under the school's pass mark, subjects in the fail band of the grading scale, average down ten points or more) and, before this term's cards are released, the marks entered so far (below the pass mark in a subject with at least 30 marks entered) |
| POST | `/api/v1/insights/comment-drafts` | Flag `ai.report_comments` (off by default). `which: teacher` for the class teacher, `head` for a leader with `results:approve` over the section. AI drafts of report card comments from the live card, for the whole class or up to 60 chosen students. Nothing is saved: edit and save with `PUT .../report-cards/{term}/comments`. Refused once results are released; 30 runs an hour per person |

- Only first names and figures go to the model, never surnames or ids. Drafts come in batches of
  eight, four at a time; a batch that fails comes back with `draft: null` to retry.

## External examinations (WAEC, NECO, NABTEB, JAMB, BECE)

`external_exams:manage` (director, school admin, principals and head teachers, within their
section) runs these; students and their guardians see their own entries and results.

| Method | Path | Who and what |
|---|---|---|
| GET, POST | `/api/v1/external-exams/bodies`, PATCH `/bodies/{id}` | Exam bodies. WAEC, NECO, NABTEB, JAMB and BECE are added at first use; add others (Cambridge, state boards) by code |
| GET, POST | `/api/v1/external-exams?year` | Sittings: body, name, year, grading (`nine_point` A1-F9, `bece` A/C/P/F, `score_100`), eligible levels, subjects per candidate, required credit subject codes and how many credits count, registration deadline |
| GET, PATCH | `/api/v1/external-exams/{id}` | One sitting with every entry, its results and the headline figure (candidates with the credits needed including the required subjects, for example five including English and Mathematics), plus sat and credits per subject. `open_registration: false` closes registration |
| POST | `/api/v1/external-exams/{id}/entries` | Enter a student with their subjects (subjects they take at school this session, at an eligible level) and optional candidate number (unique in the sitting) |
| PATCH | `/api/v1/external-exams/entries/{id}` | Change subjects, set or clear the candidate number (allowed after registration closes), withdraw |
| POST | `/api/v1/external-exams/{id}/results` | Record or import results as rows of candidate number, subject code and grade. All or nothing; a bad row is named by number |
| GET | `/api/v1/external-exams/students/{id}` | A student's entries and results (the student, their guardians, exam managers) |

## People's records and students without email

| Method | Path | Who and what |
|---|---|---|
| GET | `/api/v1/people/{user_id}` | The record: admission number, gender, date of birth, phone, address. Yourself, your child, or people you manage (`users:read`, or `students:read` for students, within your section) |
| PATCH | `/api/v1/people/{user_id}` | Change only the fields sent (`null` clears one). `users:update`, or `students:update` for students; people change their own phone and address. Phones become international (`0803...` to `+234803...`). Only students have admission numbers and only students' email can be changed here |
| POST | `/api/v1/people/students` | `users:create`: add a student with or without an email. Admission number typed, or issued in the school's pattern. Returns a one-time password to hand over (never shown again) |
| POST | `/api/v1/people/students/{id}/password-reset` | `users:update`: a new one-time password for a student; their sessions end at once |
| GET, PATCH | `/api/v1/people/admission-settings` | `organization_settings:configure`: the pattern for issued numbers (prefix up to 8 letters or digits, year `full`, `short` or `none`, separator `/`, `-` or none, 3 to 6 digits, restart yearly or run on) and `next_sequence` to continue from a number already in use. Shows the next number |

- Students without an email sign in with their admission number (any case). Everyone else needs
  an email, enforced in the database; a student must get an email before taking a staff or parent
  role. `GET /users?q=` also finds people by exact admission number.
- Issued numbers use the start year of the current session (January admissions for 2026/2027
  get 2026). Numbers typed by hand that match the pattern are skipped, never reissued, and numbers
  already given never change when the pattern does.
- Passwords from the old system (scrypt, written by its Node service) still work, and are replaced
  with Argon2id at the first sign-in.

## Bringing a school over from the old system

```bash
# The school must exist here first (registered and verified). Dry run, then save:
MASMS_LEGACY_DSN=postgresql://reader@old-host/school_db \
  uv run python -m app.presentation.cli legacy-import --school greenfield
MASMS_LEGACY_DSN=... uv run python -m app.presentation.cli legacy-import --school greenfield --commit
```

- Reads the old school's database in one read-only `REPEATABLE READ` snapshot; nothing is written
  there. The connection string comes from `MASMS_LEGACY_DSN` or a prompt, never the command line,
  and is shown without its password in errors. Use a read-only database user.
- Brings over people, sessions and terms, classes, subjects (with their classes and teachers),
  class lists (into the current session), parent links, attendance, approved report cards
  (as historical results on each student's academic record, linked to the term and subjects here
  so a mid-session move keeps the cumulative average whole; live report cards are only ones this
  system released) and each student's fee balance (one "brought forward" invoice for what they
  owed, or credit for money held, both against the `balances_forward` ledger account so they never
  count as this year's income or cash; voiding or reversing one goes back the same way).
  Balances match the old system's own debtors list: it kept scholarships and refunds beside
  invoices without netting them, so the report lists each active scholarship (to set up again
  here) and each student's completed refunds (to check) instead. People already here are
  matched by email. Old passwords keep working; anyone without one is left pending for an invite.
  Archived people come over disabled.
- Without `--commit` everything is checked and the JSON report printed, then rolled back. The
  run is one transaction: it saves all or nothing. Exit code 1 if any row was rejected.
- `legacy_id_map` remembers which old id became which new one, so the command can be run again
  (after fixing old data, or just before cutover) and only brings over what's new.
- What can't be mapped (unknown roles or levels, unreadable dates, attendance outside every
  session) is listed with the reason instead of guessed. The run is audited as
  `migration.school_imported` with counts only.
- The step-by-step plan for a school's move, with checks and rollback:
  [docs/cutover-runbook.md](docs/cutover-runbook.md).
