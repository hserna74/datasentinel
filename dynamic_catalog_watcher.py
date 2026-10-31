"""Recursive inotify monitoring for enabled catalog source roots.

One Watchdog emitter is scheduled per catalog root. Its recursive inotify
watch-group installs one kernel watch per directory while sharing one inotify
instance per catalog, instead of creating an instance for every directory.
"""
import logging
import os
import platform
import threading

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

logger = logging.getLogger(__name__)


def _diagnostic_enabled():
    return os.environ.get("DATASENTINEL_INOTIFY_DEBUG", "").strip().lower() in ("1", "true", "yes", "on")


def _diagnostic(message, *args):
    if _diagnostic_enabled():
        logger.info("[INOTIFY-DIAG] " + message, *args)
_TEMP_SUFFIXES = (".tmp", ".temp", ".part", ".partial", ".swp", ".swo",
                  ".crdownload", ".download")
_IGNORED_COMPONENTS = {"@eaDir", "#recycle", "@Recycle", ".snapshot", "lost+found"}


def _ignored(path, excluded_folders, excluded_extensions):
    normalized = os.path.normpath(str(path or ""))
    components = normalized.replace(chr(92), "/").split("/")
    if any(component in _IGNORED_COMPONENTS or component in excluded_folders
           for component in components):
        return True
    name = os.path.basename(normalized).lower()
    return (name.startswith("~$") or name.startswith(".~lock.")
            or name.endswith(_TEMP_SUFFIXES)
            or os.path.splitext(name)[1].lower() in excluded_extensions)


def _directory_count(root):
    """Count the directories Watchdog recursive mode will need to watch."""
    count = 0
    for current, dirs, _files in os.walk(root, followlinks=False):
        dirs[:] = [name for name in dirs
                   if not os.path.islink(os.path.join(current, name))]
        count += 1  # includes the root itself
    return count


def _read_kernel_limit(name):
    try:
        with open("/proc/sys/fs/inotify/" + name, "r", encoding="ascii") as handle:
            return int(handle.read().strip())
    except (OSError, ValueError):
        return None


class _CatalogHandler(FileSystemEventHandler):
    def __init__(self, owner, relations):
        super().__init__()
        self.owner = owner
        self.relations = list(relations)

    def _dispatch(self, path, event_type):
        for relation in tuple(self.relations):
            self.owner.defer(relation, path, event_type=event_type)

    def on_created(self, event):
        _diagnostic("evento=created ruta=%s directorio=%s", event.src_path, event.is_directory)
        if event.is_directory:
            self.owner.defer_tree(self.relations, event.src_path, event_type="created")
        else:
            self._dispatch(event.src_path, "created")

    def on_modified(self, event):
        _diagnostic("evento=modified ruta=%s directorio=%s", event.src_path, event.is_directory)
        if not event.is_directory:
            self._dispatch(event.src_path, "modified")

    def on_closed(self, event):
        _diagnostic("evento=closed ruta=%s directorio=%s", event.src_path, event.is_directory)
        if not event.is_directory:
            # Linux close-write is the final signal after a writer closes the file.
            # Preserve an earlier create classification when events are coalesced.
            self._dispatch(event.src_path, "modified")

    def on_moved(self, event):
        _diagnostic("evento=moved origen=%s destino=%s directorio=%s", event.src_path, event.dest_path, event.is_directory)
        if event.is_directory:
            self.owner.defer_tree(self.relations, event.dest_path, event_type="created")
        else:
            # A moved-in destination is a newly appearing file in this catalog.
            self._dispatch(event.dest_path, "created")


