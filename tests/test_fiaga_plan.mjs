import test from 'node:test';
import assert from 'node:assert/strict';
import {applyPlanSuggestions, needsTask, planForm, readPlan} from '../src/pqrs_claro/static/recorrido/fiaga-plan.js';

function fakeRow(requestId, department = '', instruction = '', managerId = '') {
  const input = {value: department};
  const select = {value: requestId};
  const box = {hidden: true, innerHTML: ''};
  return {
    querySelector(selector) {
      if (selector === '[name="department"]') return input;
      if (selector === '[name="request_id"]') return select;
      if (selector === '[name="instruction"]') return {value:instruction};
      if (selector === '[name="manager_id"]') return {value:managerId};
      if (selector === '[data-plan-suggestion]') return box;
      return null;
    },
    input,
    box,
  };
}

test('planForm muestra estado automático de IA sin botón manual y etiqueta abierta a responsable', () => {
  const html = planForm({requests: []});
  assert.match(html, /data-plan-ai-status/);
  assert.doesNotMatch(html, /data-plan-suggest/);
  assert.match(html, /dependencia o responsable/);
});

test('separa las respuestas completas de las peticiones sin texto o con faltantes', () => {
  const requests = [
    {id:'P1', title:'Información <interna>', answer:'Respuesta <privada>'},
    {id:'P2', title:'Matrícula', answer:'Parcial', gap:'Comprobar estado'},
    {id:'P3', title:'Acta', answer:'Parcial', gaps:['Falta acta']},
    {id:'P4', title:'Lugar', answer:'   '},
    {id:'P5', title:'Horario', answer:'A las cinco.'},
  ];
  const detail = {requests, tasks:[{department:'Archivo "A"'}]};
  assert.deepEqual(requests.map(needsTask), [false, true, true, true, false]);
  const html = planForm(detail);
  assert.match(html, /Con respuesta · Peticiones 1, 5/);
  assert.match(html, /Respuesta &lt;privada&gt;/);
  assert.match(html, /Archivo &quot;A&quot;/);
  assert.doesNotMatch(html, /Parcial|<privada>|<interna>/);
  const returned = planForm(detail, true, 'P3');
  assert.match(returned, /data-returning="true" data-preferred="P3"/);
  assert.doesNotMatch(returned, /plan-answered/);
});

test('conserva el orden, la reserva opcional y dos encargos de una misma petición', () => {
  const certificate = fakeRow('P3', ' Secretaría ', ' Adjuntar acta. ', 'gestor-2');
  const signature = fakeRow('P3', 'Dirección', 'Verificar firma.');
  const form = {querySelectorAll:() => [signature, certificate]};
  assert.deepEqual(readPlan(form), [
    {request_id:'P3', department:'Dirección', instruction:'Verificar firma.'},
    {request_id:'P3', department:'Secretaría', instruction:'Adjuntar acta.', manager_id:'gestor-2'},
  ]);
  certificate.input.value = ' ';
  assert.throws(() => readPlan(form), /responsable/);
  assert.equal(readPlan(form, false)[1].department, '');
  assert.deepEqual(readPlan({querySelectorAll:() => []}), []);
});

test('descarta sugerencias obsoletas al reordenar dos turnos de una petición o cambiar el texto', () => {
  const acta = fakeRow('P3', '', 'Adjuntar acta.');
  const firma = fakeRow('P3', '', 'Comprobar firma.');
  const form = {querySelectorAll:() => [firma, acta]};
  const tasks = [{request_id:'P3', instruction:'Adjuntar acta.'}, {request_id:'P3', instruction:'Firmar acta.'}];
  const suggestions = ['Secretaría','Dirección'].map((responsible, index) => ({index, request_id:'P3', responsible}));
  assert.equal(applyPlanSuggestions(form, suggestions, {tasks}).filled, 0);
  assert.equal(acta.input.value, '');
  assert.equal(firma.input.value, '');
  assert.equal(firma.box.hidden, true);
});

test('applyPlanSuggestions llena campos vacíos sin sobrescribir texto manual y escapa HTML', () => {
  const r1 = fakeRow('P1', '');
  const r2 = fakeRow('P2', 'Decanatura');
  const form = {
    dataset: {},
    querySelectorAll(selector) {
      return selector === '.task-editor' ? [r1, r2] : [];
    },
  };
  const summary = applyPlanSuggestions(form, [
    {
      index: 0,
      request_id: 'P1',
      kind: 'docente',
      responsible: 'Docente: Carlos Trujillo',
      reason: 'La petición pide respuesta <personal> del profesor.',
    },
    {
      index: 1,
      request_id: 'P2',
      kind: 'tercero',
      responsible: 'Tercero externo: Ministerio',
      reason: 'Corresponde a entidad externa.',
    },
  ]);
  assert.deepEqual(summary, {filled: 1, alternative: 1, total: 2});
  assert.equal(r1.input.value, 'Docente: Carlos Trujillo');
  assert.equal(form.dataset.edited, undefined);
  assert.equal(r1.box.hidden, false);
  assert.match(r1.box.innerHTML, /Sugerencia IA · Docente/);
  assert.match(r1.box.innerHTML, /&lt;personal&gt;/);
  assert.doesNotMatch(r1.box.innerHTML, /<personal>/);

  assert.equal(r2.input.value, 'Decanatura');
  assert.equal(r2.box.hidden, false);
  assert.match(r2.box.innerHTML, /Usar sugerencia/);
  assert.match(r2.box.innerHTML, /Sugerencia IA · Tercero/);
});
