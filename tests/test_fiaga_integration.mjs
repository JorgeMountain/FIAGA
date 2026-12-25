import test from 'node:test';
import assert from 'node:assert/strict';
import {caseView} from '../src/pqrs_claro/static/recorrido/fiaga-case.js';
import {reviewRows} from '../src/pqrs_claro/static/recorrido/fiaga-integration.js';
import {bindPoolAnnexes, contributionOptions} from '../src/pqrs_claro/static/recorrido/fiaga-annexes.js';

const file = {id:'f1', filename:'Acta <14>.pdf', url:'/api/cases/demo/pool/files/f1'};
const contribution = {actor_id:'g1', note:'Acta aprobada.', files:[file]};
const task = {id:'t1', round:1, status:'completed', request_id:'p2', department:'Secretaría', contributions:[contribution]};
const detail = {
  stage:'final_review', case_id:'demo', revision:4, review_imported:true, draft:'Respuesta de prueba',
  requests:[
    {id:'p1', title:'Matrícula', answer:'Vigente.'},
    {id:'p2', title:'Acta', answer:'Se adjunta el acta.', contribution_sources:[{kind:'attachment',id:'f1'}]},
  ],
  tasks:[task],
};
const render = (overrides={}, actor='admin') => caseView({...detail,...overrides}, actor, []);

test('compara el aporte de la dependencia con la respuesta de la misma petición', () => {
  const html = render();
  assert.match(html, /1 aporte integrado · 2 peticiones con respuesta/);
  assert.match(html, /Petición 2 · Acta/);
  assert.match(html, /Acta aprobada[.]/);
  assert.match(html, /Respuesta integrada en el oficio/);
  assert.match(html, /Se adjunta el acta[.]/);
  assert.match(html, /Acta &lt;14&gt;.pdf/);
  assert.match(html, /data-quick-annex="p2"/);
  assert.match(html, /data-return-for="p2" data-department="Secretaría"/);
  assert.equal((html.match(/data-command="approve"/g)||[]).length, 1);
  assert.equal((html.match(/id="plan"/g)||[]).length, 1);
  assert.doesNotMatch(html, /data-integration-select="0"/);
  for (const restricted of [render({}, 'g1'), render({scope_revoked:true})]) {
    assert.doesNotMatch(restricted, /data-integration|data-command="approve"|id="plan"/);
  }
});

