import {caseDownload} from './annexes.js';
import {icon} from './inbox-icons.js';
import {esc} from './views.js';

const states = {available:'Disponible', claimed:'En gestión', waiting:'En espera', completed:'Aporte entregado'};

export function activeTurn(detail) {
  const tasks = detail.tasks || [];
  return tasks.find(task => task.status === 'available' || task.status === 'claimed') || tasks.at(-1);
}

function contributions(task, people, caseId) {
  return (task.contributions || []).map(item => `<div class="contribution">
    <strong>Aporte de ${esc(people(item.actor_id))}</strong>
    ${item.note ? `<p>${esc(item.note)}</p>` : ''}
    ${item.files?.length ? `<ul>${item.files.map(file => {
      const url = caseDownload(file.url, caseId);
      return `<li>${url ? `<a href="${esc(url)}" download>${esc(file.filename)}</a>` : esc(file.filename)}
        ${file.extraction_error ? '<span class="help"> · Revisa el original. La lectura automática quedó incompleta.</span>' : ''}</li>`;
    }).join('')}</ul>` : ''}</div>`).join('');
}

function timeline(tasks, current, detail, actor, people) {
  return `<ol class="turns">${tasks.map((task, index) => {
    const active = task === current;
    const completed = task.status === 'completed';
    const mine = task.status === 'claimed' && task.owner_id === actor;
    const status = states[task.status] || task.status;
    const number = detail.requests.findIndex(request => request.id === task.request_id) + 1;
    const heading = `<span class="turn-index" aria-hidden="true">${completed ? icon('check') : index + 1}</span>
      <span><strong>${esc(task.department)}</strong><span class="turn-state">${esc(status)}${mine ? ' · Tu turno' : ''}</span></span>`;
    return `<li class="turn-${esc(task.status)}">
      ${active ? `<div class="turn-step" ${completed ? '' : 'aria-current="step"'}>${heading}</div>`
        : `<details><summary class="turn-step">${heading}${icon('chevron-down')}</summary>
          <div class="turn-record">
            ${number ? `<strong>Petición ${number}</strong><p>${esc(detail.requests[number - 1].text)}</p>` : ''}
            <strong>Encargo</strong><p>${esc(task.instruction)}</p>
            ${task.manager_id && !completed ? `<p>Tramitador designado · ${esc(people(task.manager_id))}</p>` : ''}
            ${contributions(task, people, detail.case_id)}
          </div></details>`}
    </li>`;
  }).join('')}</ol>`;
}

function petition(detail, task) {
  const request = detail.requests.find(item => item.id === task.request_id);
  const page = request?.source_refs?.[0]?.page;
  const url = '/api/cases/' + encodeURIComponent(detail.case_id) + '/original'
    + (Number.isInteger(page) && page > 0 ? '#page=' + page : '');
  return `<details class="turn-petition">
    <summary>${icon('file')} Consultar petición original</summary>
    ${request ? `<p>${esc(request.text)}</p>` : ''}
    <a href="${url}" target="_blank" rel="noopener">Abrir PDF original ${icon('external-link')}</a>
  </details>`;
}

function contributionFields(task) {
  const asksForMinutes = /\bactas?\b/i.test(task.instruction);
  return `<label class="field">Resultado de la verificación
      <select name="outcome" aria-describedby="turn-guidance">
        <option value="free">Respuesta o archivo de soporte</option>
        <option value="file">${asksForMinutes ? 'Encontré el acta' : 'Adjunto el documento solicitado'}</option>
        <option value="verified">Verifiqué el dato</option>
        <option value="missing">No encontré el documento</option>
        <option value="partial">Necesito información adicional</option>
        <option value="other">Corresponde a otra dependencia</option>
      </select></label>
    <p class="help turn-guidance" id="turn-guidance" role="status"></p>
    <label class="field">Respuesta de ${esc(task.department)}
      <textarea name="note" rows="3" maxlength="16000" placeholder="Registra la respuesta o deja constancia de la gestión."></textarea>
    </label>
    <div class="turn-upload">
      <div class="turn-upload-title">
        <label for="turn-files">Archivos de soporte</label>
        <label class="turn-picker">${icon('upload')}<span data-turn-label>Elegir archivos</span>
          <input name="files" id="turn-files" type="file" accept=".pdf,.docx,.txt,.png,.jpg,.jpeg" multiple
            aria-describedby="turn-upload-help turn-file-error">
        </label>
      </div>
      <ul class="turn-files" aria-label="Archivos seleccionados"></ul>
      <p class="help" id="turn-upload-help">PDF, DOCX, TXT, PNG o JPG. Hasta 20 archivos y 20 MB en total.</p>
      <p id="turn-file-error" role="alert"></p>
    </div>`;
}

