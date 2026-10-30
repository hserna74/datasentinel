"""Read-only inotify diagnostics for one explicitly selected test directory.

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
_DEFAULT_TEST_PATH = "/media/Video/Test"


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
        if not event.is_directory:
            self._queue_log("WRITE_CLOSED", event.src_path)

    def on_created(self, event):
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
    """Watch only DATASENTINEL_INOTIFY_DEBUG_PATH, non-recursively.

    The test path must be an existing directory contained in an enabled catalog
    source root. This prevents accidentally watching the full catalog or an
    unrelated filesystem location.
    """
    if platform.system() != "Linux":
        logger.warning("INOTIFY_DEBUG no iniciado: el observador requiere Linux.")
        return None

    test_path = os.path.realpath(
        os.environ.get("DATASENTINEL_INOTIFY_DEBUG_PATH", _DEFAULT_TEST_PATH).strip()
        or _DEFAULT_TEST_PATH
    )
    if not os.path.isdir(test_path):
        logger.warning(
            "INOTIFY_DEBUG carpeta de prueba no accesible: path=%s", test_path,
        )
        return None

    matching_catalog = None
    for relation in catalog_relations or []:
        source = str(relation.get("source_path") or "").strip()
        if not source:
            continue
        source_root = os.path.realpath(source)
        try:
            inside_source = os.path.commonpath([source_root, test_path]) == source_root
        except ValueError:
            inside_source = False
        if inside_source:
            matching_catalog = str(
                relation.get("name") or relation.get("id") or "Catálogo"
            )
            break

    if matching_catalog is None:
        logger.warning(
            "INOTIFY_DEBUG ruta de prueba fuera de los orígenes de catálogo habilitados: path=%s",
            test_path,
        )
        return None

    logger.setLevel(logging.DEBUG)
    observer = Observer()
    handler = InotifyChangeHandler(matching_catalog, test_path)
    try:
        # Critical: never recurse into the catalog tree. One watch for this folder.
        observer.schedule(handler, test_path, recursive=False)
        observer.start()
    except Exception:
        observer.stop()
        handler.stop_pending_logs()
        logger.exception("No se pudo iniciar el observador inotify de diagnóstico.")
        return None

    logger.info(
        "INOTIFY_DEBUG observando únicamente carpeta=%s catálogo=%s "
        "(recursive=false; solo diagnóstico; sin procesamiento)",
        test_path, matching_catalog,
    )
    return InotifyDebugWatcher(observer, [handler])
