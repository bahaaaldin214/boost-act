"""Read-only audit for duplicate staged accelerometer sessions.

Usage:
    python -m act.tools.audit_duplicates --root <dir> [--manifest data.json]
        [--out audit.csv] [--fingerprint] [--subjects 8005,8030]

Layout audited: <root>/sub-XXXX/accel/ses-N/sub-XXXX_ses-N_accel.csv

Default mode only stats files (size). Bytes are read only with --fingerprint,
and then only for files that share a size with another session of the same
subject. A manifest-cached fingerprint is reused when its size matches.

Manifest records are matched to disk by (subject_id, run == ses number); the
manifest's absolute file_path is ignored because it may be on another mount.

Exit codes:
    0  no duplicate group found (loose / ._ / missing-session findings alone
       are reported but still exit 0)
    1  at least one duplicate group (same size, or same fingerprint with
       --fingerprint) with more than one member
    2  usage or IO error
"""
from __future__ import annotations

import argparse
import ast
import csv
import json
import os
import re
import sys
from collections import defaultdict

from act.utils.fingerprint import FINGERPRINT_ALGO, file_fingerprint

COLUMNS = [
    "subject", "issue", "ses", "path", "size", "fingerprint",
    "group_id", "original_ses", "in_manifest", "note",
]
DUP_ISSUES = ("duplicate_content", "duplicate_size_only")
SES_RE = re.compile(r"^ses-(\d+)$")


def _sub_id(name):
    return str(name).strip().replace("sub-", "", 1)


