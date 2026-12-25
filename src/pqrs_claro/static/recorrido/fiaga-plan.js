import {icon} from './inbox-icons.js';
import {esc} from './views.js';

export const kindLabels = {
  dependencia: 'Dependencia',
  docente: 'Docente',
  directivo: 'Directivo',
  comite: 'Comité',
  tercero: 'Tercero',
  por_definir: 'Por definir',
};

const missing = r => r.gap?.trim() || (r.gaps || []).join('\n').trim();
export const needsTask = r => Boolean(missing(r) || !r.answer?.trim());
const field = (row, name) => row.querySelector(`[name="${name}"]`);
const autoAssigned = new WeakSet();
const maxTasks = 400;

function taskEditor(id, task, requests, managers) {
  const options = requests.map((r, i) => `<option value="${esc(r.id)}"
    ${r.id === task.request_id ? 'selected' : ''}>Petición ${i + 1} · ${esc(r.title || r.text)}</option>`).join('');
  return `<fieldset class="task-editor" id="${id}">
    <legend>Turno <span data-order></span></legend>
    <label class="field plan-petition"><span class="sr-only">Petición</span>
      <select name="request_id" required>${options}</select>
    </label>
    <details class="plan-original"><summary>Consultar petición</summary><p></p></details>
    <label class="field">Dependencia o responsable<input name="department" list="plan-departments" required maxlength="200"
      placeholder="Ej. Secretaría" value="${esc(task.department)}"></label>
    <div class="plan-suggestion" data-plan-suggestion hidden></div>
    <label class="field">Tramitador<select name="manager_id">
      <option value="">Cualquier tramitador</option>
      ${managers.map(m => `<option value="${esc(m.id)}" ${task.manager_id === m.id ? 'selected' : ''}>${esc(m.name)}</option>`).join('')}
    </select></label>
    <label class="field">Aporte solicitado<textarea name="instruction" required rows="3" maxlength="8000"
      placeholder="Describe el dato o archivo que debe aportar la dependencia.">${esc(task.instruction)}</textarea></label>
    <div class="row-actions">
      <button type="button" data-plan="up">Subir</button>
      <button type="button" data-plan="down">Bajar</button>
      <button type="button" class="quiet remove" data-plan="remove">${icon('trash')}Quitar</button>
    </div>
  </fieldset>`;
}

export function planForm(detail, returning = false, preferredRequestId = '') {
  const answered = detail.requests.flatMap((r, i) => needsTask(r) ? [] : [i]);
  const departments = new Set((detail.tasks || []).map(t => t.department).filter(Boolean));
  const resolved = answered.length && !returning ? `<details class="plan-answered">
    <summary>${icon('check')}Con respuesta · ${answered.length === 1 ? 'Petición' : 'Peticiones'} ${answered.map(i => i + 1).join(', ')} ${icon('chevron-down')}</summary>
    ${answered.map(i => `<p><strong>Petición ${i + 1} · ${esc(detail.requests[i].title)}</strong>${esc(detail.requests[i].answer)}</p>`).join('')}
  </details>` : '';
  return `<form id="plan" class="panel pool-workspace" data-returning="${returning}" data-preferred="${esc(preferredRequestId)}" novalidate>
    <div class="plan-layout">
      <section class="plan-sequence" aria-labelledby="plan-title">
        <div class="plan-head">
          <h2 id="plan-title">${returning ? 'Devolver al Pool' : 'Orden de los trámites'}</h2>
          <button type="button" data-plan="add" class="quiet">${icon('plus')}Añadir trámite</button>
        </div>
        ${returning ? '<p class="help">Indica qué debe corregir cada dependencia o responsable. Se conservan los aportes anteriores.</p>'
          : '<p class="sr-only">Selecciona el turno para indicar la dependencia o responsable. Arrastra para cambiar el orden o usa Subir y Bajar.</p>'}
        <ol data-plan-list></ol>
        <p class="empty-plan" data-empty-plan></p>
        <div data-plan-missing></div>
        ${resolved}
        <p class="plan-ai-status" data-plan-ai-status role="status" hidden></p>
      </section>
      <div id="plan-rows"></div>
    </div>
    <div class="pool-footer">
      <p class="plan-next" id="plan-next">${icon('info')}<span data-plan-next></span></p>
      <button class="primary" type="submit" data-plan-submit aria-describedby="plan-next"></button>
    </div>
    <datalist id="plan-departments">${[...departments].map(d => `<option value="${esc(d)}"></option>`).join('')}</datalist>
  </form>`;
}

