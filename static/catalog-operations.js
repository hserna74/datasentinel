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
  cancel.addEventListener('click', () => { dialog.close(); operation = null; list.replaceChildren(); message.textContent = ''; });
  confirm.addEventListener('click', async () => {
    const ids = [...list.querySelectorAll('input:checked')].map(input => Number(input.value));
    if (!ids.length) { message.textContent = en ? 'Select at least one catalog.' : 'Selecciona al menos un catálogo.'; return; }
    confirm.disabled = true;
    message.textContent = en ? 'Adding task to queue…' : 'Añadiendo tarea a la cola…';
    try {
      const response = await fetch('/api/catalog-operations/enqueue', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({operation,catalog_ids:ids})});
      const data = await response.json();
      if (!response.ok) throw new Error(data.message || (en ? 'Could not queue operation.' : 'No se pudo encolar la operación.'));
      dialog.close();
      const host = document.getElementById('catalog-operation-message');
      if (host) host.textContent = en ? 'Operation added to the task queue.' : 'Operación añadida a la cola de tareas.';
      operation = null; list.replaceChildren(); message.textContent = '';
      if (document.body.dataset.page === 'tasks' && typeof refreshTasks === 'function') refreshTasks();
    } catch (error) { message.textContent = error.message; }
    finally { confirm.disabled = false; }
  });
})();