def _coerce_records(value):
    """List of record dicts from a list, or a JSON / Python-repr string of one."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            try:
                value = ast.literal_eval(value)
            except (ValueError, SyntaxError):
                return []
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    return [r for r in value if isinstance(r, dict)]


def load_manifest(path):
    """Load a manifest into {subject: [record dicts]}.

    Accepts dict-of-lists (production res/data.json) and dict whose values are
    JSON or Python-repr strings of lists (repo act/res/data.json). Raises
    ValueError when no record parses at all.
    """
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("manifest must be a JSON object keyed by subject id")
    out = {str(k): _coerce_records(v) for k, v in data.items()}
    if not any(out.values()):
        raise ValueError(f"manifest {path} has zero parsable records (check its format)")
    return out


def manifest_index(manifest):
    """{subject_id: {ses_int: [records]}} keyed by record 'run'."""
    index = defaultdict(lambda: defaultdict(list))
    for subject, records in (manifest or {}).items():
        for record in records or []:
            try:
                run = int(record.get("run"))
            except (TypeError, ValueError, AttributeError):
                continue
            index[_sub_id(subject)][run].append(record)
    return index


def list_subjects(root, subjects=None):
    wanted = {_sub_id(s) for s in subjects} if subjects else None
    names = []
    for entry in sorted(os.listdir(root)):
        if not entry.startswith("sub-") or not os.path.isdir(os.path.join(root, entry)):
            continue
        if wanted is not None and _sub_id(entry) not in wanted:
            continue
        names.append(entry)
    return names


def scan_subject(root, sub_dir):
    """Single stat-only pass. Returns {"sessions": {ses: info}, "loose": [...], "dots": [...]}."""
    accel = os.path.join(root, sub_dir, "accel")
    result = {"sessions": {}, "loose": [], "dots": []}
    if not os.path.isdir(accel):
        return result
    with os.scandir(accel) as it:
        entries = sorted(it, key=lambda e: e.name)
    for entry in entries:
        match = SES_RE.match(entry.name)
        if match and entry.is_dir():
            csvs = []
            subdirs = []
            with os.scandir(entry.path) as inner:
                for item in sorted(inner, key=lambda e: e.name):
                    if item.is_dir():
                        subdirs.append(item.path)
                    elif item.name.startswith("._"):
                        result["dots"].append(item.path)
                    elif item.name.lower().endswith(".csv"):
                        csvs.append(item.path)
            for sd in subdirs:  # rare: nested dirs, look for ._ files only
                for dirpath, _d, files in os.walk(sd):
                    result["dots"].extend(os.path.join(dirpath, n) for n in sorted(files) if n.startswith("._"))
            info = {"dir": entry.path, "csvs": csvs}
            if len(csvs) == 1:
                info["size"] = os.path.getsize(csvs[0])
            result["sessions"][int(match.group(1))] = info
        elif entry.is_dir():
            for dirpath, _d, files in os.walk(entry.path):
                result["dots"].extend(os.path.join(dirpath, n) for n in sorted(files) if n.startswith("._"))
        elif entry.name.startswith("._"):
            result["dots"].append(entry.path)
        else:
            result["loose"].append(entry.path)
    return result


def human_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024.0


def _cached_fp(records, size):
    for record in records:
        fp = record.get("fingerprint")
        if (isinstance(fp, dict) and fp.get("size") == size
                and fp.get("head_tail_sha256") and fp.get("algo", FINGERPRINT_ALGO) == FINGERPRINT_ALGO):
            return fp
    return None


def _row(subject, issue, **kw):
    row = {c: "" for c in COLUMNS}
    row.update(subject=subject, issue=issue)
    row.update(kw)
    return row


def audit_subject(root, sub_dir, index=None, fingerprint=False, edge_bytes=None, use_cache=True,
                  scan=None, progress=None, fp_cache=None):
    """Findings for one subject. ``index`` = manifest_index(...) or None.

    ``fp_cache`` ({csv path: fingerprint dict}) is filled so callers can reuse
    fingerprints; ``progress`` is called with one message per file read.
    """
    rows = []
    sid = _sub_id(sub_dir)
    if scan is None:
        scan = scan_subject(root, sub_dir)
    if fp_cache is None:
        fp_cache = {}
    sessions = scan["sessions"]
    mruns = index.get(sid, {}) if index is not None else None

    def in_m(ses):
        return None if mruns is None else (ses in mruns)

    for path in scan["loose"]:
        rows.append(_row(sid, "loose_flat_file", path=path, size=os.path.getsize(path),
                         note="flat-layout file directly under accel/"))
    for path in scan["dots"]:
        rows.append(_row(sid, "appledouble_file", path=path, size=os.path.getsize(path),
                         note="macOS resource file"))

    eligible = {}
    for ses, info in sorted(sessions.items()):
        n = len(info["csvs"])
        if n == 0:
            rows.append(_row(sid, "ses_no_csv", ses=ses, path=info["dir"], in_manifest=in_m(ses)))
        elif n > 1:
            rows.append(_row(sid, "ses_multiple_csv", ses=ses, path=info["dir"],
                             in_manifest=in_m(ses), note=";".join(os.path.basename(c) for c in info["csvs"])))
        elif info["size"] == 0:
            rows.append(_row(sid, "empty_csv", ses=ses, path=info["csvs"][0], size=0, in_manifest=in_m(ses)))
        else:
            eligible[ses] = info["size"]
        if mruns is not None and ses not in mruns:
            rows.append(_row(sid, "ses_not_in_manifest", ses=ses, path=info["dir"],
                             size=info.get("size", ""), in_manifest=False))
    if mruns is not None:
        for run in sorted(mruns):
            if run not in sessions:
                rows.append(_row(sid, "manifest_ses_missing_on_disk", ses=run,
                                 path=os.path.join(root, sub_dir, "accel", f"ses-{run}"),
                                 in_manifest=True))

    by_size = defaultdict(list)
    for ses, size in eligible.items():
        by_size[size].append(ses)
    total = sum(len(m) for m in by_size.values() if len(m) > 1) if fingerprint else 0
    done = 0
    gnum = 0
    for size, members in sorted(by_size.items(), key=lambda kv: min(kv[1])):
        if len(members) < 2:
            continue
        members.sort()
        fps = {}
        if fingerprint:
            for ses in members:
                csv_path = sessions[ses]["csvs"][0]
                done += 1
                fp = _cached_fp(mruns.get(ses, []), size) if (use_cache and mruns) else None
                if fp is None:
                    fp = fp_cache.get(csv_path)
                if fp is None:
                    if progress:
                        progress(f"[{done}/{total}] fingerprint sub-{sid} ses-{ses} ({human_size(size)})")
                    fp = file_fingerprint(csv_path, edge_bytes=edge_bytes)
                fp_cache[csv_path] = fp
                fps[ses] = fp
            parts = defaultdict(list)
            for ses in members:
                parts[fps[ses]["head_tail_sha256"]].append(ses)
            partitions = sorted(parts.values(), key=min)
            issue = "duplicate_content"
        else:
            partitions = [members]
            issue = "duplicate_size_only"
        for part in partitions:
            if len(part) < 2:
                ses = part[0]
                rows.append(_row(sid, "size_equal_content_differs", ses=ses,
                                 path=sessions[ses]["csvs"][0], size=size,
                                 fingerprint=fps[ses]["head_tail_sha256"], in_manifest=in_m(ses),
                                 note="same size as ses " + ",".join(str(m) for m in members if m != ses)))
                continue
            gnum += 1
            known = [s for s in part if mruns is not None and s in mruns]
            original = min(known) if known else min(part)
            gnote = "" if known else "no_manifest_member"
            for ses in part:
                note = "original" if ses == original else f"copy_of_ses-{original}"
                if gnote:
                    note += ";" + gnote
                if not fingerprint:
                    note += ";suspected_size_only"
                rows.append(_row(sid, issue, ses=ses, path=sessions[ses]["csvs"][0], size=size,
                                 fingerprint=fps[ses]["head_tail_sha256"] if fingerprint else "",
                                 group_id=f"{sid}-g{gnum}", original_ses=original,
                                 in_manifest=in_m(ses), note=note))
    return rows


def audit(root, manifest=None, fingerprint=False, subjects=None, edge_bytes=None, use_cache=True, progress=None):
    """Return a list of finding dicts (keys = COLUMNS). Never writes."""
    index = manifest_index(manifest) if manifest is not None else None
    rows = []
    for sub_dir in list_subjects(root, subjects):
        rows.extend(audit_subject(root, sub_dir, index, fingerprint, edge_bytes, use_cache, progress=progress))
    return rows


def write_csv(rows, path, columns=COLUMNS):
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            out = dict(row)
            if "in_manifest" in out and isinstance(out["in_manifest"], bool):
                out["in_manifest"] = "yes" if out["in_manifest"] else "no"
            elif out.get("in_manifest") is None:
                out["in_manifest"] = ""
            writer.writerow(out)


def summarize(rows, scanned):
    dup = [r for r in rows if r["issue"] in DUP_ISSUES]
    copies = [r for r in dup if r["ses"] != r["original_ses"]]
    return {
        "subjects_scanned": scanned,
        "subjects_with_dup_groups": len({r["subject"] for r in dup}),
        "dup_groups": len({r["group_id"] for r in dup}),
        "dup_sessions": len(copies),
        "other_findings": len(rows) - len(dup),
    }


def build_parser():
    p = argparse.ArgumentParser(
        prog="python -m act.tools.audit_duplicates",
        description="Read-only audit for duplicate staged sessions. Exit 0 = no duplicate "
                    "groups (loose/._/missing-session findings are reported but alone still "
                    "exit 0); 1 = duplicate group(s) found; 2 = usage/IO error.")
    p.add_argument("--root", required=True, help="staged root, e.g. act-int-ready")
    p.add_argument("--manifest", help="data.json (matched by subject + run == ses)")
    p.add_argument("--out", help="write findings CSV here")
    p.add_argument("--fingerprint", action="store_true",
                   help="read head/tail bytes of same-size files to confirm content")
    p.add_argument("--subjects", help="comma-separated subject ids, e.g. 8005,8030")
    return p


def main(argv=None):
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    try:
        if not os.path.isdir(args.root):
            raise OSError(f"root is not a directory: {args.root}")
        manifest = load_manifest(args.manifest) if args.manifest else None
        subjects = [s for s in args.subjects.split(",") if s.strip()] if args.subjects else None
        scanned = len(list_subjects(args.root, subjects))
        rows = audit(args.root, manifest, args.fingerprint, subjects,
                     progress=(lambda m: print(m, file=sys.stderr)) if args.fingerprint else None)
        if args.out:
            write_csv(rows, args.out)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    s = summarize(rows, scanned)
    mode = "fingerprint" if args.fingerprint else "size_only (suspected)"
    print(f"mode={mode} subjects_scanned={s['subjects_scanned']} "
          f"subjects_with_dup_groups={s['subjects_with_dup_groups']} "
          f"dup_groups={s['dup_groups']} dup_sessions={s['dup_sessions']} "
          f"other_findings={s['other_findings']}")
    return 1 if s["dup_groups"] else 0


if __name__ == "__main__":
    sys.exit(main())
