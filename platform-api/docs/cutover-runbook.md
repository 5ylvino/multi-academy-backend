# Moving a school from the old system: cutover runbook

One school at a time. The old system keeps one Postgres database per school; the new platform
keeps every school in one database, isolated by row-level security. `legacy-import` copies one
old school database into its school here. It never writes to the old database, runs as a dry run
unless told `--commit`, saves all or nothing, and can be run again: anything already brought over
is skipped (the `legacy_id_map` table remembers which old record became which new one).

## What comes over

| Old system | Here | Notes |
|---|---|---|
| Users | School accounts | Matched by email to accounts already here. Old roles mapped (`teacher` to subject teacher, `admin` to school admin, `accountant` to bursar, `owner`/`proprietor` to director); roles with no equivalent are listed and dropped, and someone with no known role is left out. Old scrypt passwords keep working and are upgraded at first sign-in; anyone without one is left *pending* (send an invite). Archived or inactive people come over disabled. Admission number, gender and phone go into the person's record. Section staff are placed in the section that holds their old school level |
| Sessions and terms | Sessions and terms | Matched by name and term code. The term marked current there becomes current here if none is set |
| Classes and subjects | Classes and subjects | Matched by code. Class teachers, subject teachers and which classes take a subject come too |
| Class lists | Enrolments in the current session | One class per student (the most recent link) |
| Parent links | Guardian links | |
| Student attendance | Attendance marks | `sick` and `leave` become excused. A mark outside every session is listed and left out |
| Approved report cards | Released report cards, marked "brought over" | Frozen as they were. Positions and class figures are worked out across the class. Old terms count towards cumulative results and end-of-session promotion. **Report cards not approved in the old system are left out** (listed in the report) |
| Fee balances | One opening balance per student | What a student owed (open invoices less what was paid against each, less advance credit) becomes one open invoice, "Balance brought forward from the previous system"; money held for them becomes credit. Both post against the `opening_balances` ledger account, not this year's fee income or cash. Nobody is notified |

Not brought over: invoice and payment history line by line (the old system stays available
read-only for that), staff attendance, timetables, lesson notes, CBT, library, transport, hostel,
clinic and messages. Anything the import can't map is listed with the reason instead of guessed.

## Two weeks before

1. **Create the school here** with the same link name (slug) it should keep, registered with the
   director's email from the old system so the two accounts are matched. Choose every school level
   the old school uses (nursery, primary, secondary), or classes of a missing level are rejected.
2. Set the school's finance settings (currency, due days) before any import that brings balances.
3. Get a **read-only** database user on the old school database. Never use its owner.
4. **Rehearse** on a staging copy of the new platform:

   ```bash
   export MASMS_LEGACY_DSN='postgresql://reader:...@old-host:5432/<school_db>'
   uv run python -m app.presentation.cli legacy-import --school <slug> > dry-run.json
   ```

   The connection string is read from `MASMS_LEGACY_DSN` (or prompted), never typed on the
   command line, and shown without its password in errors. The exit code is 1 when anything was
   rejected.
5. Go through `dry-run.json` with the school:
   - every `rejected` line: fix it in the old system (a bad email, an unknown role or level, a
     missing date), or accept that it stays out;
   - `notes`: people without a usable password (they'll get invites), teachers to assign, people
     whose section must be chosen, and part-paid invoices the old database can't attribute;
   - `report_cards` notes: **approve or finish every term's results in the old system** before
     cutover, or plan to finish that term here;
   - `fee_balances` note: the totals brought forward. The bursar checks them against the old
     system's debtors list. Agree any differences now;
   - `fee_balances` scholarship notes: the old system never applied scholarships to invoices, so
     each active one is listed. The bursar sets them up here (Finance, Scholarships) before the
     first term's billing run so the new bills apply them;
   - `fee_balances` refund notes: completed refunds per student. The old system didn't net them
     into balances either; the bursar confirms each listed student's brought-forward figure.
6. Commit the rehearsal on staging (`--commit`) and have the head, a class teacher, the bursar, a
   parent and a student sign in and check their screens.

## Cutover day

1. Tell the school the old system closes at the agreed time (end of a school day). Put the old
   system in maintenance mode, or revoke its write access, so nothing changes during the import.
2. Take a backup of the new database (point-in-time recovery mark is enough on managed Postgres).
3. Run the dry run once more against the frozen data, check the counts match the rehearsal plus
   any expected changes, then commit:

   ```bash
   uv run python -m app.presentation.cli legacy-import --school <slug> --commit > import.json
   ```

   The run is one transaction: if it fails, nothing is saved; fix and run again.
4. Verify, and keep `import.json` with the cutover record:
   - `source_counts` against `read` for each kind; `rejected` only what the school accepted;
   - trial balance (`GET /api/v1/finance/ledger/trial-balance`) is balanced, `fee_income` is
     unchanged by the import and `opening_balances` equals the agreed totals;
   - three students' statements match their balances in the old system;
   - one released report card per class and term opens and prints;
   - a student signs in with the admission number and old password; a teacher with email and old
     password; the current term is right.
5. Switch the school's web address to the new platform.
6. Send invites to people left pending (`POST /api/v1/users/{id}/invite`) and assign the
   teachers and sections the notes asked for.
7. The import is in the audit trail as `migration.school_imported` with its counts.

## If something is wrong

- **Before switching the address**: restore the backup from step 2 (or delete the school and
  create it again), fix, and repeat. The old system was never written to.
- **A wrong opening balance after cutover**: void the opening invoice with a reason (it reverses
  against opening balances, not income), or reverse the brought-forward credit, then record the
  right amount. Every step is audited.
- **Late changes in the old system** (a report card approved after the export): approve it there
  and run the import again; only what's new comes over. Results for a class and term that already
  has results here are never overwritten (listed in the notes).

## After cutover

Keep the old school database read-only for at least one full session (fee history, disputes,
transcripts), then archive it encrypted and drop it on the date agreed with the school.
