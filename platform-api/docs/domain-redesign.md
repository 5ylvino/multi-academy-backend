# Domain redesign: our own model, not the old system's

Status: accepted 30 Nov 2026. Owner's direction: "use what you recommend, not trying to align with
the old version", every feature working end to end. "US standard" means the quality of the
software (engineering, security, reliability, UX), not a US school model: the customers are
Nigerian schools, so the domain fits Nigerian schooling (Nursery, Primary, JSS, SSS, three terms,
CA and exam, WAEC/NECO/JAMB) and stays configurable for British- and American-curriculum
schools in Nigeria.

The rule from now on: **the domain and schema are designed on merit. The legacy importer maps old
data into this model and never shapes it.** No column, enum, default, API field or rule exists
because the old system had it.

## 1. Audit: where the code bent to the old layout

| # | Where | What the old system dictated | Why it's wrong for a modern product |
| --- | --- | --- | --- |
| A1 | `domain/academics/structure.py` `SchoolLevelCode` | Three fixed bands (nursery, primary, secondary) and **no grade levels at all**; classes and subjects hang off a band | Every SIS models grade levels (PK, K, 1-12 or Nursery 1 ... SSS 3) with an order. Without them, promotion can't know the next grade, reports can't group by grade and US schools can't be set up at all |
| A2 | `TermCode` enum | Exactly three terms called first, second, third | US schools run semesters, trimesters or quarters (often quarters inside semesters). Grading periods must be data with an order, not an enum |
| A3 | `domain/assessment/scheme.py` | Score parts per band that must add to 100, at most one exam, default 10/15/15/60 copied from the old system | Modern gradebooks are assignment-based: categories with weights (homework 20%, quizzes 30%, tests 50%), points per assignment, drop-lowest, missing and excused marks |
| A4 | `domain/assessment/results.py` | "Rules carried over from the old system": cumulative = average of earlier term totals; class positions always computed and printed | Grading-period grades come from the gradebook; final grades combine periods by school-set weights. Class rank is optional (most US schools don't publish it) |
| A5 | Report cards only | No transcript, no GPA, no credits | US secondary schools need GPA (weighted and unweighted), credits earned and a cumulative transcript; colleges ask for it |
| A6 | `domain/finance/billing.py` | One invoice per student per term from a "billing run"; scholarships per session applied per term | Billing should follow a fee schedule and **payment plans** (pay in full, by semester, monthly instalments with due dates and late fees) independent of the academic calendar |
| A7 | `InvoiceKind.OPENING`, `PaymentMethod.OPENING_BALANCE` named for the old system | A balance forward is a normal accounting idea; only the wording and the importer coupling are legacy | Keep the concept as `balance_forward`, usable for any school joining mid-year, not only from our old system |
| A8 | `domain/identity/roles.py` | Fixed role names from the old system (bursar, head teacher, assistant head teacher, class teacher, subject teacher) | Roles are permission bundles; titles differ by country. US schools need counselor and registrar roles too. Titles become per-school labels on stable role keys |
| A9 | Imported report cards (`results_routes.py` `imported`, `max_score: "not known on cards from the old system"`) | Old cards were forced into the live report-card table, so the API carries holes only old data has | Prior-school and pre-cutover grades are **historical records** on the transcript (every US SIS has them for transfer students). Live report cards stay clean |
| A10 | Admission number `<year>/<number>` | Old numbering pattern | A per-school student ID pattern, plus optional state/national ID |
| A11 | Attendance statuses present, late, absent, excused; daily class register only; risk thresholds 90%/75% | Old categories | Configurable attendance codes mapped to standard categories (present, tardy, excused absence, unexcused absence, early dismissal, remote); daily and per-period attendance; **chronic absenteeism at 10% of days missed** (US federal definition); same-day absence alerts to families |
| A12 | Insights rules keyed to "the latest released card" and old fail bands | Old report-card shape | Signals from live period grades, missing assignments and attendance categories |

## 2. Features decided on merit

| Feature | Decision | Why |
| --- | --- | --- |
| Fee instalments | **In, as payment plans** | Standard for US private and charter schools; families expect monthly plans with autopay reminders and late fees |
| Absence alerts | **In** | Same-day notification of an unexcused absence is a safety expectation in US schools |
| Virtual classes | **In, as meeting links** on course sections and timetable periods (Zoom, Google Meet, Teams URLs, validated) | Schools already pay for a video tool; building our own video would add cost and risk for no gain |
| WAEC / JAMB results | **In, generalised as standardized test scores** (SAT, ACT, PSAT, AP, state tests, WAEC, NECO, JAMB, IGCSE as configurable test types with subtests) | One feature serves every market; no exam board is hard-coded |
| Class positions on report cards | **Optional, off by default** | Public ranking is discouraged in US schools; schools that want it switch it on |
| Everything else built in Phases 0-5 | Kept | Each passes on merit (ledger, MFA, RLS, audit, safeguarding, clinic, transport, boarding, CBT, library, consent, AI tutor, payroll, documents) |

New compliance items (US standard): FERPA directory-information opt-out per student and parent
access to records (the audit trail already logs record views); COPPA, so the AI tutor needs a
parent's consent for a learner under 13; record retention settings.

## 3. Target model

### Organisation and calendar

- **Grade levels** (`grade_levels`): per school, `code`, `name`, `ordinal`, `section_id`,
  `is_graduating`. Presets: US K-12 (PK, K, 1-12), Nigeria (Creche, Nursery 1-2, Primary 1-6,
  JSS 1-3, SSS 1-3), UK (Reception, Years 1-13). A school edits freely.
- **Sections** keep their meaning (a school's divisions, such as Elementary, Middle, High), but group
  grade levels instead of the three fixed bands.
- **School years** (today's academic sessions) and **grading periods**: `kind` (semester,
  trimester, quarter, term), `sequence`, optional `parent_id` (quarters inside a semester), dates
  inside the year, one current period.

### Courses and rosters

- **Course** (today's subject): code, name, subject area, credits, grade levels, honors/AP weight.
- **Homeroom** (today's class): a grade level's group with a homeroom teacher and capacity, used for
  daily attendance and pastoral care.
- **Course section**: a course taught to a roster in a year, teacher(s), room, meeting link. The
  roster defaults to a homeroom (self-contained classes) and can be set per student (electives).

### Grading

- Grading scales with letter, range and GPA points (unweighted 4.0, honors +0.5, AP +1.0 set per
  course weight).
- Gradebook per course section: categories with weights, assignments with points and due dates,
  scores with missing, excused, late and dropped flags.
- Period grades computed from the gradebook, then posted (teacher submits, leader approves: the
  two-person rule stays). Final grades combine periods and a final exam by school-set weights.
- Report cards are frozen snapshots of posted grades (versioning and withdrawal stay).
- Transcript: final grades, credits attempted and earned, term and cumulative GPA, plus historical
  records (prior schools and pre-cutover data).

### Attendance

- School-set attendance codes mapped to standard categories; daily (homeroom) and per period
  (course section). Chronic-absence flag at 10%; absence alert to guardians the same day.

### Finance

- Fee schedule per grade level and year; **payment plans** with instalments, due dates, late-fee
  rule; invoices per instalment; discounts and financial aid per year applied across instalments;
  balance forward for any school joining mid-year. The ledger, idempotency and two-person rules stay.

### Identity

- Stable role keys with per-school titles; add counselor and registrar.
- Student ID pattern per school, optional state ID.

## 4. Order of work

Each step ships with its migration, domain and API changes, tests, README notes, and the legacy
importer updated to map into it.

1. **R1 Calendar and grade levels**: grade levels with presets, sections over grade levels,
   grading periods replacing fixed terms, promotion by grade order.
2. **R2 Courses and rosters**: courses, homerooms, course sections with rosters and meeting links;
   timetable, CBT and attendance moved onto sections.
3. **R3 Gradebook and grading**: categories, assignments, grading scales with GPA, period and final
   grades, report cards from posted grades, transcripts, optional class rank, historical records.
4. **R4 Attendance**: codes and categories, period attendance, chronic absence, absence alerts.
5. **R5 Finance**: fee schedules, payment plans and instalments, late fees, balance forward.
6. **R6 Identity and compliance**: role titles, counselor and registrar, student ID pattern,
   FERPA directory opt-out, COPPA consent for the AI tutor.
7. **R7 Standardized tests** and insights on the new signals.
8. **R8 Importer and end-to-end verification**: importer maps into the new model only; every route
   exercised against a running server.

Nothing is deployed, so migrations transform the dev schema in place; no production data exists to
preserve.
