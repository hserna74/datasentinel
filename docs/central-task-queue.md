# Central task queue — implementation notes

## Scope of this branch

This branch introduces a persistent FIFO task queue and integrates manual/scheduled integrity scans, manual backups, and manual/scheduled backup verification. Duplicate analysis and any independent CRC/duplicate entry points still need to be routed through the manager before the queue can be considered universal.

## Guarantees in this slice

- Queue and task history are persisted in the existing SQLite database file via a new additive `tasks` table.
- Registered task handlers run one at a time within one Python process.
- Pending tasks can be cancelled before execution.
- Running handlers receive a `threading.Event` cancellation signal and must check it cooperatively.
- Task completion, failure, cancellation, and result metadata are persisted.
- Tasks that were marked running when the application restarts are changed to `interrupted`; the system does not falsely claim their work continued.

## Integration still required before production use

1. Route duplicate analysis and any standalone CRC jobs through the manager; avoid keeping an independent execution path that bypasses FIFO serialization.
2. Verify every scheduled callback and UI/API entry point submits a task rather than starting a thread or calling an engine directly.
3. Improve cancellation adapters so each engine stops cooperatively and records a truthful terminal state.
4. Define per-type compatibility rules. The current worker deliberately serializes every registered type.
5. Ensure deployment runs one queue worker process. The current lock is process-local; multiple WSGI processes require a cross-process lease/claim mechanism before sharing worker responsibility.
6. Add integration tests for concurrent HTTP submissions, schedule/manual races, real-engine cancellation, database migration, and restart recovery.
7. Execute the complete test suite and validate the Docker image against a test NAS volume before declaring the PR ready.

## Task state model

`pending → running → completed | completed_with_errors | failed | cancelled`

A task that was running when the process disappeared is marked `interrupted` at startup. This is a history state, not an automatic retry; retrying potentially destructive work should be an explicit policy.

## Local test command

Run from the repository root:

```sh
python -m unittest tests.test_task_manager -v
```
