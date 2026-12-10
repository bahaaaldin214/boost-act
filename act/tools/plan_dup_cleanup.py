"""Plan (and optionally apply) quarantine of duplicate staged sessions.

Usage:
    python -m act.tools.plan_dup_cleanup --root <dir> [--manifest data.json]
        --plan-out plan.csv [--derivatives-root <out>/derivatives/GGIR-3.2.6]
        [--subjects 8005,8030] [--resume] [--full-hash]
        [--manifest-out corrected.json]
        [--apply --i-have-lab-approval] [--include-derivatives]

Default is a DRY RUN: the plan CSV is written and nothing is moved.
Group members are always fingerprinted (size alone is not enough to act), but
only members of same-size groups are read.

Actions (plan column "action"):
  keep                    only copy, group original, or size-equal-but-different
  quarantine              identical copy of a kept session (lowest manifest-known
                          ses is kept; lowest ses with note no_manifest_member
                          if none is known); loose flat file identical to a
                          staged session (loose_duplicate); ._ file (appledouble)
  review                  loose flat file with unique content (possibly an
                          unstaged recording; never moved)
  review_manifest_conflict  identical group where >1 member is a manifest record
                          (never moved; --full-hash adds a full sha256 note)

--apply needs --i-have-lab-approval, otherwise exit 2 and nothing moves.
Quarantined items are MOVED (never deleted) to
<parent of root>/_quarantine_dupes_<YYYY-MM-DD>/<root basename>/<relative path>
and are re-fingerprinted against the keeper right before moving. Existing
destinations are never overwritten (any collision aborts before moving anything).
Derivative dirs (<derivatives-root>/sub-X/accel/ses-N, as written by
act/core/acc_new.R) are listed in the plan and moved only with
--include-derivatives, and only if their session moved in this run.

The plan CSV is written per subject; <plan>.done lists finished subjects so
--resume can skip them (a partially written subject is redone).

The input manifest is NEVER modified. --manifest-out writes a corrected COPY
without the records of quarantined sessions (dry run: what apply would
produce). Session numbers are not renumbered. Reconciling the real manifest
(--reconcile-manifest-only / --rebuild-manifest-only, docs/cli.md) is a separate
owner step. Exit codes: 0 ok, 2 usage/IO error or refused/failed apply.
"""
from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import json
import os
import shutil
import sys

from act.tools import audit_duplicates as ad
from act.utils.fingerprint import file_fingerprint, fingerprints_match

PLAN_COLUMNS = ["subject", "ses", "path", "action", "reason", "group_id", "keep_ses",
                "derivative_paths", "note"]
APPLIED_COLUMNS = ["subject", "ses", "kind", "src", "dest", "status", "detail"]
FILE_REASONS = ("loose_duplicate", "appledouble")


def is_file_row(p):
    return str(p["reason"]).startswith(FILE_REASONS)


def derivative_dirs(derivatives_root, sid, ses, listing=None):
    """Existing <deriv>/sub-X/accel/ses-N dir as a list (layout from acc_new.R).

    ``listing`` = names in <deriv>/sub-X/accel (one listdir per subject).
    """
    if not derivatives_root:
        return []
    accel = os.path.join(derivatives_root, f"sub-{sid}", "accel")
    if listing is None:
        listing = _listing(derivatives_root, sid)
    name = f"ses-{ses}"
    return [os.path.join(accel, name)] if name in listing else []


def _listing(derivatives_root, sid):
    if not derivatives_root:
        return set()
    try:
        return set(os.listdir(os.path.join(derivatives_root, f"sub-{sid}", "accel")))
    except OSError:
        return set()


def full_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _prow(sid, ses, path, action, reason, group_id="", keep_ses="", deriv="", note=""):
    return {"subject": sid, "ses": ses, "path": path, "action": action, "reason": reason,
            "group_id": group_id, "keep_ses": keep_ses, "derivative_paths": deriv, "note": note}


