# Duplicate staged sessions

## Real-data findings

INT staging audit: 33 subjects, 42 duplicate groups, 163 duplicate copies. All 163 copies also have wasted GGIR output.

## Cause

- Oct 2025: `Save._next_available_session` (`act/utils/save.py`) gave each incoming record the next free `ses-N` number on every nightly run in `data/act-int-test`, so an already-staged recording was re-staged under a new ses number (e.g. sub-8005 ses-6..17 copy ses-4/ses-5).
- 2026-06-18: a bulk copy of that tree into `act-int-ready` carried the copies (and some flat-layout files directly under `accel/`) along. macOS `._*` files may also exist.
- Consequence: the flat-layout files made `acc_new.R` halt GGIR for the whole study every week (INT since 2026-07-20, OBS since 2026-09-21). Fixed in this branch: `acc_new.R` skips non-`ses-*` files with a WARNING; it also skips already-completed sessions by default (`GGIR_FORCE_RERUN` / `--force_rerun` to override).

## Current guard

- Manifest identity dedupe (existing).
- Content guard `skip_duplicate_content`: fingerprint = size + sha256 of first and last 2 MiB (`act/utils/fingerprint.py`), cached in the manifest record.
- Known limitation: a change confined to the middle of a file with identical size is not detected.

## Audit (read-only)

```bash
python -m act.tools.audit_duplicates --root <.../act-int-ready> --manifest act/res/data.json --out audit.csv
python -m act.tools.audit_duplicates --root <root> --manifest data.json --fingerprint --subjects 8005,8030 --out audit.csv
```

Default only stats files (size); groups are `duplicate_size_only` (suspected). `--fingerprint` reads head/tail bytes of same-size files only (cached manifest fingerprints reused; progress on stderr). Records match by (subject, run == ses), never by `file_path`. `--manifest` accepts the production dict-of-lists form and the repo form whose values are strings of lists; zero parsable records exits 2. Exit codes: 0 no duplicate group (loose / `._` / manifest-mismatch findings alone still exit 0), 1 duplicates found, 2 usage/IO error.

## Clean up (quarantine, never delete)

```bash
# dry run: writes plan.csv, moves nothing
python -m act.tools.plan_dup_cleanup --root <root> --manifest data.json --plan-out plan.csv \
    --derivatives-root <out>/derivatives/GGIR-3.2.6 [--subjects 8005] [--resume] [--full-hash] \
    [--manifest-out data.corrected.json]
# apply, only after lab approval
python -m act.tools.plan_dup_cleanup ... --apply --i-have-lab-approval [--include-derivatives]
```

Plan actions:

- `keep`: only copies, group originals, size-equal-but-different content.
- `quarantine`: identical copies (the lowest manifest-known ses is kept; lowest ses with note `no_manifest_member` if none); a loose flat file identical to a staged session (`loose_duplicate`); `._*` files (`appledouble`).
- `review`: loose flat file with unique content (`loose_unique_content_possible_unstaged_recording`). Possibly an unstaged recording; printed loudly, never moved.
- `review_manifest_conflict`: identical group where more than one member is a manifest record (real case: sub-8018 ses-1 dated 2025-01-21 and ses-2 dated 2025-01-22 share size and head/tail). Never moved. `--full-hash` adds `full_sha256=...;full_content_identical=yes|no` in the note column, still review-only.

Mechanics:

- Always fingerprints, but only same-size group members. The plan CSV is written per subject; `<plan>.done` lists finished subjects, and `--resume` skips them (a partly written subject is redone).
- `--apply` without `--i-have-lab-approval` exits 2 and moves nothing. Fingerprints are re-checked against the keeper before each move (sessions and loose duplicates); existing destinations are never overwritten (any collision aborts before moving).
- Items move to `<parent of root>/_quarantine_dupes_<date>/<root name>/<relative path>`. An applied log CSV is written next to the plan.
- Derivatives (`<derivatives-root>/sub-X/accel/ses-N`, i.e. `session_output_dir` in `act/core/acc_new.R`) are listed in the plan and moved (under `.../derivatives/...`) only with `--include-derivatives`, and only if their session moved in this run.
- The input manifest is never modified. `--manifest-out PATH` writes a corrected COPY (production dict-of-lists JSON) without records of quarantined sessions; in dry run it holds what apply would produce. Session numbers are not renumbered (gaps remain); GGIR derivatives of remaining sessions are unaffected. Since a quarantined copy is by construction not the kept manifest record, the copy usually equals the input.
- Afterwards, owner step: reconcile/rebuild the real manifest (`--reconcile-manifest-only` / `--rebuild-manifest-only`, see [cli.md](cli.md)) and rerun GGIR for affected subjects.

## Open question

Session naming for participants who did an Observational wear before Intervention: INT numbering restarts at 1. The lab prefers the term "wear period". Not decided here.
