"""Cheap content fingerprint for large accelerometer CSVs.

Reading ~1 GB files over the RDSS mount just to compare them is too slow, so
the fingerprint hashes only the first and last ``edge_bytes`` of the file plus
its size.

Known limitation: a change confined to the middle of a file larger than
``2 * edge_bytes`` that keeps the size identical is NOT detected. Real
re-exports of the same recording share header, length, and trailing samples,
so this is accepted as a fast duplicate screen, not a proof of identity.
"""
import hashlib
import os

FINGERPRINT_EDGE_BYTES = 2 * 1024 * 1024
FINGERPRINT_ALGO = "size+sha256(head2MiB+tail2MiB)"


def file_fingerprint(path, edge_bytes=None):
    """Return {"size", "head_tail_sha256", "algo"} for ``path``."""
    edge = FINGERPRINT_EDGE_BYTES if edge_bytes is None else int(edge_bytes)
    size = os.path.getsize(path)
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        if size <= 2 * edge:
            digest.update(handle.read())
        else:
            digest.update(handle.read(edge))
            handle.seek(size - edge)
            digest.update(handle.read(edge))
    return {
        "size": size,
        "head_tail_sha256": digest.hexdigest(),
        "algo": FINGERPRINT_ALGO,
    }


def fingerprints_match(left, right):
    """True when two fingerprint dicts describe the same content."""
    if not left or not right:
        return False
    return (
        left.get("size") == right.get("size")
        and left.get("head_tail_sha256") == right.get("head_tail_sha256")
    )
