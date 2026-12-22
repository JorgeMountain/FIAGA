import assert from 'node:assert/strict';
import test from 'node:test';
import {writingPanel} from '../src/pqrs_claro/static/recorrido/fiaga-analysis.js';
import {redactionWorkspace} from '../src/pqrs_claro/static/recorrido/redaction-workspace.js';
import {requestSecopPanel,secopLink} from '../src/pqrs_claro/static/recorrido/secop-lookups.js';

const current={id:'demo',filename:'solicitud.pdf',identification:{requests:[
  {id:'P1',title:'Contrato',description:'Identificar convenio'},
  {id:'P2',title:'Norma',description:'Verificar artículos aplicables'},
]}};
const trace={query:'CO1.PCCNTR.9999999',queried_at:'2026-05-01T14:35:27-05:00',duration_ms:789,
  attempted:true,status:'verified',source_id:'abc-42',version:3,duplicate:true,
  reason:'Referencia identificada en <matriz>',url:'https://community.secop.gov.co/Public/test?a=x&b=y'};
const finding={request_id:'P1',secop_lookups:[trace],supports:[]};
const mapping={status:'ready',results:[finding]};
const running={status:'running',secop_pending:{P1:['ABC-2025','<otro>']}};
const render=(map,opts={},rows=[])=>redactionWorkspace(current,{status:'ready'},map,{},{
  status:'editing',requests:rows,
},{fiaga:true,selectedRequest:'P1',...opts});

test('la consulta figura solo en su petición y no pide volver a buscar',()=>{
  const pending=render(running);
  assert.match(pending,/SECOP II · Consulta automática/);
  assert.match(pending,/Verificando la petición… ABC-2025 · &lt;otro&gt;/);
  assert.doesNotMatch(pending,/fiaga-external-search|<otro>/);
  assert.doesNotMatch(render(running,{selectedRequest:'P2'}),/SECOP II|ABC-2025/);
  const ready=render(mapping);
  assert.match(ready,/ID verificado/);
  assert.match(ready,/14:35:27|2:35:27/);
  assert.match(ready,/789 ms · Consulta enviada/);
  assert.match(ready,/&lt;matriz&gt;/);
  assert.match(ready,/href="\/api\/sources\/abc-42\/original\?case_id=demo"/);
  assert.match(ready,/href="https:\/\/community\.secop\.gov\.co\/Public\/test\?a=x&amp;b=y"/);
  assert.match(ready,/Ver constancia · v3/);
  assert.doesNotMatch(ready,/fiaga-external-search|<matriz>/);
  assert.match(render(mapping,{fiaga:false}),/ID verificado/);
  assert.doesNotMatch(render(mapping,{selectedRequest:'P2'}),/9999999|abc-42/);
});