def plan_subject(root, sub_dir, index=None, derivatives_root=None, edge_bytes=None,
                 full_hash=False, progress=None):
    sid = ad._sub_id(sub_dir)
    scan = ad.scan_subject(root, sub_dir)
    fp_cache = {}
    rows = ad.audit_subject(root, sub_dir, index, fingerprint=True, edge_bytes=edge_bytes,
                            use_cache=False, scan=scan, progress=progress, fp_cache=fp_cache)
    listing = _listing(derivatives_root, sid)

    def deriv(ses):
        return ";".join(derivative_dirs(derivatives_root, sid, ses, listing))

    sessions = scan["sessions"]
    plan = []
    grouped = set()
    orig_of = {}
    groups = {}
    for r in rows:
        if r["issue"] == "duplicate_content":
            groups.setdefault(r["group_id"], []).append(r)

    for gid, members in groups.items():
        known = [m["ses"] for m in members if m["in_manifest"] is True]
        no_known = not known
        keeper = members[0]["original_ses"]
        if len(known) > 1:
            note_by = {}
            identical = ""
            if full_hash:
                hashes = {}
                for i, m in enumerate(members, 1):
                    if progress:
                        progress(f"[{i}/{len(members)}] full-hash sub-{sid} ses-{m['ses']} "
                                 f"({ad.human_size(m['size'])})")
                    hashes[m["ses"]] = full_sha256(m["path"])
                identical = "yes" if len(set(hashes.values())) == 1 else "no"
                note_by = {s: f"full_sha256={h};full_content_identical={identical}" for s, h in hashes.items()}
            for m in members:
                grouped.add(m["ses"])
                orig_of[m["ses"]] = keeper
                plan.append(_prow(sid, m["ses"], m["path"], "review_manifest_conflict",
                                  "multiple_manifest_records:ses " + ",".join(str(k) for k in sorted(known)),
                                  gid, "", deriv(m["ses"]),
                                  note_by.get(m["ses"], "head_tail_match_only;use --full-hash to confirm")))
            continue
        for m in members:
            ses = m["ses"]
            grouped.add(ses)
            orig_of[ses] = keeper
            suffix = ";no_manifest_member" if no_known else ""
            if ses == keeper:
                plan.append(_prow(sid, ses, m["path"], "keep", "original_of_duplicate_group" + suffix,
                                  gid, keeper, deriv(ses)))
            else:
                plan.append(_prow(sid, ses, m["path"], "quarantine", f"identical_to_ses-{keeper}" + suffix,
                                  gid, keeper, deriv(ses)))

    for r in rows:
        if r["issue"] == "size_equal_content_differs":
            grouped.add(r["ses"])
            plan.append(_prow(sid, r["ses"], r["path"], "keep", "size_equal_content_differs",
                              "", r["ses"], deriv(r["ses"]), r["note"]))
        elif r["issue"] == "appledouble_file":
            plan.append(_prow(sid, "", r["path"], "quarantine", "appledouble"))
        elif r["issue"] == "loose_flat_file":
            plan.append(_loose_row(sid, r, sessions, fp_cache, orig_of, index, edge_bytes, progress))

    for ses, info in sorted(sessions.items()):
        if ses not in grouped:
            plan.append(_prow(sid, ses, info["dir"], "keep", "only_copy", "", ses, deriv(ses)))
    plan.sort(key=lambda p: (int(p["ses"]) if str(p["ses"]).isdigit() else 10 ** 9, p["path"]))
    return plan


