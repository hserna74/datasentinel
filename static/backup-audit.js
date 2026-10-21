(() => {
  const language = document.documentElement.lang === 'en' ? 'en' : 'es';
  const en = language === 'en';
  const labels = {
    running: en ? 'Auditing enabled backup catalogs… This may take time for large libraries.' : 'Auditando los catálogos de copia habilitados… Puede tardar en bibliotecas grandes.',
    done: en ? 'Audit finished' : 'Auditoría finalizada',
    failed: en ? 'Audit failed' : 'La auditoría ha fallado',
    verified: en ? 'Verified' : 'Verificados',
    files: en ? 'Files checked' : 'Archivos comprobados',
    catalogs: en ? 'Catalogs checked' : 'Catálogos comprobados',
    issues: en ? 'Findings' : 'Incidencias',
    clean: en ? 'No discrepancies found.' : 'No se han encontrado discrepancias.',
    historyError: en ? 'Could not load audit history.' : 'No se pudo cargar el historial de auditorías.',
    none: en ? 'No audit history yet.' : 'Todavía no hay auditorías registradas.',
    status: en ? 'Status' : 'Estado',
    path: en ? 'Path' : 'Ruta',
    detail: en ? 'No additional detail' : 'Sin detalle adicional',
    result: en ? 'OK' : 'Correcto',
    warning: en ? 'Warning' : 'Aviso',
  };
  const $ = id => document.getElementById(id);
  const button = $('btn-backup-audit');
  if (!button) return;

  const number = value => Number(value || 0).toLocaleString(en ? 'en-US' : 'es-ES');
  const statusNames = {
    missing: en ? 'Missing destination file' : 'Falta en destino',
    size_mismatch: en ? 'Size mismatch' : 'Tamaño distinto',
    checksum_mismatch: en ? 'Checksum mismatch' : 'CRC32 distinto',
    unreadable: en ? 'Unreadable file' : 'Archivo ilegible',
    extra_destination: en ? 'Destination-only file' : 'Archivo extra en destino',
    catalog_errors: en ? 'Catalog unavailable' : 'Catálogo no disponible',
  };
  const clear = node => { while (node.firstChild) node.removeChild(node.firstChild); };
  const cell = (row, value) => {
    const td = document.createElement('td');
    td.textContent = value == null || value === '' ? '—' : String(value);
    row.appendChild(td);
  };
  const makeRow = (parent, values) => {
    const tr = document.createElement('tr');
    values.forEach(value => cell(tr, value));
    parent.appendChild(tr);
    return tr;
  };
  const findingLabel = status => statusNames[status] || status || labels.warning;

  function renderReport(report) {
    const summary = $('backup-audit-summary');
    clear(summary);
    [
      [labels.files, report.files_checked],
      [labels.verified, report.verified],
      [labels.issues, (report.findings || []).length],
      [labels.catalogs, report.catalogs_checked],
    ].forEach(([label, value]) => {
      const article = document.createElement('article');
      article.className = 'integrity-kpi';
      const inner = document.createElement('div');
      const caption = document.createElement('span');
      caption.className = 'kpi-label';
      caption.textContent = label;
      const strong = document.createElement('strong');
      strong.textContent = number(value);
      inner.append(caption, strong);
      article.appendChild(inner);
      summary.appendChild(article);
    });
    summary.hidden = false;

    const table = $('backup-audit-findings');
    const body = $('backup-audit-findings-body');
    clear(body);
    const findings = report.findings || [];
    findings.slice(0, 100).forEach(item => makeRow(body, [
      item.relation_name || ('#' + (item.relation_id ?? '')),
      findingLabel(item.status),
      item.relative_path,
      item.detail || labels.detail,
    ]));
    if (findings.length > 100) {
      makeRow(body, [en ? 'More results' : 'Más resultados', '', '', en
        ? 'Only the first 100 findings are shown; the complete report is stored in the activity log.'
        : 'Se muestran las primeras 100 incidencias; el informe completo está en el registro de actividad.']);
    }
    table.hidden = findings.length === 0;
    $('backup-audit-status').textContent = report.status === 'OK'
      ? labels.done + '. ' + labels.clean
      : labels.done + ': ' + number(findings.length) + ' ' + labels.issues.toLowerCase() + '.';
  }

  async function loadHistory() {
    const status = $('backup-audit-history-status');
    const table = $('backup-audit-history');
    const body = $('backup-audit-history-body');
    try {
      const response = await fetch('/api/backup/audit/history?limit=10', {headers: {'Accept':'application/json'}});
      const data = await response.json();
      if (!response.ok || data.result !== 'ok') throw new Error(data.message || labels.historyError);
      clear(body);
      (data.events || []).forEach(event => {
        let details = event.details || {};
        if (typeof details === 'string') { try { details = JSON.parse(details); } catch (_) { details = {}; } }
        const report = details.report || details;
        const findingCount = Array.isArray(report.findings) ? report.findings.length : Number(report.findings_count || 0);
        const summary = (en ? 'Files: ' : 'Archivos: ') + number(report.files_checked)
          + ' · ' + (en ? 'verified: ' : 'verificados: ') + number(report.verified)
          + ' · ' + (en ? 'findings: ' : 'incidencias: ') + number(findingCount);
        makeRow(body, [event.timestamp, event.priority === 'WARNING' ? labels.warning : labels.result, summary]);
      });
      status.textContent = (data.events || []).length ? '' : labels.none;
      table.hidden = !(data.events || []).length;
    } catch (error) {
      status.textContent = labels.historyError;
      table.hidden = true;
    }
  }

  button.addEventListener('click', async () => {
    button.disabled = true;
    $('backup-audit-status').textContent = labels.running;
    $('backup-audit-summary').hidden = true;
    $('backup-audit-findings').hidden = true;
    try {
      const response = await fetch('/api/backup/audit', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'Accept':'application/json'},
        body: JSON.stringify({})
      });
      const data = await response.json();
      if (!response.ok || data.result !== 'ok') throw new Error(data.message || labels.failed);
      renderReport(data.report || {});
      await loadHistory();
    } catch (error) {
      $('backup-audit-status').textContent = labels.failed + ': ' + (error.message || String(error));
    } finally {
      button.disabled = false;
    }
  });

  loadHistory();
})();
