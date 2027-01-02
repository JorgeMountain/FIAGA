import assert from 'node:assert/strict';
import test from 'node:test';
import {writingPanel} from '../src/pqrs_claro/static/recorrido/fiaga-analysis.js';
import {redactionWorkspace} from '../src/pqrs_claro/static/recorrido/redaction-workspace.js';
import {fieldCoverageNote} from '../src/pqrs_claro/static/recorrido/source-analysis-feedback.js';

const current = {id:'demo',filename:'solicitud.pdf',identification:{requests:[
  {id:'P1',title:'Contrato',description:'Pagos del contrato'},
  {id:'P2',title:'Plazo',description:'Revisar la fecha de inicio'},
]}};
const matrix = {period_rows:3,all_rows:8,secop_matches:2,value_conflicts:1,date_conflicts:0};
const fields = {
  amount:{label:'Valor contratado',state:'conciliar',reported_rows:3,rows:3},
  paid:{label:'Giro efectivo',state:'dato_reportado',reported_rows:1,rows:3},
  process:{label:'Proceso SECOP',state:'dato_parcial',reported_rows:0,rows:3},
};
const finding = {request_id:'P1',supports:[],field_review:{matrix,fields},
  second_search:{status:'completed',added_candidates:5,added_supports:2}};
const detail = {case_id:'demo',stage:'initial_review',requests:[{...finding,id:'P1',text:'Contrato'}]};
const render = (scope={}, options={}) => redactionWorkspace(current,{status:'ready'},
  {status:'ready',results:[finding],...scope},{},{status:'editing',requests:[]},
  {fiaga:true,selectedRequest:'P1',...options});

test('Bolsa y redacción limitan la cobertura a las filas del periodo y exigen comprobar los giros',()=>{
  for (const html of [writingPanel(detail,false),render(),render({},{fiaga:false})]) {
    assert.equal(html.match(/Cobertura por campo/g)?.length,1);
    assert.match(html,/Filas del periodo: 3 · Coincidencias con SECOP II: 2/);
    assert.match(html,/Diferencias de valor: 1 · Diferencias de fecha de firma: 0/);
    assert.match(html,/3 de 3 filas con dato · Pendiente de conciliación/);
    assert.match(html,/1 de 3 filas con dato · Verificar con el comprobante/);
    assert.match(html,/0 de 3 filas con dato · Dato parcial/);
    assert.match(html,/no acredita el pago/);
    assert.match(html,/Completada · Fragmentos nuevos: 5 · Nuevos respaldos: 2/);
    assert.doesNotMatch(html,/de 8 filas|Dato reportado/);
  }
});

test('sin filas ni coincidencias de SECOP no se infiere que se verificaron los datos',()=>{
  const html = fieldCoverageNote({field_review:{
    matrix:{period_rows:0,secop_matches:0,value_conflicts:0,date_conflicts:0},
    fields:{amount:{label:'Valor',state:'dato_reportado',reported_rows:0,rows:0}},
  }});
  assert.match(html,/Sin coincidencias para conciliar/);
  assert.match(html,/0 de 0 filas con dato · Sin verificar/);
  assert.doesNotMatch(html,/Diferencias de valor|Dato reportado/);
});

test('el detalle se retira al cambiar de petición, caducar las fuentes o perder acceso',()=>{
  assert.doesNotMatch(render({},{selectedRequest:'P2'}),/Cobertura por campo/);
  for (const scope of [{scope_revoked:true},{stale:true},{status:'stale'}]) {
    assert.doesNotMatch(render(scope),/Cobertura por campo/);
    assert.doesNotMatch(writingPanel({...detail,...scope},false),/Cobertura por campo/);
    assert.equal(fieldCoverageNote({...finding,...scope}),'');
  }
  assert.equal(fieldCoverageNote({field_review:{fields}}),'');
  assert.equal(fieldCoverageNote({second_search:{status:'desconocido'}}),'');
  assert.match(fieldCoverageNote({field_review:{matrix,fields}}),/Cobertura por campo/);
});

test('una segunda búsqueda sin matriz conserva el estado de la primera evaluación',()=>{
  for (const [status, expected] of [['failed',/No se completó/],['retained',/Se conservó/],
    ['no_new_evidence',/Sin evidencia nueva sobre el ejercicio del cargo/],
    ['no_new_candidates',/Sin nuevos fragmentos/]]) {
    const html = fieldCoverageNote({second_search:{status,added_candidates:0,added_supports:9}});
    assert.match(html,expected);
    assert.doesNotMatch(html,/Nuevos respaldos|Filas del periodo/);
  }
});

