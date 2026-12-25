import {esc} from './views.js';
import {caseLink} from './fiaga-home.js';
import {caseDownload} from './annexes.js';
import {needsTask, planForm, preferPlanRequest} from './fiaga-plan.js';
import {icon} from './inbox-icons.js';

// Completing a turn does not imply the draft used that contribution. The server
// can leave the text unchanged or an administrator can correct it independently.
function citedContribution(request, task, item) {
  return request.contribution_sources?.some(source => {
    if (source.kind === 'attachment') return item.files?.some(file => file.id && file.id === source.id);
    return source.kind === 'note' && source.department === task.department && source.actor_id === item.actor_id
      && source.quote && item.note?.replace(/\r\n?/g, '\n').includes(source.quote);
  });
}

export function citedTurn(request, task, events = []) {
  if (task.contributions?.length !== 1 || !citedContribution(request, task, task.contributions[0])) return false;
  if (!request.human_review) return true;
  // A correction keeps the old sources. Use event order, including when several
  // actions share a timestamp. An earlier review can precede this delivery.
  const delivered = events.findIndex(e => e.action === 'completed' && e.task_id === task.id);
  return delivered >= 0 && !events.some((e, index) => index > delivered &&
    e.action === 'request_reviewed' && e.request_id === request.id &&
    (typeof e.before?.answer !== 'string' || e.before.answer !== e.after?.answer));
}

// One decision per petition, even when several departments or rounds contributed.
export function reviewRows(detail) {
  const byRequest = new Map();
  for (const task of detail.tasks || []) {
    if (!task.contributions?.length) continue;
    if (!byRequest.has(task.request_id)) byRequest.set(task.request_id, []);
    byRequest.get(task.request_id).push(task);
  }
  const rows = detail.requests.map((request, index) => {
    const tasks = byRequest.get(request.id) || [];
    return {
      request, tasks, index, pending: needsTask(request),
      cited: tasks.length === 1 && citedTurn(request, tasks[0], detail.events),
      title: 'Petición ' + (index + 1) + (request.title ? ' · ' + request.title : ''),
      departments: [...new Set(tasks.map(t => t.department).filter(Boolean))],
    };
  });
  return rows.some(row => row.tasks.length) ? rows.filter(row => row.tasks.length || row.pending) : rows;
}

function support(file, caseId) {
  const url = caseDownload(file.url, caseId);
  return `<div class="integration-support">${icon('file')}<span>${esc(file.filename)}</span>
    ${url ? `<a href="${esc(url)}" download>Descargar soporte<span class="sr-only"> ${esc(file.filename)}</span></a>` : ''}
    ${file.extraction_error ? '<p class="gap">Lectura incompleta. Revisa el archivo original.</p>' : ''}</div>`;
}

function comparison(row, detail, active) {
  const {request, tasks, index, pending} = row;
  const gaps = request.gaps?.length ? request.gaps : [request.gap || 'Falta una respuesta sustentada.'];
  return `<article class="integration-detail" id="answer-${index}" aria-labelledby="answer-title-${index}" ${active ? '' : 'hidden'}>
    <h2 id="answer-title-${index}" tabindex="-1">${esc(row.title)}</h2>
    ${pending ? `<div class="gap"><strong>Falta resolver</strong>${gaps.map(g => `<p>${esc(g)}</p>`).join('')}</div>` : ''}
    ${tasks.map(task => `<section>
      <h3>Aporte de ${esc(task.department)}${tasks.length > 1 ? ` · Ronda ${esc(task.round || 1)}` : ''}</h3>
      ${task.contributions.map(item => `
        ${item.note ? `<blockquote>“${esc(item.note)}”</blockquote>` : ''}
        ${(item.files || []).map(file => support(file, detail.case_id)).join('')}`).join('')}
    </section>`).join('')}
    ${request.answer?.trim() ? `<section><h3>${pending ? 'Respuesta por completar' : row.cited ? 'Respuesta integrada en el oficio' : 'Respuesta en el oficio'}</h3>
      <p class="integration-answer">${esc(request.answer)}</p></section>` : ''}
    <div data-quick-annex="${esc(request.id)}"></div>
    <a data-home class="integration-edit" href="${caseLink(detail.case_id)}#redaccion/${index + 1}">Ver petición, fuentes y correcciones</a>
  </article>`;
}

function returnButtons(row, active) {
  const departments = row.departments.length ? row.departments : [''];
  return `<div class="actions" data-return-actions="${row.index}" ${active ? '' : 'hidden'}>
    ${departments.map(dept => `<button type="button" data-return-for="${esc(row.request.id)}" data-department="${esc(dept)}">
      ${dept ? 'Devolver a ' + esc(dept) : 'Solicitar aporte'}</button>`).join('')}
  </div>`;
}

