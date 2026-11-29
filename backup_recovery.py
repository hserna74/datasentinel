"""Isolated, non-destructive recovery drills for manifest-backed backups."""
import os
import shutil
import tempfile
from datetime import datetime

from backup import calculate_crc32
from database import connect_db


MAX_DRILL_FILES = 25
MAX_DRILL_BYTES = 256 * 1024 * 1024


def run_recovery_drill(db_path, max_files=25):
    """Copy a bounded sample of backup files into a temporary sandbox and verify it.

    This proves that selected backup files can be read, copied and checksum-verified.
    It never writes to source or backup paths, never updates the manifest, and always
    removes the temporary sandbox. It is deliberately not a production restore.
    """
    try:
        max_files = int(max_files)
    except (TypeError, ValueError):
        raise ValueError("max_files must be an integer")
    if not 1 <= max_files <= MAX_DRILL_FILES:
        raise ValueError(f"max_files must be between 1 and {MAX_DRILL_FILES}")

    started_at = datetime.now().isoformat(timespec="seconds")
    result = {
        "result": "completed",
        "started_at": started_at,
        "checked": 0,
        "restored_and_verified": 0,
        "missing": 0,
        "mismatched": 0,
        "errors": 0,
        "skipped_size_limit": 0,
        "max_files": max_files,
        "issues": [],
        "safety": {
            "source_modified": False,
            "backup_modified": False,
            "manifest_modified": False,
            "temporary_files_cleaned": True,
        },
    }

    with connect_db(db_path) as conn:
        rows = conn.execute(
            """SELECT filepath, backup_path, crc32, size
               FROM backup_manifest ORDER BY filepath LIMIT ?""",
            (max_files,),
        ).fetchall()

    result["selected"] = len(rows)
    if not rows:
        result["result"] = "no_manifest_entries"
        result["finished_at"] = datetime.now().isoformat(timespec="seconds")
        return result

    total_bytes = 0
    with tempfile.TemporaryDirectory(prefix="datasentinel-recovery-drill-") as sandbox:
        for index, (source_path, backup_path, expected_crc, expected_size) in enumerate(rows, 1):
            result["checked"] += 1
            issue = {"filepath": source_path, "status": "OK"}
            try:
                if not backup_path or not os.path.isfile(backup_path):
                    result["missing"] += 1
                    issue.update(status="MISSING", detail="Backup file is missing or unreadable.")
                elif expected_size is None or int(expected_size) < 0:
                    result["errors"] += 1
                    issue.update(status="ERROR", detail="Manifest contains an invalid file size.")
                elif total_bytes + int(expected_size) > MAX_DRILL_BYTES:
                    result["skipped_size_limit"] += 1
                    issue.update(status="SKIPPED_SIZE_LIMIT",
                                  detail="The drill byte limit would be exceeded.")
                elif os.path.getsize(backup_path) != int(expected_size):
                    result["mismatched"] += 1
                    issue.update(status="SIZE_MISMATCH",
                                  detail="Backup size differs from the manifest.")
                else:
                    backup_crc = calculate_crc32(backup_path)
                    if backup_crc is None:
                        result["errors"] += 1
                        issue.update(status="ERROR", detail="Could not read backup to calculate CRC32.")
                    elif str(backup_crc).upper() != str(expected_crc or "").upper():
                        result["mismatched"] += 1
                        issue.update(status="CRC_MISMATCH",
                                      detail="Backup CRC32 differs from the manifest.")
                    else:
                        staged_path = os.path.join(sandbox, f"{index:06d}.recovery-test")
                        # Never use an unbounded copy here: the source may grow
                        # after the manifest size check. Copy at most the declared
                        # size, then detect truncation, growth or concurrent edits.
                        before = os.stat(backup_path)
                        copied = 0
                        extra_data = False
                        with open(backup_path, "rb") as source, open(staged_path, "xb") as target:
                            while copied < int(expected_size):
                                chunk = source.read(min(1024 * 1024, int(expected_size) - copied))
                                if not chunk:
                                    break
                                target.write(chunk)
                                copied += len(chunk)
                            extra_data = bool(source.read(1))
                            target.flush()
                        after = os.stat(backup_path)
                        before_signature = (
                            before.st_dev, before.st_ino, before.st_size,
                            getattr(before, "st_mtime_ns", int(before.st_mtime * 1_000_000_000)),
                            getattr(before, "st_ctime_ns", int(before.st_ctime * 1_000_000_000)),
                        )
                        after_signature = (
                            after.st_dev, after.st_ino, after.st_size,
                            getattr(after, "st_mtime_ns", int(after.st_mtime * 1_000_000_000)),
                            getattr(after, "st_ctime_ns", int(after.st_ctime * 1_000_000_000)),
                        )
                        if copied != int(expected_size) or extra_data or before_signature != after_signature:
                            os.remove(staged_path)
                            result["errors"] += 1
                            issue.update(status="RESTORE_READ_ERROR",
                                          detail="Backup changed while being copied; the bounded recovery copy was discarded.")
                        else:
                            total_bytes += copied
                            staged_size = os.path.getsize(staged_path)
                            staged_crc = calculate_crc32(staged_path)
                            if staged_size != int(expected_size) or staged_crc is None:
                                result["errors"] += 1
                                issue.update(status="RESTORE_READ_ERROR",
                                              detail="Staged recovery copy could not be verified.")
                            elif str(staged_crc).upper() != str(expected_crc).upper():
                                result["mismatched"] += 1
                                issue.update(status="RESTORE_CRC_MISMATCH",
                                              detail="Staged recovery copy differs from the manifest.")
                            else:
                                result["restored_and_verified"] += 1
            except (OSError, TypeError, ValueError) as exc:
                result["errors"] += 1
                issue.update(status="ERROR", detail=str(exc))
            if issue["status"] != "OK":
                result["issues"].append(issue)

    result["finished_at"] = datetime.now().isoformat(timespec="seconds")
    if result["missing"] or result["mismatched"] or result["errors"] or result["skipped_size_limit"]:
        result["result"] = "completed_with_issues"
    return result
