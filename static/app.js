const UI_LANGUAGE = document.documentElement.lang || 'es';

        function showSection(section, button) {
            if (section === 'statistics') loadStatistics();
            document.querySelectorAll('[data-view]').forEach(function (panel) {
                panel.hidden = panel.dataset.view !== section;
            });
            document.querySelectorAll('.nav-item[data-section]').forEach(function (item) {
                if (item.dataset.section === section) {
                    item.setAttribute('aria-current', 'page');
                } else {
                    item.removeAttribute('aria-current');
                }
            });
        }

        function exportStatistics() {
            const days = document.getElementById('stats-period').value;
            window.location.href = '/api/statistics/export.csv?days=' + encodeURIComponent(days);
        }

        function loadStatistics() {
            const message = document.getElementById('stats-message');
            const kpis = document.getElementById('stats-kpis');
            const daily = document.getElementById('stats-daily');
            const library = document.getElementById('stats-library');
            const table = document.getElementById('stats-daily-table');
            if (!message || !kpis || !daily || !library || !table) return;
            message.textContent = UI_LANGUAGE === 'en' ? 'Loading statistics…' : 'Cargando estadísticas…';
            const days = document.getElementById('stats-period').value;
            fetch('/api/statistics?days=' + encodeURIComponent(days))
                .then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
                .then(data => {
                    const s = data.summary || {};
                    const l = data.library || {};
                    const rows = data.daily || [];
                    const duration = Math.round(s.duration_seconds || 0);
                    const durationLabel = Math.floor(duration / 3600) + ' h ' + Math.floor((duration % 3600) / 60) + ' min';
                    const cards = [
                        [UI_LANGUAGE === 'en' ? 'Photos scanned' : 'Fotos examinadas', s.scanned || 0, (s.scan_runs || 0) + (UI_LANGUAGE === 'en' ? ' runs' : ' ejecuciones')],
                        [UI_LANGUAGE === 'en' ? 'Files copied' : 'Archivos copiados', s.copied || 0, (s.backup_runs || 0) + (UI_LANGUAGE === 'en' ? ' backup runs' : ' ejecuciones de backup')],
                        [UI_LANGUAGE === 'en' ? 'Damaged records' : 'Registros corruptos', s.corrupt || 0, UI_LANGUAGE === 'en' ? 'Across selected period' : 'En el periodo seleccionado'],
                        [UI_LANGUAGE === 'en' ? 'Missing records' : 'Registros faltantes', s.missing || 0, UI_LANGUAGE === 'en' ? 'Across selected period' : 'En el periodo seleccionado'],
                        [UI_LANGUAGE === 'en' ? 'Total scan time' : 'Tiempo total', durationLabel, UI_LANGUAGE === 'en' ? 'Scan + backup duration' : 'Escaneo + copia de seguridad'],
                        [UI_LANGUAGE === 'en' ? 'Backup errors' : 'Errores de backup', s.backup_errors || 0, (s.backup_skipped || 0) + (UI_LANGUAGE === 'en' ? ' skipped' : ' omitidos')],
                        [UI_LANGUAGE === 'en' ? 'Verified backups' : 'Copias verificadas', l.verified_backups || s.verified_backups || 0, UI_LANGUAGE === 'en' ? 'Current manifest' : 'Manifiesto actual'],
                        [UI_LANGUAGE === 'en' ? 'File actions' : 'Acciones sobre archivos', s.file_actions || 0, UI_LANGUAGE === 'en' ? 'Restore, quarantine, resolve…' : 'Restaurar, cuarentena, resolver…']
                    ];
                    kpis.innerHTML = '';
                    cards.forEach(([label, value, note]) => {
                        const card = document.createElement('div');
                        card.className = 'stats-kpi';
                        const title = document.createElement('div'); title.className = 'stats-kpi-label'; title.textContent = label;
                        const number = document.createElement('strong'); number.className = 'stats-kpi-value'; number.textContent = Number.isFinite(value) ? Number(value).toLocaleString() : value;
                        const sub = document.createElement('div'); sub.className = 'stats-kpi-note'; sub.textContent = note;
                        card.append(title, number, sub); kpis.appendChild(card);
                    });

                    const insightHost = document.getElementById('stats-insights');
                    const strip = document.getElementById('stats-summary-strip');
                    const scanned = Number(s.scanned || 0);
                    const corrupt = Number(s.corrupt || 0);
                    const missing = Number(s.missing || 0);
                    const copied = Number(s.copied || 0);
                    const backupErrors = Number(s.backup_errors || 0);
                    const backupSkipped = Number(s.backup_skipped || 0);
                    const totalLibrary = Number(l.total || 0);
                    const healthyLibrary = Number(l.ok || 0);
                    const issueTotal = corrupt + missing;
                    const integrityScore = totalLibrary > 0 ? Math.max(0, Math.min(100, (healthyLibrary / totalLibrary) * 100)) : null;
                    const backupAttempts = copied + backupSkipped + backupErrors;
                    const backupSuccess = backupAttempts > 0 ? ((copied + backupSkipped) / backupAttempts) * 100 : null;
                    const averagePerRun = Number(s.scan_runs || 0) > 0 ? scanned / Number(s.scan_runs) : 0;
                    const latestDay = rows.length ? rows[rows.length - 1] : null;
                    const peakDay = rows.reduce((best, row) => !best || Number(row.scanned || 0) > Number(best.scanned || 0) ? row : best, null);
                    const fmt = value => Number(value || 0).toLocaleString();
                    const insightCards = [
                        {
                            title: UI_LANGUAGE === 'en' ? 'Current integrity score' : 'Índice de integridad actual',
                            value: integrityScore === null ? '—' : integrityScore.toFixed(1) + '%',
                            note: totalLibrary ? fmt(healthyLibrary) + ' / ' + fmt(totalLibrary) + (UI_LANGUAGE === 'en' ? ' indexed files healthy' : ' archivos indexados correctos') : (UI_LANGUAGE === 'en' ? 'No indexed files yet' : 'Todavía no hay archivos indexados'),
                            progress: integrityScore
                        },
                        {
                            title: UI_LANGUAGE === 'en' ? 'Issue rate in selected period' : 'Tasa de incidencias del periodo',
                            value: (scanned + issueTotal) > 0 ? ((issueTotal / (scanned + issueTotal)) * 100).toFixed(2) + '%' : '—',
                            note: fmt(issueTotal) + (UI_LANGUAGE === 'en' ? ' corrupt or missing records' : ' registros corruptos o ausentes')
                        },
                        {
                            title: UI_LANGUAGE === 'en' ? 'Backup completion ratio' : 'Éxito de las copias',
                            value: backupSuccess === null ? '—' : backupSuccess.toFixed(1) + '%',
                            note: backupAttempts ? fmt(copied) + (UI_LANGUAGE === 'en' ? ' copied · ' : ' copiados · ') + fmt(backupSkipped) + (UI_LANGUAGE === 'en' ? ' unchanged · ' : ' sin cambios · ') + fmt(backupErrors) + (UI_LANGUAGE === 'en' ? ' errors' : ' errores') : (UI_LANGUAGE === 'en' ? 'No backup activity in this period' : 'Sin actividad de backup en este periodo'),
                            progress: backupSuccess
                        }
                    ];
                    insightHost.innerHTML = '';
                    insightCards.forEach(item => {
                        const card = document.createElement('section');
                        card.className = 'stats-insight';
                        const title = document.createElement('div'); title.className = 'stats-insight-title'; title.textContent = item.title;
                        const value = document.createElement('strong'); value.className = 'stats-insight-value'; value.textContent = item.value;
                        const note = document.createElement('div'); note.className = 'stats-insight-note'; note.textContent = item.note;
                        card.append(title, value, note);
                        if (item.progress !== undefined && item.progress !== null) {
                            const track = document.createElement('div'); track.className = 'stats-health-track';
                            const fill = document.createElement('div'); fill.className = 'stats-health-fill';
                            fill.style.width = Math.max(0, Math.min(100, item.progress)) + '%';
                            if (item.progress < 90) fill.style.background = item.progress < 70 ? 'var(--bad)' : '#d97706';
                            track.appendChild(fill); card.appendChild(track);
                        }
                        insightHost.appendChild(card);
                    });
                    strip.innerHTML = '';
                    const stripItems = [
                        (UI_LANGUAGE === 'en' ? 'Average per scan: ' : 'Media por escaneo: ') + fmt(averagePerRun),
                        (UI_LANGUAGE === 'en' ? 'Latest recorded day: ' : 'Último día registrado: ') + (latestDay ? latestDay.day : '—'),
                        (UI_LANGUAGE === 'en' ? 'Peak scan day: ' : 'Día con más archivos: ') + (peakDay ? peakDay.day + ' (' + fmt(peakDay.scanned) + ')' : '—')
                    ];
                    stripItems.forEach(label => { const pill = document.createElement('span'); pill.textContent = label; strip.appendChild(pill); });

                    const barMetrics = [
                        ['scanned', UI_LANGUAGE === 'en' ? 'Scanned' : 'Examinadas', ''],
                        ['copied', UI_LANGUAGE === 'en' ? 'Copied' : 'Copiadas', 'copied'],
                        ['corrupt', UI_LANGUAGE === 'en' ? 'Damaged' : 'Corruptas', 'corrupt'],
                        ['missing', UI_LANGUAGE === 'en' ? 'Missing' : 'Faltantes', 'missing']
                    ];
                    daily.innerHTML = '';
                    if (!rows.length) {
                        daily.innerHTML = '<div class="stats-empty">' + (UI_LANGUAGE === 'en' ? 'No scan history for this period yet.' : 'Todavía no hay historial de escaneos en este periodo.') + '</div>';
                    } else {
                        rows.slice(-14).forEach(row => {
                            const heading = document.createElement('div');
                            heading.style.cssText = 'font-size:.82rem;font-weight:750;margin-top:5px;';
                            heading.textContent = row.day;
                            daily.appendChild(heading);
                            barMetrics.forEach(([key, label, cls]) => {
                                const line = document.createElement('div'); line.className = 'stats-bar-row';
                                const name = document.createElement('span'); name.className = 'stats-bar-label'; name.textContent = label;
                                const track = document.createElement('div'); track.className = 'stats-bar-track';
                                const fill = document.createElement('div'); fill.className = 'stats-bar-fill ' + cls;
                                const seriesMax = Math.max(1, ...rows.map(item => Number(item[key] || 0)));
                                fill.style.width = Math.min(100, (Number(row[key] || 0) / seriesMax) * 100) + '%';
                                track.appendChild(fill);
                                const val = document.createElement('strong'); val.className = 'stats-bar-value'; val.textContent = Number(row[key] || 0).toLocaleString();
                                line.append(name, track, val); daily.appendChild(line);
                            });
                        });
                    }

                    const libraryRows = [
                        [UI_LANGUAGE === 'en' ? 'Total indexed files' : 'Archivos indexados', l.total || 0],
                        [UI_LANGUAGE === 'en' ? 'Healthy' : 'Correctos', l.ok || 0],
                        [UI_LANGUAGE === 'en' ? 'Damaged' : 'Corruptos', l.corrupt || 0],
                        [UI_LANGUAGE === 'en' ? 'Missing' : 'No encontrados', l.missing || 0],
                        [UI_LANGUAGE === 'en' ? 'Quarantined' : 'En cuarentena', l.quarantined || 0],
                        [UI_LANGUAGE === 'en' ? 'Other states' : 'Otros estados', l.other || 0],
                        [UI_LANGUAGE === 'en' ? 'Verified backup copies' : 'Copias verificadas', s.verified_backups || 0]
                    ];
                    library.innerHTML = '';
                    libraryRows.forEach(([label, value]) => {
                        const item = document.createElement('div'); item.className = 'stats-library-item';
                        const name = document.createElement('span'); name.textContent = label;
                        const amount = document.createElement('strong'); amount.textContent = Number(value || 0).toLocaleString();
                        item.append(name, amount); library.appendChild(item);
                    });

                    table.innerHTML = '';
                    if (!rows.length) {
                        table.textContent = UI_LANGUAGE === 'en' ? 'No daily records.' : 'No hay registros diarios.';
                    } else {
                        const tbl = document.createElement('table');
                        const headings = UI_LANGUAGE === 'en'
                            ? ['Date', 'Runs', 'Scanned', 'Copied', 'Damaged', 'Missing', 'Duration (s)']
                            : ['Fecha', 'Ejecuciones', 'Examinadas', 'Copiadas', 'Corruptas', 'Faltantes', 'Duración (s)'];
                        const thead = document.createElement('thead'); const trHead = document.createElement('tr');
                        headings.forEach(label => { const th = document.createElement('th'); th.textContent = label; trHead.appendChild(th); });
                        thead.appendChild(trHead); tbl.appendChild(thead);
                        const tbody = document.createElement('tbody');
                        rows.slice().reverse().forEach(row => {
                            const tr = document.createElement('tr');
                            [row.day, row.runs, row.scanned, row.copied, row.corrupt, row.missing, row.duration_seconds].forEach(value => {
                                const td = document.createElement('td'); td.textContent = typeof value === 'number' ? value.toLocaleString() : value; tr.appendChild(td);
                            });
                            tbody.appendChild(tr);
                        });
                        tbl.appendChild(tbody); table.appendChild(tbl);
                    }
                    const periodLabel = days === '0'
                        ? (UI_LANGUAGE === 'en' ? 'All available history' : 'Todo el histórico disponible')
                        : (UI_LANGUAGE === 'en' ? 'Last ' + days + ' days' : 'Últimos ' + days + ' días');
                    message.textContent = periodLabel + ' · ' + (s.completed_scans || 0) + (UI_LANGUAGE === 'en' ? ' completed scans' : ' escaneos completados');
                })
                .catch(() => {
                    message.textContent = UI_LANGUAGE === 'en' ? 'Could not load statistics.' : 'No se pudieron cargar las estadísticas.';
                });
        }

        const T = UI_LANGUAGE === 'en' ? {
            idle: 'Idle', scanning: 'Scanning', copyingBackup: 'Backing up',
            backupPrefix: 'Backup', file: 'File', copied: 'Copied', skipped: 'Skipped', errors: 'Errors',
            backupDone: 'Backup completed', copiedCount: 'copied', skippedCount: 'skipped', errorCount: 'errors',
            processing: 'Processing', cancelScan: 'Cancel scan', cancelProcess: 'Cancel operation',
            cancelConfirm: 'Are you sure you want to cancel the current operation?',
            cancelSent: 'Cancellation request sent.', corrupt: 'Damaged', missing: 'Missing',
            preview: 'Preview', quarantine: 'Quarantine', confirmDelete: 'Confirm deletion', ignore: 'Ignore in future',
            noIssues: 'This run found no damaged or missing files.', issueTitle: 'Issue details — run',
            quarantineConfirm: 'Move this file to the quarantine folder?', movedToQuarantine: 'File moved to quarantine successfully.',
            moveError: 'Error moving file', confirmDeleted: 'Do you confirm this file has been deleted and should no longer be listed?',
            ignoreMissing: 'Stop reporting this missing file?', resolveError: 'Could not update the issue',
            deletedConfirmed: 'Deletion confirmed. It will not be reported again.',
            issueIgnored: 'Issue ignored. It will not be reported again.',
            serverCommunicationError: 'Server communication error.', saved: 'Settings saved successfully.', notAvailable: 'N/A',
            restore: 'Restore from verified backup', restoreConfirm: 'Restore this file from the verified backup? The current file will be preserved in quarantine.', restoreDone: 'File restored successfully. The previous file was moved to quarantine.', restoreError: 'Could not restore from backup',
            healthHealthy: 'No pending corruption or missing-file incidents', healthCritical: 'There are corruption or missing-file incidents', healthCounts: 'Files: {total} total · {ok} healthy · {corrupt} damaged · {missing} missing', storageFree: 'Free space: {free}', lastBackup: 'Last backup: {status} · copied: {copied} · skipped: {skipped} · errors: {errors}', readOnly: 'Read-only mode is enabled', duplicateNone: 'No exact duplicates found.', duplicateGroups: 'Duplicate groups: {groups} · extra copies: {files}', duplicateError: 'Could not search for duplicates.', duplicateProcessing: 'Searching for duplicates…', duplicateCancelled: 'Duplicate search cancelled. No partial results or pending CRCs were saved.', duplicateCancelRequested: 'Cancellation requested; waiting for the current file to finish.', duplicateAlreadyRunning: 'A duplicate search is already running.',
            steps: {'En reposo':'Idle','Backup en reposo':'Backup idle','Buscando archivos...':'Finding files...','Verificando imágenes...':'Checking images...','Verificando archivos desaparecidos...':'Checking for missing files...','Análisis interrumpido por el usuario':'Scan cancelled by user','En reposo (Última ejecución finalizada)':'Idle (last run completed)','Backup finalizado':'Backup completed','Backup cancelado por el usuario':'Backup cancelled by user'}
        } : {
            idle: 'En reposo', scanning: 'Escaneando', copyingBackup: 'Copiando archivos al respaldo',
            backupPrefix: 'Copia de seguridad', file: 'Archivo', copied: 'Copiados', skipped: 'Omitidos', errors: 'Errores',
            backupDone: 'Copia de seguridad finalizada', copiedCount: 'copiados', skippedCount: 'omitidos', errorCount: 'errores',
            processing: 'Procesando', cancelScan: 'Cancelar análisis', cancelProcess: 'Cancelar proceso',
            cancelConfirm: '¿Quieres cancelar el proceso actual?',
            cancelSent: 'Se ha enviado la solicitud de cancelación.', corrupt: 'Dañada', missing: 'No encontrada',
            preview: 'Vista previa', quarantine: 'Cuarentena', confirmDelete: 'Confirmar borrado', ignore: 'Ignorar en adelante',
            noIssues: 'Esta ejecución no ha encontrado archivos dañados ni ausentes.', issueTitle: 'Detalle de incidencias — ejecución',
            quarantineConfirm: '¿Mover este archivo a la carpeta de cuarentena?', movedToQuarantine: 'El archivo se ha movido a cuarentena correctamente.',
            moveError: 'Error al mover el archivo', confirmDeleted: '¿Confirmas que el archivo se ha borrado y no debe seguir apareciendo?',
            ignoreMissing: '¿Quieres dejar de avisar sobre este archivo no encontrado?', resolveError: 'No se pudo actualizar la incidencia',
            deletedConfirmed: 'Borrado confirmado. No se volverá a avisar.', issueIgnored: 'Incidencia ignorada. No se volverá a avisar.',
            serverCommunicationError: 'Error de comunicación con el servidor.', saved: 'Configuración guardada correctamente.', notAvailable: 'N/D',
            restore: 'Restaurar desde copia verificada', restoreConfirm: '¿Restaurar este archivo desde la copia verificada? El archivo actual se conservará en cuarentena.', restoreDone: 'Archivo restaurado correctamente. El anterior se ha movido a cuarentena.', restoreError: 'No se pudo restaurar desde la copia',
            healthHealthy: 'No hay incidencias pendientes de corrupción o archivos ausentes', healthCritical: 'Hay incidencias de corrupción o archivos no encontrados', healthCounts: 'Archivos: {total} total · {ok} correctos · {corrupt} dañados · {missing} ausentes', storageFree: 'Espacio libre: {free}', lastBackup: 'Última copia: {status} · copiadas: {copied} · omitidas: {skipped} · errores: {errors}', readOnly: 'El modo de solo lectura está activado', duplicateNone: 'No se encontraron duplicados exactos.', duplicateGroups: 'Grupos duplicados: {groups} · copias adicionales: {files}', duplicateError: 'No se pudieron buscar duplicados.', duplicateProcessing: 'Buscando duplicados…', duplicateCancelled: 'Búsqueda cancelada. No se han guardado resultados parciales ni CRC pendientes.', duplicateCancelRequested: 'Cancelación solicitada; esperando a que termine el archivo actual.', duplicateAlreadyRunning: 'Ya hay una búsqueda de duplicados en curso.',
            steps: {'En reposo':'En reposo','Backup en reposo':'Copia de seguridad en reposo','Buscando archivos...':'Buscando archivos...','Verificando imágenes...':'Verificando imágenes...','Verificando archivos desaparecidos...':'Verificando archivos no encontrados...','Análisis interrumpido por el usuario':'Análisis cancelado por el usuario','En reposo (Última ejecución finalizada)':'En reposo (última ejecución finalizada)','Backup finalizado':'Copia de seguridad finalizada','Backup cancelado por el usuario':'Copia de seguridad cancelada por el usuario'}
        };
        function translateStep(step) { if (step === 'Backup automático desactivado') return UI_LANGUAGE === 'en' ? 'Automatic backup after CRC checks is disabled' : step; if (step && step.startsWith('Error en backup:')) return UI_LANGUAGE === 'en' ? step.replace('Error en backup:', 'Backup error:') : step.replace('Error en backup:', 'Error en la copia de seguridad:'); return T.steps[step] || step; }

        let currentSelectedScanId = null;


        function formatBytes(value) {
            if (!value) return '0 B';
            const units = ['B', 'KB', 'MB', 'GB', 'TB'];
            let n = value, i = 0;
            while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
            return `${n.toFixed(i ? 1 : 0)} ${units[i]}`;
        }

        function loadLogs() {
            const output = document.getElementById('log-output');
            const count = document.getElementById('logs-count');
            const level = document.getElementById('logs-level').value;
            output.textContent = UI_LANGUAGE === 'en' ? 'Loading logs…' : 'Cargando registros…';
            fetch('/api/logs?limit=300&level=' + encodeURIComponent(level))
                .then(r => {
                    if (!r.ok) throw new Error('HTTP ' + r.status);
                    return r.json();
                })
                .then(data => {
                    output.textContent = (data.lines || []).join('') ||
                        (UI_LANGUAGE === 'en' ? 'No log entries available.' : 'No hay registros disponibles.');
                    count.textContent = (data.count || 0) + (UI_LANGUAGE === 'en' ? ' entries' : ' registros');
                    output.scrollTop = output.scrollHeight;
                })
                .catch(() => {
                    output.textContent = UI_LANGUAGE === 'en' ? 'Unable to load logs.' : 'No se pudieron cargar los registros.';
                    count.textContent = '';
                });
        }

        function loadHealth() {
            fetch('/api/health')
                .then(r => r.json())
                .then(data => {
                    const c = data.counts || {};
                    const summary = document.getElementById('health-summary');
                    summary.textContent = (data.status === 'critical' ? T.healthCritical : T.healthHealthy)
                        + ' — ' + T.healthCounts.replace('{total}', c.total || 0)
                            .replace('{ok}', c.ok || 0).replace('{corrupt}', c.corrupt || 0)
                            .replace('{missing}', c.missing || 0);
                    summary.style.color = data.status === 'critical' ? '#b71c1c' : '#1b5e20';
                    let storageText = T.storageFree.replace('{free}', formatBytes((data.storage || {}).free_bytes || 0));
                    if (data.last_backup) {
                        const backup = data.last_backup;
                        storageText += ' · ' + T.lastBackup.replace('{status}', backup.status)
                            .replace('{copied}', backup.copied).replace('{skipped}', backup.skipped)
                            .replace('{errors}', backup.errors);
                    }
                    if (data.read_only) storageText += ' · ' + T.readOnly;
                    document.getElementById('health-storage').textContent = storageText;
                })
                .catch(() => { document.getElementById('health-summary').textContent = T.serverCommunicationError; });
        }

        let duplicateReadOnly = true;
        let duplicateScanInProgress = false;

        function findDuplicates() {
            if (duplicateScanInProgress) return;
            duplicateScanInProgress = true;
            const findButton = document.getElementById('duplicates-find');
            const cancelButton = document.getElementById('duplicates-cancel');
            findButton.disabled = true;
            cancelButton.style.display = 'inline-block';
            const summary = document.getElementById('duplicates-summary');
            const results = document.getElementById('duplicates-results');
            const actions = document.getElementById('duplicates-actions');
            summary.textContent = T.duplicateProcessing;
            results.innerHTML = '';
            actions.style.display = 'none';
            fetch('/api/duplicates')
                .then(r => r.json().then(data => ({httpOk: r.ok, data})))
                .then(({httpOk, data}) => {
                    if (data.result !== 'queued') return {ok: httpOk, data};
                    const taskId = data.task.id;
                    return new Promise((resolve, reject) => {
                        let attempts = 0;
                        const poll = () => {
                            fetch('/api/tasks?limit=1000')
                                .then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
                                .then(tasks => {
                                    const task = [...(tasks.active || []), ...(tasks.history || [])].find(item => item.id === taskId);
                                    if (!task) throw new Error('Task disappeared from queue');
                                    if (['completed', 'completed_with_errors'].includes(task.status)) {
                                        resolve({ok: true, data: task.result || {result: 'success', groups: [], group_count: 0, duplicate_files: 0, read_only: true}});
                                    } else if (task.status === 'cancelled' || task.status === 'interrupted') {
                                        resolve({ok: true, data: {result: 'cancelled', cancelled: true}});
                                    } else if (task.status === 'failed') {
                                        reject(new Error(task.error || task.message || 'Duplicate task failed'));
                                    } else if (++attempts > 7200) {
                                        reject(new Error('Timed out waiting for duplicate task'));
                                    } else {
                                        window.setTimeout(poll, 500);
                                    }
                                })
                                .catch(reject);
                        };
                        poll();
                    });
                })
                .then(({ok, data}) => {
                    if (!ok && data.result !== 'already_running' && data.result !== 'cancelled') throw new Error('HTTP error');
                    if (data.cancelled || data.result === 'cancelled') {
                        summary.textContent = T.duplicateCancelled;
                        return;
                    }
                    if (data.result === 'already_running') {
                        summary.textContent = T.duplicateAlreadyRunning;
                        return;
                    }
                    duplicateReadOnly = !!data.read_only;
                    if (!data.group_count) {
                        summary.textContent = T.duplicateNone;
                        return;
                    }
                    summary.textContent = T.duplicateGroups.replace('{groups}', data.group_count).replace('{files}', data.duplicate_files)
                        + (duplicateReadOnly
                            ? (UI_LANGUAGE === 'en' ? ' — read-only: proposed candidates only; no files will be deleted.' : ' — modo lectura: solo candidatas propuestas; no se borrará ningún archivo.')
                            : (UI_LANGUAGE === 'en' ? ' — select which copies to delete; one copy per group must remain.' : ' — selecciona qué copias borrar; debe quedar una por grupo.'));
                    actions.style.display = 'flex';
                    document.getElementById('duplicates-export').style.display = duplicateReadOnly ? 'inline-block' : 'none';
                    document.getElementById('duplicates-delete').style.display = duplicateReadOnly ? 'none' : 'inline-block';
                    (data.groups || []).forEach((group, groupIndex) => {
                        const card = document.createElement('section');
                        card.style.cssText = 'border:1px solid var(--line);border-radius:12px;padding:16px;margin:14px 0;background:var(--surface-soft)';
                        const heading = document.createElement('h3');
                        heading.textContent = (UI_LANGUAGE === 'en' ? 'Duplicate group ' : 'Grupo de duplicados ') + (groupIndex + 1)
                            + ' · ' + formatBytes(group.size) + ' · CRC32 ' + group.crc32;
                        card.appendChild(heading);
                        const grid = document.createElement('div');
                        grid.style.cssText = 'display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px';
                        group.files.forEach(filepath => {
                            const isCandidate = group.candidates.includes(filepath);
                            const item = document.createElement('label');
                            item.style.cssText = 'display:block;min-width:0;background:white;border:1px solid var(--line);border-radius:10px;padding:10px;overflow-wrap:anywhere';
                            const ext = filepath.split('.').pop().toLowerCase();
                            const media = document.createElement(['mp4','mov','mkv','avi','m4v','mts','m2ts','3gp','webm'].includes(ext) ? 'video' : 'img');
                            media.src = '/api/photo/preview?path=' + encodeURIComponent(filepath);
                            media.style.cssText = 'width:100%;height:150px;object-fit:contain;background:#edf0f5;border-radius:6px;margin-bottom:8px';
                            if (media.tagName === 'VIDEO') { media.controls = true; media.preload = 'metadata'; }
                            else { media.alt = UI_LANGUAGE === 'en' ? 'Duplicate preview' : 'Vista previa del duplicado'; }
                            item.appendChild(media);
                            const proposed = document.createElement('div');
                            proposed.style.cssText = 'font-size:.8rem;font-weight:700;margin:4px 0 8px;color:' + (isCandidate ? 'var(--bad)' : 'var(--good)');
                            proposed.textContent = isCandidate
                                ? (UI_LANGUAGE === 'en' ? 'Proposed deletion' : 'Candidata a borrar')
                                : (UI_LANGUAGE === 'en' ? 'Keep this copy' : 'Conservar esta copia');
                            item.appendChild(proposed);
                            if (!duplicateReadOnly) {
                                const checkLabel = document.createElement('span');
                                const checkbox = document.createElement('input');
                                checkbox.type = 'checkbox';
                                checkbox.className = 'duplicate-delete-checkbox';
                                checkbox.value = filepath;
                                checkbox.checked = isCandidate;
                                checkLabel.appendChild(checkbox);
                                checkLabel.append(' ' + (UI_LANGUAGE === 'en' ? 'Select for deletion' : 'Seleccionar para borrar'));
                                item.appendChild(checkLabel);
                            } else {
                                const note = document.createElement('div');
                                note.style.fontSize = '.82rem';
                                note.textContent = isCandidate
                                    ? (UI_LANGUAGE === 'en' ? 'Candidate only; delete manually after review.' : 'Solo propuesta; bórrala manualmente tras revisarla.')
                                    : (UI_LANGUAGE === 'en' ? 'Suggested copy to keep.' : 'Copia propuesta para conservar.');
                                item.appendChild(note);
                            }
                            const path = document.createElement('div');
                            path.style.cssText = 'font-size:.78rem;color:var(--muted);margin-top:8px;overflow-wrap:anywhere';
                            path.textContent = filepath;
                            item.appendChild(path);
                            grid.appendChild(item);
                        });
                        card.appendChild(grid);
                        results.appendChild(card);
                    });
                })
                .catch(() => { summary.textContent = T.duplicateError; })
                .finally(() => {
                    duplicateScanInProgress = false;
                    findButton.disabled = false;
                    cancelButton.style.display = 'none';
                });
        }

        function cancelDuplicateSearch() {
            if (!duplicateScanInProgress) return;
            const summary = document.getElementById('duplicates-summary');
            const cancelButton = document.getElementById('duplicates-cancel');
            cancelButton.disabled = true;
            summary.textContent = T.duplicateCancelRequested;
            fetch('/api/duplicates/cancel', { method: 'POST' })
                .then(r => r.json().then(data => ({ok: r.ok, data})))
                .then(({ok, data}) => {
                    if (!ok && data.result !== 'not_running') {
                        summary.textContent = T.duplicateError;
                    }
                })
                .catch(() => { summary.textContent = T.duplicateError; })
                .finally(() => { cancelButton.disabled = false; });
        }

        function deleteSelectedDuplicates() {
            const selected = Array.from(document.querySelectorAll('.duplicate-delete-checkbox:checked')).map(el => el.value);
            if (!selected.length) {
                alert(UI_LANGUAGE === 'en' ? 'Select at least one file to delete.' : 'Selecciona al menos un archivo para borrar.');
                return;
            }
            const promptText = (UI_LANGUAGE === 'en'
                ? 'Permanently delete ' + selected.length + ' selected file(s)? This cannot be undone. At least one copy per duplicate group must remain.'
                : '¿Borrar definitivamente ' + selected.length + ' archivo(s) seleccionado(s)? Esta acción no se puede deshacer. Debe quedar al menos una copia por grupo.')
                + '\n\n' + selected.join('\n');
            if (!confirm(promptText)) return;
            fetch('/api/duplicates/delete', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ paths: selected, confirmed: true })
            })
            .then(r => r.json().then(data => ({ok: r.ok, data})))
            .then(({ok, data}) => {
                if (!ok || !['success', 'partial'].includes(data.result)) {
                    const messages = {
                        must_keep_one_per_group: UI_LANGUAGE === 'en' ? 'You must keep at least one copy in every group.' : 'Debes conservar al menos una copia de cada grupo.',
                        read_only_mode: UI_LANGUAGE === 'en' ? 'Deletion is disabled in read-only mode.' : 'El borrado está deshabilitado en modo lectura.',
                        not_a_current_duplicate: UI_LANGUAGE === 'en' ? 'The duplicate list changed. Search again before deleting.' : 'La lista de duplicados ha cambiado. Vuelve a buscar antes de borrar.'
                    };
                    alert(messages[data.result] || ((UI_LANGUAGE === 'en' ? 'Deletion failed: ' : 'Error al borrar: ') + (data.result || 'error')));
                    return;
                }
                let message = (UI_LANGUAGE === 'en' ? 'Deleted: ' : 'Borrados: ') + (data.deleted || []).length;
                if ((data.failures || []).length) message += '\\n' + (UI_LANGUAGE === 'en' ? 'Failures: ' : 'Fallos: ') + data.failures.map(x => x.path + ' (' + x.reason + ')').join('\\n');
                alert(message);
                findDuplicates();
                loadHealth();
            })
            .catch(() => alert(T.serverCommunicationError));
        }

        function restoreFromBackup(path) {
            if (!confirm(T.restoreConfirm + '\\n' + path)) return;
            fetch('/api/photo/restore', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ path })
            })
            .then(r => r.json().then(data => ({ok: r.ok, data})))
            .then(({ok, data}) => {
                if (!ok || data.result !== 'success') {
                    alert(T.restoreError + ': ' + (data.result || 'error'));
                    return;
                }
                alert(T.restoreDone);
                loadHealth();
                if (currentSelectedScanId) {
                    const selected = document.querySelector('.clickable-row.selected');
                    if (selected) selectScan(currentSelectedScanId, selected);
                }
            })
            .catch(() => alert(T.serverCommunicationError));
        }

        function updateStatus() {
            fetch('/api/status')
                .then(r => r.json())
                .then(data => {
                    const btn = document.getElementById('btn-scan');
                    const btnCancel = document.getElementById('btn-cancel');
                    const badge = document.getElementById('status-badge');
                    const text = document.getElementById('status-text');
                    const fileText = document.getElementById('status-file');
                    const fill = document.getElementById('progress-fill');
                    const backup = data.backup || {};
                    const backupRunning = !!backup.is_running;
                    const scanRunning = !!data.is_running;
                    // The integrity page has its own task-aware status poller.
                    const integrityPage = !!document.querySelector('[data-view="integrity"]');
                    // Catalog integrity is driven by the persistent task queue.
                    // Do not let this legacy scan poller overwrite its status or
                    // re-enable the scan button while the queued task is running.
                    if (integrityPage) return;

                    if (backupRunning) {
                        btn.disabled = true;
                        btnCancel.style.display = scanRunning ? 'inline-block' : 'none';
                        btnCancel.textContent = T.cancelProcess;
                        if (!integrityPage) badge.className = "badge badge-running";
                        if (!integrityPage) badge.innerText = T.copyingBackup;
                        if (!integrityPage) text.innerText = `${T.backupPrefix}: ${translateStep(backup.step)} (${backup.processed} / ${backup.total}) — ${backup.percent}%`;
                        if (!integrityPage) fileText.innerText = backup.current_file ? `${T.file}: ${backup.current_file} | ${T.copied}: ${backup.copied} | ${T.skipped}: ${backup.skipped} | ${T.errors}: ${backup.errors}` : '';
                        if (!integrityPage) fill.style.width = `${backup.percent}%`;
                    } else if (scanRunning) {
                        btn.disabled = true;
                        btnCancel.style.display = 'inline-block';
                        btnCancel.textContent = T.cancelScan;
                        if (!integrityPage) badge.className = "badge badge-running";
                        if (!integrityPage) badge.innerText = T.scanning;
                        if (!integrityPage) text.innerText = `${translateStep(data.step)} (${data.scanned} / ${data.total_estimated})`;
                        if (!integrityPage) fileText.innerText = data.current_file ? `${T.processing}: ${data.current_file}` : '';
                        const pct = data.total_estimated > 0 ? (data.scanned / data.total_estimated) * 100 : 0;
                        if (!integrityPage) fill.style.width = `${pct}%`;
                    } else {
                        btn.disabled = false;
                        btnCancel.style.display = 'none';
                        if (!integrityPage) badge.className = "badge badge-idle";
                        if (!integrityPage) badge.innerText = T.idle;
                        if (!integrityPage) text.innerText = backup.step === "Backup finalizado"
                            ? `${T.backupDone}: ${backup.copied} ${T.copiedCount}, ${backup.skipped} ${T.skippedCount}, ${backup.errors} ${T.errorCount}`
                            : backup.step === "Backup cancelado por el usuario" ? translateStep(backup.step) : data.step;
                        if (!integrityPage) fileText.innerText = "";
                        if (!integrityPage) fill.style.width = ['Backup finalizado', 'Backup cancelado por el usuario'].includes(backup.step) ? `${backup.percent}%` : "0%";
                    }

                    const startButton = document.getElementById('btn-backup-start');
                    const cancelButton = document.getElementById('btn-backup-cancel');
                    const backupBadge = document.getElementById('backup-status-badge');
                    const backupText = document.getElementById('backup-status-text');
                    if (startButton && backupText) {
                        startButton.disabled = scanRunning || backupRunning;
                        cancelButton.style.display = backupRunning ? 'inline-block' : 'none';
                        backupBadge.className = backupRunning ? 'badge badge-running' : 'badge badge-idle';
                        backupBadge.textContent = backupRunning
                            ? (UI_LANGUAGE === 'en' ? 'Running' : 'En ejecución')
                            : (UI_LANGUAGE === 'en' ? 'Ready' : 'Preparado');
                        backupText.textContent = translateStep(backup.step || (UI_LANGUAGE === 'en' ? 'Waiting for backup' : 'Esperando backup'));
                        const percent = Math.max(0, Math.min(100, Number(backup.percent || 0)));
                        document.getElementById('backup-progress-fill').style.width = percent + '%';
                        document.getElementById('backup-progress').setAttribute('aria-valuenow', String(percent));
                        document.getElementById('backup-progress-caption').textContent = percent + '% — ' + (backup.processed || 0) + ' / ' + (backup.total || 0);
                        document.getElementById('backup-current-file').textContent = backup.current_file
                            ? (UI_LANGUAGE === 'en' ? 'Current file: ' : 'Archivo actual: ') + backup.current_file : '';
                        document.getElementById('backup-copied').textContent = backup.copied || 0;
                        document.getElementById('backup-skipped').textContent = backup.skipped || 0;
                        document.getElementById('backup-errors').textContent = backup.errors || 0;
                    }
                })
                .catch(() => {});
        }

        function startBackup() {
            fetch('/api/backup/start', { method: 'POST' })
                .then(r => r.json().then(data => ({ok: r.ok, data})))
                .then(({ok, data}) => {
                    if (!ok) {
                        const messages = {
                            read_only_mode: UI_LANGUAGE === 'en' ? 'Backup is disabled in read-only mode.' : 'El backup está deshabilitado en modo de solo lectura.',
                            backup_disabled: UI_LANGUAGE === 'en' ? 'Enable backups first in Settings.' : 'Activa las copias de seguridad en Configuración antes de iniciar.'
                        };
                        if (data.result !== 'already_running') alert(messages[data.result] || (UI_LANGUAGE === 'en' ? 'Could not start backup.' : 'No se pudo iniciar el backup.'));
                    }
                    updateStatus();
                })
                .catch(() => alert(T.serverCommunicationError));
        }

        function cancelBackup() {
            if (!confirm(UI_LANGUAGE === 'en' ? 'Cancel the current backup?' : '¿Cancelar la copia de seguridad en curso?')) return;
            fetch('/api/backup/cancel', { method: 'POST' })
                .then(() => updateStatus())
                .catch(() => alert(T.serverCommunicationError));
        }

        function triggerScan() {
            const selector = document.getElementById('scan-library');
            const library = selector ? selector.value : 'photos';
            fetch('/api/scan/start', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ library })
            })
            .then(r => r.json().then(data => ({ ok: r.ok, data })))
            .then(({ ok, data }) => {
                if (!ok) {
                    alert(data.message || (UI_LANGUAGE === 'en'
                        ? 'Could not start the integrity scan.'
                        : 'No se pudo iniciar el escaneo de integridad.'));
                } else if (data.result === 'already_running') {
                    alert(UI_LANGUAGE === 'en'
                        ? 'An integrity scan or backup is already running.'
                        : 'Ya hay un escaneo de integridad o una copia de seguridad en curso.');
                }
                updateStatus();
            })
            .catch(() => alert(T.serverCommunicationError));
        }

        function cancelScan() {
            if (confirm(T.cancelConfirm)) {
                fetch('/api/scan/cancel', { method: 'POST' })
                    .then(r => r.json())
                    .then(() => {
                        alert(T.cancelSent);
                        updateStatus();
                    });
            }
        }

        function selectScan(scanId, rowElement) {
            currentSelectedScanId = scanId;
            document.querySelectorAll('.clickable-row').forEach(r => r.classList.remove('selected'));
            rowElement.classList.add('selected');

            fetch(`/api/scans/${scanId}/details`)
                .then(r => r.json())
                .then(data => {
                    const title = document.getElementById('detail-title');
                    const subtitle = document.getElementById('detail-subtitle');
                    const table = document.getElementById('detail-table');
                    const tbody = document.getElementById('detail-tbody');
                    const exportBtn = document.getElementById('btn-export');

                    title.innerText = `${T.issueTitle} #${scanId}`;
                    tbody.innerHTML = '';

                    if (data.length === 0) {
                        subtitle.innerText = T.noIssues;
                        subtitle.style.display = "block";
                        table.style.display = "none";
                        exportBtn.style.display = "none";
                    } else {
                        subtitle.style.display = "none";
                        table.style.display = "table";
                        exportBtn.style.display = "inline-block";

                        data.forEach(item => {
                            const tr = document.createElement('tr');
                            const statusClass = item.status === 'CORRUPT' ? 'text-corrupt' : 'text-missing';
                            const statusLabel = item.status === 'CORRUPT' ? T.corrupt : T.missing;
                            
                            const previewCell = document.createElement('td');
                            if (item.status === 'CORRUPT') {
                                const img = document.createElement('img');
                                img.src = `/api/photo/preview?path=${encodeURIComponent(item.filepath)}`;
                                img.className = 'img-preview';
                                img.alt = T.preview;
                                previewCell.appendChild(img);
                            } else {
                                previewCell.textContent = T.notAvailable;
                            }

                            const pathCell = document.createElement('td');
                            pathCell.textContent = item.filepath || '';
                            const statusCell = document.createElement('td');
                            statusCell.className = statusClass;
                            statusCell.textContent = statusLabel;
                            const errorCell = document.createElement('td');
                            errorCell.textContent = item.error || '';
                            const actionCell = document.createElement('td');
                            if (item.status === 'CORRUPT') {
                                const quarantineBtn = document.createElement('button');
                                quarantineBtn.className = 'btn-warning';
                                quarantineBtn.textContent = T.quarantine;
                                quarantineBtn.addEventListener('click', () => moveToQuarantine(encodeURIComponent(item.filepath)));
                                actionCell.appendChild(quarantineBtn);
                            }
                            if (['CORRUPT', 'MISSING'].includes(item.status) && item.restore_available === true) {
                                const restoreBtn = document.createElement('button');
                                restoreBtn.className = 'btn-secondary';
                                restoreBtn.style.marginLeft = '6px';
                                restoreBtn.textContent = T.restore;
                                restoreBtn.addEventListener('click', () => restoreFromBackup(item.filepath));
                                actionCell.appendChild(restoreBtn);
                            }
                            if (item.status === 'MISSING') {
                                const deletedBtn = document.createElement('button');
                                deletedBtn.textContent = T.confirmDelete;
                                deletedBtn.className = 'btn-warning';
                                deletedBtn.addEventListener('click', () => resolveMissing(item.filepath, 'confirm_deleted'));
                                const ignoreBtn = document.createElement('button');
                                ignoreBtn.textContent = T.ignore;
                                ignoreBtn.className = 'btn-secondary';
                                ignoreBtn.style.marginLeft = '6px';
                                ignoreBtn.addEventListener('click', () => resolveMissing(item.filepath, 'ignore'));
                                actionCell.append(deletedBtn, ignoreBtn);
                            } else if (item.status !== 'CORRUPT') {
                                actionCell.textContent = T.notAvailable;
                            }

                            tr.append(previewCell, pathCell, statusCell, errorCell, actionCell);
                            tbody.appendChild(tr);
                        });
                    }
                });
        }

        function moveToQuarantine(encodedPath) {
            const path = decodeURIComponent(encodedPath);
            if (confirm(`${T.quarantineConfirm}\n${path}`)) {
                fetch('/api/photo/quarantine', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ path: path })
                })
                .then(r => r.json())
                .then(res => {
                    if (res.result === 'success') {
                        alert(T.movedToQuarantine);
                        if (currentSelectedScanId) selectScan(currentSelectedScanId, document.querySelector('.clickable-row.selected'));
                    } else {
                        alert(`${T.moveError}: ${res.message || res.result}`);
                    }
                });
            }
        }

        function resolveMissing(path, action) {
            const message = action === 'confirm_deleted'
                ? `${T.confirmDeleted}\n${path}`
                : `${T.ignoreMissing}\n${path}`;
            if (!confirm(message)) return;
            fetch('/api/photo/missing/resolve', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ path, action })
            })
            .then(r => r.json().then(data => ({ ok: r.ok, data })))
            .then(({ok, data}) => {
                if (!ok || data.result !== 'success') {
                    alert(`${T.resolveError}: ${data.result || 'error'}`);
                    return;
                }
                alert(action === 'confirm_deleted'
                    ? T.deletedConfirmed
                    : T.issueIgnored);
                if (currentSelectedScanId) {
                    const selected = document.querySelector('.clickable-row.selected');
                    if (selected) selectScan(currentSelectedScanId, selected);
                }
            })
           .catch(() => alert(T.serverCommunicationError));
        }

        function exportCSV() {
            if (currentSelectedScanId) {
                window.location.href = `/api/scans/${currentSelectedScanId}/export/csv`;
            }
        }

        function loadConfig() {
            fetch('/api/config')
                .then(r => r.json())
                .then(cfg => {
                    if (cfg.webhook_url) document.getElementById('cfg-webhook').value = cfg.webhook_url;
                    if (cfg.exclude_folders) document.getElementById('cfg-exclude').value = cfg.exclude_folders;
                    const excludedExtensions = document.getElementById('cfg-exclude-file-extensions');
                    if (excludedExtensions) excludedExtensions.value = cfg.exclude_file_extensions || '';
                    document.getElementById('cfg-backup-enabled').checked = (cfg.backup_enabled === 'true');
                    const debugMode = document.getElementById('cfg-debug-mode');
                    if (debugMode) debugMode.checked = (cfg.debug_mode === 'true');
                    const integrityValidity = document.getElementById('cfg-integrity-validity-hours');
                    if (integrityValidity) integrityValidity.value = cfg.integrity_validity_hours || '1440';
                    const crcRefreshMaxPerHour = document.getElementById('cfg-crc-refresh-max-per-hour');
                    if (crcRefreshMaxPerHour) crcRefreshMaxPerHour.value = cfg.crc_refresh_max_per_hour || '100';
                    const catalogRefreshInterval = document.getElementById('cfg-catalog-reconcile-interval-minutes');
                    if (catalogRefreshInterval) catalogRefreshInterval.value = cfg.catalog_reconcile_interval_minutes || String((Number(cfg.catalog_reconcile_interval_hours) || 1) * 60);
                });
        }

        function escapeFilesystemText(value) {
            return String(value ?? '').replace(/[&<>"']/g, char => ({
                '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
            }[char]));
        }

        function loadFilesystemBackupRelations() {
            const tbody = document.getElementById('filesystem-backup-relations');
            if (!tbody) return;
            fetch('/api/filesystem-backups')
                .then(r => r.json())
                .then(data => {
                    const relations = data.relations || [];
                    if (!relations.length) {
                        tbody.innerHTML = '<tr><td colspan="7">' +
                            (UI_LANGUAGE === 'en' ? 'No relations configured yet.' : 'Todavía no hay relaciones configuradas.') +
                            '</td></tr>';
                        return;
                    }
                    tbody.innerHTML = relations.map(rel => '<tr>' +
                        '<td>' + escapeFilesystemText(rel.name) + '</td>' +
                        '<td><code>' + escapeFilesystemText(rel.source_path) + '</code></td>' +
                        '<td><code>' + escapeFilesystemText(rel.destination_path || (UI_LANGUAGE === 'en' ? 'Not configured' : 'Sin configurar')) + '</code></td>' +
                        '<td>' + (rel.source_read_only ? (UI_LANGUAGE === 'en' ? 'Yes' : 'Sí') : (UI_LANGUAGE === 'en' ? 'No' : 'No')) + '</td>' +
                        '<td>' + (rel.enabled ? (UI_LANGUAGE === 'en' ? 'Active' : 'Activa') : (UI_LANGUAGE === 'en' ? 'Disabled' : 'Inactiva')) + '</td>' +
                        '<td><label><input type="checkbox" ' + (rel.dynamic_monitoring ? 'checked' : '') +
                        ' onchange="setFilesystemBackupMonitoring(' + rel.id + ', this.checked)"> ' +
                        (rel.dynamic_monitoring ? (UI_LANGUAGE === 'en' ? 'On' : 'Sí') : (UI_LANGUAGE === 'en' ? 'Off' : 'No')) +
                        '</label></td>' +
                        '<td><button type="button" class="button-secondary" onclick="deleteFilesystemBackupRelation(' + rel.id + ')">' +
                        (UI_LANGUAGE === 'en' ? 'Delete' : 'Eliminar') + '</button></td></tr>').join('');
                })
                .catch(() => {
                    tbody.innerHTML = '<tr><td colspan="7">' +
                        (UI_LANGUAGE === 'en' ? 'Could not load relations.' : 'No se pudieron cargar las relaciones.') +
                        '</td></tr>';
                });
        }

        function addFilesystemBackupRelation() {
            const message = document.getElementById('fs-backup-message');
            const payload = {
                name: document.getElementById('fs-backup-name').value.trim(),
                source_path: document.getElementById('fs-backup-source').value.trim(),
                destination_path: document.getElementById('fs-backup-destination').value.trim(),
                source_read_only: document.getElementById('fs-backup-read-only').checked,
                enabled: document.getElementById('fs-backup-enabled').checked,
                dynamic_monitoring: document.getElementById('fs-backup-dynamic-monitoring').checked
            };
            message.textContent = UI_LANGUAGE === 'en' ? 'Saving…' : 'Guardando…';
            fetch('/api/filesystem-backups', {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            })
            .then(r => r.json().then(data => ({ ok: r.ok, data })))
            .then(({ ok, data }) => {
                if (!ok) {
                    message.textContent = data.message || (UI_LANGUAGE === 'en' ? 'Could not add relation.' : 'No se pudo añadir la relación.');
                    return;
                }
                document.getElementById('fs-backup-name').value = '';
                if (data.dynamic_monitoring && !data.watching) {
                    message.textContent = !data.catalog_enabled
                        ? (UI_LANGUAGE === 'en' ? 'Setting saved; monitoring starts when the catalog is active.' : 'Configuración guardada; la supervisión se iniciará cuando el catálogo esté activo.')
                        : (UI_LANGUAGE === 'en'
                            ? 'Relation saved, but real-time monitoring is inactive. Check the NAS inotify watch limit and source mount.'
                            : 'Relación guardada, pero la supervisión en tiempo real está inactiva. Comprueba el límite INOTIFY del NAS y el montaje del origen.');
                } else {
                    message.textContent = UI_LANGUAGE === 'en' ? 'Relation added.' : 'Relación añadida.';
                }
                loadFilesystemBackupRelations();
            })
            .catch(() => { message.textContent = UI_LANGUAGE === 'en' ? 'Communication error.' : 'Error de comunicación.'; });
        }

        function setFilesystemBackupMonitoring(id, enabled) {
            const message = document.getElementById('fs-backup-message');
            fetch('/api/filesystem-backups/' + encodeURIComponent(id), {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ dynamic_monitoring: Boolean(enabled) })
            })
            .then(r => r.json().then(data => ({ ok: r.ok, data })))
            .then(({ ok, data }) => {
                if (!ok) {
                    message.textContent = data.message || (UI_LANGUAGE === 'en' ? 'Could not update monitoring.' : 'No se pudo actualizar la supervisión.');
                    loadFilesystemBackupRelations();
                    return;
                }
                if (enabled && !data.watching) {
                    message.textContent = !data.catalog_enabled
                        ? (UI_LANGUAGE === 'en' ? 'Setting saved; monitoring starts when the catalog is active.' : 'Configuración guardada; la supervisión se iniciará cuando el catálogo esté activo.')
                        : (UI_LANGUAGE === 'en'
                            ? 'Setting saved, but real-time monitoring is inactive. Check the NAS inotify watch limit and source mount.'
                            : 'Configuración guardada, pero la supervisión en tiempo real está inactiva. Comprueba el límite INOTIFY del NAS y el montaje del origen.');
                } else {
                    message.textContent = UI_LANGUAGE === 'en' ? 'Monitoring setting saved.' : 'Configuración de supervisión guardada.';
                }
                loadFilesystemBackupRelations();
            })
            .catch(() => {
                message.textContent = UI_LANGUAGE === 'en' ? 'Communication error.' : 'Error de comunicación.';
                loadFilesystemBackupRelations();
            });
        }

        function deleteFilesystemBackupRelation(id) {
            if (!confirm(UI_LANGUAGE === 'en' ? 'Delete this filesystem backup relation?' : '¿Eliminar esta relación de copia?')) return;
            fetch('/api/filesystem-backups/' + encodeURIComponent(id), { method: 'DELETE' })
                .then(r => r.json().then(data => ({ ok: r.ok, data })))
                .then(({ ok, data }) => {
                    const message = document.getElementById('fs-backup-message');
                    message.textContent = ok ? (UI_LANGUAGE === 'en' ? 'Relation deleted.' : 'Relación eliminada.')
                        : (data.message || (UI_LANGUAGE === 'en' ? 'Could not delete relation.' : 'No se pudo eliminar la relación.'));
                    if (ok) loadFilesystemBackupRelations();
                })
                .catch(() => { document.getElementById('fs-backup-message').textContent = UI_LANGUAGE === 'en' ? 'Communication error.' : 'Error de comunicación.'; });
        }

        function loadFilesystemFileTypes() {
            fetch('/api/filesystem-file-types')
                .then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
                .then(data => {
                    const categories = data.categories || {};
                    const fields = { Fotos: 'fs-ext-photos', 'Vídeos': 'fs-ext-videos', Otros: 'fs-ext-others' };
                    Object.entries(fields).forEach(([category, id]) => {
                        const field = document.getElementById(id);
                        if (field) field.value = (categories[category] || []).join(', ');
                    });
                })
                .catch(() => {
                    const message = document.getElementById('fs-ext-message');
                    if (message) message.textContent = UI_LANGUAGE === 'en' ? 'Could not load file extensions.' : 'No se pudieron cargar las extensiones.';
                });
        }

        function saveFilesystemFileTypes() {
            const message = document.getElementById('fs-ext-message');
            const categories = {
                Fotos: document.getElementById('fs-ext-photos').value,
                'Vídeos': document.getElementById('fs-ext-videos').value,
                Otros: document.getElementById('fs-ext-others').value
            };
            message.textContent = UI_LANGUAGE === 'en' ? 'Saving…' : 'Guardando…';
            fetch('/api/filesystem-file-types', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ categories })
            })
            .then(r => r.json().then(data => ({ ok: r.ok, data })))
            .then(({ ok, data }) => {
                if (!ok) {
                    message.textContent = data.message || (UI_LANGUAGE === 'en' ? 'Could not save extensions.' : 'No se pudieron guardar las extensiones.');
                    return;
                }
                message.textContent = UI_LANGUAGE === 'en' ? 'File types saved.' : 'Tipos de archivo guardados.';
                loadFilesystemFileTypes();
            })
            .catch(() => { message.textContent = UI_LANGUAGE === 'en' ? 'Communication error.' : 'Error de comunicación.'; });
        }

        function testEmailNotification() {
            const button = document.getElementById('btn-test-email');
            const message = document.getElementById('email-test-message');
            if (!button || !message) return;
            button.disabled = true;
            message.textContent = UI_LANGUAGE === 'en' ? 'Sending test email…' : 'Enviando correo de prueba…';
            fetch('/api/notifications/test-email', { method: 'POST' })
                .then(r => r.json().then(data => ({ ok: r.ok, data })))
                .then(({ ok, data }) => {
                    message.textContent = data.message || (ok
                        ? (UI_LANGUAGE === 'en' ? 'Test email sent.' : 'Correo de prueba enviado.')
                        : (UI_LANGUAGE === 'en' ? 'Could not send test email.' : 'No se pudo enviar el correo de prueba.'));
                    message.style.color = ok ? 'var(--success, var(--muted))' : 'var(--danger, var(--muted))';
                })
                .catch(() => {
                    message.textContent = UI_LANGUAGE === 'en' ? 'Communication error.' : 'Error de comunicación.';
                    message.style.color = 'var(--danger, var(--muted))';
                })
                .finally(() => { button.disabled = false; });
        }

        function saveConfig() {
            const payload = {
                webhook_url: document.getElementById('cfg-webhook').value,
                exclude_folders: document.getElementById('cfg-exclude').value,
                exclude_file_extensions: document.getElementById('cfg-exclude-file-extensions').value,
                backup_enabled: document.getElementById('cfg-backup-enabled').checked ? 'true' : 'false',
                debug_mode: document.getElementById('cfg-debug-mode').checked ? 'true' : 'false',
                integrity_validity_hours: document.getElementById('cfg-integrity-validity-hours').value,
                crc_refresh_max_per_hour: document.getElementById('cfg-crc-refresh-max-per-hour').value,
                catalog_reconcile_interval_minutes: document.getElementById('cfg-catalog-reconcile-interval-minutes').value,
            };

            fetch('/api/config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload)
            })
            .then(r => r.json().then(data => ({ ok: r.ok, data })))
            .then(({ ok, data }) => {
                if (!ok || data.result !== 'saved') {
                    const message = data.message || (UI_LANGUAGE === 'en'
                        ? 'Could not save settings.'
                        : 'No se pudo guardar la configuración.');
                    alert(message);
                    return;
                }
                alert(T.saved);
                loadConfig();
            })
            .catch(() => alert(T.serverCommunicationError));
        }