export function integrationPanel(detail) {
  const rows = reviewRows(detail);
  const missing = rows.filter(row => row.pending);
  const selected = missing[0] || rows.find(row => row.tasks.some(t => t.contributions.some(c => c.files?.length))) || rows[0];
  const count = missing.length;
  const hasTasks = rows.some(row => row.tasks.length);
  const title = !hasTasks ? 'Peticiones' : count ? 'Aportes y pendientes'
    : rows.every(row => row.cited) ? 'Aportes integrados' : 'Aportes recibidos';
  const status = count === 1 ? '1 petición pendiente' : count + ' peticiones pendientes';
  return `<section class="panel pool-workspace" data-integration>
    <div class="integration-grid">
      <section class="integration-list">
        <h2>${title}</h2>
        ${rows.map(row => `<button type="button" class="integration-pick" data-integration-select="${row.index}"
          aria-pressed="${row === selected}" aria-controls="answer-${row.index}">
          ${row.pending ? icon('clock') : icon('check')}
          <span><strong>${esc(row.title)}</strong>${esc(row.departments.join(' · '))}
            ${row.pending ? '<small>Requiere atención</small>' : ''}</span></button>`).join('')}
        <div class="integration-links">
          <button type="button" class="quiet" data-view-office>${icon('file')}Ver oficio completo</button>
          <a data-home href="${caseLink(detail.case_id)}#redaccion">Revisar peticiones y fuentes</a>
        </div>
      </section>
      ${rows.map(row => comparison(row, detail, row === selected)).join('')}
    </div>
    <div class="integration-save actions" data-quick-load>
      <span role="status">Consultando anexos…</span>
      <button type="button" data-quick-retry hidden>Volver a consultar anexos</button>
    </div>
    <div class="integration-save actions" data-quick-actions hidden>
      <span role="status" data-quick-status></span>
      <button type="button" data-quick-save>Guardar anexos</button>
      <button type="button" data-quick-reset>Deshacer selección</button>
    </div>
    <div class="pool-footer">
      <strong class="integration-status${count ? ' has-gaps' : ''}">${count ? icon('clock') + status : icon('check') + 'Sin pendientes de respuesta'}</strong>
      <div class="actions">
        ${rows.map(row => returnButtons(row, row === selected)).join('')}
        <button type="button" class="primary" data-command="approve" ${count ? 'disabled' : ''}>Aprobar oficio</button>
      </div>
    </div>
  </section>
  ${selected ? `<details class="return-panel"><summary>Solicitar un nuevo aporte</summary>${planForm(detail, true, selected.request.id)}</details>` : ''}`;
}

export function bindIntegration(workspace) {
  const panel = workspace.querySelector('[data-integration]');
  if (!panel) return;
  const disclosure = workspace.querySelector('.return-panel');
  const plan = disclosure?.querySelector('#plan');
  disclosure?.querySelector('summary').addEventListener('click', () => {
    if (disclosure.open || plan.dataset.edited) return;
    const group = panel.querySelector('[data-return-actions]:not([hidden])');
    const target = group.querySelector('[data-return-for]');
    const department = group.childElementCount === 1 ? target.dataset.department : '';
    preferPlanRequest(plan, target.dataset.returnFor, department);
  });
  panel.addEventListener('click', event => {
    const choice = event.target.closest('[data-integration-select]');
    if (choice) {
      const index = choice.dataset.integrationSelect;
      for (const button of panel.querySelectorAll('[data-integration-select]')) {
        button.setAttribute('aria-pressed', String(button === choice));
      }
      for (const article of panel.querySelectorAll('.integration-detail')) article.hidden = article.id !== 'answer-' + index;
      for (const group of panel.querySelectorAll('[data-return-actions]')) group.hidden = group.dataset.returnActions !== index;
      const heading = panel.querySelector('#answer-title-' + index);
      heading.focus({preventScroll:true});
      if (heading.getBoundingClientRect().top > window.innerHeight - 180) heading.scrollIntoView({block:'start'});
      else heading.scrollIntoView({block:'nearest'});
    }
    const back = event.target.closest('[data-return-for]');
    if (back) {
      preferPlanRequest(plan, back.dataset.returnFor, back.dataset.department, {explicit:true});
      disclosure.open = true;
      plan.querySelector('fieldset:not([hidden]) [name="instruction"]')?.focus({preventScroll:true});
      disclosure.scrollIntoView({block:'start'});
    }
    if (event.target.closest('[data-view-office]')) {
      const office = workspace.querySelector('[data-pool-office]');
      office.open = true;
      office.querySelector('summary').focus({preventScroll:true});
      office.scrollIntoView({block:'start'});
    }
  });
}
