import test from 'node:test';
import assert from 'node:assert/strict';
import {activeTurn, bindTurns, readContribution, taskPanel} from '../src/pqrs_claro/static/recorrido/fiaga-turns.js';

const manager = id => ({g1:'Gestor 1', g2:'Gestor 2'}[id] || id);
const turn = {id:'t2', request_id:'P3', department:'Secretaría', manager_id:'g2',
  instruction:'Verificar y adjuntar el acta.', status:'claimed', owner_id:'g2', round:1};
const previous = {id:'t1', request_id:'P2', department:'Admisiones', instruction:'Verificar la matrícula.',
  status:'completed', round:1, contributions:[{actor_id:'g1', note:'Matrícula activa.'}]};
const next = {id:'t3', request_id:'P5', department:'Financiera', status:'waiting',
  instruction:'Indicar el presupuesto.', round:1};
const detail = {case_id:'doc', stage:'pool', requests:[
  {id:'P2', text:'¿Estoy matriculado?'},
  {id:'P3', text:'Copia del acta <interna>.', source_refs:[{page:2}]},
  {id:'P5', text:'¿Cuál es el presupuesto?'},
], tasks:[previous, turn, next]};

test('muestra el encargo vigente, el original y la secuencia sin abrir los turnos en espera', () => {
  assert.equal(activeTurn(detail), turn);
  const html = taskPanel(detail, 'g2', manager);
  assert.match(html, /Aporte entregado/);
  assert.match(html, /Matrícula activa/);
  assert.match(html, /En gestión · Tu turno/);
  assert.match(html, /En espera/);
  assert.match(html, /se habilitará el turno de Financiera/);
  assert.match(html, /Copia del acta &lt;interna&gt;/);
  assert.match(html, /href="\/api\/cases\/doc\/original#page=2"/);
  assert.match(html, /Encontré el acta/);
  assert.equal(html.match(/<form/g).length, 1);
  assert.match(html, /id="contribute" data-task="t2"/);
  assert.doesNotMatch(html, /data-command="claim"/);
});

test('solo el tramitador autorizado puede tomar un turno y solo su dueño recibe el formulario', () => {
  const waiting = {...detail, tasks:[{...turn, status:'available', owner_id:null}, next]};
  assert.match(taskPanel(waiting, 'g2', manager), /data-command="claim" data-task="t2"/);
  for (const id of ['g1','admin']) {
    const reserved = taskPanel(waiting, id, manager);
    assert.match(reserved, /Turno reservado para Gestor 2/);
    assert.doesNotMatch(reserved, /data-command="claim"|id="contribute"/);
    const claimed = taskPanel(detail, id, manager);
    assert.match(claimed, /Lo está tramitando Gestor 2/);
    assert.doesNotMatch(claimed, /id="contribute"|data-command="claim"/);
  }
  const open = {...waiting, tasks:[{...next, status:'available'}]};
  assert.match(taskPanel(open, 'g1', manager), /data-command="claim"/);
  assert.doesNotMatch(taskPanel(open, 'admin', manager), /data-command="claim"/);
});

test('conserva las rondas, limita descargas al expediente y anuncia el último turno', () => {
  const old = {...previous, contributions:[{actor_id:'g1', note:'<Aporte>', files:[
    {filename:'acta.pdf',url:'/api/cases/doc/pool/files/id',extraction_error:'Error'},
    {filename:'otra.pdf',url:'/api/cases/otro/pool/files/id'},
  ]}]};
  const last = {...turn, round:2, instruction:'Verificar la vigencia.'};
  const html = taskPanel({...detail, tasks:[old,last]}, 'g2', manager);
  assert.match(html, /Consultar ronda 1/);
  assert.match(html, /&lt;Aporte&gt;/);
  assert.match(html, /href="\/api\/cases\/doc\/pool\/files\/id"/);
  assert.match(html, /lectura automática quedó incompleta/);
  assert.doesNotMatch(html, /\/api\/cases\/otro|Encontré el acta/);
  assert.match(html, /FIAGA integrará/);
  const done = {...detail, stage:'integration', tasks:[old]};
  assert.equal(activeTurn(done), old);
  assert.doesNotMatch(taskPanel(done, 'g1', manager), /id="contribute"|data-command="claim"|aria-current="step"/);
  assert.match(taskPanel({stage:'final_review'}, 'admin', manager), /sin requerir aportes/);
});

function form(noteText, attachments = [], outcome = 'free', label = '') {
  return {elements:{
    note:{value:noteText}, files:{files:attachments},
    outcome:{value:outcome, selectedOptions:[{textContent:label}]},
  }};
}
const support = new File(['prueba'], 'acta.pdf', {type:'application/pdf'});

test('preserva el contrato de note y files y permite entregar solo texto o solo archivo', () => {
  const text = readContribution(form('Respuesta.'));
  assert.deepEqual([...text], [['note','Respuesta.']]);
  const upload = readContribution(form('', [support]));
  assert.equal(upload.get('note'), '');
  assert.equal(upload.get('files').name, 'acta.pdf');
  const result = readContribution(form('El comité se reunió.', [support], 'file', 'Encontré el acta'));
  assert.deepEqual([...result.keys()], ['note','files']);
  assert.equal(result.get('note'), 'Encontré el acta.\nEl comité se reunió.');
  const partial = readContribution(form('Falta la página 2.', [], 'partial', 'Necesito información adicional'));
  assert.equal(partial.get('note'), 'Necesito información adicional.\nFalta la página 2.');
});

test('el resultado por sí solo no reemplaza el soporte ni supera los límites de la API', () => {
  assert.throws(() => readContribution(form('   ')), /Escribe una respuesta/);
  assert.throws(() => readContribution(form('Texto.', [], 'file')), /Adjunta/);
  assert.throws(() => readContribution(form('', [support], 'partial')), /constancia/);
  assert.throws(() => readContribution(form('a'.repeat(16000), [], 'verified','Verifiqué el dato')), /16 000/);
  assert.throws(() => readContribution(form('', Array(21).fill(support))), /20 archivos/);
  assert.throws(() => readContribution(form('', [{name:'acta.pdf', size:21*1024*1024}])), /20 MB/);
  for (const invalid of [new File(['x'],'no.html'),new File([],'vacio.pdf')]) {
    assert.throws(() => readContribution(form('', [invalid])), /contenido y un formato/);
  }
});

test('la guía adapta los requisitos al resultado elegido y escapa el nombre del archivo', () => {
  const fields = form('', [new File(['contenido'],'<prueba>.txt')], 'file').elements;
  const nodes = {};
  const data = {elements:fields, querySelector:key => nodes[key] ??= {addEventListener() {}}};
  const {outcome, files, note} = fields;
  outcome.addEventListener = files.addEventListener = function(event, handler) { this[event] = handler; };
  files.setCustomValidity = message => { files.error = message; };
  bindTurns({querySelector: () => data});
  assert.equal(files.required,true);
  assert.equal(note.required,false);
  assert.match(nodes['.turn-files'].innerHTML,/&lt;prueba&gt;\.txt/);
  outcome.value = 'partial';
  outcome.change();
  assert.equal(files.required,false);
  assert.equal(note.required,true);
  files.files = [new File([], 'vacio.pdf')];
  files.change();
  assert.match(files.error,/contenido/);
  files.files = [];
  files.change();
  assert.equal(files.error, '');
  assert.equal(nodes['.turn-files'].innerHTML, '');
});
