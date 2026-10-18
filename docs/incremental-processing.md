# Incremental and resumable processing

DataSentinel persists the last successful per-file state in SQLite, independently
for integrity checks and backups. A backup state is scoped to the catalog relation
and destination; integrity state is scoped to the source file.

A completed result is reusable only while source and destination size/mtime
signatures still match and the result is newer than
`DATASENTINEL_CACHE_TTL_SECONDS` (default: 86400 seconds / 24 hours). Expired
or changed entries are processed normally and CRC/format checks run again. Set
the environment variable to `0` to disable cache reuse.

The cache avoids repeating expensive reads immediately after cancellation or
during frequent runs, but metadata signatures are not cryptographic proof that
bytes have not changed. Periodic revalidation is therefore retained by the TTL.
A file is marked completed only after its integrity validation or backup/copy
verification has succeeded. Conflicts and errors are not treated as completed
cache entries and will be retried/reviewed on subsequent runs.

This is an optimization of repeated work, not a substitute for an explicit
full integrity scan when stronger assurance is required.