function footer(task, actor, people, next) {
  let message, action = '';
  if (task.status === 'claimed' && task.owner_id === actor) {
    message = next ? `Al entregar tu aporte se habilitará el turno de ${esc(next.department)}.`
      : 'Al entregar tu aporte, FIAGA integrará las respuestas de esta ronda.';
    action = '<button type="submit" class="primary">Entregar aporte</button>';
  } else if (task.status === 'claimed') {
    message = `Lo está tramitando ${esc(people(task.owner_id))}.`;
  } else if (task.manager_id && task.manager_id !== actor) {
    message = `Turno reservado para ${esc(people(task.manager_id))}.`;
  } else if (actor === 'admin') {
    message = 'Selecciona un perfil de tramitador para tomar este turno.';
  } else {
    message = 'Cuando tomes el turno, podrás retomarlo desde Mi trabajo.';
    action = `<button type="button" class="primary" data-command="claim" data-task="${esc(task.id)}">Tomar trámite</button>`;
  }
  return `<div class="pool-footer"><p>${icon('info')} ${message}</p>${action}</div>`;
}

export function taskPanel(detail, actor, people) {
  const current = activeTurn(detail);
  if (!current) {
    const message = ['preparing','admin_review','initial_review'].includes(detail.stage)
      ? 'El administrador publica los trámites después de revisar los faltantes del borrador.'
      : 'Esta solicitud pasó a revisión final sin requerir aportes de las dependencias.';
    return `<section class="panel panel-body"><h2>Secuencia de turnos</h2><p>${message}</p></section>`;
  }
  const rounds = new Map();
  for (const task of detail.tasks) {
    const round = task.round || 1;
    if (!rounds.has(round)) rounds.set(round, []);
    rounds.get(round).push(task);
  }
  const round = current.round || 1;
  const tasks = rounds.get(round);
  const active = detail.stage === 'pool' && ['available','claimed'].includes(current.status);
  const mine = active && current.status === 'claimed' && current.owner_id === actor;
  const title = mine ? 'Tu aporte' : active ? 'Detalle del turno' : 'Último aporte';
  const workspace = `<div class="turn-grid">
    <div class="turn-sequence">
      <h2>Secuencia de turnos</h2>
      ${timeline(tasks, current, detail, actor, people)}
      ${petition(detail, current)}
    </div>
    <section class="turn-current"><h2>${title}</h2>
      <div class="turn-instruction"><strong>Encargo</strong><p>${esc(current.instruction)}</p></div>
      ${mine ? contributionFields(current) : contributions(current, people, detail.case_id)}
    </section></div>
    ${active ? footer(current, actor, people, tasks.find(task => task.status === 'waiting')) : ''}`;
  return `<section class="panel pool-workspace exp-turn-panel">
    ${mine ? `<form id="contribute" data-task="${esc(current.id)}">${workspace}</form>` : workspace}
    ${[...rounds].reverse().filter(([key]) => key !== round).map(([key, rows]) =>
      `<details class="exp-old-round"><summary>Consultar ronda ${esc(key)} · ${rows.length} ${rows.length === 1 ? 'trámite' : 'trámites'}</summary>
        ${timeline(rows, null, detail, actor, people)}</details>`).join('')}
  </section>`;
}

const guidance = {
  free: 'Escribe una respuesta o adjunta un archivo.',
  file: 'Adjunta el documento. Puedes añadir una aclaración.',
  verified: 'Indica el dato y cómo lo verificaste.',
  missing: 'Indica dónde buscaste, qué fechas revisaste y qué pudiste verificar.',
  partial: 'Explica qué lograste comprobar y qué falta para responder.',
  other: 'Explica el motivo y sugiere un responsable. El administrador decidirá si abre otra ronda.',
};