export function applyPlanSuggestions(form, suggestions = [], {markEdited = false, tasks} = {}) {
  const editors = [...form.querySelectorAll('.task-editor')];
  let filled = 0;
  let alternative = 0;
  for (const item of suggestions) {
    const row = editors[item.index];
    if (!row || !item.responsible) continue;
    if (item.request_id && field(row, 'request_id')?.value !== item.request_id) continue;
    // A single petition may have multiple independent assignments in the same round.
    const original = tasks?.[item.index];
    if (tasks && (original?.request_id !== field(row, 'request_id').value ||
      original.instruction !== field(row, 'instruction').value.trim())) continue;
    const input = field(row, 'department');
    const box = row.querySelector('[data-plan-suggestion]');
    const label = kindLabels[item.kind] || 'Sugerencia';
    const current = input.value.trim();
    if (!current) {
      input.value = item.responsible;
      autoAssigned.add(input);
      if (markEdited) form.dataset.edited = 'true';
      filled++;
    }
    if (!current || current === item.responsible) {
      box.innerHTML = `<span class="plan-suggestion-kind">Sugerencia IA · ${esc(label)}</span> <span>${esc(item.reason)}</span>`;
    } else {
      alternative++;
      box.innerHTML = `<span class="plan-suggestion-kind">Sugerencia IA · ${esc(label)}</span> <span>${esc(item.responsible)} — ${esc(item.reason)}</span> <button type="button" class="quiet plan-apply-suggestion" data-plan="apply-suggestion" data-value="${esc(item.responsible)}" data-kind="${esc(label)}" data-reason="${esc(item.reason)}">Usar sugerencia</button>`;
    }
    box.hidden = false;
  }
  if (filled) form.dispatchEvent?.(new Event('plan-suggested'));
  return {filled, alternative, total: suggestions.length};
}

export function preferPlanRequest(form, requestId, department = '', {explicit = false} = {}) {
  form.dispatchEvent(new CustomEvent('plan-prefer', {detail:{requestId, department, explicit}}));
}

