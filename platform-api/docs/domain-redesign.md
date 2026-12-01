# Domain redesign: our own model, not the old system's

Status: accepted 30 Nov 2026. Owner's direction: "use what you recommend, not trying to align with
the old version", every feature working end to end.

"US standard" means the **quality of the software** (engineering, security, reliability, UX), not a
US school model. The customers are Nigerian schools, so the domain fits Nigerian schooling
(Creche and Nursery, Primary, JSS, SSS, three terms, continuous assessment and exams,
WAEC/NECO/JAMB) and stays configurable for the British- and American-curriculum schools that also
operate in Nigeria.

The rule from now on: **the domain and schema are designed on merit. The legacy importer maps old
data into this model and never shapes it.** No column, enum, default, API field or rule exists
because the old system had it.

## 1. Audit: where the code bent to the old layout

| # | Where | What the old system dictated | What a well-designed product needs |
| --- | --- | --- | --- |
| A1 | `domain/academics/structure.py` `SchoolLevelCode` | Three fixed bands (nursery, primary, secondary) and **no class levels at all**: a class is only "in secondary" | Each school's ordered list of levels (Creche, Nursery 1-2, Primary 1-6, JSS 1-3, SS 1-3). Promotion needs to know that JSS 3 follows JSS 2; fees, schemes, reports and WAEC entries are per level |
| A2 | `TermCode` enum | Exactly three terms named first, second, third | Three terms stay the default, but the number and names are data, so a school with a different calendar (or a British- or American-curriculum school) works without code changes |
| A3 | `domain/assessment/scheme.py` | Scheme per band; default parts copied from the old system | Scheme per level (or shared by several levels), any number of CA parts and an exam, a school default, and the ability to record several assessments under one CA part |
| A4 | `domain/assessment/results.py` | "Rules carried over from the old system" | Same outcomes Nigerian schools expect (term totals, cumulative third-term average, positions), each rule a school setting with a clear default: whether positions print, how the session average is formed, pass mark |
| A5 | Report cards only | No affective/psychomotor ratings, no record that follows the student | Affective and psychomotor ratings on the card (standard on Nigerian report cards); a cumulative academic record per student for transfers and exam registration |
| A6 | `domain/finance/billing.py` | One invoice per student per term from a billing run, nothing else | Fee schedules per level and term, **instalment plans** (e.g. 60% at resumption, 40% by mid-term) with due dates and optional late fees, sibling and staff-child discounts |
| A7 | `InvoiceKind.OPENING`, `PaymentMethod.OPENING_BALANCE` | Named for the old system | A normal **balance forward**, usable for any student joining with arrears, not only our old system |
| A8 | Imported report cards in the live report-card table (`imported`, `max_score: "not known on cards from the old system"`) | Old cards forced into the live shape, so the API carries holes only old data has | Earlier results (previous school, before cutover) are **historical records** on the student's academic record. Live report cards stay clean |
| A9 | Admission number fixed as `<year>/<number>` | Old numbering | A per-school admission-number pattern (prefix, year, sequence, padding) |
| A10 | Attendance: a once-a-day class register, fixed 90% and 75% thresholds in insights | Old categories | Morning and afternoon sessions (as Nigerian registers are kept), attendance thresholds as settings, **same-day absence alerts** to parents |
| A11 | Insights keyed to "the latest released card" and old fail bands | Old report-card shape | Signals from live score sheets, CBT and attendance, using the school's own grading scale |
| A12 | Subjects tied to one band; every student in a class takes every class subject unless exempted | Old class-subject list | Subjects per level; **subject combinations** for SS (science, arts, commercial and electives) chosen per student, which drive score sheets, timetables and exam registration |

## 2. Features decided on merit

| Feature | Decision | Why |
| --- | --- | --- |
| Fee instalments | **In, as instalment plans** | Most Nigerian schools let parents pay in parts; a plan with due dates beats ad-hoc part payments |
| Absence alerts | **In** | Parents expect to know the same day; it is a safety feature |
| Virtual classes | **In, as meeting links** on timetable periods and classes (Zoom, Google Meet, Teams URLs, validated) | Schools already use these tools; building our own video would add cost and risk for no gain |
| WAEC / NECO / JAMB / BECE | **In, as external examinations**: entries per student and subject, candidate numbers, and results recorded or imported | Every secondary school handles these; the exam bodies are configurable records, not hard-coded |
| Positions on report cards | **Kept, as a setting (on by default)** | Nigerian parents expect them; some schools have stopped publishing them |
| Everything else built in Phases 0-5 | Kept | Each passes on merit (ledger, MFA, RLS, audit, safeguarding, clinic, transport, boarding, CBT, library, consent, AI tutor, payroll, documents) |