const previewTypes = {pdf:'application/pdf', txt:'text/plain', png:'image/png', jpg:'image/jpeg', jpeg:'image/jpeg'};
const previewType = file => previewTypes[file.name.match(/\.(pdf|txt|png|jpe?g)$/i)?.[1]?.toLowerCase()];

function fileError(files) {
  if (files.length > 20) return 'Selecciona un máximo de 20 archivos.';
  if (files.some(file => !file.size || !/\.(pdf|docx|txt|png|jpe?g)$/i.test(file.name))) {
    return 'Revisa los archivos. Deben tener contenido y un formato admitido.';
  }
  if (files.reduce((n, file) => n + file.size, 0) > 20 * 1024 * 1024) {
    return 'Los archivos superan los 20 MB en total.';
  }
  return '';
}

// The pool accepts only an attributed note and files. Keep free-form entries unchanged.
export function readContribution(form) {
  const {outcome, note, files:input} = form.elements;
  const files = [...input.files];
  const error = fileError(files);
  if (error) throw new Error(error);
  if (outcome.value === 'file' && !files.length) throw new Error('Adjunta el documento solicitado.');
  if (!note.value.trim() && (!files.length || !['free','file'].includes(outcome.value))) {
    throw new Error(!files.length && outcome.value === 'free' ? guidance.free : 'Escribe una constancia de la verificación.');
  }
  const prefix = outcome.value === 'free' ? '' : outcome.selectedOptions[0].textContent + '.\n';
  if (prefix.length + note.value.length > 16000) throw new Error('Acorta la respuesta. El límite con el resultado es de 16 000 caracteres.');
  const body = new FormData();
  body.set('note', prefix + note.value);
  files.forEach(file => body.append('files', file));
  return body;
}

function fileRow(file, index) {
  const size = file.size < 1048576 ? Math.ceil(file.size / 1024) + ' KB'
    : (file.size / 1048576).toLocaleString('es-CO', {maximumFractionDigits:1}) + ' MB';
  const name = esc(file.name);
  return `<li>${icon('file')}<strong>${name}</strong><span>${size}</span>
    ${previewType(file) ? `<button type="button" class="quiet" data-turn-preview="${index}" aria-label="Ver archivo ${name}">Ver archivo</button>` : ''}
    <button type="button" class="quiet" data-turn-remove="${index}" aria-label="Quitar ${name}">${icon('trash')}</button></li>`;
}

export function bindTurns(workspace) {
  const form = workspace.querySelector('#contribute');
  if (!form) return;
  const {outcome, note, files} = form.elements;
  const list = form.querySelector('.turn-files');
  function updateOutcome() {
    form.querySelector('#turn-guidance').textContent = guidance[outcome.value];
    files.required = outcome.value === 'file';
    note.required = !['free','file'].includes(outcome.value);
  }
  function updateFiles() {
    const selected = [...files.files];
    const error = fileError(selected);
    files.setCustomValidity(error);
    form.querySelector('[data-turn-label]').textContent = selected.length ? 'Cambiar archivos' : 'Elegir archivos';
    form.querySelector('#turn-file-error').textContent = error;
    list.innerHTML = selected.map(fileRow).join('');
  }
  outcome.addEventListener('change', updateOutcome);
  files.addEventListener('change', updateFiles);
  list.addEventListener('click', event => {
    const button = event.target.closest('button');
    if (!button) return;
    if (button.hasAttribute('data-turn-remove')) {
      const transfer = new DataTransfer();
      [...files.files].forEach((file, index) => {
        if (index !== Number(button.dataset.turnRemove)) transfer.items.add(file);
      });
      files.files = transfer.files;
      updateFiles();
      files.focus();
      return;
    }
    const file = files.files[Number(button.dataset.turnPreview)];
    const type = previewType(file);
    if (!type) return;
    const url = URL.createObjectURL(new Blob([file], {type}));
    window.open(url, '_blank', 'noopener');
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  });
  updateOutcome();
  updateFiles();
}
