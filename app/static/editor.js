// Teacher editor: every control posts a small JSON action to /api/edit and
// re-renders the page from the returned state.

const toastEl = document.getElementById('toast');
let toastTimer = null;

function toast(message, kind = 'ok') {
  if (!toastEl) return;
  toastEl.textContent = message;
  toastEl.className = 'toast show' + (kind === 'error' ? ' error' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toastEl.className = 'toast'; }, 3200);
}

async function post(action, body = {}) {
  const response = await fetch('/api/edit', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action, ...body }),
  });
  let data;
  try { data = await response.json(); } catch { data = { ok: false, errors: ['服务器返回异常'] }; }
  if (!response.ok || !data.ok) {
    toast((data.errors || ['操作失败']).join('；'), 'error');
    return null;
  }
  return data;
}

function reload(data) {
  // Re-render from the server so the preview can never drift from the model.
  window.location.reload();
}

function formObject(form) {
  const out = {};
  for (const field of form.elements) {
    if (!field.name) continue;
    if (field.type === 'checkbox') {
      if (field.name === 'total') {
        out.total = field.checked;
        continue;
      }
      if (!field.checked) continue;
      (out[field.name] = out[field.name] || []).push(field.value);
    } else {
      out[field.name] = field.value;
    }
  }
  return out;
}

document.getElementById('title-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (await post('title', formObject(event.currentTarget))) reload();
});

for (const form of document.querySelectorAll('.header-edit')) {
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const values = formObject(form);
    const data = await post('update-header', {
      axis: form.dataset.axis,
      header_id: form.dataset.header,
      label: values.label,
      start: values.start,
      span: values.span,
    });
    if (data) reload(data);
  });
}

for (const button of document.querySelectorAll('[data-delete-header]')) {
  button.addEventListener('click', async () => {
    const label = button.closest('.header-edit')?.querySelector('[name=label]')?.value || '该表头';
    if (!confirm(`删除表头「${label}」？被它影响的数据格会标红，修好前不能发布。`)) return;
    const data = await post('delete-header', {
      axis: button.dataset.axis,
      header_id: button.dataset.deleteHeader,
    });
    if (data) {
      if (data.affected?.length) toast(`已删除；${data.affected.length} 格需要重修`, 'error');
      reload(data);
    }
  });
}

for (const button of document.querySelectorAll('[data-move]')) {
  button.addEventListener('click', async () => {
    const data = await post('move-header', {
      axis: button.dataset.axis,
      header_id: button.dataset.move,
      direction: Number(button.dataset.dir),
    });
    if (data) reload(data);
  });
}

for (const form of document.querySelectorAll('.add-header')) {
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const values = formObject(form);
    const data = await post('add-header', {
      axis: form.dataset.axis,
      band_id: form.dataset.band,
      label: values.label,
      start: values.start === '' ? null : values.start,
      span: values.span || 1,
    });
    if (data) reload(data);
  });
}

for (const form of document.querySelectorAll('.add-band')) {
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const values = formObject(form);
    if (!values.name.trim()) { toast('请填写层级名称', 'error'); return; }
    const data = await post('add-band', { axis: form.dataset.axis, name: values.name.trim() });
    if (data) reload(data);
  });
}

for (const form of document.querySelectorAll('.cell-edit')) {
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const values = formObject(form);
    const data = await post('update-cell', {
      cell_id: form.dataset.cell,
      row: values.row, col: values.col,
      rowspan: values.rowspan, colspan: values.colspan,
      text: values.text,
    });
    if (data) reload(data);
  });
}

for (const form of document.querySelectorAll('.total-form')) {
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const values = formObject(form);
    const data = await post('set-total', {
      cell_id: form.dataset.cell,
      total: Boolean(values.total),
      refs: values.refs || [],
    });
    if (data) {
      toast(values.total ? '合计设置已保存' : '已取消合计');
      reload(data);
    }
  });
}

for (const button of document.querySelectorAll('[data-delete-cell]')) {
  button.addEventListener('click', async () => {
    if (!confirm('删除这个数据格？')) return;
    const data = await post('delete-cell', { cell_id: button.dataset.deleteCell });
    if (data) reload(data);
  });
}

for (const form of document.querySelectorAll('.manual-form')) {
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const values = formObject(form);
    const headers = values.headers || [];
    const action = headers.length ? 'set-manual' : 'clear-manual';
    const data = await post(action, { cell_id: form.dataset.cell, headers });
    if (data) {
      toast(headers.length ? '已按手选表头替换默认' : '已清空手选，恢复默认');
      reload(data);
    }
  });
}

for (const button of document.querySelectorAll('[data-clear-manual]')) {
  button.addEventListener('click', async () => {
    const data = await post('clear-manual', { cell_id: button.dataset.clearManual });
    if (data) { toast('已恢复默认读法'); reload(data); }
  });
}

document.querySelector('.add-cell')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  const values = formObject(event.currentTarget);
  const data = await post('add-cell', {
    row: values.row, col: values.col,
    rowspan: values.rowspan, colspan: values.colspan,
    text: values.text,
  });
  if (data) reload(data);
});

document.getElementById('publish')?.addEventListener('click', async () => {
  const response = await fetch('/api/publish', { method: 'POST' });
  const data = await response.json();
  if (!response.ok || !data.ok) {
    toast('发布未生效：' + (data.errors || ['未知错误']).join('；'), 'error');
    if (data.previous) {
      document.getElementById('publish-note').textContent =
        `发布失败，学生仍看到 ${data.previous} 发布的那一版。`;
    }
    return;
  }
  toast(`已发布 ${data.cells} 格 · ${data.published_at}`);
  document.getElementById('publish-note').textContent =
    `学生当前看到的是 ${data.published_at} 发布的那一版（${data.cells} 格）。`;
});

document.getElementById('import-form')?.addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const body = new FormData(form);
  const response = await fetch('/api/import', { method: 'POST', body });
  const data = await response.json();
  if (!response.ok || !data.ok) {
    toast('导入失败：' + (data.errors || ['未知错误']).join('；'), 'error');
    return;
  }
  toast('已导入到草稿');
  reload(data);
});

// Keyboard shortcuts for moving between the displayed header cells: not
// needed (buttons are focusable), but keep Tab from trapping inside a table.