function refreshBackupPage() {
    fetch('/api/status').then(r => r.json()).then(data => {
        const backup = data.backup || {};
        const scanRunning = !!data.is_running;
        const backupRunning = !!backup.is_running;
        const startButton = document.getElementById('btn-backup-start');
        const cancelButton = document.getElementById('btn-backup-cancel');
        const badge = document.getElementById('backup-status-badge');
        const statusText = document.getElementById('backup-status-text');
        if (!startButton || !cancelButton || !badge || !statusText) return;
        startButton.disabled = scanRunning || backupRunning;
        cancelButton.style.display = backupRunning ? 'inline-block' : 'none';
        badge.className = backupRunning ? 'badge badge-running' : 'badge badge-idle';
        badge.textContent = backupRunning ? (UI_LANGUAGE === 'en' ? 'Running' : 'En ejecución') : (UI_LANGUAGE === 'en' ? 'Ready' : 'Preparado');
        statusText.textContent = translateStep(backup.step || (UI_LANGUAGE === 'en' ? 'Waiting for backup' : 'Esperando backup'));
        const percent = Math.max(0, Math.min(100, Number(backup.percent || 0)));
        const progress = document.getElementById('backup-progress');
        const fill = document.getElementById('backup-progress-fill');
        if (progress) progress.setAttribute('aria-valuenow', String(percent));
        if (fill) fill.style.width = percent + '%';
        const caption = document.getElementById('backup-progress-caption');
        if (caption) caption.textContent = percent + '%';
        const current = document.getElementById('backup-current-file');
        if (current) current.textContent = backup.current_file || '';
        [['backup-copied',backup.copied],['backup-skipped',backup.skipped],['backup-errors',backup.errors]].forEach(([id,value]) => {
            const el = document.getElementById(id); if (el) el.textContent = value ?? 0;
        });
    }).catch(() => {
        const statusText = document.getElementById('backup-status-text');
        if (statusText) statusText.textContent = UI_LANGUAGE === 'en' ? 'Could not retrieve backup status.' : 'No se pudo consultar el estado del backup.';
    });
}

document.addEventListener('DOMContentLoaded', function () {
    const page = document.body.dataset.page;
    if (page === 'integrity') { setInterval(updateStatus, 2000); setInterval(loadHealth, 30000); updateStatus(); loadHealth(); }
    if (page === 'statistics') loadStatistics();
    if (page === 'logs') loadLogs();
    if (page === 'settings') { loadConfig(); loadFilesystemBackupRelations(); loadFilesystemFileTypes(); }
    // The backup page status is owned by catalog-operations.js and the persistent task queue.
    // Do not poll /api/status here: it overwrites the same UI with process-local state.
});