def _loose_row(sid, r, sessions, fp_cache, orig_of, index, edge_bytes, progress):
    path, size = r["path"], r["size"]
    mruns = index.get(sid, {}) if index is not None else {}
    cands = sorted((s for s, i in sessions.items() if i.get("size") == size and size),
                   key=lambda s: (s not in mruns, s))
    if cands:
        if progress:
            progress(f"[loose] fingerprint {os.path.basename(path)} ({ad.human_size(size)})")
        loose_fp = file_fingerprint(path, edge_bytes=edge_bytes)
        for ses in cands:
            csv_path = sessions[ses]["csvs"][0]
            fp = fp_cache.get(csv_path)
            if fp is None:
                fp = fp_cache[csv_path] = file_fingerprint(csv_path, edge_bytes=edge_bytes)
            if fingerprints_match(loose_fp, fp):
                keep = orig_of.get(ses, ses)
                return _prow(sid, "", path, "quarantine", "loose_duplicate", "", keep,
                             note=f"identical_to_ses-{keep}")
    return _prow(sid, "", path, "review", "loose_unique_content_possible_unstaged_recording")


def build_plan(root, manifest=None, subjects=None, derivatives_root=None, edge_bytes=None,
               full_hash=False, progress=None, on_subject=None, skip_subjects=()):
    index = ad.manifest_index(manifest) if manifest is not None else None
    plan = []
    for sub_dir in ad.list_subjects(root, subjects):
        sid = ad._sub_id(sub_dir)
        if sid in skip_subjects:
            continue
        rows = plan_subject(root, sub_dir, index, derivatives_root, edge_bytes, full_hash, progress)
        plan.extend(rows)
        if on_subject:
            on_subject(sid, rows)
    return plan


def read_plan(path):
    with open(path, newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    for r in rows:
        for k in ("ses", "keep_ses"):
            if str(r.get(k, "")).isdigit():
                r[k] = int(r[k])
        for k in PLAN_COLUMNS:
            r.setdefault(k, "")
    return rows


def quarantine_root(root, today=None):
    today = today or datetime.date.today()
    real = os.path.realpath(root)
    return os.path.join(os.path.dirname(real), f"_quarantine_dupes_{today.isoformat()}")


def session_csv(root, sid, ses):
    d = os.path.join(root, f"sub-{sid}", "accel", f"ses-{ses}")
    try:
        names = [n for n in os.listdir(d) if n.lower().endswith(".csv") and not n.startswith("._")]
    except OSError:
        return None
    return os.path.join(d, names[0]) if len(names) == 1 else None


def apply_plan(root, plan, derivatives_root=None, include_derivatives=False, today=None, edge_bytes=None):
    """Move quarantine rows. Returns (log_rows, ok). Never deletes."""
    qroot = quarantine_root(root, today)
    abs_root = os.path.abspath(root)
    base = os.path.basename(os.path.realpath(root))
    items = []  # (plan row, kind, src, dest)
    for p in plan:
        if p["action"] != "quarantine":
            continue
        sid, ses = p["subject"], p["ses"]
        if is_file_row(p):
            rel = os.path.relpath(os.path.abspath(p["path"]), abs_root)
            items.append((p, "file", p["path"], os.path.join(qroot, base, rel)))
            continue
        src = os.path.dirname(p["path"])
        items.append((p, "session", src, os.path.join(qroot, base, f"sub-{sid}", "accel", f"ses-{ses}")))
        if include_derivatives and p["derivative_paths"]:
            dbase = os.path.basename(os.path.realpath(derivatives_root))
            for d in p["derivative_paths"].split(";"):
                rel = os.path.relpath(os.path.realpath(d), os.path.realpath(derivatives_root))
                items.append((p, "derivative", d, os.path.join(qroot, "derivatives", dbase, rel)))
    order = {"session": 0, "derivative": 1, "file": 2}
    items.sort(key=lambda i: order[i[1]])
    session_srcs = [os.path.abspath(i[2]) for i in items if i[1] == "session"]

    def covered(src):
        a = os.path.abspath(src)
        return any(a == s or a.startswith(s + os.sep) for s in session_srcs)

    log = []
    clash = [i for i in items if not (i[1] == "file" and covered(i[2])) and os.path.lexists(i[3])]
    if clash:
        for p, kind, src, dest in clash:
            log.append({"subject": p["subject"], "ses": p["ses"], "kind": kind, "src": src,
                        "dest": dest, "status": "refused_dest_exists", "detail": "nothing moved"})
        return log, False
    ok = True
    keeper_cache = {}
    moved_sessions = set()
    for p, kind, src, dest in items:
        row = {"subject": p["subject"], "ses": p["ses"], "kind": kind, "src": src, "dest": dest,
               "status": "", "detail": ""}
        try:
            if kind == "derivative" and (p["subject"], p["ses"]) not in moved_sessions:
                row["status"] = "skipped_session_not_moved"
                ok = False
                log.append(row)
                continue
            if kind == "file" and covered(src):
                moved = any(os.path.abspath(src).startswith(os.path.abspath(
                    os.path.join(root, f"sub-{k[0]}", "accel", f"ses-{k[1]}")) + os.sep) for k in moved_sessions)
                row["status"] = "covered_by_session_move" if moved else "skipped_session_not_moved"
                log.append(row)
                continue
            if kind == "session" or (kind == "file" and p["reason"] == "loose_duplicate"):
                keeper = session_csv(root, p["subject"], p["keep_ses"])
                if keeper is None:
                    row["status"] = "skipped_keeper_missing"
                    ok = False
                    log.append(row)
                    continue
                if keeper not in keeper_cache:
                    keeper_cache[keeper] = file_fingerprint(keeper, edge_bytes=edge_bytes)
                mine = p["path"] if kind == "file" else p["path"]
                if not fingerprints_match(keeper_cache[keeper], file_fingerprint(mine, edge_bytes=edge_bytes)):
                    row["status"] = "skipped_fingerprint_mismatch"
                    ok = False
                    log.append(row)
                    continue
            if not os.path.lexists(src):
                row["status"] = "skipped_src_missing"
                log.append(row)
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.move(src, dest)
            row["status"] = "moved"
            if kind == "session":
                moved_sessions.add((p["subject"], p["ses"]))
        except (OSError, RuntimeError) as exc:
            row["status"] = "error"
            row["detail"] = str(exc)
            ok = False
        log.append(row)
    return log, ok


def corrected_manifest(manifest, removals):
    """Copy of manifest without records whose (subject, run) is in removals."""
    out = {}
    for subject, records in manifest.items():
        keep = []
        for rec in records:
            try:
                run = int(rec.get("run"))
            except (TypeError, ValueError):
                run = None
            if run is not None and (ad._sub_id(subject), run) in removals:
                continue
            keep.append(rec)
        out[subject] = keep
    return out


def write_manifest(manifest, path):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=2, default=str)
        handle.write("\n")