class DynamicCatalogWatcher:
    def __init__(self, relations, enqueue, excluded_folders, excluded_extensions,
                 debounce_seconds=0.8, reserve_watches=None):
        self.enqueue_callback = enqueue
        self.excluded_folders = excluded_folders
        self.excluded_extensions = excluded_extensions
        self.debounce_seconds = max(0.0, float(debounce_seconds))
        self.reserve_watches = None if reserve_watches is None else max(0, int(reserve_watches))
        self.observer = Observer()
        self.lock = threading.RLock()
        self.scheduled = {}
        self.handlers = {}
        self.pending = {}
        self.flush_timer = None
        self.started = False
        self.stopped = False
        self.last_capacity = None
        self.refresh(relations)

    def _capacity(self, relations):
        grouped = {}
        for relation in relations:
            root = os.path.realpath(str(relation.get("source_path") or ""))
            if root and os.path.isdir(root):
                grouped.setdefault(root, []).append(relation)
        roots = []
        required = 0
        for root, catalog_relations in sorted(grouped.items()):
            count = _directory_count(root)
            roots.append((root, catalog_relations, count))
            required += count
        kernel_limit = _read_kernel_limit("max_user_watches")
        instances_limit = _read_kernel_limit("max_user_instances")
        return roots, required, kernel_limit, instances_limit

    def _capacity_ok(self, roots, required, kernel_limit, instances_limit):
        reserve = max(1024, required) if self.reserve_watches is None else self.reserve_watches
        needed = required + reserve
        enough_watches = kernel_limit is not None and kernel_limit >= needed
        # Only the catalog watcher instances are counted; diagnostic test watchers
        # are not part of the production monitoring lifecycle.
        instances_required = len(roots) + 1
        enough_instances = instances_limit is not None and instances_limit >= instances_required
        self.last_capacity = {
            "directories_required": required,
            "reserve_watches": reserve,
            "kernel_max_user_watches": kernel_limit,
            "kernel_max_user_instances": instances_limit,
            "inotify_instances_required": instances_required,
            "catalog_roots": len(roots),
            "ready": bool(enough_watches and enough_instances),
        }
        if not enough_watches:
            logger.error(
                "Supervisión dinámica no iniciada: los catálogos necesitan %s watches "
                "(incluida reserva de %s), pero fs.inotify.max_user_watches=%s. "
                "Eleva el límite en el NAS host y vuelve a activar la supervisión.",
                required, reserve, kernel_limit,
            )
        if not enough_instances:
            logger.error(
                "Supervisión dinámica no iniciada: se necesitan al menos %s instancias "
                "INOTIFY y fs.inotify.max_user_instances=%s.",
                instances_required, instances_limit,
            )
        return enough_watches and enough_instances

    def defer_tree(self, relations, directory, event_type="created"):
        """Queue files already present in a new or moved-in directory tree."""
        if not os.path.isdir(directory):
            _diagnostic("árbol descartado: no es directorio ruta=%s", directory)
            return
        base = os.path.realpath(directory)
        for relation in relations:
            source_root = os.path.realpath(relation["source_path"])
            try:
                if os.path.commonpath([source_root, base]) != source_root:
                    _diagnostic("árbol fuera de catálogo descartado catalogo=%s ruta=%s", relation.get("name"), directory)
                    continue
            except ValueError:
                continue
            for current, dirs, files in os.walk(base, followlinks=False):
                dirs[:] = [name for name in dirs
                           if not os.path.islink(os.path.join(current, name))]
                for filename in files:
                    self.defer(relation, os.path.join(current, filename), event_type=event_type)

    def defer(self, relation, path, event_type="modified"):
        if self.stopped:
            _diagnostic("evento descartado: watcher detenido ruta=%s", path)
            return
        if _ignored(path, set(self.excluded_folders()), set(self.excluded_extensions())):
            _diagnostic("evento descartado por exclusiones ruta=%s catalogo=%s", path, relation.get("name"))
            return
        try:
            root = os.path.realpath(relation["source_path"])
            candidate = os.path.realpath(path)
            if os.path.commonpath([root, candidate]) != root:
                _diagnostic("evento fuera de raíz descartado catalogo=%s ruta=%s raiz=%s", relation.get("name"), candidate, root)
                return
        except (OSError, ValueError, KeyError) as exc:
            _diagnostic("evento no normalizable descartado ruta=%s error=%s", path, exc)
            return
        key = (int(relation["id"]), candidate)
        with self.lock:
            previous = self.pending.get(key)
            # Creation wins over later modify/close-write notifications in the
            # same debounce window, so one file produces one correctly classified event.
            if previous and previous.get("event_type") == "created":
                event_type = "created"
            self.pending[key] = {"relation": relation, "event_type": event_type}
            # One debounce timer drains a batch of file events. Do not create
            # one Python thread/timer for every file in a large directory copy.
            _diagnostic("evento acumulado catalogo=%s tipo=%s ruta=%s pendientes=%s", relation.get("name"), event_type, candidate, len(self.pending))
            if self.flush_timer is None:
                self.flush_timer = threading.Timer(self.debounce_seconds, self._flush_pending)
                self.flush_timer.daemon = True
                self.flush_timer.start()

    def _flush_pending(self):
        with self.lock:
            batch = list(self.pending.items())
            self.pending.clear()
            self.flush_timer = None
        _diagnostic("debounce vaciado: %s fichero(s) pendientes", len(batch))
        for key, pending in batch:
            self._flush_one(key, pending["relation"], pending["event_type"])

    def _flush_one(self, key, relation, event_type):
        if self.stopped:
            return
        path = key[1]
        try:
            root = os.path.realpath(relation["source_path"])
            candidate = os.path.realpath(path)
            if os.path.commonpath([root, candidate]) != root:
                _diagnostic("flush descartado: fuera de raíz catalogo=%s ruta=%s", relation.get("name"), candidate)
                return
            if not os.path.isfile(candidate):
                _diagnostic("flush descartado: ya no es fichero catalogo=%s ruta=%s", relation.get("name"), candidate)
                return
            if _ignored(candidate, set(self.excluded_folders()), set(self.excluded_extensions())):
                _diagnostic("flush descartado por exclusiones catalogo=%s ruta=%s", relation.get("name"), candidate)
                return
            _diagnostic("callback enqueue catalogo=%s tipo=%s ruta=%s", relation.get("name"), event_type, candidate)
            self.enqueue_callback(relation, candidate, event_type)
            _diagnostic("callback enqueue finalizado catalogo=%s ruta=%s", relation.get("name"), candidate)
        except (OSError, ValueError, KeyError) as exc:
            _diagnostic("flush descartado por error de ruta catalogo=%s ruta=%s error=%s", relation.get("name"), path, exc)
            return
        except Exception:
            logger.exception("No se pudo encolar el cambio del catálogo %s: %s",
                             relation.get("name"), path)

    def refresh(self, relations):
        """Apply the persisted monitoring configuration without restarting Flask."""
        desired = [item for item in (relations or [])
                   if item.get("enabled") and item.get("dynamic_monitoring")]
        missing_sources = [item for item in desired
                           if not os.path.isdir(str(item.get("source_path") or ""))]
        available = [item for item in desired
                     if os.path.isdir(str(item.get("source_path") or ""))]
        roots, required, kernel_limit, instance_limit = self._capacity(available)
        capacity_ok = self._capacity_ok(roots, required, kernel_limit, instance_limit)
        if missing_sources:
            logger.error("Supervisión dinámica sin cobertura para orígenes inaccesibles: %s",
                         [item.get("name") for item in missing_sources])
            if self.last_capacity is not None:
                self.last_capacity["missing_sources"] = [item.get("source_path") for item in missing_sources]
                self.last_capacity["ready"] = False
        desired_by_root = {item[0]: item for item in roots}
        with self.lock:
            # One recursive watch group per distinct source path. When the set
            # of catalogs sharing that source changes, update its event fan-out.
            for old_root, (old_watch, old_handler) in list(self.scheduled.items()):
                new_item = desired_by_root.get(old_root)
                if new_item is None:
                    try:
                        self.observer.unschedule(old_watch)
                    except Exception:
                        logger.debug("No se pudo retirar el watch del origen %s",
                                     old_root, exc_info=True)
                    self.scheduled.pop(old_root, None)
                else:
                    old_handler.relations = list(new_item[1])

            missing = [item for item in roots if item[0] not in self.scheduled]
            if missing and not capacity_ok:
                return False

            # Watchdog creates one inotify instance per recursive source root
            # and manages the underlying per-directory watches itself.
            for root, catalog_relations, _count in missing:
                handler = _CatalogHandler(self, catalog_relations)
                try:
                    watch = self.observer.schedule(handler, root, recursive=True)
                    self.scheduled[root] = (watch, handler)
                except Exception:
                    logger.exception("No se pudo programar la supervisión recursiva del origen %s",
                                     root)
                    return False

            if not self.started and self.scheduled:
                self.observer.start()
                self.started = True
        logger.info(
            "Supervisión dinámica activa: %s catálogos, %s directorios estimados, "
            "límite kernel=%s watches; reserva=%s.",
            len(roots), required, kernel_limit, self.reserve_watches,
        )
        return bool(capacity_ok and not missing_sources)

    def status(self):
        return dict(self.last_capacity or {})

    def stop(self):
        self.stopped = True
        with self.lock:
            timer = self.flush_timer
            self.flush_timer = None
            self.pending.clear()
        if timer:
            timer.cancel()
        if self.started:
            self.observer.stop()
            self.observer.join(timeout=5)


def start_dynamic_catalog_watcher(relations, enqueue, excluded_folders,
                                  excluded_extensions, reserve_watches=None):
    if platform.system() != "Linux":
        logger.warning("La supervisión dinámica requiere Linux; no se inicia.")
        return None
    watcher = DynamicCatalogWatcher(
        relations, enqueue, excluded_folders, excluded_extensions,
        reserve_watches=reserve_watches,
    )
    if not relations:
        logger.info("No hay catálogos supervisados al inicio; el gestor queda disponible para cambios posteriores.")
    elif not watcher.scheduled:
        logger.warning("La supervisión dinámica permanece inactiva por límites del kernel u origen no accesible.")
    return watcher
