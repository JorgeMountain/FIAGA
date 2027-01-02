import assert from 'node:assert/strict';
import test from 'node:test';
import {writingPanel} from '../src/pqrs_claro/static/recorrido/fiaga-analysis.js';
import {redactionWorkspace} from '../src/pqrs_claro/static/recorrido/redaction-workspace.js';
import {dossierMap} from '../src/pqrs_claro/static/recorrido/dossier-map.js';

const requests = ['Contrato', 'Plazo'].map((title,i) => ({id:'P'+(i+1), title, description:title, text:title}));
const current = {id:'caso 3&4', filename:'peticion.pdf', identification:{requests}};
const results = requests.map(r => ({request_id:r.id, supports:[]}));
const ref = {source_id:'doc ?7&5', page:2, line_start:5, line_end:7};
const document_map = {
  documents:[
    {source_id:ref.source_id, title:'Oficio 1436', annex:1, status:'readable'},
    {source_id:'otro', title:'Oficio 1437', annex:2, status:'review', review_pages:[3]},
    {source_id:'pdf', title:'Recibo', annex:null, status:'unread'},
  ],
  declared:[{annex:3, page:4, line_start:19, line_end:19}], unmatched:[3],
  links:[{...ref, target_id:'otro', reference:'1437', kind:'office'}],
  alerts:[{code:'office_identity_conflict', message:'Cotejar consecutivos.', references:['1436','1437'],
    locations:[{...ref, role:'Negación'}, {source_id:'otro', page:1, line_start:3, line_end:3, role:'Encabezado'}]}],
  requests:requests.map(r => ({request_id:r.id, source_ids:['otro',ref.source_id]})),
};
const detail = {case_id:current.id, stage:'initial_review', requests, document_map};
test('distingue una pista temática de un número explícito y enlaza ambos extremos',()=>{
  const html = dossierMap({...detail, document_map:{...document_map,
    links:[{...document_map.links[0],target_page:1,target_line:4}],
    requests:[{...document_map.requests[0],locations:[
      {...ref,kind:'tema',reference:'plan de estudios'},
      {...ref,source_id:'otro',kind:'acta',reference:'123'},
    ]}],
  }});
  assert.match(html,/Coincidencia temática · plan de estudios/);
  assert.match(html,/Referencia explícita · acta · 123/);
  assert.ok(html.indexOf('Referencia explícita') < html.indexOf('Coincidencia temática'));
  assert.match(html,/map-request-1/);
  assert.match(html,/→ .*#page=1">Anexo 2 · Oficio 1437 · pág. 1 · línea 4/);
});
const render = (scope={}, options={}) => redactionWorkspace(current,{status:'ready'},
  {status:'ready',results,document_map,...scope},{},{status:'editing',requests:[]},
  {fiaga:true,selectedRequest:'P1',...options});

test('un solo cotejo por expediente con ambos originales y alertas visibles antes de desplegar el inventario',()=>{
  for (const html of [writingPanel(detail,false), writingPanel(detail,true), render(), render({},{fiaga:false,selectedRequest:'P2'})]) {
    assert.equal(html.match(/Mapa documental del expediente/g)?.length,1);
    assert.equal(html.match(/Cotejar consecutivos/g)?.length,1);
    const section = html.match(/<section class="panel dossier-map"[\s\S]*?<\/section>/)[0];
    assert.ok(section.indexOf('Cotejar consecutivos') < section.indexOf('<details'));
    assert.match(section,/1436 \/ 1437/);
    assert.match(section,/Negación · .*\/api\/sources\/doc%20%3F7%265\/original\?case_id=caso%203%264#page=2">Anexo 1 · Oficio 1436 · pág. 2 · líneas 5–7/);
    assert.match(section,/Encabezado · .*\/api\/sources\/otro\/original\?case_id=caso%203%264#page=1">Anexo 2 · Oficio 1437 · pág. 1 · línea 3 /);
    assert.match(section,/\/api\/cases\/caso%203%264\/original#page=4">Anexo 3 · pág. 4 · línea 19 /);
    assert.match(section,/Sin vincular en el inventario/);
    assert.match(section,/Revisar lectura.*#page=3/);
    assert.match(section,/Sin lectura/);
    assert.match(section,/Documentos del expediente \(3\)/);
    assert.match(section,/Relaciones entre documentos \(1\)/);
    assert.match(section,/Pistas por petición \(2\)/);
    assert.match(section,/no acreditan hechos ni entrega/);
    assert.doesNotMatch(section,/<button|<form|data-action|data-review|faltante/i);
  }
});

test('el mapa se oculta si los datos faltan, perdieron vigencia o cambió el alcance',()=>{
  for (const changes of [{document_map:null}, {document_map:{}}, {stale:true}, {status:'stale'}, {scope_revoked:true},
    {scope_reduced:true}, {document_map:{...document_map,case_id:'otro'}}, {document_map:{...document_map,stale:true}},
    {document_map:{...document_map,documents:[{...document_map.documents[0],scope_revoked:true}]}}]) {
    for (const html of [writingPanel({...detail,...changes},false),render(changes)]) {
      assert.doesNotMatch(html,/dossier-map|Oficio 1436|Cotejar consecutivos/);
    }
  }
  assert.equal(dossierMap(detail,'distinto'),'');
  assert.equal(dossierMap({...detail,requests:[{...requests[0],stale:true}]}),'');
  assert.doesNotMatch(render({results:[results[0], {...results[1],scope_revoked:true}]}),/dossier-map/);
});

test('texto escapado y vínculos limitados a identificadores del inventario',()=>{
  const text = '<b>"&</b>';
  const html = dossierMap({...detail,document_map:{...document_map,
    documents:[{...document_map.documents[0],title:'Doc'+text,url:'https://externo.invalid'},document_map.documents[1]],
    alerts:[{message:'Aviso'+text,references:['Referencia'+text],locations:[{...ref,role:'Rol'+text}]}],
    links:[{...document_map.links[0],reference:'Relación'+text},{...ref,target_id:'retirado',reference:'no mostrar'}],
    requests:[{request_id:'P1',source_ids:['retirado']}],
  }});
  for (const prefix of ['Doc','Aviso','Referencia','Rol','Relación']) {
    assert.ok(html.includes(prefix+'&lt;b&gt;&quot;&amp;&lt;/b&gt;'));
  }
  assert.doesNotMatch(html,/<b>|externo\.invalid|retirado|no mostrar|Pistas por petición/);
});