def build_parser():
    p = argparse.ArgumentParser(
        prog="python -m act.tools.plan_dup_cleanup",
        description="Plan quarantine of duplicate sessions (dry run by default). --apply requires "
                    "--i-have-lab-approval. Moves, never deletes. Never edits the input manifest "
                    "(--manifest-out writes a corrected copy); reconcile the real one separately "
                    "(docs/cli.md).")
    p.add_argument("--root", required=True)
    p.add_argument("--manifest")
    p.add_argument("--plan-out", required=True, help="plan CSV path")
    p.add_argument("--subjects", help="comma-separated subject ids")
    p.add_argument("--derivatives-root", help="e.g. <out>/derivatives/GGIR-3.2.6")
    p.add_argument("--apply", action="store_true", help="actually move quarantine rows")
    p.add_argument("--i-have-lab-approval", action="store_true", help="required with --apply")
    p.add_argument("--include-derivatives", action="store_true",
                   help="also move derivative session dirs (needs --derivatives-root)")
    p.add_argument("--resume", action="store_true",
                   help="skip subjects already finished in an existing plan CSV (see <plan>.done)")
    p.add_argument("--full-hash", action="store_true",
                   help="full sha256 for manifest-conflict groups (review only)")
    p.add_argument("--manifest-out", help="write corrected manifest COPY here (needs --manifest)")
    return p


def _err(msg):
    print(f"error: {msg}", file=sys.stderr)
    return 2


