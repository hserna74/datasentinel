"""Persistent task queue primitives for DataSentinel.

This module is deliberately independent from Flask and the existing job engines.
Workers must be submitted through TaskManager.run() to benefit from the in-process
single-worker guarantee. SQLite persistence keeps queue/history visible across
application restarts; tasks found running at startup are marked interrupted because
Python worker threads cannot survive a process restart.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Callable, Iterator, Optional

from database import connect_db


logger = logging.getLogger(__name__)


ACTIVE_STATES = ("pending", "running")
TERMINAL_STATES = ("completed", "completed_with_errors", "failed", "cancelled", "interrupted")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class TaskNotFound(KeyError):
    """Requested task does not exist."""


class TaskManager:
    """SQLite-backed FIFO queue with one worker executing at a time.

    The manager intentionally serializes all registered task functions for the
    first implementation. A future policy layer may allow safe combinations of
    task types. This lock is process-local; deployments with multiple app worker
    processes must use a single scheduler/worker process or add a cross-process
    lease before enabling concurrent workers.
    """

    def __init__(self, db_path: str, *, auto_start: bool = True):
        self.db_path = db_path
        self._condition = threading.Condition()
        self._handlers: dict[str, Callable[[dict[str, Any], threading.Event], Any]] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self._closed = False
        self._worker: Optional[threading.Thread] = None
        self._init_db()
        self._recover_running_tasks()
        if auto_start:
            self.start()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        # Use the same SQLite policy as the rest of the application, including
        # foreign_keys, busy timeout, WAL-compatible settings and SQL diagnostics.
        with connect_db(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            yield conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    task_type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    catalog_name TEXT,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    progress REAL NOT NULL DEFAULT 0,
                    message TEXT,
                    result_json TEXT,
                    error TEXT,
                    cancel_requested INTEGER NOT NULL DEFAULT 0,
                    idempotency_key TEXT
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status_created ON tasks(status, created_at)")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS task_execution_refs (
                    task_id TEXT NOT NULL,
                    ref_type TEXT NOT NULL,
                    ref_id TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (task_id, ref_type, ref_id),
                    FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS task_file_results (
                    task_id TEXT NOT NULL,
                    filepath TEXT NOT NULL,
                    catalog_name TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    detail TEXT,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (task_id, catalog_name, filepath),
                    FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_task_file_results_task ON task_file_results(task_id, status)")
            # Older installations may have created a table-level UNIQUE(task_type, idempotency_key)
            # constraint. That permanently reserves keys even after a task finishes, defeating
            # the active-only idempotency policy below. Rebuild only when that legacy constraint
            # is present; preserve every task and the child-table foreign-key relationships.
            legacy_unique = False
            for index in conn.execute("PRAGMA index_list(tasks)").fetchall():
                if not index["unique"] or index["name"] == "idx_tasks_active_idempotency":
                    continue
                columns = [row["name"] for row in conn.execute(
                    "PRAGMA index_info('" + str(index["name"]).replace("'", "''") + "')"
                ).fetchall()]
                if columns == ["task_type", "idempotency_key"] and not index["partial"]:
                    legacy_unique = True
                    break
            if legacy_unique:
                conn.execute("PRAGMA foreign_keys = OFF")
                conn.execute("""
                    CREATE TABLE tasks_rebuilt (
                        id TEXT PRIMARY KEY, task_type TEXT NOT NULL, title TEXT NOT NULL,
                        catalog_name TEXT, payload_json TEXT NOT NULL DEFAULT '{}',
                        status TEXT NOT NULL, created_at TEXT NOT NULL, started_at TEXT,
                        finished_at TEXT, progress REAL NOT NULL DEFAULT 0, message TEXT,
                        result_json TEXT, error TEXT, cancel_requested INTEGER NOT NULL DEFAULT 0,
                        idempotency_key TEXT
                    )
                """)
                conn.execute("""
                    INSERT INTO tasks_rebuilt
                    SELECT id, task_type, title, catalog_name, payload_json, status,
                           created_at, started_at, finished_at, progress, message,
                           result_json, error, cancel_requested, idempotency_key
                    FROM tasks
                """)
                conn.execute("DROP TABLE tasks")
                conn.execute("ALTER TABLE tasks_rebuilt RENAME TO tasks")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status_created ON tasks(status, created_at)")
                conn.execute("PRAGMA foreign_keys = ON")
                violations = conn.execute("PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise sqlite3.IntegrityError(
                        "La migración de idempotencia ha detectado referencias foráneas inválidas"
                    )

            conn.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_active_idempotency
                ON tasks(task_type, idempotency_key)
                WHERE idempotency_key IS NOT NULL AND status IN ('pending', 'running')
            """)

    def _recover_running_tasks(self) -> None:
        with self._connect() as conn:
            conn.execute("""
                UPDATE tasks
                SET status='interrupted', finished_at=?, message=?,
                    error=COALESCE(error, ?), cancel_requested=0
                WHERE status='running'
            """, (utc_now(), "La aplicación se reinició durante la ejecución.",
                  "El proceso anterior no puede recuperarse automáticamente."))

    def register_handler(
        self,
        task_type: str,
        handler: Callable[[dict[str, Any], threading.Event], Any],
    ) -> None:
        if not task_type or not callable(handler):
            raise ValueError("task_type y handler son obligatorios")
        self._handlers[task_type] = handler

    def start(self) -> None:
        with self._condition:
            if self._worker and self._worker.is_alive():
                return
            self._closed = False
            self._worker = threading.Thread(target=self._worker_loop,
                                            name="datasentinel-task-worker", daemon=True)
            self._worker.start()

    def close(self, timeout: float = 2.0) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify_all()
            worker = self._worker
        if worker:
            worker.join(timeout=timeout)

    def submit(
        self, task_type: str, title: str, *, catalog_name: Optional[str] = None,
        payload: Optional[dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
    ) -> dict[str, Any]:
        if task_type not in self._handlers:
            raise ValueError(f"No hay un ejecutor registrado para el tipo '{task_type}'")
        task_id = uuid.uuid4().hex
        with self._connect() as conn:
            cursor = conn.execute("""
                INSERT INTO tasks (id, task_type, title, catalog_name, payload_json,
                                   idempotency_key, status, created_at, message)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                ON CONFLICT(task_type, idempotency_key)
                WHERE idempotency_key IS NOT NULL
                  AND status IN ('pending', 'running')
                DO NOTHING
            """, (task_id, task_type, title, catalog_name,
                  json.dumps(payload or {}, ensure_ascii=False), idempotency_key,
                  utc_now(), "En cola"))

            if cursor.rowcount == 0:
                # The partial unique index atomically selected the existing active
                # task. No IntegrityError is raised or logged for this expected case.
                existing = conn.execute("""
                    SELECT id FROM tasks
                    WHERE task_type=? AND idempotency_key=?
                      AND status IN ('pending', 'running')
                    ORDER BY created_at, rowid LIMIT 1
                """, (task_type, idempotency_key)).fetchone()
                if existing is None:
                    raise RuntimeError(
                        "La clave de idempotencia colisionó, pero no se encontró "
                        "la tarea activa correspondiente"
                    )
                return self.get(existing["id"])
        with self._condition:
            self._condition.notify()
        return self.get(task_id)

    def cancel(self, task_id: str) -> dict[str, Any]:
        with self._condition:
            with self._connect() as conn:
                row = conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
                if row is None:
                    raise TaskNotFound(task_id)
                if row["status"] == "pending":
                    conn.execute("""
                        UPDATE tasks SET status='cancelled', finished_at=?, message=?,
                                         cancel_requested=1 WHERE id=? AND status='pending'
                    """, (utc_now(), "Cancelado antes de comenzar", task_id))
                elif row["status"] == "running":
                    event = self._cancel_events.get(task_id)
                    if event:
                        event.set()
                    conn.execute("""
                        UPDATE tasks SET cancel_requested=1, message=?
                        WHERE id=? AND status='running'
                    """, ("Cancelación solicitada; esperando una parada segura", task_id))
                else:
                    return self.get(task_id)
            self._condition.notify_all()
        return self.get(task_id)

    def cancel_all(self) -> dict[str, Any]:
        """Request cancellation for every queued or running task in one transaction."""
        with self._condition:
            cancelled_pending = 0
            cancellation_requested = 0
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT id, status FROM tasks WHERE status IN ('pending', 'running')"
                ).fetchall()
                now = utc_now()
                for row in rows:
                    task_id, status = row["id"], row["status"]
                    if status == "pending":
                        changed = conn.execute(
                            """UPDATE tasks SET status='cancelled', finished_at=?, message=?,
                                      cancel_requested=1
                               WHERE id=? AND status='pending'""",
                            (now, "Cancelado antes de comenzar", task_id),
                        ).rowcount
                        cancelled_pending += int(changed > 0)
                    elif status == "running":
                        event = self._cancel_events.get(task_id)
                        if event:
                            event.set()
                        changed = conn.execute(
                            """UPDATE tasks SET cancel_requested=1, message=?
                               WHERE id=? AND status='running'""",
                            ("Cancelación solicitada; esperando una parada segura", task_id),
                        ).rowcount
                        cancellation_requested += int(changed > 0)
            self._condition.notify_all()
        return {
            "result": "cancellation_requested",
            "pending_cancelled": cancelled_pending,
            "running_cancellation_requested": cancellation_requested,
            "total": cancelled_pending + cancellation_requested,
        }

    def update_progress(self, task_id: str, *, progress: Optional[float] = None,
                        message: Optional[str] = None) -> None:
        fields, values = [], []
        if progress is not None:
            fields.append("progress=?")
            values.append(max(0.0, min(100.0, float(progress))))
        if message is not None:
            fields.append("message=?")
            values.append(message)
        if fields:
            values.append(task_id)
            with self._connect() as conn:
                conn.execute(f"UPDATE tasks SET {', '.join(fields)} WHERE id=? AND status='running'", values)

    def get(self, task_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise TaskNotFound(task_id)
        return self._serialize(row)

    def list_tasks(self, *, active_only: bool = False, limit: int = 200) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 1000))
        with self._connect() as conn:
            if active_only:
                rows = conn.execute("""
                    SELECT * FROM tasks WHERE status IN ('pending','running')
                    ORDER BY CASE status WHEN 'running' THEN 0 ELSE 1 END, created_at, rowid
                    LIMIT ?
                """, (limit,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM tasks ORDER BY created_at DESC, rowid DESC LIMIT ?",
                                     (limit,)).fetchall()
        return [self._serialize(row) for row in rows]

    def clear_history(self) -> int:
        """Delete finished task records and their task-scoped details only."""
        with self._connect() as conn:
            task_ids = [row["id"] for row in conn.execute(
                "SELECT id FROM tasks WHERE status NOT IN ('pending', 'running')"
            ).fetchall()]
            if not task_ids:
                return 0
            placeholders = ",".join("?" for _ in task_ids)
            # Delete dependent rows explicitly as well as relying on FK cascades,
            # so task history cleanup remains safe with older SQLite connections.
            conn.execute(
                f"DELETE FROM task_execution_refs WHERE task_id IN ({placeholders})",
                task_ids,
            )
            conn.execute(
                f"DELETE FROM task_file_results WHERE task_id IN ({placeholders})",
                task_ids,
            )
            cursor = conn.execute(
                f"DELETE FROM tasks WHERE id IN ({placeholders}) "
                "AND status NOT IN ('pending', 'running')",
                task_ids,
            )
            return cursor.rowcount

    @staticmethod
    def _serialize(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        try:
            result["payload"] = json.loads(result.pop("payload_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            result["payload"] = {}
        try:
            result["result"] = json.loads(result.pop("result_json")) if result.get("result_json") else None
        except (TypeError, json.JSONDecodeError):
            result["result"] = None
        result["cancel_requested"] = bool(result["cancel_requested"])
        return result

    def link_execution(self, task_id: str, ref_type: str, ref_id: Any) -> None:
        """Associate a task with a legacy operation-history record without duplicating it."""
        if ref_type not in {"scan", "backup", "backup_verification"}:
            raise ValueError("Tipo de referencia de ejecución no válido")
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO task_execution_refs(task_id, ref_type, ref_id) VALUES (?, ?, ?)",
                (task_id, ref_type, str(ref_id)),
            )

    def record_file_result(self, task_id: str, filepath: str, status: str,
                           *, catalog_name: Optional[str] = None, detail: Optional[str] = None) -> None:
        """Persist the latest per-file outcome for this task, independent of live file state."""
        if not task_id or not filepath:
            return
        with self._connect() as conn:
            conn.execute("""
                INSERT INTO task_file_results(task_id, filepath, catalog_name, status, detail, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id, catalog_name, filepath) DO UPDATE SET
                    status=excluded.status,
                    detail=excluded.detail,
                    updated_at=excluded.updated_at
            """, (task_id, filepath, catalog_name or "", status, detail, utc_now()))

    def list_file_results(self, task_id: str, *, limit: int = 5000) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 10000))
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT filepath, catalog_name, status, detail, updated_at
                FROM task_file_results WHERE task_id=?
                ORDER BY filepath COLLATE NOCASE LIMIT ?
            """, (task_id, limit)).fetchall()
        return [dict(row) for row in rows]

    def list_execution_refs(self, task_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT ref_type, ref_id, created_at FROM task_execution_refs
                WHERE task_id=? ORDER BY created_at, ref_type, ref_id
            """, (task_id,)).fetchall()
        return [dict(row) for row in rows]

    def _worker_loop(self) -> None:
        while True:
            with self._condition:
                if self._closed:
                    return
                with self._connect() as conn:
                    row = conn.execute("""
                        SELECT * FROM tasks WHERE status='pending'
                        ORDER BY created_at, rowid LIMIT 1
                    """).fetchone()
                if row is None:
                    self._condition.wait(timeout=1.0)
                    continue
                task_id = row["id"]
                handler = self._handlers.get(row["task_type"])
                if handler is None:
                    with self._connect() as conn:
                        conn.execute("""UPDATE tasks SET status='failed', finished_at=?,
                            message=?, error=? WHERE id=? AND status='pending'""",
                            (utc_now(), "No se puede ejecutar", "No hay handler registrado", task_id))
                    continue
                cancel_event = threading.Event()
                self._cancel_events[task_id] = cancel_event
                with self._connect() as conn:
                    changed = conn.execute("""
                        UPDATE tasks SET status='running', started_at=?, message=?, progress=0
                        WHERE id=? AND status='pending'
                    """, (utc_now(), "En ejecución", task_id)).rowcount
                if not changed:
                    self._cancel_events.pop(task_id, None)
                    continue
                task = self._serialize(row)
                task["status"] = "running"
            try:
                handler_payload = dict(task["payload"])
                handler_payload["_task_id"] = task_id
                result = handler(handler_payload, cancel_event)
                cancelled = cancel_event.is_set()
                status = "cancelled" if cancelled else (
                    "completed_with_errors" if isinstance(result, dict) and result.get("errors") else "completed"
                )
                message = "Cancelado" if cancelled else ("Terminado con incidencias" if status == "completed_with_errors" else "Completado")
                result_json = json.dumps(result, ensure_ascii=False, default=str) if result is not None else None
                with self._connect() as conn:
                    conn.execute("""
                        UPDATE tasks SET status=?, finished_at=?, progress=CASE WHEN ? THEN progress ELSE 100.0 END, message=?,
                                         result_json=?, cancel_requested=?
                        WHERE id=? AND status='running'
                    """, (status, utc_now(), int(cancelled), message,
                          result_json, int(cancelled), task_id))
            except Exception as exc:
                logger.exception(
                    "La tarea %s (%s) ha fallado: %s",
                    task_id, row["task_type"], exc,
                )
                with self._connect() as conn:
                    conn.execute("""
                        UPDATE tasks SET status='failed', finished_at=?, message=?, error=?
                        WHERE id=? AND status='running'
                    """, (utc_now(), "Error durante la ejecución", str(exc), task_id))
            finally:
                with self._condition:
                    self._cancel_events.pop(task_id, None)
                    self._condition.notify_all()