test('da prioridad a faltantes aun sin turno y bloquea la aprobación', () => {
  for (const pending of [{gaps:['Falta matrícula']}, {gap:'Pendiente'}, {answer:' '}]) {
    const html = render({requests:[{...detail.requests[0],...pending},detail.requests[1]]});
    assert.match(html, /1 aporte recibido · 1 petición con respuesta/);
    assert.match(html, /data-integration-select="0"\s+aria-pressed="true"/);
    assert.match(html, /data-command="approve" disabled/);
    assert.match(html, /1 petición pendiente/);
    assert.match(html, /#redaccion\/1/);
  }
});

test('varias dependencias y rondas se agrupan sin atribuir al oficio una entrega no citada', () => {
  const next = {...task,id:'t2',round:2,department:'Archivo',contributions:[{note:'Revisión <final>'}]};
  const tasks = [task,next];
  const rows = reviewRows({...detail,tasks});
  assert.equal(rows.length, 1);
  assert.deepEqual(rows[0].departments,['Secretaría','Archivo']);
  const html = render({tasks});
  assert.match(html,/2 aportes recibidos/);
  assert.match(html,/Secretaría · Ronda 1/);
  assert.match(html,/Archivo · Ronda 2/);
  assert.match(html,/Revisión &lt;final&gt;/);
  assert.match(html,/Devolver a Archivo/);
  assert.match(html,/Devolver a Secretaría/);
  assert.doesNotMatch(html,/Respuesta integrada en el oficio/);
  const first = {...detail.requests[1], contribution_sources:[]};
  assert.match(render({requests:[first]}), /1 aporte recibido/);
  first.contribution_sources.push({kind:'note',department:'Secretaría',actor_id:'g1',quote:'Acta aprobada'});
  assert.match(render({requests:[first]}), /1 aporte integrado/);
});

test('una cita histórica no acredita el texto corregido después de recibir el aporte', () => {
  const reviewed = {...detail.requests[1], answer:'El acta fue rechazada.', human_review:{actor_id:'admin'}};
  const requests = [detail.requests[0], reviewed];
  const delivery = {action:'completed', task_id:task.id};
  const edit = {action:'request_reviewed', request_id:reviewed.id,
    before:{answer:'El acta fue aprobada.'}, after:{answer:reviewed.answer}};
  for (const events of [[], [delivery, edit], [delivery, edit, {action:'final_review'}]]) {
    const html = render({requests, events});
    assert.match(html, /1 aporte recibido/);
    assert.match(html, /El acta fue rechazada/);
    assert.doesNotMatch(html, /Respuesta integrada en el oficio|Aportes integrados/);
  }
  const correctedGaps = {...edit, before:edit.after};
  for (const events of [[edit, delivery], [delivery, correctedGaps], [delivery, {...edit, request_id:'p1'}]]) {
    assert.match(render({requests, events}), /1 aporte integrado/);
  }
});

test('el paso directo a revisión conserva todas las peticiones y permite solicitar un aporte', () => {
  const html = render({tasks:[]});
  assert.equal((html.match(/data-integration-select=/g)||[]).length,2);
  assert.match(html,/Solicitar aporte/);
  assert.doesNotMatch(html,/Aportes integrados|Devolver a Secretaría/);
  assert.match(html,/Aprobar oficio/);
});

test('los soportes se asocian por origen e identificador de petición, nunca por nombre', () => {
  const item={source_id:'uno',kind:'contribution',request_ids:['p2'],filename:file.filename};
  const html=contributionOptions([item,{...item,source_id:'dos',request_ids:['p1']},
    {...item,source_id:'tres',kind:'secop'}],'p2','demo');
  assert.match(html,/data-attachment="uno"/);
  assert.doesNotMatch(html,/dos|tres|checked/);
  const otherCase={...file,url:'/api/cases/otro/pool/files/f1'};
  assert.doesNotMatch(render({tasks:[{...task,contributions:[{files:[otherCase]}]}]}),/cases\/otro/);
});

test('la selección junto al aporte y el panel de anexos comparten el guardado y el bloqueo', async () => {
  const options=[{source_id:'uno',kind:'contribution',request_ids:['p2'],filename:'Acta.pdf',size:500}];
  const server={stage:detail.stage,revision:4,attachment_options:options,attachment_source_ids:[]};
  const box=()=>({dataset:{attachment:'uno'},matches:()=>true});
  const full=box(), inline=box(), approve={}, quickSave={}, quickReset={}, reset={}, save={};
  const element=selectors=>({querySelector:key=>selectors[key]||null});
  const content={...element({'[data-annex-save]':save,'[data-annex-reset]':reset}),
    replaceChildren(){},querySelectorAll:()=>[full]};
  const panel={isConnected:true,...element({'[data-annex-content]':content,'[data-annex-status]':{}})};
  const quick=element({'[data-quick-save]':quickSave,'[data-quick-reset]':quickReset,'[data-quick-status]':{}});
  const load=element({'[role=status]':{},button:{}});
  const slot={dataset:{quickAnnex:'p2'},replaceChildren(){}};
  const review={...element({'[data-quick-actions]':quick,'[data-quick-load]':load,
    '[data-command="approve"]:not(:disabled)':approve}),
    querySelectorAll:key=>key==='[data-quick-annex]'?[slot]:[inline]};
  const workspace=element({'[data-pool-annexes]':panel,'[data-integration]':review});
  const api=async (path,body,method)=>{
    if(!body)return structuredClone(server);
    assert.equal(method,'PUT');
    assert.equal(body.revision,4);
    server.attachment_source_ids=body.attachment_source_ids;
    server.revision++;
    return {...detail,revision:5};
  };
  const state=bindPoolAnnexes(workspace,detail,'admin',api,()=>{});
  assert.equal(approve.disabled,true);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(approve.disabled,false);
  assert.match(slot.innerHTML,/Incluir Acta.pdf como anexo/);
  inline.checked=true;
  review.onchange({target:inline});
  assert.equal(full.checked,true);
  assert.equal(approve.disabled,true);
  assert.equal(state.changed,true);
  assert.deepEqual(server.attachment_source_ids,[]);
  quickReset.onclick();
  assert.equal(inline.checked,false);
  assert.equal(approve.disabled,false);
  full.checked=true;
  content.onchange({target:full});
  assert.equal(inline.checked,true);
  await quickSave.onclick();
  assert.equal(state.changed,false);
  assert.equal(approve.disabled,false);
  assert.deepEqual(server.attachment_source_ids,['uno']);
});

test('un catálogo de anexos de otra revisión mantiene bloqueada la aprobación hasta reintentar', async () => {
  const approve={}, retry={}, status={}, save={}, reset={};
  const node = (selectors = {}) => ({
    querySelector:key=>selectors[key] || null, querySelectorAll:()=>[], replaceChildren(){},
  });
  const content=node({'[data-annex-save]':save,'[data-annex-reset]':reset});
  const panel={isConnected:true,...node({'[data-annex-content]':content,'[data-annex-status]':{}})};
  const load=node({'[role=status]':status,button:retry});
  const quick=node({'[data-quick-save]':{},'[data-quick-reset]':{},'[data-quick-status]':{}});
  const review=node({'[data-quick-actions]':quick,'[data-quick-load]':load,
    '[data-command="approve"]:not(:disabled)':approve});
  const workspace=node({'[data-pool-annexes]':panel,'[data-integration]':review});
  const server={stage:detail.stage,revision:3,attachment_options:[],attachment_source_ids:[]};
  bindPoolAnnexes(workspace,detail,'admin',async()=>structuredClone(server),()=>{});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(approve.disabled,true);
  assert.match(status.textContent,/expediente cambió/);
  assert.equal(retry.hidden,false);
  server.revision=detail.revision;
  server.needs_confirmation=true;
  await retry.onclick();
  assert.equal(load.hidden,true);
  assert.equal(approve.disabled,true);
  assert.equal(save.disabled,false);
  assert.equal(quick.hidden,false);
});