Privacy: the **Nigeria Data Protection Act 2023** applies. Children's data needs a parent's or
guardian's consent, so the AI tutor asks a parent's consent before a child's first session; data
subject requests (access, correction) are handled through the audit trail and exports; retention
settings per record type.

## 3. Target model

- **Levels** (`grade_levels`): per school, `code`, `name`, `ordinal`, `stage` (ISCED 0-3: early
  childhood, primary, lower secondary, upper secondary), `section_id`. Default at sign-up: the
  Nigerian list (Creche, Nursery 1-2, Primary 1-6, JSS 1-3, SS 1-3), narrowed to what the school
  teaches. British and American lists are also offered. Schools edit freely.
- **Sections** keep their meaning (e.g. "Nursery and Primary" under a head teacher, "Secondary"
  under a principal) and group levels. Role fit (principal for secondary, head teacher for nursery
  and primary) follows each level's stage.
- **Sessions and terms**: terms are ordered within a session by date (three by default), with
  names the school chooses.
- **Classes** (arms such as JSS 1A) belong to one level. **Subjects** belong to a level; SS students
  carry a subject combination.
- **Assessment**: schemes per level with CA parts and an exam; grading scales per school with
  remarks; results rules as settings; affective and psychomotor ratings; report cards frozen at
  release; historical records for earlier results.
- **Attendance**: morning and afternoon sessions, thresholds as settings, absence alerts.
- **Finance**: fee schedules per level and term, instalment plans, discounts, balance forward. The
  ledger, idempotency and two-person rules stay.
- **External examinations**: exam bodies, entries, candidate numbers, results.

## 4. Order of work

Each step ships with its migration, domain and API changes, tests, README notes, and the legacy
importer updated to map into it.

1. **R1 Levels and terms**: levels with presets (Nigerian default), sections over levels, role fit
   by stage, terms as ordered data, promotion to the next level.
2. **R2 Subjects and combinations** (done): subject combinations for SS students driving score sheets,
   timetables and CBT; meeting links on timetable periods.
3. **R3 Assessment** (done): results rules as settings, affective and psychomotor ratings,
   academic record with historical results. Schemes are already per level since R1. Moving the
   importer's old cards onto historical records is part of R8, because a cutover in mid-session
   needs those earlier terms for the cumulative average, and the importer is reworked there.
4. **R4 Attendance** (done): morning and afternoon sessions, thresholds as settings, absence
   alerts. The insights rules adopt the school's threshold in R7.
5. **R5 Finance** (done): instalment plans applied by the billing run, family and staff-child
   discounts as school rules, balance brought forward as its own invoice kind. Fee schedules are
   the per-level, per-term fee items from R1. Late fees (added after R8, on the owner's go-ahead):
   per school and off by default, flat or a percentage with an optional cap, grace days, charged
   once per overdue invoice as a separate `late_fee` invoice by the hourly worker, and waived by
   voiding that invoice.
6. **R6 Admission numbers, privacy and consent** (done): admission-number pattern per school,
   guardian consent records for the AI tutor (in the app or a paper form, withdrawable with
   erasure), retention settings for tutor conversations and read notifications with an hourly
   purge. Data subject access and correction stay with people's records, the audit trail and
   exports.
7. **R7 External examinations** (done) and insights on the new signals: bodies, sittings, entries,
   results import and the five-credits figure; insights use the school's attendance settings and
   pass mark and read marks entered before release.
8. **R8 Importer and end-to-end verification** (done): importer maps into the new model only (old
   cards become historical records linked to the term and subjects, which the cumulative average
   reads for earlier terms); every route exercised against a running server by
   `tests/e2e/smoke.py`.

Nothing is deployed, so migrations transform the dev schema in place; no production data exists to
preserve.
