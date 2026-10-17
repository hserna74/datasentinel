(() => {
  const en = document.documentElement.lang === 'en';
  const labels = {
    integrity: en ? 'Integrity scan' : 'Comprobación de integridad',
    backup: en ? 'Backup' : 'Copia de seguridad',
    backup_verification: en ? 'Backup verification' : 'Verificación de copias',
    duplicates: en ? 'Duplicate check' : 'Comprobación de duplicados'
  };
  let operation = null;
  const dialog = document.getElementById('catalog-selection-dialog');
  if (!dialog) return;
  const list = document.getElementById('catalog-selection-list');
  const message = document.getElementById('catalog-selection-message');
  const confirm = document.getElementById('confirm-catalog-selection');
  const cancel = document.getElementById('cancel-catalog-selection');
  const help = document.getElementById('catalog-selection-help');
  const title = document.getElementById('catalog-selection-title');
  document.querySelectorAll('[data-catalog-operation]').forEach(button => {
    button.addEventListener('click', () => openSelection(button.dataset.catalogOperation, button));
  });
  async function openSelection(nextOperation, button) {
    operation = nextOperation;
    list.replaceChildren();
    message.textContent = en ? 'Loading compatible catalogs…' : 'Cargando catálogos compatibles…';
    title.textContent = en ? 'Select catalogs' : 'Seleccionar catálogos';
    help.textContent = (en ? 'Choose one or more catalogs for: ' : 'Elige uno o varios catálogos para: ') + (labels[operation] || operation) + '.';
    confirm.disabled = true;
    button.disabled = true;
    try {
      const response = await fetch('/api/catalog-operations/catalogs?operation=' + encodeURIComponent(operation), {cache:'no-store'});
      const data = await response.json();
      if (!response.ok) throw new Error(data.message || (en ? 'Could not load catalogs.' : 'No se pudieron cargar los catálogos.'));
      if (!(data.catalogs || []).length) {
        message.textContent = en ? 'No compatible active catalogs are available.' : 'No hay catálogos activos compatibles con esta operación.';
      } else {
        for (const catalog of data.catalogs) {
          const label = document.createElement('label');
          label.style.cssText = 'display:flex;align-items:center;gap:10px;padding:10px;border:1px solid var(--line);border-radius:8px;cursor:pointer';
          const checkbox = document.createElement('input');
          checkbox.type = 'checkbox'; checkbox.value = String(catalog.id);
          checkbox.addEventListener('change', () => {
            confirm.disabled = list.querySelectorAll('input:checked').length === 0;
          });
          const name = document.createElement('span'); name.textContent = catalog.name;
          label.append(checkbox, name); list.appendChild(label);
        }
        message.textContent = '';
      }
      dialog.showModal();
    } catch (error) {
      const host = document.getElementById('catalog-operation-message');
      if (host) host.textContent = error.message;
      else alert(error.message);
    } finally { button.disabled = false; }
  }
  // The backup page uses the same persistent task queue as the task-list page.
  const backupUi = document.getElementById('backup-progress-fill') ? {
    badge: document.getElementById('backup-status-badge'),
    text: document.getElementById('backup-status-text'),
    fill: document.getElementById('backup-progress-fill'),
    track: document.getElementById('backup-progress'),
    caption: document.getElementById('backup-progress-caption'),
    file: document.getElementById('backup-current-file'),
    copied: document.getElementById('backup-copied'),
    skipped: document.getElementById('backup-skipped'),
    errors: document.getElementById('backup-errors'),
    cancelButton: document.getElementById('btn-backup-cancel')
  } : null;
  async function refreshBackupStatus() {
    if (!backupUi) return;
    try {
      const response = await fetch('/api/tasks?limit=200', {cache:'no-store'});
      if (!response.ok) return;
      const data = await response.json();
      const tasks = [...(data.active || []), ...(data.history || [])];
      const task = tasks.find(item => item.task_type === 'catalog_operation' &&
        item.payload?.operation === 'backup' && (item.status === 'running' || item.status === 'pending'))
        || tasks.find(item => item.task_type === 'catalog_operation' && item.payload?.operation === 'backup');
      if (!task) return;
      const active = task.status === 'running' || task.status === 'pending';
      const progress = Math.max(0, Math.min(100, Number(task.progress) || 0));
      backupUi.badge.textContent = task.status === 'pending' ? (en ? 'Queued' : 'En cola')
        : task.status === 'running' ? (en ? 'Running' : 'En ejecución')
        : task.status === 'completed' ? (en ? 'Completed' : 'Completado')
        : task.status === 'completed_with_errors' ? (en ? 'Completed with errors' : 'Completado con errores')
        : task.status === 'failed' ? (en ? 'Failed' : 'Fallido')
        : task.status === 'cancelled' ? (en ? 'Cancelled' : 'Cancelado') : task.status;
      backupUi.badge.className = 'badge ' + (active ? 'badge-running' : 'badge-idle');
      backupUi.text.textContent = task.message || task.title || '';
      backupUi.fill.style.width = progress + '%';
      backupUi.track.setAttribute('aria-valuenow', String(progress));
      backupUi.caption.textContent = progress + '%';
      backupUi.file.textContent = task.catalog_name || '';
      backupUi.cancelButton.style.display = active ? '' : 'none';
      const result = task.result || {};
      backupUi.copied.textContent = result.copied ?? '0';
      backupUi.skipped.textContent = result.skipped ?? '0';
      backupUi.errors.textContent = result.errors ?? '0';
    } catch (_) { /* Keep the last known UI state if the queue is temporarily unavailable. */ }
  }
  if (backupUi) { refreshBackupStatus(); setInterval(refreshBackupStatus, 1500); }

  // Keep the duplicate page in sync with the persistent task queue shown on /tasks.
  const duplicatesUi = document.getElementById('duplicates-progress-fill') ? {
    badge: document.getElementById('duplicates-status-badge'),
    text: document.getElementById('duplicates-status-text'),
    fill: document.getElementById('duplicates-progress-fill'),
    track: document.getElementById('duplicates-progress'),
    caption: document.getElementById('duplicates-progress-caption'),
    summary: document.getElementById('duplicates-summary'),
    results: document.getElementById('duplicates-results')
  } : null;
  let lastDuplicateTaskId = null;
  function renderDuplicateResult(task) {
    if (!duplicatesUi || !task || !task.result) return;
    const result = task.result;
    if (!Array.isArray(result.groups)) return;
    duplicatesUi.summary.textContent = en
      ? 'Checked ' + (result.processed ?? 0) + ' files · ' + result.groups.length + ' duplicate groups · ' + (result.issue_count ?? (result.issues || []).length) + ' issues'
      : 'Archivos revisados: ' + (result.processed ?? 0) + ' · grupos duplicados: ' + result.groups.length + ' · incidencias: ' + (result.issue_count ?? (result.issues || []).length);
    duplicatesUi.results.replaceChildren();
    if (!result.groups.length) {
      const empty = document.createElement('p');
      empty.textContent = en ? 'No exact duplicate groups were found.' : 'No se han encontrado grupos de duplicados exactos.';
      duplicatesUi.results.appendChild(empty);
    } else {
      for (const group of result.groups) {
        const card = document.createElement('section');
        card.style.cssText = 'border:1px solid var(--line);border-radius:8px;padding:12px;margin:10px 0;';
        const heading = document.createElement('strong');
        const matchedFiles = Array.isArray(group.files) ? group.files : [];
        heading.textContent = en
          ? matchedFiles.length + ' matching files · ' + Number(group.size || 0).toLocaleString() + ' bytes'
          : matchedFiles.length + ' archivos coincidentes · ' + Number(group.size || 0).toLocaleString() + ' bytes';
        card.appendChild(heading);
        const list = document.createElement('ul');
        list.style.cssText = 'margin:8px 0 0;padding-left:22px;overflow-wrap:anywhere;';
        for (const file of matchedFiles) {
          const item = document.createElement('li');
          item.textContent = (file.catalog ? file.catalog + ' — ' : '') + (file.path || '');
          list.appendChild(item);
        }
        card.appendChild(list);
        duplicatesUi.results.appendChild(card);
      }
    }
    if ((result.issues || []).length) {
      const issues = document.createElement('details');
      const summary = document.createElement('summary');
      summary.textContent = en ? 'Issues (' + result.issues.length + ')' : 'Incidencias (' + result.issues.length + ')';
      issues.appendChild(summary);
      const list = document.createElement('ul');
      for (const issue of result.issues) {
        const item = document.createElement('li');
        item.textContent = [issue.catalog, issue.path, issue.error || issue.issue].filter(Boolean).join(' — ');
        list.appendChild(item);
      }
      issues.appendChild(list);
      duplicatesUi.results.appendChild(issues);
    }
  }
  async function refreshDuplicatesStatus() {
    if (!duplicatesUi) return;
    try {
      const response = await fetch('/api/tasks?limit=200', {cache:'no-store'});
      if (!response.ok) return;
      const data = await response.json();
      const tasks = [...(data.active || []), ...(data.history || [])]
        .filter(item => item.task_type === 'catalog_operation' && item.payload?.operation === 'duplicates');
      const task = tasks.find(item => item.status === 'running' || item.status === 'pending') || tasks[0];
      if (!task) return;
      const active = task.status === 'running' || task.status === 'pending';
      const progress = Math.max(0, Math.min(100, Number(task.progress) || 0));
      const statuses = {
        pending: en ? 'Queued' : 'En cola',
        running: en ? 'Running' : 'En ejecución',
        completed: en ? 'Completed' : 'Completada',
        completed_with_errors: en ? 'Completed with errors' : 'Completada con errores',
        failed: en ? 'Failed' : 'Fallida',
        cancelled: en ? 'Cancelled' : 'Cancelada',
        interrupted: en ? 'Interrupted' : 'Interrumpida'
      };
      duplicatesUi.badge.textContent = statuses[task.status] || task.status;
      duplicatesUi.badge.className = 'badge ' + (active ? 'badge-running' : 'badge-idle');
      duplicatesUi.text.textContent = task.error || task.message || task.title || '';
      duplicatesUi.fill.style.width = progress + '%';
      duplicatesUi.track.setAttribute('aria-valuenow', String(progress));
      duplicatesUi.caption.textContent = progress + '%';
      if (task.id !== lastDuplicateTaskId || !active) {
        lastDuplicateTaskId = task.id;
        renderDuplicateResult(task);
      }
    } catch (_) { /* Keep the last known UI state if the queue is temporarily unavailable. */ }
  }
  if (duplicatesUi) { refreshDuplicatesStatus(); setInterval(refreshDuplicatesStatus, 1500); }
  cancel.addEventListener('click', () => { dialog.close(); operation = null; reviewingConflicts = false; pendingConflicts = []; selectedCatalogIds = []; confirm.textContent = en ? 'Confirm selection' : 'Confirmar selección'; list.replaceChildren(); message.textContent = ''; });
  let reviewingConflicts = false;
  let pendingConflicts = [];
  let selectedCatalogIds = [];
  confirm.addEventListener('click', async () => {
    const ids = reviewingConflicts ? selectedCatalogIds : [...list.querySelectorAll('input[type="checkbox"]:checked')].map(input => Number(input.value));
    if (!reviewingConflicts && !ids.length) {
      message.textContent = en ? 'Select at least one catalog.' : 'Selecciona al menos un catálogo.';
      return;
    }
    confirm.disabled = true;
    try {
      if (operation === 'backup' && !reviewingConflicts) {
        selectedCatalogIds = ids.slice();
        message.textContent = en ? 'Checking for CRC conflicts…' : 'Buscando conflictos de CRC…';
        const response = await fetch('/api/catalog-operations/backup-conflicts', {
          method:'POST', headers:{'Content-Type':'application/json'},
          body:JSON.stringify({catalog_ids:ids})
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.message || (en ? 'Could not inspect backup conflicts.' : 'No se pudieron revisar los conflictos.'));
        pendingConflicts = (data.conflicts || []).filter(item => item.valid);
        const invalid = (data.conflicts || []).filter(item => !item.valid);
        if (pendingConflicts.length || invalid.length) {
          reviewingConflicts = true;
          list.replaceChildren();
          title.textContent = en ? 'Review files with different CRC32' : 'Revisar archivos con CRC32 diferente';
          help.textContent = en
            ? 'Select overwrite only for files whose source version should replace the backup. Unselected files are preserved.'
            : 'Marca sobrescribir solo en los archivos cuyo origen debe reemplazar la copia. Los no marcados se conservan.';
          message.textContent = invalid.length
            ? (en ? invalid.length + ' invalid file conflict(s) will not be overwritten.' : invalid.length + ' conflicto(s) con archivos no válidos no se sobrescribirán.')
            : '';
          pendingConflicts.forEach((conflict, index) => {
            const card = document.createElement('label');
            card.style.cssText = 'display:block;border:1px solid var(--line);border-radius:8px;padding:12px;margin:8px 0;overflow-wrap:anywhere;';
            const choice = document.createElement('input');
            choice.type = 'checkbox';
            choice.dataset.conflictIndex = String(index);
            choice.style.marginRight = '8px';
            const heading = document.createElement('strong');
            heading.textContent = (conflict.catalog || '') + ' — ' + conflict.relative_path;
            const details = document.createElement('div');
            details.style.cssText = 'font-size:.9em;color:var(--muted);margin-top:6px;white-space:pre-wrap;';
            details.textContent = (en ? 'Source: ' : 'Origen: ') + conflict.source_path + '\n' +
              (en ? 'Backup: ' : 'Destino: ') + conflict.destination_path + '\n' +
              'CRC32: ' + conflict.source_crc32 + ' → ' + conflict.destination_crc32 + '\n' +
              (en ? 'Size: ' : 'Tamaño: ') + Number(conflict.source_size).toLocaleString() + ' / ' +
              Number(conflict.destination_size).toLocaleString() + ' bytes';
            const media = document.createElement('div');
            media.style.cssText = 'display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;margin-top:10px;';
            const extension = (conflict.extension || '').toLowerCase();
            const isImage = ['.jpg','.jpeg','.png','.webp','.bmp','.gif','.tif','.tiff'].includes(extension);
            const isVideo = ['.mp4','.mov','.m4v','.webm','.ogv'].includes(extension);
            if (isImage || isVideo) {
              [[en ? 'Source' : 'Origen', conflict.source_path], [en ? 'Backup' : 'Copia', conflict.destination_path]].forEach(([caption, path]) => {
                const preview = document.createElement('div');
                const label = document.createElement('div');
                label.textContent = caption;
                label.style.fontWeight = '600';
                const url = '/api/catalog-operations/backup-conflict-preview?path=' + encodeURIComponent(path);
                let visual;
                if (isImage) {
                  visual = document.createElement('img');
                  visual.alt = caption + ' ' + conflict.relative_path;
                  visual.loading = 'lazy';
                  visual.style.cssText = 'display:block;width:100%;max-height:220px;object-fit:contain;background:var(--line);border-radius:6px;';
                } else {
                  visual = document.createElement('video');
                  visual.controls = true;
                  visual.preload = 'metadata';
                  visual.style.cssText = 'display:block;width:100%;max-height:220px;background:#111;border-radius:6px;';
                }
                visual.src = url;
                preview.append(label, visual);
                media.appendChild(preview);
              });
            }
            const action = document.createElement('span');
            action.textContent = en ? 'Overwrite destination with source' : 'Sobrescribir destino con el origen';
            card.append(choice, action, heading, media, details);
            list.appendChild(card);
          });
          invalid.forEach(conflict => {
            const item = document.createElement('div');
            item.style.cssText = 'border:1px solid var(--line);border-radius:8px;padding:12px;margin:8px 0;overflow-wrap:anywhere;';
            item.textContent = (en ? 'Not eligible for overwrite: ' : 'No apto para sobrescribir: ') +
              conflict.relative_path + ' — ' + (conflict.validation_detail || 'INVALID');
            list.appendChild(item);
          });
          confirm.textContent = en ? 'Queue backup with these decisions' : 'Encolar backup con estas decisiones';
          confirm.disabled = false;
          return;
        }
      }
      const decisions = {};
      if (reviewingConflicts) {
        list.querySelectorAll('input[data-conflict-index]:checked').forEach(input => {
          const conflict = pendingConflicts[Number(input.dataset.conflictIndex)];
          if (conflict) decisions[conflict.source_path] = true;
        });
      }
      const response = await fetch('/api/catalog-operations/enqueue', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({operation,catalog_ids:ids, conflict_decisions:decisions})
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.message || (en ? 'Could not queue operation.' : 'No se pudo encolar la operación.'));
      dialog.close();
      const host = document.getElementById('catalog-operation-message');
      if (host) host.textContent = en ? 'Operation added to the task queue.' : 'Operación añadida a la cola de tareas.';
      operation = null; reviewingConflicts = false; pendingConflicts = []; selectedCatalogIds = [];
      list.replaceChildren(); message.textContent = '';
      confirm.textContent = en ? 'Confirm selection' : 'Confirmar selección';
      if (document.body.dataset.page === 'tasks' && typeof refreshTasks === 'function') refreshTasks();
    } catch (error) {
      message.textContent = error.message;
    } finally { confirm.disabled = false; }
  });
})();