test('los candidatos no incorporados se distinguen y se escapan sin crear vínculos inseguros',()=>{
  const ambiguous={status:'ambiguous',query:'<ABC>',message:'Aclarar "el contrato"',
    candidates:[{title:'<img src=x>',reference:'77-2025',url:'javascript:alert(1)'}]};
  const html=render({status:'ready',results:[{...finding,secop_lookups:[ambiguous]}]});
  assert.match(html,/Contrato por identificar/);
  assert.match(html,/Coincidencias sin incorporar/);
  assert.match(html,/&lt;img src=x&gt; · 77-2025/);
  assert.match(html,/Aclarar &quot;el contrato&quot;/);
  assert.match(html,/data-refine-secop="true"/);
  assert.doesNotMatch(html,/href="javascript:|<img src=x>|Ver constancia|data-external-import/);
  const refined=requestSecopPanel({results:[{...finding,secop_lookups:[{...ambiguous,refined:true},trace]}]},'P1','demo',{refineIndex:0});
  assert.match(refined,/Búsqueda afinada por ID/);
  assert.doesNotMatch(refined,/data-refine-secop|Aclarar/);
});

test('muestra la diferencia entre consulta fallida y falta de envío',()=>{
  const logs=['queue_timeout','circuit_open','missing_criteria','timeout','unavailable','not_found'].map(
    (status,i)=>({status,attempted:i>2}));
  const html=requestSecopPanel({results:[{...finding,secop_lookups:logs}]},'P1','demo');
  assert.equal(html.match(/Sin envío/g).length,3);
  assert.equal(html.match(/Consulta enviada/g).length,3);
  for(const label of ['Plazo agotado en cola','Servicio en pausa','Tiempo agotado',
    'Faltan datos para consultar','Servicio no disponible','Sin coincidencias'])assert.ok(html.includes(label));
});

test('un ID confirmado no acredita por sí solo cada dato solicitado',()=>{
  const partial={...trace,incomplete:true,message:'Falta comprobar la fecha en <acta>.'};
  const html=render({status:'ready',results:[{...finding,secop_lookups:[partial]}]});
  assert.match(html,/ID verificado · Evidencia incompleta/);
  assert.match(html,/Falta comprobar la fecha en &lt;acta&gt;/);
  assert.match(html,/Ver constancia/);
  assert.doesNotMatch(html,/secop-lookup is-verified|fiaga-external-search/);
  const currentMap={status:'ready',results:[{...finding,secop_lookups:[partial]}]};
  const oldDraft={status:'stale',stale:true,results:[{request_id:'P1',draft:{paragraphs:[{text:'Texto retirado'}]}}]};
  const recalculated=redactionWorkspace(current,{status:'waiting_review'},currentMap,oldDraft,
    {status:'editing',requests:[{request_id:'P1',stale:false}]},{fiaga:true});
  assert.match(recalculated,/ID verificado · Evidencia incompleta/);
  assert.doesNotMatch(recalculated,/Texto retirado/);
});

test('al revocar o desactualizar los resultados se ocultan trazas y botones',()=>{
  for(const condition of [{stale:true},{status:'stale'},{scope_revoked:true}]){
    for(const map of [mapping,running]){
      const html=render({...map,...condition});
      assert.doesNotMatch(html,/9999999|abc-42|ABC-2025|fiaga-external-search|secop-activity/);
    }
  }
  assert.doesNotMatch(render(mapping,{},[{request_id:'P1',stale:true}]),/9999999|abc-42/);
});

test('Fuentes y redacción del pool presenta el mismo detalle y respeta el alcance',()=>{
  const detail={case_id:'demo',stage:'initial_review',requests:[{...finding,id:'P1',text:'Contrato'}]};
  assert.match(writingPanel(detail,false),/ID verificado/);
  assert.doesNotMatch(writingPanel({...detail,scope_revoked:true},false),/9999999|abc-42/);
  assert.match(writingPanel({...detail,stage:'preparing',progress:{
    status:'running',requests:[{id:'P1',secop_pending:['ABC-2025']}],
  }},false),/Verificando la petición… ABC-2025/);
});

test('solo se aceptan enlaces HTTPS oficiales sin credenciales ni puertos alternativos',()=>{
  for(const value of ['https://www.datos.gov.co.invalid/', 'https://www.datos.gov.co:8443',
    'http://community.secop.gov.co/', 'https://evil.invalid@secop.gov.co/', '//www.datos.gov.co/',
    'https://www.datos.gov.co@invalid.example/', 'javascript:alert(1)',null])assert.equal(secopLink(value),'');
  assert.match(secopLink('https://www.datos.gov.co/d/jbjy-vk9h'),/rel="noopener noreferrer"/);
});

const listing={
  nit:'000123456',start:'2023-01-01',end:'2024-12-31',scope:'Contratos de <Entidad ficticia>',
  pages:2,count:17,scanned:21,years:[{year:2023,count:16},{year:2024,count:1}],complete:true,xlsx:true,
};
const listed={...trace,query:'filtro interno',case_id:'demo',listing,url:'https://www.datos.gov.co/d/jbjy-vk9h'};
const listedMap=log=>({status:'ready',results:[{...finding,secop_lookups:[log]}]});
const classification={
  included:17,excluded:3,pending:1,reviewed:8,initial_count:16,added:2,removed:1,
  model:'modelo <prueba>',processes:4,internal:'detalle no proyectado',
};

test('una paginación completa distingue lo consultado, lo leído por IA y el cambio preliminar del inventario',()=>{
  const map=listedMap({...listed,listing:{...listing,classification}});
  const pool=writingPanel({case_id:'demo',stage:'initial_review',requests:[
    {...map.results[0],id:'P1',text:'Listado institucional'},
  ]},false);
  for(const html of [requestSecopPanel(map,'P1','demo'),render(map),pool]){
    assert.match(html,/Listado institucional · Contratos de &lt;Entidad ficticia&gt; · 17 fichas incluidas · Clasificación preliminar · 1 ficha por clasificar/);
    assert.match(html,/Paginación completa del filtro · 2 páginas consultadas · 21 fichas consultadas/);
    assert.match(html,/17 fichas incluidas · 3 fichas excluidas · 1 ficha pendiente/);
    assert.match(html,/16 fichas iniciales · 2 fichas agregadas · 1 ficha retirada/);
    assert.match(html,/8 fichas leídas por IA · 4 procesos de compra enlazados · modelo &lt;prueba&gt;/);
    assert.match(html,/hoja «Revisión IA» del Excel de trabajo es de uso interno/);
    assert.match(html,/Descargar Excel de trabajo/);
    assert.doesNotMatch(html,/4 fichas por clasificar|detalle no proyectado|<prueba>|is-verified/);
  }
});

test('clasificar todas las fichas recibidas no completa una paginación parcial',()=>{
  const review={...classification,pending:0,excluded:4,reviewed:1,processes:1};
  for(const log of [{source_id:null},{source_id:listed.source_id,xlsx:false}]){
    const html=render(listedMap({...listed,source_id:log.source_id,
      listing:{...listing,classification:review,complete:false,xlsx:log.xlsx??true}}));
    assert.match(html,/Clasificación preliminar · Cobertura parcial/);
    assert.match(html,/17 fichas incluidas · 4 fichas excluidas · 0 fichas pendientes/);
    assert.match(html,/1 ficha leída por IA · 1 proceso de compra enlazado/);
    assert.doesNotMatch(html,/Paginación completa|por clasificar|is-verified|Revisión IA|secop\.xlsx/);
  }
});

test('conserva ceros explícitos y distingue los cambios de cada inventario bajo una misma revisión',()=>{
  const review={...classification,reviewed:0,initial_count:17,added:0,removed:0,processes:0,model:''};
  const logs=[
    {...listed,listing:{...listing,scope:'Interadministrativa',classification:review}},
    {...listed,listing:{...listing,scope:'Bloque C',count:20,years:[],
      classification:{...review,included:20,initial_count:20,excluded:0}}},
  ];
  const html=requestSecopPanel({status:'ready',results:[{...finding,secop_lookups:logs}]},'P1','demo');
  const [first,second]=html.split('</details>');
  assert.match(first,/Interadministrativa[\s\S]*17 fichas incluidas · 3 fichas excluidas · 1 ficha pendiente/);
  assert.match(second,/Bloque C[\s\S]*20 fichas incluidas · 0 fichas excluidas · 1 ficha pendiente/);
  for(const part of [first,second]){
    assert.match(part,/0 fichas agregadas · 0 fichas retiradas/);
    assert.match(part,/0 fichas leídas por IA · 0 procesos de compra enlazados/);
  }
});

test('el listado muestra fechas inclusivas, paginación y desglose anual en las tres vistas',()=>{
  const map=listedMap(listed);
  const pool=writingPanel({case_id:'demo',stage:'initial_review',requests:[
    {...map.results[0],id:'P1',text:'Listado institucional'},
  ]},false);
  for(const html of [requestSecopPanel(map,'P1','demo'),render(map),pool]){
    assert.match(html,/Listado institucional · 17 fichas incluidas/);
    assert.match(html,/21 fichas revisadas · 17 fichas incluidas · 4 fichas por clasificar/);
    assert.match(html,/NIT 000123456/);
    assert.match(html,/Del 01\/01\/2023 al 31\/12\/2024/);
    assert.match(html,/Contratos de &lt;Entidad ficticia&gt;/);
    assert.match(html,/Paginación completa del filtro · 2 páginas consultadas/);
    assert.match(html,/<th scope="row">2023<\/th><td>16<\/td>/);
    assert.match(html,/<th scope="row">2024<\/th><td>1<\/td>/);
    assert.match(html,/No acredita la totalidad de los convenios institucionales ni los pagos realizados/);
    assert.match(html,/href="\/api\/sources\/abc-42\/original\?case_id=demo"/);
    assert.match(html,/href="\/api\/sources\/abc-42\/secop\.xlsx\?case_id=demo" download/);
    assert.doesNotMatch(html,/ID verificado|filtro interno|fiaga-external-search|<Entidad ficticia>/);
  }
});

test('la paginación completa puede dejar evidencia incompleta y no promete un Excel',()=>{
  const log={...listed,listing:{...listing,xlsx:false},incomplete:true,message:'Faltan las actas <firmadas>.'};
  const html=render(listedMap(log));
  assert.match(html,/Paginación completa del filtro/);
  assert.match(html,/Evidencia incompleta/);
  assert.match(html,/Faltan las actas &lt;firmadas&gt;/);
  assert.match(html,/Ver constancia/);
  assert.doesNotMatch(html,/is-verified|secop\.xlsx|ID verificado/);
  const partial=render(listedMap({...log,listing:{...listing,complete:false,pages:1,provisional:true}}));
  assert.match(partial,/Cobertura parcial · 1 página consultada/);
  assert.match(partial,/Corte provisional/);
  assert.match(partial,/Se usó la fecha del escrito porque falta confirmar la fecha de radicación/);
  assert.doesNotMatch(partial,/Paginación completa|is-verified/);
});

test('una interrupción no se transforma en un listado vacío ni se pide el ID de un contrato',()=>{
  const failed={...listed,listing:{...listing,pages:0,count:0,complete:false},
    status:'circuit_open',attempted:false,source_id:null};
  const html=render(listedMap(failed));
  assert.match(html,/Cobertura sin comprobar/);
  assert.match(html,/Servicio en pausa/);
  assert.doesNotMatch(html,/0 fichas|<table|Ver constancia|secop\.xlsx|fiaga-external-search/);
  const empty=render(listedMap({...failed,attempted:true,status:'not_found',
    listing:{...listing,pages:1,count:0,scanned:0,years:[]}}));
  assert.match(empty,/0 fichas incluidas/);
  assert.doesNotMatch(empty,/fiaga-external-search|secop\.xlsx|ID verificado/);
});

test('una constancia de listado se oculta si cambia el expediente o se retira el acceso',()=>{
  for(const map of [listedMap({...listed,case_id:'otro'}),{...listedMap(listed),stale:true},
    {...listedMap(listed),scope_revoked:true}]){
    assert.doesNotMatch(render(map),/000123456|abc-42|secop\.xlsx|17 fichas/);
  }
});
