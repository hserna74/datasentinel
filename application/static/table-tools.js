(function () {
  'use strict';

  const english = (document.documentElement.lang || '').toLowerCase().startsWith('en');
  const labels = {
    filterPlaceholder: english ? 'Filter…' : 'Filtrar…',
    filterBy: english ? 'Filter by' : 'Filtrar por',
    sortBy: english ? 'Sort by' : 'Ordenar por',
    ascending: english ? 'ascending' : 'ascendente',
    descending: english ? 'descending' : 'descendente',
    noMatches: english ? 'No rows match these filters.' : 'Ninguna fila coincide con estos filtros.'
  };
  const collator = new Intl.Collator(english ? 'en' : 'es', {
    numeric: true,
    sensitivity: 'base'
  });
  const tableStates = new WeakMap();

  function isPlaceholderRow(row) {
    return row.cells.length === 1 && Number(row.cells[0].colSpan || 1) > 1;
  }

  function cellValue(row, columnIndex) {
    const cell = row.cells[columnIndex];
    if (!cell) return '';
    return String(cell.dataset.sortValue !== undefined ? cell.dataset.sortValue : cell.textContent || '').trim();
  }

  function numericValue(value) {
    const cleaned = String(value).trim().replace(/^#\s*/, '');
    if (!/^[+-]?\d+(?:\.\d+)?$/.test(cleaned)) return null;
    const parsed = Number(cleaned);
    return Number.isFinite(parsed) ? parsed : null;
  }

  function compareRows(left, right, columnIndex, direction) {
    const a = cellValue(left.row, columnIndex);
    const b = cellValue(right.row, columnIndex);
    const numberA = numericValue(a);
    const numberB = numericValue(b);
    let comparison;
    if (numberA !== null && numberB !== null) {
      comparison = numberA === numberB ? 0 : (numberA < numberB ? -1 : 1);
    } else {
      comparison = collator.compare(a, b);
    }
    if (comparison !== 0) return comparison * direction;
    return left.index - right.index;
  }

  function updateSortIndicators(state) {
    state.headerCells.forEach((th, index) => {
      const active = state.sortColumn === index;
      th.setAttribute('aria-sort', active
        ? (state.sortDirection === 1 ? 'ascending' : 'descending')
        : 'none');
      const indicator = state.sortButtons[index].querySelector('.table-sort-indicator');
      indicator.textContent = active ? (state.sortDirection === 1 ? '▲' : '▼') : '↕';
      state.sortButtons[index].title = labels.sortBy + ' ' + state.columnNames[index] +
        (active ? ' (' + (state.sortDirection === 1 ? labels.ascending : labels.descending) + ')' : '');
    });
  }

  function applyTableState(state) {
    const body = state.body;
    // Remove the previous helper-generated empty row before rebuilding the view.
    Array.from(body.rows).filter(row => row.dataset.tableToolsGenerated).forEach(row => row.remove());
    const existingRows = Array.from(body.rows);
    const placeholders = existingRows.filter(isPlaceholderRow);
    const dataRows = existingRows.filter(row => !isPlaceholderRow(row));
    const filtersActive = state.filters.some(value => value.trim() !== '');

    const matchingRows = dataRows.filter(row => state.filters.every((filter, index) => {
      const query = filter.trim().toLocaleLowerCase(english ? 'en-US' : 'es-ES');
      if (!query) return true;
      return cellValue(row, index).toLocaleLowerCase(english ? 'en-US' : 'es-ES').includes(query);
    }));
    const matchingSet = new Set(matchingRows);
    dataRows.forEach(row => { row.hidden = !matchingSet.has(row); });
    placeholders.forEach(row => { row.hidden = filtersActive; });

    let orderedRows = dataRows.map((row, index) => ({row, index}));
    if (state.sortColumn !== null) {
      orderedRows.sort((left, right) =>
        compareRows(left, right, state.sortColumn, state.sortDirection)
      );
    }
    const fragment = document.createDocumentFragment();
    orderedRows.forEach(item => fragment.appendChild(item.row));
    placeholders.forEach(row => fragment.appendChild(row));
    body.appendChild(fragment);

    if (filtersActive && matchingRows.length === 0) {
      const emptyRow = document.createElement('tr');
      emptyRow.dataset.tableToolsGenerated = 'true';
      emptyRow.className = 'table-tools-empty';
      const cell = document.createElement('td');
      cell.colSpan = state.columnCount;
      cell.textContent = labels.noMatches;
      emptyRow.appendChild(cell);
      body.appendChild(emptyRow);
    }
  }

  function initializeTable(table) {
    if (tableStates.has(table)) return tableStates.get(table);
    const head = table.tHead;
    const body = table.tBodies && table.tBodies[0];
    const headerRow = head && head.rows[0];
    if (!head || !body || !headerRow || !headerRow.cells.length) return null;

    const headerCells = Array.from(headerRow.cells);
    const columnNames = headerCells.map((th, index) => th.textContent.trim() || ('Column ' + (index + 1)));
    const state = {
      table,
      body,
      headerCells,
      columnNames,
      columnCount: headerCells.length,
      filters: columnNames.map(() => ''),
      filterInputs: [],
      sortButtons: [],
      sortColumn: null,
      sortDirection: 1
    };

    headerCells.forEach((th, index) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'table-sort-button';
      const label = document.createElement('span');
      label.className = 'table-sort-label';
      while (th.firstChild) label.appendChild(th.firstChild);
      const indicator = document.createElement('span');
      indicator.className = 'table-sort-indicator';
      indicator.setAttribute('aria-hidden', 'true');
      indicator.textContent = '↕';
      button.append(label, indicator);
      button.setAttribute('aria-label', labels.sortBy + ' ' + columnNames[index]);
      button.addEventListener('click', () => {
        if (state.sortColumn === index) {
          state.sortDirection *= -1;
        } else {
          state.sortColumn = index;
          state.sortDirection = 1;
        }
        updateSortIndicators(state);
        applyTableState(state);
      });
      th.replaceChildren(button);
      th.scope = 'col';
      th.setAttribute('aria-sort', 'none');
      state.sortButtons.push(button);
    });

    const filterRow = document.createElement('tr');
    filterRow.className = 'table-filter-row';
    headerCells.forEach((_, index) => {
      const cell = document.createElement('th');
      cell.scope = 'col';
      const input = document.createElement('input');
      input.type = 'search';
      input.className = 'table-column-filter';
      input.placeholder = labels.filterPlaceholder;
      input.setAttribute('aria-label', labels.filterBy + ' ' + columnNames[index]);
      input.autocomplete = 'off';
      input.addEventListener('input', () => {
        state.filters[index] = input.value;
        applyTableState(state);
      });
      cell.appendChild(input);
      filterRow.appendChild(cell);
      state.filterInputs.push(input);
    });
    head.appendChild(filterRow);

    tableStates.set(table, state);
    updateSortIndicators(state);
    applyTableState(state);
    return state;
  }

  function refreshTableTools(target) {
    let table = target;
    if (table && table.tagName !== 'TABLE') {
      table = table.closest ? table.closest('table') : null;
    }
    if (!table || !table.matches || !table.matches('table[data-table-tools]')) return;
    const state = initializeTable(table);
    if (state) applyTableState(state);
  }

  function initializeAllTables() {
    document.querySelectorAll('table[data-table-tools]').forEach(initializeTable);
  }

  window.refreshTableTools = refreshTableTools;
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initializeAllTables, {once: true});
  } else {
    initializeAllTables();
  }
})();