export function bindPlan(form, detail, managers, savedRows) {
  const requests = detail.requests;
  const returning = form.dataset.returning === 'true';
  const rows = form.querySelector('#plan-rows');
  const list = form.querySelector('[data-plan-list]');
  const add = form.querySelector('[data-plan="add"]');
  const submit = form.querySelector('[data-plan-submit]');
  const required = requests.filter(needsTask);
  const requestFor = row => requests[field(row, 'request_id').selectedIndex];
  const selector = row => list.querySelector(`[aria-controls="${row.id}"]`);
  const editorFor = button => form.querySelector('#' + button.getAttribute('aria-controls'));
  let serial = 0;

  function append(task) {
    rows.insertAdjacentHTML('beforeend', taskEditor(`plan-task-${++serial}`, task, requests, managers));
    return rows.lastElementChild;
  }
  function select(row) {
    for (const editor of rows.children) editor.hidden = editor !== row;
    for (const button of list.querySelectorAll('[data-plan-select]')) {
      button.setAttribute('aria-pressed', String(button.getAttribute('aria-controls') === row?.id));
    }
  }
  function syncSummary(row) {
    const button = selector(row);
    const department = field(row, 'department').value.trim();
    const instruction = field(row, 'instruction').value.trim();
    button.querySelector('.plan-description').textContent = instruction || 'Indica el aporte solicitado';
    button.querySelector('.plan-responsible').textContent = department || 'Por asignar';
    button.classList.toggle('unassigned', !department);
    if (row === rows.firstElementChild && !submit.disabled) {
      const first = department ? `${department} inicia.` : 'Se habilitará el primer turno.';
      form.querySelector('[data-plan-next]').textContent = rows.childElementCount > 1
        ? `${first} Los demás turnos se habilitan en orden.`
        : 'Al publicar, el trámite quedará disponible en el Pool.';
    }
  }
  function update(active) {
    const editors = [...rows.children];
    const count = editors.length;
    const covered = new Set(editors.map(requestFor));
    const uncovered = required.filter(r => !covered.has(r));
    list.innerHTML = editors.map((row, i) => {
      const request = requestFor(row);
      row.dataset.request = request.id;
      row.querySelector('[data-order]').textContent = `${i + 1} de ${count}`;
      row.querySelector('[data-plan="up"]').disabled = i === 0;
      row.querySelector('[data-plan="down"]').disabled = i === count - 1;
      row.querySelector('.plan-original p').textContent = request.text || request.title;
      return `<li><button type="button" data-plan-select aria-controls="${row.id}" draggable="${count > 1}">
        <span class="plan-number">${count > 1 ? icon('grip') : ''}<span class="sr-only">Turno </span>${i + 1}</span>
        <span class="plan-copy"><strong>Petición ${field(row, 'request_id').selectedIndex + 1} · ${esc(request.title || request.text)}</strong>
          <span class="plan-description"></span></span>
        <span class="plan-responsible"></span></button></li>`;
    }).join('');
    rows.hidden = !count;
    const empty = form.querySelector('[data-empty-plan]');
    empty.hidden = Boolean(count);
    empty.textContent = returning || uncovered.length
      ? 'Añade un trámite para continuar.' : 'Todas las peticiones tienen respuesta. Puedes pasar a revisión final.';
    form.querySelector('[data-plan-missing]').innerHTML = uncovered.map(r =>
      `<button type="button" data-plan="restore" data-request="${esc(r.id)}">${icon('plus')}Asignar petición ${requests.indexOf(r) + 1}</button>`
    ).join('');
    const next = form.querySelector('[data-plan-next]');
    if (!count) next.textContent = returning ? 'La devolución necesita al menos un trámite.' : 'No se abrirán turnos en el Pool.';
    if (uncovered.length) next.textContent = 'Falta asignar un trámite a cada petición pendiente.';
    add.disabled = count >= maxTasks || !requests.length;
    if (count >= maxTasks) {
      for (const button of form.querySelectorAll('[data-plan="restore"]')) button.disabled = true;
      if (uncovered.length || count > maxTasks) next.textContent = 'Cada ronda admite hasta 400 trámites. Revisa el orden y las asignaciones.';
    }
    submit.disabled = Boolean(uncovered.length || (returning && !count) || count > maxTasks);
    const publish = count ? `Publicar ${count} ${count === 1 ? 'trámite' : 'trámites'}` : 'Publicar trámites';
    submit.textContent = returning ? 'Publicar devolución' : count || uncovered.length ? publish : 'Pasar a revisión final';
    select(active);
    editors.forEach(syncSummary);
  }

  if (savedRows) {
    savedRows.forEach(task => { append(task).dataset.edited = 'true'; });
    form.dataset.edited = 'true';
  } else {
    required.forEach(request => append({request_id: request.id, instruction: missing(request)}));
    if (returning && !required.length && requests.length) append({request_id: form.dataset.preferred});
  }
  update([...rows.children].find(row => requestFor(row).id === form.dataset.preferred) || rows.firstElementChild);

  form.addEventListener('plan-suggested', () => [...rows.children].forEach(syncSummary));
  form.addEventListener('plan-prefer', ({detail:{requestId, department, explicit}}) => {
    const request = requests.find(r => r.id === requestId);
    if (!request || !returning) return;
    const same = [...rows.children].filter(row => requestFor(row) === request);
    const recipient = row => field(row, 'department').value.trim();
    let row = same.find(row => recipient(row) === department) ||
      same.find(row => !recipient(row)) ||
      same.find(row => !row.dataset.edited) ||
      (!department ? same[0] : null);
    if (!row && !required.length && !form.dataset.edited && rows.firstElementChild) {
      row = rows.firstElementChild;
      field(row, 'request_id').value = requestId;
      field(row, 'department').value = '';
      autoAssigned.delete(field(row, 'department'));
      row.querySelector('[data-plan-suggestion]').hidden = true;
    }
    if (!row && rows.childElementCount >= maxTasks) {
      form.querySelector('[data-plan-next]').textContent = 'La ronda ya tiene 400 trámites. Quita uno para añadir otro.';
      return;
    }
    if (!row) row = append({request_id: requestId, instruction: same.length ? '' : missing(request)});
    if (department && recipient(row) !== department) {
      field(row, 'department').value = department;
      autoAssigned.delete(field(row, 'department'));
      row.querySelector('[data-plan-suggestion]').hidden = true;
    }
    if (explicit) {
      row.dataset.edited = 'true';
      if (department) autoAssigned.delete(field(row, 'department'));
      form.dispatchEvent(new Event('input', {bubbles:true}));
    }
    update(row);
  });

  // Reveal the first invalid editor before native validation tries to focus its fields.
  form.addEventListener('submit', event => {
    for (const row of rows.children) {
      for (const input of row.querySelectorAll('[required]')) {
        const tooLong = input.maxLength > 0 && input.value.length > input.maxLength;
        input.setCustomValidity(tooLong ? `Usa hasta ${input.maxLength} caracteres.` : input.value.trim() ? '' : 'Completa este campo.');
        if (!input.validity.valid) {
          event.preventDefault();
          event.stopPropagation();
          select(row);
          input.reportValidity();
          return;
        }
      }
    }
  });
  form.addEventListener('input', event => {
    form.dataset.edited = 'true';
    const row = event.target.closest('.task-editor');
    if (!row) return;
    row.dataset.edited = 'true';
    event.target.setCustomValidity('');
    const department = field(row, 'department');
    if (event.target === department) autoAssigned.delete(department);
    if (['request_id', 'instruction', 'department'].includes(event.target.name)) {
      if (autoAssigned.delete(department)) department.value = '';
      row.querySelector('[data-plan-suggestion]').hidden = true;
    }
    if (event.target.name === 'request_id') {
      const previous = requests.find(request => request.id === row.dataset.request);
      const note = field(row, 'instruction');
      if (!note.value.trim() || note.value.trim() === missing(previous)) note.value = missing(requestFor(row));
      update(row);
    } else {
      syncSummary(row);
    }
  });
  function move(row, target, after) {
    rows.insertBefore(row, after ? target.nextElementSibling : target);
    update(row);
    form.dispatchEvent(new Event('input', {bubbles:true}));
    selector(row).focus();
  }
  form.addEventListener('click', event => {
    const choice = event.target.closest('[data-plan-select]');
    if (choice) {
      const editor = editorFor(choice);
      select(editor);
      if (event.detail === 0) field(editor, 'request_id').focus({preventScroll:true});
      const {top} = editor.getBoundingClientRect();
      if (top < 0 || top > window.innerHeight - 100) rows.scrollIntoView({block:'start'});
      return;
    }
    const button = event.target.closest('[data-plan]');
    if (!button) return;
    form.dataset.edited = 'true';
    const command = button.dataset.plan;
    const row = button.closest('fieldset');
    if (command === 'apply-suggestion') {
      row.dataset.edited = 'true';
      const input = field(row, 'department');
      input.value = button.dataset.value;
      autoAssigned.delete(input);
      row.querySelector('[data-plan-suggestion]').innerHTML = `<span class="plan-suggestion-kind">Sugerencia IA · ${esc(button.dataset.kind)}</span> <span>${esc(button.dataset.reason)}</span>`;
      syncSummary(row);
      input.focus();
    } else if (command === 'add' || command === 'restore') {
      const request = requests.find(r => r.id === button.dataset.request)
        || required.find(r => ![...rows.children].some(e => requestFor(e) === r));
      const selected = rows.querySelector('.task-editor:not([hidden])');
      const editor = append(request ? {request_id:request.id, instruction:missing(request)}
        : {request_id:selected ? requestFor(selected).id : requests[0].id});
      update(editor);
      field(editor, command === 'add' ? 'request_id' : 'department').focus();
    } else if (command === 'remove') {
      const next = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      update(next);
      (next ? field(next, 'request_id') : add).focus();
    } else if (command === 'up') move(row, row.previousElementSibling, false);
    else if (command === 'down') move(row, row.nextElementSibling, true);
  });

  let dragged = null;
  list.addEventListener('dragstart', event => {
    dragged = event.target.closest('[data-plan-select]');
    if (dragged) event.dataTransfer.effectAllowed = 'move';
  });
  list.addEventListener('dragover', event => {
    if (!dragged) return;
    const target = event.target.closest('[data-plan-select]');
    if (target && target !== dragged) event.preventDefault();
    for (const item of list.children) item.classList.toggle('drag-target', item === target?.parentElement && target !== dragged);
  });
  list.addEventListener('drop', event => {
    const target = event.target.closest('[data-plan-select]');
    if (!dragged || !target || dragged === target) return;
    event.preventDefault();
    const from = editorFor(dragged);
    const to = editorFor(target);
    dragged = null;
    move(from, to, Boolean(from.compareDocumentPosition(to) & Node.DOCUMENT_POSITION_FOLLOWING));
  });
  list.addEventListener('dragend', () => {
    dragged = null;
    list.querySelector('.drag-target')?.classList.remove('drag-target');
  });
}

export function readPlan(form, validate = true) {
  return [...form.querySelectorAll('.task-editor')].map(row => {
    const value = name => field(row, name).value.trim();
    const task = {request_id: value('request_id'), department: value('department'), instruction: value('instruction')};
    if (validate && (!task.department || !task.instruction)) throw new Error('Escribe el responsable y el aporte de cada trámite.');
    if (value('manager_id')) task.manager_id = value('manager_id');
    return task;
  });
}
