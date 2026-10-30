"""Read-only inotify diagnostics for configured catalog source paths.

This module only reports filesystem events. It deliberately does not enqueue
work, inspect file contents, calculate checksums, or write to the DataSentinel DB.
"""
import logging
import os
import platform
import threading

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

logger = logging.getLogger(__name__)

_TEMP_SUFFIXES = (
    ".tmp", ".temp", ".part", ".partial", ".swp", ".swo",
    ".crdownload", ".download",
)
_IGNORED_COMPONENTS = {"@eaDir", "#recycle", "@Recycle", ".snapshot", "lost+found"}


def _enabled(value):
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _is_ignored_path(path):
    """Ignore known filesystem metadata folders and transient upload files."""
    normalized = os.path.normpath(str(path or ""))
    components = normalized.replace("\\", "/").split("/")
    if any(component in _IGNORED_COMPONENTS for component in components):
        return True
    name = os.path.basename(normalized).lower()
    return (
        name.startswith("~$")
        or name.startswith(".~lock.")
        or name.endswith(_TEMP_SUFFIXES)
    )


class InotifyChangeHandler(FileSystemEventHandler):
    """Coalesce noisy inotify notifications and log completed filesystem changes."""

    def __init__(self, catalog_name, root_path, debounce_seconds=0.6):
        super().__init__()
        self.catalog_name = str(catalog_name or "Catálogo")
        self.root_path = os.path.realpath(root_path)
        self.debounce_seconds = max(0.0, float(debounce_seconds))
        self._lock = threading.Lock()
        self._timers = {}

    def _queue_log(self, event_type, path, destination=None):
        # For moves, filter by the final destination. A temporary upload file
        # renamed to its final name is a meaningful change and must be reported.
        if destination:
            if _is_ignored_path(destination):
                return
        elif _is_ignored_path(path):
            return
        key = (event_type, os.path.normcase(os.path.realpath(path)),
               os.path.normcase(os.path.realpath(destination)) if destination else "")
        if self.debounce_seconds == 0:
            self._write_log(event_type, path, destination)
            return
        with self._lock:
            previous = self._timers.pop(key, None)
            if previous:
                previous.cancel()
            timer = threading.Timer(
                self.debounce_seconds, self._finish_log,
                args=(key, event_type, path, destination),
            )
            timer.daemon = True
            self._timers[key] = timer
            timer.start()

    def _finish_log(self, key, event_type, path, destination):
        with self._lock:
            self._timers.pop(key, None)
        self._write_log(event_type, path, destination)

    def _write_log(self, event_type, path, destination=None):
        if destination:
            logger.debug(
                "INOTIFY_CHANGE event=%s catalog=%s from=%s to=%s",
                event_type, self.catalog_name, path, destination,
            )
        else:
            logger.debug(
                "INOTIFY_CHANGE event=%s catalog=%s path=%s",
                event_type, self.catalog_name, path,
            )

    def on_closed(self, event):
        # Linux inotify IN_CLOSE_WRITE: log after the writer closes the file.
        if not event.is_directory:
            self._queue_log("WRITE_CLOSED", event.src_path)

    def on_created(self, event):
        # File creation is normally followed by IN_CLOSE_WRITE; report directory
        # creation here and let close-write report the completed file contents.
        if event.is_directory:
            self._queue_log("DIRECTORY_CREATED", event.src_path)

    def on_moved(self, event):
        if event.is_directory:
            self._queue_log("DIRECTORY_MOVED", event.src_path, event.dest_path)
        else:
            self._queue_log("FILE_MOVED", event.src_path, event.dest_path)

    def on_deleted(self, event):
        self._queue_log(
            "DIRECTORY_DELETED" if event.is_directory else "FILE_DELETED",
            event.src_path,
        )

    def stop_pending_logs(self):
        """Cancel delayed debug messages when the observer is stopped."""
        with self._lock:
            timers = list(self._timers.values())
            self._timers.clear()
        for timer in timers:
            timer.cancel()


class InotifyDebugWatcher:
    """Lifecycle wrapper for the optional Linux inotify observer."""

    def __init__(self, observer, handlers):
        self.observer = observer
        self.handlers = handlers

    def stop(self):
        self.observer.stop()
        self.observer.join(timeout=5)
        for handler in self.handlers:
            handler.stop_pending_logs()


def start_inotify_debug_watcher(catalog_relations):
    """Watch active catalog source roots and log changes; never process files."""
    if platform.system() != "Linux":
        logger.warning("INOTIFY_DEBUG no iniciado: el observador requiere Linux.")
        return None

    roots = []
    for relation in catalog_relations or []:
        source = str(relation.get("source_path") or "").strip()
        if not source:
            continue
        root = os.path.realpath(source)
        if not os.path.isdir(root):
            logger.warning(
                "INOTIFY_DEBUG catálogo no accesible: catalog=%s path=%s",
                relation.get("name") or relation.get("id"), source,
            )
            continue
        if any(root == existing or root.startswith(existing + os.sep)
               for existing, _name in roots):
            continue
        roots = [(existing, name) for existing, name in roots
                 if not existing.startswith(root + os.sep)]
        roots.append((root, str(relation.get("name") or relation.get("id") or "Catálogo")))

    if not roots:
        logger.warning("INOTIFY_DEBUG activado, pero no hay rutas de origen accesibles para observar.")
        return None

    # The dedicated logger emits DEBUG even when general application debug is off.
    logger.setLevel(logging.DEBUG)
    observer = Observer()
    handlers = []
    try:
        for root, catalog_name in roots:
            handler = InotifyChangeHandler(catalog_name, root)
            observer.schedule(handler, root, recursive=True)
            handlers.append(handler)
        observer.start()
    except Exception:
        observer.stop()
        for handler in handlers:
            handler.stop_pending_logs()
        logger.exception("No se pudo iniciar el observador inotify de diagnóstico.")
        return None

    for root, catalog_name in roots:
        logger.info(
            "INOTIFY_DEBUG observando catálogo=%s ruta=%s (solo diagnóstico; sin procesamiento)",
            catalog_name, root,
        )
    return InotifyDebugWatcher(observer, handlers)