test('escapa el texto y omite cifras inconsistentes, estados desconocidos y contenido privado',()=>{
  const html = fieldCoverageNote({request_id:'"><img>',field_review:{matrix,fields:{
    party:{label:'<img> & "X"',state:'<script>',reported_rows:4,rows:3},
    amount:{label:'Valor',state:'constructor',reported_rows:1,rows:8},
  }},second_search:{status:'completed',query:'PRIVADO',added_candidates:-5,added_supports:'<img>'}});
  assert.match(html,/&lt;img&gt; &amp; &quot;X&quot;/);
  assert.match(html,/Sin verificar/);
  assert.doesNotMatch(html,/<img>|<script>|constructor|PRIVADO|filas con dato|Fragmentos nuevos|Nuevos respaldos/);
});


test('La coincidencia financiera aparece como pista pendiente, sin certificar un giro',()=>{
  const review={fields,matrix:{...matrix,financial_review:{references:1,extracts:2,pending:1}}};
  const item={...finding,field_review:review};
  const html=fieldCoverageNote(item);
  assert.match(html,/Cotejar 2 extractos financieros/);
  assert.match(html,/pendientes de clasificación \(1\)/);
  assert.match(html,/Verificar fecha, entidad y comprobante/);
  assert.equal(fieldCoverageNote(item,{scope_revoked:true}),'');
});


test('SAP distingue una referencia contable de la acreditación del giro y respeta el alcance',()=>{
  const sap_review={contracts:4,projects:4,linked_contracts:4,sap_references:130,
    payment_documents:475,accounting_receipts:40,inside_dates:35,outside_dates:5,
    receipt_contracts:1,direct_payments:0,direct_sap_receipts:0};
  const item={...finding,field_review:{fields,matrix:{...matrix,sap_review}}};
  const html=fieldCoverageNote(item);
  assert.match(html,/Se encontraron 40 números de comprobante/);
  assert.match(html,/dentro de la ejecución publicada \(35\) y fuera \(5\)/);
  assert.match(html,/Coincidencias por documento de SAP \(0\)/);
  assert.match(html,/gi[r]o directo para cotejar \(0\)/);
  assert.equal(fieldCoverageNote(item,{scope_revoked:true}),'');
  sap_review.inside_dates=37;
  assert.doesNotMatch(fieldCoverageNote(item),/Cruce con SAP/);
});

test('Los cotejos de 3B omiten cifras incompatibles, datos personales y alcances revocados',()=>{
  const treasury_review={receipts_checked:3,payment_documents_checked:8,original_receipts:0,
    verified_payments:0,advances:1,refunds:2,reversals:0,cancellations:0,beneficiaries:0,
    ambiguous:0,name:'PRIVADO'};
  const dossier_review={documents:5,contracts:2,start_confirmations:1};
  const project_review={pointed:4,confirmed:3,unresolved:1};
  const row={...matrix,treasury_review,dossier_review,project_review};
  const item={field_review:{fields,matrix:row}};
  const html=fieldCoverageNote(item);
  assert.match(html,/matrices de contratos y pagos \(3 de 4\)/);
  assert.match(html,/fecha de inicio del contrato \(1\)/);
  assert.match(html,/3 números de comprobante y 8 referencias/);
  assert.match(html,/total girado sigue sin determinarse/);
  assert.doesNotMatch(html,/PRIVADO/);
  assert.equal(fieldCoverageNote(item,{scope_revoked:true}),'');
  treasury_review.verified_payments=1;
  dossier_review.start_confirmations=6;
  project_review.confirmed=4;
  assert.doesNotMatch(fieldCoverageNote(item),/Tesorería|fecha de inicio del contrato|matrices de contratos/);
});

test('La Ola 4 distingue nombres, localizadores y extractos sin exponer el contenido',()=>{
  const archive_review={partial:12,locator:4,request:5,name:38,filename:'NOMBRE-PRIVADO'};
  const item={field_review:{fields,matrix:{...matrix,archive_review}}};
  const html=fieldCoverageNote(item);
  assert.match(html,/12 originales/);
  assert.match(html,/4 referencias/);
  assert.match(html,/transferencia interna con referencias coincidentes \(5\)/);
  assert.match(html,/38 archivos adicionales/);
  assert.doesNotMatch(html,/NOMBRE-PRIVADO/);
  assert.equal(fieldCoverageNote(item,{scope_revoked:true}),'');
});

test('Las filas de hojas extensas son referencias solo en alcance autorizado',()=>{
  const archive_review={large_books:2,large_rows:8,source:'PRIVADO'};
  const item={field_review:{fields,matrix:{...matrix,archive_review}}};
  const note=fieldCoverageNote(item);
  assert.match(note,/8 filas con referencias/);
  assert.match(note,/en 2 libros/);
  assert.doesNotMatch(note,/PRIVADO/);
  assert.equal(fieldCoverageNote(item,{scope_revoked:true}),'');
  archive_review.large_books=9;
  assert.doesNotMatch(fieldCoverageNote(item),/filas con referencias/);
});
