(() => {
  const en = document.documentElement.lang === 'en';
  const labels = {
    integrity: en ? 'Integrity scan' : 'Comprobación de integridad',
    backup: en ? 'Backup' : 'Copia de seguridad',
    backup_verification: en ? 'Backup verification' : 'Verificación de copias',
    duplicates: en ? 'Duplicate check' : 'Comprobación de duplicados',
  };
  let operation = null;
  let lastIntegrityTaskId = null;
  const integrityUi = document.getElementById('progress-fill') ? {
    badge: document.getElementById('status-badge'),
    text: document.getElementById('status-text'),
    detail: document.getElementById('status-file'),
    fill: document.getElementById('progress-fill'),
    button: document.getElementById('btn-scan')
  } : null;
  const dialog = document.getElementById('catalog-selection-dialog');
  if (!dialog) return;
  const list = document.getElementById('catalog-selection-list');
  const message = document.getElementById('catalog-selection-message');
  const confirm = document.getElementById('confirm-catalog-selection');
  const cancel = document.getElementById('cancel-catalog-selection');
  const help = document.getElementById('catalog-selection-help');
  const title = document.getElementById('catalog-selection-title');
  const forceCrcCheckbox = document.getElementById('force-crc-recalculation');
  const forceCrcWarning = document.getElementById('force-crc-warning');
  if (forceCrcCheckbox && forceCrcWarning) {
    forceCrcCheckbox.addEventListener('change', () => {
      forceCrcWarning.hidden = !forceCrcCheckbox.checked;
    });
  }
  document.querySelectorAll('[data-catalog-operation]').forEach(button => {
    button.addEventListener('click', () => openSelection(button.dataset.catalogOperation, button));
  });
  const tree = document.getElementById('catalog-selection-tree');
  const selectedByCatalog = new Map(), excludedByCatalog = new Map();
  async function openSelection(nextOperation, button) {
    operation = nextOperation; list.replaceChildren(); tree.replaceChildren();
    selectedByCatalog.clear(); excludedByCatalog.clear();
    message.textContent = en ? 'Loading compatible catalogs…' : 'Cargando catálogos compatibles…';
    title.textContent = en ? 'Select catalogs and files' : 'Seleccionar catálogos y ficheros';
    help.textContent = (en ? 'Expand a catalog and select files/folders for: ' : 'Despliega un catálogo y marca ficheros/carpetas para: ') + (labels[operation] || operation) + '.';
    confirm.disabled = true; button.disabled = true;
    try {
      const response = await fetch('/api/catalog-operations/catalogs?operation=' + encodeURIComponent(operation), {cache:'no-store'});
      const data = await response.json();
      if (!response.ok) throw new Error(data.message || 'No se pudieron cargar los catálogos.');
      const root = document.createElement('div');
      root.textContent = '/';
      root.setAttribute('aria-label', en ? 'Root' : 'Raíz');
      root.style.cssText = 'font-weight:700;padding:8px 10px;border:1px solid var(--line);border-radius:8px;margin-bottom:6px;';
      tree.appendChild(root);
      for (const catalog of data.catalogs || []) {
        const id = String(catalog.id);
        const row = document.createElement('div');
        row.style.cssText = 'display:flex;align-items:center;gap:8px;padding:8px;margin-left:18px;border:1px solid var(--line);border-radius:8px;';
        const expander = document.createElement('button');
        expander.type = 'button'; expander.textContent = '▸';
        expander.setAttribute('aria-label', en ? 'Expand catalog' : 'Desplegar catálogo');
        expander.style.cssText = 'width:22px;padding:0;border:0;background:transparent;flex:none;';
        const catalogCheckbox = document.createElement('input');
        catalogCheckbox.type = 'checkbox';
        catalogCheckbox.setAttribute('aria-label', (en ? 'Select catalog ' : 'Seleccionar catálogo ') + catalog.name);
        const icon = document.createElement('span'); icon.textContent = '🗂️';
        const name = document.createElement('span'); name.textContent = catalog.name; name.style.cssText = 'font-weight:600;overflow-wrap:anywhere;flex:1;';
        row.append(expander, catalogCheckbox, icon, name); tree.appendChild(row);
        catalogCheckbox.addEventListener('change', () => {
          if (catalogCheckbox.checked) {
            selectedByCatalog.set(id, [{path:'', type:'directory'}]);
            excludedByCatalog.set(id, []);
          } else {
            selectedByCatalog.delete(id);
            excludedByCatalog.delete(id);
          }
          updateConfirm();
        });
        const panelHost = document.createElement('div'); panelHost.style.display = 'none'; panelHost.style.marginLeft = '18px'; tree.appendChild(panelHost);
        let opened = false;
        expander.addEventListener('click', async () => {
          if (!opened) {
            expander.disabled = true;
            try {
              selectedByCatalog.set(id, selectedByCatalog.get(id) || []);
              excludedByCatalog.set(id, excludedByCatalog.get(id) || []);
              const res = await fetch('/api/catalog-operations/tree?operation=' + encodeURIComponent(operation) + '&catalog_id=' + encodeURIComponent(id) + '&parent_path=', {cache:'no-store'});
              const body = await res.json();
              if (!res.ok) throw new Error(body.message || 'No se pudieron cargar los ficheros.');
              renderTree(catalog, body.nodes || [], panelHost);
              panelHost.style.display = '';
              expander.textContent = '▾'; opened = true; message.textContent = '';
            } catch (error) {
              selectedByCatalog.delete(id); excludedByCatalog.delete(id); message.textContent = error.message;
            } finally { expander.disabled = false; updateConfirm(); }
          } else {
            opened = false; panelHost.style.display = 'none'; expander.textContent = '▸';
          }
        });
      }
      dialog.showModal();
      message.textContent = en ? 'Expand a catalog, then select at least one file/folder.' : 'Despliega un catálogo y selecciona al menos un fichero o carpeta.';
    } catch (error) { const host=document.getElementById('catalog-operation-message'); if(host)host.textContent=error.message; else alert(error.message); }
    finally { button.disabled = false; }
  }
  function renderTree(catalog, nodes, panel) {
    const id=String(catalog.id);
    // Reuse the catalog's panel on every expansion; never append another copy of its tree.
    panel.replaceChildren();
    panel.dataset.treeCatalog=id;
    panel.style.cssText='border-left:1px solid var(--line);padding:6px 0 6px 10px;margin:4px 0 8px 18px;';
    const search=document.createElement('input'); search.type='search'; search.placeholder=en?'Filter files/folders…':'Filtrar ficheros/carpetas…'; search.style.cssText='width:100%;margin:8px 0;padding:8px;'; panel.appendChild(search);
    const host=document.createElement('div'); host.style.cssText='display:grid;gap:3px;'; panel.appendChild(host);
    const loaded=new Set(), checks=new Map();
    function recordSelection(){const selected=[],excluded=[];if(catalogCheckboxFor(id)?.checked)selected.push({path:'',type:'directory'});for(const [path,item] of checks){if(item.cb.checked)selected.push({path,type:item.node.type});else if(item.touched)excluded.push({path,type:item.node.type});}selectedByCatalog.set(id,selected);excludedByCatalog.set(id,excluded);updateConfirm();}
    function catalogCheckboxFor(catalogId){return [...tree.querySelectorAll('input[type="checkbox"][aria-label]')].find(input=>input.getAttribute('aria-label')===(en?'Select catalog ':'Seleccionar catálogo ')+(catalog.name||''));}
    async function loadChildren(parentPath,target,depth){
      if(loaded.has(parentPath))return; loaded.add(parentPath);
      const url='/api/catalog-operations/tree?operation='+encodeURIComponent(operation)+'&catalog_id='+encodeURIComponent(id)+'&parent_path='+encodeURIComponent(parentPath);
      const response=await fetch(url,{cache:'no-store'}),data=await response.json();
      if(!response.ok){loaded.delete(parentPath);throw new Error(data.message||'No se pudieron cargar los ficheros.');}
      const children=[...(data.nodes||[])].sort((a,b)=>a.type===b.type?a.name.localeCompare(b.name,undefined,{sensitivity:'base'}):(a.type==='directory'?-1:1));
      if(!children.length&&parentPath===''){const empty=document.createElement('p');empty.style.color='var(--muted)';empty.textContent=en?'No indexed files yet. Wait for the periodic catalog refresh.':'Todavía no hay ficheros indexados. Espera a la actualización periódica del catálogo.';target.appendChild(empty);}
      for(const node of children){
        const row=document.createElement('div');row.style.cssText='display:flex;align-items:center;gap:7px;min-width:0;padding:2px 0;margin-left:'+Math.min(depth,12)*14+'px;';
        const expander=document.createElement('button');expander.type='button';expander.textContent=node.type==='directory'?'▸':'';expander.setAttribute('aria-label',en?'Expand folder':'Desplegar carpeta');expander.style.cssText='width:22px;padding:0;border:0;background:transparent;flex:none;';
        const cb=document.createElement('input');cb.type='checkbox';const icon=document.createElement('span');icon.textContent=node.type==='directory'?'📁':'📄';
        const name=document.createElement('span');name.textContent=node.name;name.style.cssText='overflow-wrap:anywhere;min-width:0;';
        row.append(expander,cb,icon,name);target.appendChild(row);
        const item={node,cb,row,childrenHost:null,expanded:false,touched:false};for(const [ancestorPath,ancestor] of checks){if(node.path.startsWith(ancestorPath+'/')&&ancestor.node.type==='directory'&&ancestor.cb.checked)cb.checked=true;}checks.set(node.path,item);
        if(node.type==='directory'){
          const childrenHost=document.createElement('div');childrenHost.style.display='none';target.appendChild(childrenHost);item.childrenHost=childrenHost;
          expander.addEventListener('click',async()=>{if(!item.expanded){try{await loadChildren(node.path,childrenHost,depth+1);item.expanded=true;childrenHost.style.display='';expander.textContent='▾';}catch(error){message.textContent=error.message;}}else{item.expanded=false;childrenHost.style.display='none';expander.textContent='▸';}});
        }else{expander.disabled=true;expander.style.visibility='hidden';}
        cb.addEventListener('change',()=>{item.touched=true;for(const [path,descendant] of checks)if(path.startsWith(node.path+'/')){descendant.cb.checked=cb.checked;descendant.touched=true;}recordSelection();});
      }
    }
    search.addEventListener('input',()=>{const q=search.value.trim().toLowerCase();for(const item of checks.values()){item.row.style.display=!q||item.node.path.toLowerCase().includes(q)?'':'none';if(item.childrenHost&&q)item.childrenHost.style.display='';}});
    loadChildren('',host,0).catch(error=>{message.textContent=error.message;});
  }
  function updateConfirm(){
    const chosen=[...selectedByCatalog.keys()].filter(id=>(selectedByCatalog.get(id)||[]).some(entry=>!(excludedByCatalog.get(id)||[]).some(ex=>ex.path===entry.path&&ex.type===entry.type)));
    confirm.disabled=!chosen.length;
  }
  // The backup page presents a read-only projection of the persistent task queue.
  async function refreshBackupStatus() {
    const body = document.getElementById('backup-task-list');
    if (!body) return;
    try {
      const response = await fetch('/api/tasks?limit=1000', {cache:'no-store'});
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const data = await response.json();
      const tasks = [...(data.active || []), ...(data.history || [])]
        .filter(task => task.task_type === 'backup' ||
          (task.task_type === 'catalog_operation' && task.payload?.operation === 'backup'))
        .sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')));
      body.replaceChildren();
      if (!tasks.length) {
        const row = document.createElement('tr');
        const cell = document.createElement('td');
        cell.colSpan = 7;
        cell.textContent = en ? 'No backup tasks to show.' : 'No hay tareas de copia de seguridad que mostrar.';
        row.appendChild(cell);
        body.appendChild(row);
      } else {
        const labels = {
          pending: en ? 'Queued' : 'En cola',
          running: en ? 'Running' : 'En ejecución',
          completed: en ? 'Completed' : 'Completada',
          completed_with_errors: en ? 'Completed with issues' : 'Completada con incidencias',
          failed: en ? 'Failed' : 'Fallida',
          cancelled: en ? 'Cancelled' : 'Cancelada',
          interrupted: en ? 'Interrupted by restart' : 'Interrumpida por reinicio'
        };
        const formatDate = value => {
          if (!value) return '—';
          const date = new Date(value);
          if (Number.isNaN(date.getTime())) return value;
          try {
            return new Intl.DateTimeFormat(undefined, {
              timeZone: document.body.dataset.timezone || 'Europe/Madrid',
              year: 'numeric', month: '2-digit', day: '2-digit',
              hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false
            }).format(date);
          } catch (_) { return date.toLocaleString(); }
        };
        const addCell = (row, value) => {
          const cell = document.createElement('td');
          cell.textContent = value == null || value === '' ? '—' : String(value);
          row.appendChild(cell);
          return cell;
        };
        for (const task of tasks) {
          const row = document.createElement('tr');
          addCell(row, task.title || task.task_type);
          addCell(row, task.catalog_name || task.payload?.library || '—');
          addCell(row, labels[task.status] || task.status || '—');
          const progressCell = addCell(row, '');
          const track = document.createElement('div');
          track.className = 'progress-bar-bg';
          const fill = document.createElement('div');
          fill.className = 'progress-bar-fill';
          const percent = Math.max(0, Math.min(100, Number(task.progress) || 0));
          fill.style.width = percent + '%';
          track.appendChild(fill);
          progressCell.appendChild(track);
          const progressLabel = document.createElement('small');
          progressLabel.textContent = percent + '%';
          progressCell.appendChild(progressLabel);
          addCell(row, formatDate(task.created_at));
          const result = task.result && typeof task.result === 'object' ? task.result : {};
          const resultSummary = Object.entries(result)
            .filter(([, value]) => value == null || ['string', 'number', 'boolean'].includes(typeof value))
            .map(([key, value]) => key + ': ' + (value == null ? '—' : String(value))).join(' · ');
          addCell(row, task.error || resultSummary || task.message || '—');
          addCell(row, formatDate(task.finished_at));
          body.appendChild(row);
        }
      }
      if (window.refreshTableTools) window.refreshTableTools(body);
      const current = tasks.find(task => task.status === 'running' || task.status === 'pending') || tasks[0];
      if (current) {
        if (Array.isArray(current.result?.conflicts)) renderBackupConflicts(current);
        else {
          const conflictsPanel = document.getElementById('backup-conflicts-panel');
          if (conflictsPanel) conflictsPanel.style.display = 'none';
        }
        renderBackupRelationStats(current);
      } else {
        const conflictsPanel = document.getElementById('backup-conflicts-panel');
        if (conflictsPanel) conflictsPanel.style.display = 'none';
        renderBackupRelationStats(null);
      }
    } catch (_) {
      body.replaceChildren();
      const row = document.createElement('tr');
      const cell = document.createElement('td');
      cell.colSpan = 7;
      cell.textContent = en ? 'Could not load backup task activity.' : 'No se pudo cargar la actividad de copias de seguridad.';
      row.appendChild(cell);
      body.appendChild(row);
    }
  }
  function renderBackupRelationStats(task) {
    const panel = document.getElementById('backup-relation-stats-panel');
    const host = document.getElementById('backup-relation-stats-list');
    if (!panel || !host) return;
    const relationStats = task?.result?.relation_stats;
    if (!relationStats || typeof relationStats !== 'object') {
      panel.style.display = 'none';
      return;
    }
    const entries = Object.values(relationStats);
    panel.style.display = entries.length ? '' : 'none';
    host.replaceChildren();
    for (const stats of entries) {
      const card = document.createElement('article');
      card.style.cssText = 'border:1px solid var(--line);border-radius:10px;padding:12px;margin:10px 0;';
      const heading = document.createElement('h4');
      heading.textContent = stats.name || (en ? 'Backup' : 'Backup');
      card.appendChild(heading);
      const list = document.createElement('ul');
      list.style.cssText = 'margin:8px 0 0;padding-left:22px;';
      const metrics = [
        [en ? 'Copied because missing at destination' : 'Copiados por ausencia en destino', stats.copied_missing_destination],
        [en ? 'Copied because destination was invalid' : 'Copiados por destino inválido', stats.copied_invalid_destination],
        [en ? 'Skipped because destination already existed' : 'Omitidos por existencia en destino', stats.skipped_existing_destination],
        [en ? 'CRC32 conflicts awaiting decision' : 'Conflictos CRC32 pendientes de decisión', stats.crc_conflicts]
      ];
      for (const [label, value] of metrics) {
        const item = document.createElement('li');
        item.textContent = label + ': ' + Number(value || 0);
        list.appendChild(item);
      }
      card.appendChild(list);
      host.appendChild(card);
    }
  }
  let lastBackupConflictTaskId = null;
  function renderBackupConflicts(task) {
    const panel = document.getElementById('backup-conflicts-panel');
    const host = document.getElementById('backup-conflicts-list');
    const conflicts = task?.result?.conflicts;
    if (!panel || !host || !Array.isArray(conflicts) || task.id === lastBackupConflictTaskId) return;
    lastBackupConflictTaskId = task.id;
    panel.style.display = conflicts.length ? '' : 'none';
    host.replaceChildren();
    for (const conflict of conflicts) {
      const card = document.createElement('article');
      card.style.cssText = 'border:1px solid var(--line);border-radius:10px;padding:14px;margin:12px 0;';
      const heading = document.createElement('h4');
      heading.textContent = (conflict.relation_name || '') + ' · ' + (conflict.relative_path || conflict.filename || '');
      heading.style.overflowWrap = 'anywhere';
      card.appendChild(heading);
      const crc = document.createElement('p');
      crc.style.cssText = 'font-size:.9em;color:var(--muted);overflow-wrap:anywhere;';
      crc.textContent = (en ? 'Source CRC32: ' : 'CRC32 origen: ') + conflict.source_crc + ' · ' +
        (en ? 'Backup CRC32: ' : 'CRC32 backup: ') + conflict.destination_crc;
      card.appendChild(crc);
      if (conflict.category === 'Fotos') {
        const comparison = document.createElement('div');
        comparison.style.cssText = 'display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin:12px 0;';
        for (const side of ['source', 'destination']) {
          const column = document.createElement('div');
          const label = document.createElement('strong');
          label.textContent = side === 'source' ? (en ? 'Source' : 'Origen') : (en ? 'Backup destination' : 'Destino del backup');
          const img = document.createElement('img');
          img.alt = label.textContent;
          img.loading = 'lazy';
          img.style.cssText = 'display:block;width:100%;max-height:260px;object-fit:contain;margin-top:6px;border-radius:6px;background:var(--surface);';
          img.src = '/api/backup/conflicts/thumbnail?relation_id=' + encodeURIComponent(conflict.relation_id) +
            '&relative_path=' + encodeURIComponent(conflict.relative_path) + '&side=' + side;
          column.append(label, img);
          comparison.appendChild(column);
        }
        card.appendChild(comparison);
      }
      const actions = document.createElement('div');
      actions.style.cssText = 'display:flex;gap:10px;flex-wrap:wrap;margin-top:12px;';
      const overwrite = document.createElement('button');
      overwrite.type = 'button';
      overwrite.textContent = en ? 'Overwrite with source' : 'Sobrescribir con el origen';
      const keep = document.createElement('button');
      keep.type = 'button';
      keep.className = 'btn-secondary';
      keep.textContent = en ? 'Keep destination' : 'No sobrescribir';
      const status = document.createElement('p');
      status.style.cssText = 'margin:8px 0 0;color:var(--muted);';
      async function decide(shouldOverwrite) {
        overwrite.disabled = true; keep.disabled = true;
        status.textContent = en ? 'Saving decision…' : 'Guardando decisión…';
        try {
          const response = await fetch('/api/backup/conflicts/resolve', {
            method:'POST', headers:{'Content-Type':'application/json'},
            body:JSON.stringify({relation_id:conflict.relation_id, relative_path:conflict.relative_path, overwrite:shouldOverwrite})
          });
          const data = await response.json();
          if (!response.ok) throw new Error(data.message || (en ? 'Could not resolve conflict.' : 'No se pudo resolver el conflicto.'));
          status.textContent = shouldOverwrite
            ? (en ? 'Source copied and CRC32 verified.' : 'Origen copiado y CRC32 verificado.')
            : (en ? 'Destination kept unchanged.' : 'Destino conservado sin cambios.');
          card.dataset.resolved = 'true';
        } catch (error) {
          status.textContent = error.message;
          overwrite.disabled = false; keep.disabled = false;
        }
      }
      overwrite.addEventListener('click', () => decide(true));
      keep.addEventListener('click', () => decide(false));
      actions.append(overwrite, keep);
      card.append(actions, status);
      host.appendChild(card);
    }
  }


  // The integrity page shows only pending/running integrity tasks; completed history stays in /tasks.
  async function refreshIntegrityTaskList() {
    const body = document.getElementById('integrity-task-list');
    if (!body) return;
    try {
      const response = await fetch('/api/tasks?limit=1000', {cache:'no-store'});
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const data = await response.json();
      const tasks = [...(data.active || []), ...(data.history || [])]
        .filter(task => task.task_type === 'catalog_operation' && task.payload?.operation === 'integrity' &&
          (task.status === 'pending' || task.status === 'running'))
        .sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')));
      body.replaceChildren();
      if (!tasks.length) {
        const row = document.createElement('tr');
        const cell = document.createElement('td');
        cell.colSpan = 5;
        cell.textContent = en ? 'No active or queued integrity checks.' : 'No hay comprobaciones de integridad activas o en cola.';
        row.appendChild(cell); body.appendChild(row); return;
      }
      const statusLabels = {pending: en ? 'Queued' : 'En cola', running: en ? 'Running' : 'En ejecución'};
      const formatDate = value => {
        if (!value) return '—';
        const date = new Date(value);
        if (Number.isNaN(date.getTime())) return value;
        try { return new Intl.DateTimeFormat(undefined, {timeZone:document.body.dataset.timezone || 'Europe/Madrid',
          year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(date); }
        catch (_) { return date.toLocaleString(); }
      };
      for (const task of tasks) {
        const row = document.createElement('tr');
        const add = value => { const cell=document.createElement('td'); cell.textContent=value == null || value === '' ? '—' : String(value); row.appendChild(cell); };
        add(task.title || (en ? 'Integrity check' : 'Comprobación de integridad'));
        add(task.catalog_name || task.payload?.library || '—');
        add(statusLabels[task.status] || task.status);
        const progressCell=document.createElement('td');
        const track=document.createElement('div'); track.className='progress-bar-bg';
        const fill=document.createElement('div'); fill.className='progress-bar-fill';
        const percent=Math.max(0,Math.min(100,Number(task.progress)||0)); fill.style.width=percent+'%';
        track.appendChild(fill); progressCell.appendChild(track);
        const label=document.createElement('small'); label.textContent=percent+'%'; progressCell.appendChild(label);
        row.appendChild(progressCell);
        add(formatDate(task.created_at));
        body.appendChild(row);
      }
      if (window.refreshTableTools) window.refreshTableTools(body);
    } catch (_) {
      body.replaceChildren();
      const row=document.createElement('tr'); const cell=document.createElement('td'); cell.colSpan=5;
      cell.textContent=en ? 'Could not load integrity task activity.' : 'No se pudo cargar la actividad de integridad.';
      row.appendChild(cell); body.appendChild(row);
    }
  }
  if (document.getElementById('integrity-task-list')) {
    refreshIntegrityTaskList();
    setInterval(refreshIntegrityTaskList, 2000);
  }

  if (document.getElementById('backup-task-list')) { refreshBackupStatus(); setInterval(refreshBackupStatus, 2000); }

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
          item.style.cssText = 'margin:10px 0;overflow-wrap:anywhere;';
          const filepath = file.path || '';
          const ext = filepath.split('.').pop().toLowerCase();
          const imageExtensions = new Set(['jpg','jpeg','png','gif','webp','bmp','tif','tiff','avif','heic','heif']);
          if (imageExtensions.has(ext)) {
            const preview = document.createElement('img');
            preview.src = '/api/photo/preview?path=' + encodeURIComponent(filepath);
            preview.alt = en ? 'Duplicate image preview' : 'Vista previa de imagen duplicada';
            preview.loading = 'lazy';
            preview.style.cssText = 'display:block;max-width:240px;max-height:160px;object-fit:contain;margin:6px 0;border-radius:6px;background:var(--surface);';
            item.appendChild(preview);
          }
          const label = document.createElement('div');
          label.textContent = (file.catalog ? file.catalog + ' — ' : '') + filepath;
          item.appendChild(label);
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
  function renderIntegrityTask(task) {
    if (!integrityUi) return;
    const active = task.status === 'pending' || task.status === 'running';
    const statuses = {
      pending: en ? 'Queued' : 'En cola',
      running: en ? 'Running' : 'En ejecución',
      completed: en ? 'Completed' : 'Completada',
      completed_with_errors: en ? 'Completed with issues' : 'Completada con incidencias',
      failed: en ? 'Failed' : 'Fallida',
      cancelled: en ? 'Cancelled' : 'Cancelada',
      interrupted: en ? 'Interrupted by restart' : 'Interrumpida por reinicio'
    };
    integrityUi.badge.textContent = statuses[task.status] || task.status;
    integrityUi.badge.className = 'badge ' + (active ? 'badge-running' : 'badge-idle');
    integrityUi.text.textContent = task.error || task.message || task.title || '';
    const progress = Math.max(0, Math.min(100, Number(task.progress) || 0));
    integrityUi.fill.style.width = progress + '%';
    if (integrityUi.button) integrityUi.button.disabled = active;
    const details = [];
    if (task.catalog_name) details.push((en ? 'Catalogs: ' : 'Catálogos: ') + task.catalog_name);
    const result = task.result || {};
    if (!active && result.operation === 'integrity') {
      details.push((en ? 'Files checked: ' : 'Archivos comprobados: ') +
        Number(result.processed || 0) + '/' + Number(result.catalog_total || 0));
      details.push((en ? 'Errors: ' : 'Errores: ') +
        Number(result.errors || 0) + ' · ' +
        (en ? 'Incidents: ' : 'Incidencias: ') +
        Number(result.issue_count ?? (result.issues || []).length));
    }
    integrityUi.detail.textContent = details.join(' — ');
  }

  async function refreshIntegrityStatus() {
    if (!integrityUi) return;
    try {
      const response = await fetch('/api/tasks?limit=200', {cache:'no-store'});
      if (!response.ok) throw new Error('HTTP ' + response.status);
      const data = await response.json();
      const tasks = [...(data.active || []), ...(data.history || [])]
        .filter(item => item.task_type === 'catalog_operation' && item.payload?.operation === 'integrity');
      const task = (lastIntegrityTaskId && tasks.find(item => item.id === lastIntegrityTaskId))
        || tasks.find(item => item.status === 'running' || item.status === 'pending')
        || tasks[0];
      if (task) {
        renderIntegrityTask(task);
        return;
      }
      integrityUi.badge.textContent = en ? 'No task found' : 'Sin tarea en la cola';
      integrityUi.badge.className = 'badge badge-idle';
      integrityUi.fill.style.width = '0%';
      if (integrityUi.button) integrityUi.button.disabled = false;
      integrityUi.text.textContent = lastIntegrityTaskId
        ? (en
            ? 'The server accepted the request, but the task is not visible in the task queue. Check the server logs and /api/tasks.'
            : 'El servidor aceptó la solicitud, pero la tarea no aparece en la cola. Hay que revisar los logs del servidor y /api/tasks.')
        : (en
            ? 'No integrity task is currently recorded. Click Scan now to start one.'
            : 'No hay ninguna comprobación de integridad registrada. Pulsa Escanear ahora para iniciar una.');
      integrityUi.detail.textContent = '';
    } catch (error) {
      integrityUi.badge.textContent = en ? 'Status unavailable' : 'Estado no disponible';
      integrityUi.badge.className = 'badge badge-idle';
      integrityUi.text.textContent = (en ? 'Could not read the task queue: ' : 'No se pudo consultar la cola de tareas: ') + error.message;
    }
  }
  if (integrityUi) {
    refreshIntegrityStatus();
    setInterval(refreshIntegrityStatus, 1500);
  }

  cancel.addEventListener('click', () => { dialog.close(); operation = null; list.replaceChildren(); tree.replaceChildren(); selectedByCatalog.clear(); excludedByCatalog.clear(); message.textContent = ''; });
  confirm.addEventListener('click', async () => {
    const ids = [...selectedByCatalog.keys()].filter(id=>(selectedByCatalog.get(id)||[]).length).map(Number);
    if (!ids.length) { message.textContent = en ? 'Select at least one catalog.' : 'Selecciona al menos un catálogo.'; return; }
    const selectedPaths={},excludedPaths={};
    for(const id of ids){selectedPaths[String(id)]=selectedByCatalog.get(String(id))||[];excludedPaths[String(id)]=excludedByCatalog.get(String(id))||[];if(!selectedPaths[String(id)].length){message.textContent=en?'Select files/folders in every catalog.':'Marca ficheros o carpetas en cada catálogo.';return;}}
    confirm.disabled = true;
    message.textContent = en ? 'Adding task to queue…' : 'Añadiendo tarea a la cola…';
    try {
      const submittedOperation = operation;
      const endpoint = submittedOperation === 'integrity' ? '/api/scan/start' : '/api/catalog-operations/enqueue';
      const payload = submittedOperation === 'integrity'
        ? {library:'all', selected_paths:selectedPaths, excluded_paths:excludedPaths,
           force_crc_recalculation: Boolean(forceCrcCheckbox && forceCrcCheckbox.checked)}
        : {operation:submittedOperation,catalog_ids:ids,selected_paths:selectedPaths,excluded_paths:excludedPaths};
      const response = await fetch(endpoint, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      const data = await response.json();
      if (!response.ok) throw new Error(data.message || (en ? 'Could not queue operation.' : 'No se pudo encolar la operación.'));
      if (submittedOperation === 'integrity') {
        lastIntegrityTaskId = data.task?.id || null;
        if (integrityUi) refreshIntegrityStatus();
      }
      dialog.close();
      const host = document.getElementById('catalog-operation-message');
      if (host) host.textContent = en ? 'Operation added to the task queue.' : 'Operación añadida a la cola de tareas.';
      operation = null; list.replaceChildren(); tree.replaceChildren(); selectedByCatalog.clear(); excludedByCatalog.clear(); message.textContent = '';
      if (document.body.dataset.page === 'tasks' && typeof refreshTasks === 'function') refreshTasks();
    } catch (error) { message.textContent = error.message; }
    finally { confirm.disabled = false; }
  });
})();