def main(argv=None):
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    if args.apply and not args.i_have_lab_approval:
        return _err("--apply requires --i-have-lab-approval; nothing moved")
    if args.include_derivatives and not args.derivatives_root:
        return _err("--include-derivatives needs --derivatives-root")
    if args.manifest_out:
        if not args.manifest:
            return _err("--manifest-out needs --manifest")
        if os.path.realpath(args.manifest_out) == os.path.realpath(args.manifest):
            return _err("--manifest-out must differ from --manifest (input is never edited)")
    done_path = args.plan_out + ".done"
    progress = lambda m: print(m, file=sys.stderr)  # noqa: E731
    try:
        if not os.path.isdir(args.root):
            raise OSError(f"root is not a directory: {args.root}")
        manifest = ad.load_manifest(args.manifest) if args.manifest else None
        subjects = [s for s in args.subjects.split(",") if s.strip()] if args.subjects else None
        prev, done = [], set()
        if args.resume and os.path.exists(args.plan_out) and os.path.exists(done_path):
            with open(done_path, encoding="utf-8") as handle:
                done = {line.strip() for line in handle if line.strip()}
            prev = [r for r in read_plan(args.plan_out) if r["subject"] in done]
        with open(args.plan_out, "w", newline="", encoding="utf-8") as plan_f, \
                open(done_path, "w", encoding="utf-8") as done_f:
            writer = csv.DictWriter(plan_f, fieldnames=PLAN_COLUMNS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(prev)
            for sid in sorted(done):
                done_f.write(sid + "\n")
            plan_f.flush()
            done_f.flush()

            def on_subject(sid, rows):
                writer.writerows(rows)
                plan_f.flush()
                done_f.write(sid + "\n")
                done_f.flush()

            new = build_plan(args.root, manifest, subjects, args.derivatives_root, None,
                             args.full_hash, progress, on_subject, skip_subjects=done)
        plan = prev + new
    except (OSError, ValueError) as exc:
        return _err(exc)
    counts = {}
    for p in plan:
        counts[p["action"]] = counts.get(p["action"], 0) + 1
    print("plan: " + " ".join(f"{k}={v}" for k, v in sorted(counts.items())) + f" -> {args.plan_out}")
    unique = [p for p in plan if p["action"] == "review"]
    if unique:
        print(f"WARNING: {len(unique)} loose file(s) with UNIQUE content (possible unstaged recordings); "
              "review manually, never moved:")
        for p in unique:
            print(f"  {p['path']}")
    conflicts = [p for p in plan if p["action"] == "review_manifest_conflict"]
    if conflicts:
        print(f"WARNING: {len(conflicts)} session(s) in groups with multiple manifest records "
              "(review_manifest_conflict); never moved.")

    removals = set()
    if not args.apply:
        print("dry run: nothing moved")
        code = 0
        removals = {(p["subject"], int(p["ses"])) for p in plan
                    if p["action"] == "quarantine" and not is_file_row(p)}
    else:
        log, ok = apply_plan(args.root, plan, args.derivatives_root, args.include_derivatives)
        log_path = os.path.splitext(args.plan_out)[0] + ".applied.csv"
        try:
            ad.write_csv(log, log_path, APPLIED_COLUMNS)
        except OSError as exc:
            return _err(exc)
        removals = {(r["subject"], int(r["ses"])) for r in log
                    if r["kind"] == "session" and r["status"] == "moved"}
        moved = sum(1 for r in log if r["status"] == "moved")
        print(f"applied: moved={moved} of {len(log)} -> {log_path}")
        code = 0 if ok else 2
    if args.manifest_out:
        try:
            fixed = corrected_manifest(manifest, removals)
            write_manifest(fixed, args.manifest_out)
        except OSError as exc:
            return _err(exc)
        n = sum(len(v) for v in manifest.values()) - sum(len(v) for v in fixed.values())
        verb = "would remove" if not args.apply else "removed"
        print(f"manifest copy ({verb} {n} record(s)) -> {args.manifest_out}")
    return code


if __name__ == "__main__":
    sys.exit(main())
