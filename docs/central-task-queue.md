# Central task queue — implementation notes

## Scope of this branch

This branch introduces the persistence and worker primitives for a common FIFO task queue. It is the first implementation slice, not yet a complete end-to-end integration with the existing scan, backup, CRC, and duplicate-check entry points.

## Guarantees in this slice

- Queue and task history are persisted in the existing SQLite database file via a new additive `tasks` table.
- Registered task handlers run one at a time within one Python process.
- Pending tasks can be cancelled before execution.
- Running handlers receive a `threading.Event` cancellation signal and must check it cooperatively.
- Task completion, failure, cancellation, and result metadata are persisted.
- Tasks that were marked running when the application restarts are changed to `interrupted`; the system does not falsely claim their work continued.

## Integration still required before production use

1. Instantiate exactly one manager in the application lifecycle, after the database path is configured.
2. Register adapters for existing scan, backup, CRC-verification, and duplicate-check engines. Adapters must propagate cancellation into their engines and return structured results.
3. Change all manual and scheduled entry points to submit jobs through the manager. Do not leave direct thread starts or scheduler callbacks that bypass the queue.
4. Add authenticated/appropriate API endpoints for listing active tasks, viewing history, and requesting cancellation.
5. Add the HMI navigation entry and task queue/history view, including polling and cancellation feedback.
6. Define per-type compatibility rules. The first worker is deliberately serial, which is safe but may be more restrictive than necessary.
7. Ensure deployment runs one queue worker process. The current lock is process-local; multiple WSGI processes would need a cross-process lease/claim mechanism before sharing worker responsibility.
8. Add integration tests for concurrent HTTP submissions, schedule/manual races, cancellation of real engine operations, database migration, and restart recovery.

## Task state model

`pending → running → completed | completed_with_errors | failed | cancelled`

A task that was running when the process disappeared is marked `interrupted` at startup. This is a history state, not an automatic retry; retrying potentially destructive work should be an explicit policy.

## Local test command

Run from the repository root:

```sh
python -m unittest tests.test_task_manager -v
```
