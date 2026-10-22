# Recovery drill

DataSentinel exposes an on-demand, non-destructive recovery drill at `POST /api/backup/recovery-test`.

Example request:

```json
{"max_files": 10}
```

The endpoint selects up to the requested number of entries from `backup_manifest`, checks that each backup file exists and matches its recorded size and CRC32, copies eligible files into a temporary isolated directory, and verifies the staged copy again. The temporary directory is removed when the request finishes.

## Safety and limits

- The endpoint accepts 1–25 files per request.
- The total staged sample is limited to 256 MiB; entries that would exceed the limit are reported as skipped.
- Source files, backup files and the backup manifest are not modified.
- The drill does not restore files into their original paths or prove that application-specific metadata, permissions, or directory layout can be reconstructed.
- It runs on demand and does not send email or automatically repair anything.
- The host/container temporary filesystem must have enough free space for the selected sample.

A result of `completed` means all selected entries were staged and verified. `completed_with_issues` means one or more entries were missing, mismatched, unreadable or skipped by the size limit. An empty manifest returns `no_manifest_entries`, not a successful recovery result.

This check is complementary to the read-only backup audit and independent backup verification. Test an actual restore to a separate destination before relying on a backup for disaster recovery; a live NAS test is required to validate the deployed storage permissions and available temporary space.
