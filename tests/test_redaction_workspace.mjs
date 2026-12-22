import test from 'node:test';
import assert from 'node:assert/strict';
import {redactionRows,redactionWorkspace,redactionProgress,captureRedactionView,restoreRedactionView} from '../src/pqrs_claro/static/recorrido/redaction-workspace.js';

const current={id:'demo',filename:'solicitud.pdf',management:{owner_name:'José'},identification:{requests:[1,2,3].map(n=>({id:`P${n}`,title:`Petición ${n}`,label:`Solicitud ${n}`,description:`Pregunta ${n}`}))}};
const job={status:'running',stage:'drafts'};
const mapping={status:'ready',results:[{request_id:'P1',supports:[{source_id:'source-1',title:'Guía',page:2,version:1,quote:'Texto de la fuente.'}]}]};
const drafts={status:'running',completed_count:2,request_states:{P1:'completed',P2:'redactar',P3:'queued'},results:[{request_id:'P1',draft:{paragraphs:[{text:'Respuesta de prueba.'}]}},{request_id:'error-outside-current',error:'Error de prueba'}]};
const review={requests:[{request_id:'P1',paragraphs:[{text:'Texto editado y guardado.'}],pending:[{id:'pending-1',state:'confirmation_pending',kind:'fact',description:'Confirmar el canal de atención.'}]}]};

test('en FIAGA distingue el pasaje citado, el documento consultado y una referencia sin acceso',()=>{
  const base=mapping.results[0].supports[0];
  const cited={...base,chunk_id:'cited'};
  const consulted={...base,source_id:'source-2',chunk_id:'consulted',title:'Otro documento',quote:'Pasaje consultado.'};
  const discarded={...base,source_id:'source-3',chunk_id:'discarded',title:'Candidato descartado'};
  const finding={results:[{request_id:'P1',supports:[consulted,cited]}]};
  const saved={requests:[{...review.requests[0],available_supports:[discarded],
    paragraphs:[{text:'Respuesta revisada.',cited_chunk_ids:['cited','unavailable']}]}]};
  const render=selectedChunk=>redactionWorkspace(current,{status:'ready'},finding,{},saved,
    {fiaga:true,selectedRequest:'P1',selectedChunk});
  const initial=render();
  assert.match(initial,/Citado en el párrafo 1/);
  assert.match(initial,/data-source="source-1"/);
  assert.match(initial,/Otro documento · Consultado/);
  assert.match(initial,/referencia guardada ya no está disponible/);
  assert.doesNotMatch(initial,/Candidato descartado|Agregar evidencia|Seleccionar fuentes|data-action="live-pending"/);
  const selected=render('consulted');
  assert.match(selected,/data-source="source-2"/);
  assert.match(selected,/Consultado durante la búsqueda/);
  assert.doesNotMatch(selected,/Citado en el párrafo 1/);
});

test('FIAGA presenta el cotejo secundario separado de los faltantes y las citas',()=>{
  const text='Cotejar la página 3 del oficio <anexo>.';
  const primary={...mapping.results[0].supports[0],chunk_id:'guia:2:1:1'};
  const finding={request_id:'P1',status:'references_found',supports:[primary],missing:[],
    secondary_source_checks:[{description:text,resolution:{status:'open'}}]};
  const saved={requests:[{request_id:'P1',pending:[],paragraphs:[{text:'Respuesta guardada.',
    cited_chunk_ids:[primary.chunk_id]}]}]};
  const render=updates=>redactionWorkspace(current,{status:'ready'},
    {status:'ready',results:[finding],...updates},{},saved,{fiaga:true,selectedRequest:'P1'});
  const html=render({});
  assert.match(html,/Ver fuentes \(1\)/);
  assert.match(html,/Citado en el párrafo 1/);
  assert.match(html,/Cotejo de fuentes complementarias/);
  assert.match(html,/Abierto<\/strong> · Cotejar la página 3 del oficio &lt;anexo&gt;/);
  assert.doesNotMatch(html,/Faltantes para el pool|Revisar pendientes|<anexo>/);
  finding.secondary_source_checks[0].resolution.status='resolved';
  assert.match(render({}),/Resuelto<\/strong> · Cotejar/);
  assert.doesNotMatch(render({scope_revoked:true}),/Cotejo de fuentes complementarias|&lt;anexo&gt;/);
});

test('el aviso de corrección oculta los resultados anteriores y explica cómo recalcular',()=>{
  const options={selectedRequest:'P1',hideOutdated:true,correctionNotice:'waiting'};
  const html=redactionWorkspace(current,{status:'waiting_review'},mapping,drafts,review,options);
  assert.match(html,/role="status" data-redaction-correction="waiting"/);
  assert.match(html,/Se corrigió un documento del expediente/);
  assert.match(html,/Las fuentes cambiaron\. Estos resultados son anteriores y necesitan actualizarse\./);
  assert.doesNotMatch(html,/\$\{esc\(staleMessage\)\}|Texto de la fuente|Confirmar el canal|Texto editado y guardado|Respuesta de prueba/);
  assert.match(html,/data-action="live-resume">Recalcular preparación/);
  assert.match(html,/data-action="live-continue-draft" disabled/);
  const running=redactionWorkspace(current,job,mapping,drafts,review,options);
  assert.match(running,/La preparación está en curso/);
  assert.doesNotMatch(running,/Recalcular preparación/);
});

test('el detalle parcial informa que las demás respuestas y la confirmación se están recuperando',()=>{
  const html=redactionWorkspace(current,{status:'ready'},mapping,{},review,{selectedRequest:'P1',partialRedaction:true,hideOutdated:true});
  assert.match(html,/Texto de la fuente/);
  assert.match(html,/Confirmar el canal/);
  assert.match(html,/Selecciona esta petición para consultar su respuesta/);
  assert.match(html,/Cargando el estado de la revisión conjunta/);
  assert.match(html,/data-action="live-confirm-responses" disabled/);
});

test('la hidratación no restaura las citas, los párrafos ni los pendientes anteriores',()=>{
  const options={selectedRequest:'P1',hideOutdated:true};
  const oldMapping={...mapping,stale:true};
  const oldReview={...review,requests:review.requests.map(row=>({...row,stale:true}))};
  const oldDrafts={...drafts,stale:true};
  const stale=redactionWorkspace(current,{status:'ready'},oldMapping,oldDrafts,oldReview,options);
  assert.doesNotMatch(stale,/Texto de la fuente|Confirmar el canal|Texto editado y guardado|Respuesta de prueba/);
  const refreshed=redactionWorkspace(current,{status:'ready'},{...mapping,results:mapping.results.map(f=>({...f,missing:[{description:'Vigencia por confirmar'}]}))},oldDrafts,oldReview,options);
  assert.match(refreshed,/Texto de la fuente/);
  assert.match(refreshed,/Vigencia por confirmar/);
  assert.doesNotMatch(refreshed,/Confirmar el canal|Texto editado y guardado|Respuesta de prueba/);
});

test('recuperar respuestas anteriores no muestra un cero definitivo ni ofrece reiniciar',()=>{
  const html=redactionWorkspace({...current,saved_stage:2},{status:'idle'},{},{},{},{initialPending:true});
  assert.match(html,/Recuperando las respuestas guardadas/);
  assert.doesNotMatch(html,/0 de 3|La respuesta aún no está disponible|data-action="live-resume"/);
  assert.match(html,/Revisar identificación/);
});

test('una preparación registrada carga los estados reales aunque falte saved_stage',()=>{
  const html=redactionWorkspace(current,{status:'waiting_review'},{},{status:'idle'},{},{fiaga:true});
  assert.match(html,/Recuperando las respuestas guardadas/);
  assert.doesNotMatch(html,/0 de 3|Por preparar|La respuesta está pendiente de preparación/);
});

test('las respuestas históricas se cuentan como guardadas aunque sus comprobaciones estén desactualizadas',()=>{
  const rows=redactionRows(current,{status:'idle'},mapping,{}, {status:'stale',requests:review.requests.map(r=>({...r,stale:true}))});
  const html=redactionProgress({status:'idle'},rows,{historical:true});
  assert.match(html,/1 de 3 respuestas guardadas/);
  assert.doesNotMatch(html,/respuestas preparadas|Identificación completados/);
  assert.equal(rows[0].paragraphs[0].text,'Texto editado y guardado.');
  assert.equal(rows[0].stale,true);
});

test('muestra avance guardado real, sin contar errores ni aprobar una respuesta redactada',()=>{
  const rows=redactionRows(current,job,mapping,drafts,review);
  assert.equal(rows[0].label,'Por revisar');
  assert.equal(rows[0].paragraphs[0].text,'Texto editado y guardado.');
  assert.equal(rows[1].label,'Redactando');assert.equal(rows[2].label,'Por preparar');
  const running=redactionProgress(job,rows);
  assert.match(running,/1 de 3 respuestas preparadas/);
  assert.match(running,/Redactando la petición 2/);
  assert.match(running,/aria-valuenow="1"/);
  assert.match(running,/stage-2 current indeterminate/);

  const pausedJob={status:'waiting_review'};
  const savedRows=redactionRows(current,pausedJob,mapping,{...drafts,status:'partial'},review);
  const waiting=redactionProgress(pausedJob,savedRows);
  assert.match(waiting,/Revisa los pendientes para continuar/);
  assert.match(waiting,/aria-valuenow="1"/);
  assert.match(waiting,/stage-2 current" style="--stage-fill:33%"/);
});

test('mantiene todas las peticiones en una lista y vincula fuentes y acciones a la seleccionada',()=>{
  const html=redactionWorkspace(current,job,mapping,drafts,review,{selectedRequest:'P1',canContinue:true});
  assert.equal((html.match(/data-response-id=/g)||[]).length,3);
  assert.doesNotMatch(html,/role="tab"|Solicitud Solicitud|Respuesta aprobada/);
  assert.match(html,/Confirmar el canal de atención/);
  assert.match(html,/source-1\/original\?case_id=demo#page=2/);
  assert.match(html,/data-action="live-edit" data-index="0"/);
  assert.match(html,/data-action="live-collections"/);
  const second=redactionWorkspace(current,job,mapping,drafts,review,{selectedRequest:'P2'});
  assert.match(second,/Petición 2 · Petición 2/);
  assert.doesNotMatch(second,/Confirmar el canal de atención/);
});

test('una proyección previa vacía no oculta una respuesta que terminó mientras otras se redactan',()=>{
  const rows=redactionRows(current,job,mapping,drafts,{requests:[{request_id:'P1',pre_draft:true,paragraphs:[],pending:[]}]});
  assert.equal(rows[0].preview,true);assert.equal(rows[0].paragraphs[0].text,'Respuesta de prueba.');
  assert.match(redactionProgress(job,rows),/1 de 3 respuestas preparadas/);
  const html=redactionWorkspace(current,job,mapping,drafts,{requests:[{request_id:'P1',pre_draft:true,paragraphs:[],pending:[]}]});
  assert.match(html,/disabled title="Disponible cuando termine de guardarse/);
});

test('conserva texto anterior, marca resultados desactualizados y no los cuenta como preparados',()=>{
  const rows=redactionRows(current,job,{...mapping,stale:true},drafts,review);
  assert.equal(rows[0].label,'Por actualizar');assert.equal(rows[0].paragraphs.length,1);
  assert.match(redactionProgress(job,rows),/0 de 3 respuestas preparadas/);
});

test('expone errores recuperables sin convertirlos en documentos faltantes',()=>{
  const failed={status:'ready',results:[
    {request_id:'P1',status:'error',summary:'Falló la extracción.',evidence_states:['analysis_error']},
    {request_id:'P2',status:'no_matches',supports:[]},
    {request_id:'P3',status:'no_matches',supports:[]},
  ]};
  const html=redactionWorkspace(current,{status:'error',error:'No se completó la preparación'},failed,{},{});
  assert.match(html,/Falló la extracción/);assert.match(html,/live-retry-failed/);
  assert.doesNotMatch(html,/Documento faltante/);
});

test('preparar el índice es trabajo real previo a buscar, aunque no existan estados por petición',()=>{
  const indexing={status:'running',results:[],retrieval_progress:{phase:'indexing',prepared:52731,cached:21323,encoded:31408,queries:0}};
  const preparing={status:'running',stage:'sources'};
  const rows=redactionRows(current,preparing,indexing);
  assert.equal(rows[0].sourceActive,true);
  assert.equal(rows[0].label,'Preparando índice');
  assert.match(rows[0].message,/52\.731 fragmentos preparados/);
  assert.match(rows[0].message,/aún no ha comenzado/);
  const html=redactionWorkspace(current,preparing,indexing);
  assert.match(html,/Preparando el índice de fuentes/);
  assert.match(html,/<h3>Fuentes de respaldo<\/h3>/);
  assert.doesNotMatch(html,/Fuentes consultadas|Fuentes de respaldo \(0\)|Ver fuentes \(0\)|después de completar las anteriores|52\.731 de/);
});

test('muestra el total de fragmentos solo cuando el servidor lo informa',()=>{
  const rows=redactionRows(current,{status:'running',stage:'sources'},{status:'running',retrieval_progress:{phase:'indexing',prepared:12,total:90}});
  assert.match(rows[0].message,/12 de 90 fragmentos preparados/);
});

test('no presenta un cero definitivo al recuperar el estado o iniciar la búsqueda',()=>{
  for(const state of [{status:'running',stage:'sources'},{status:'starting'},{}]){
    const html=redactionWorkspace(current,state,{});
    assert.doesNotMatch(html,/Fuentes de respaldo \(0\)|Ver fuentes \(0\)|después de completar las anteriores/);
    assert.match(html,/Preparando la búsqueda|preparando la búsqueda|Recuperando el estado/);
  }
});

test('distingue peticiones buscando de las que esperan un turno, incluso la primera',()=>{
  const sourceRun={status:'running',request_states:{P1:'queued',P2:'searching',P3:'queued'}};
  const rows=redactionRows(current,{status:'running',stage:'sources'},sourceRun);
  assert.equal(rows[0].label,'Fuentes en espera');
  assert.equal(rows[0].sourceActive,false);
  assert.match(rows[0].message,/espera de un turno para buscar fuentes/);
  assert.equal(rows[1].label,'Buscando fuentes');
  assert.equal(rows[1].sourceActive,true);
});

test('solo una búsqueda terminada puede mostrar cero pasajes de respaldo seleccionados',()=>{
  const empty={status:'ready',results:[{request_id:'P1',status:'no_matches',supports:[]}]};
  const html=redactionWorkspace(current,{status:'waiting_review'},empty);
  assert.match(html,/Fuentes de respaldo \(0\)/);
  assert.match(html,/Búsqueda terminada. No se seleccionaron pasajes/);
  assert.doesNotMatch(html,/No existen fuentes|Documento faltante/);
});

test('un fallo de búsqueda sin resultados explica el error, sin afirmar que se consultaron cero fuentes',()=>{
  const html=redactionWorkspace(current,{status:'error',stage:'sources'},{status:'error',error:'No se pudo abrir el índice <temporal>.',results:[]});
  assert.match(html,/Requiere atención/);
  assert.match(html,/No se pudo abrir el índice &lt;temporal&gt;/);
  assert.doesNotMatch(html,/Fuentes de respaldo \(0\)|Búsqueda terminada|No existen fuentes|Documento faltante/);
});

test('conserva todos los pasajes guardados y cuenta las fuentes únicas al reanudar otras peticiones',()=>{
  const support=mapping.results[0].supports[0];
  const partial={status:'running',request_states:{P1:'completed',P2:'searching'},results:[{request_id:'P1',status:'references_found',supports:[support,{...support,page:3,quote:'Segundo pasaje conservado.'}]}]};
  const html=redactionWorkspace(current,{status:'running',stage:'sources'},partial);
  assert.match(html,/Fuentes de respaldo \(1\)/);
  assert.match(html,/Texto de la fuente\./);
  assert.match(html,/Segundo pasaje conservado\./);
  assert.equal((html.match(/class="redaction-source"/g)||[]).length,2);
});

test('advierte cobertura semántica parcial sin ocultar los pasajes encontrados',()=>{
  const partial={...mapping,retrieval_warning:'La búsqueda por significado tiene cobertura parcial.',retrieval_progress:{phase:'completed',prepared:52731,total:60000,pending:7269,complete:false,budget_exhausted:true}};
  const html=redactionWorkspace(current,{status:'ready'},partial,drafts,review);
  assert.match(html,/Búsqueda por significado con cobertura parcial/);
  assert.match(html,/7\.269 de 60\.000 fragmentos por preparar/);
  assert.match(html,/búsqueda por texto e identificadores conserva el alcance de las fuentes autorizadas/);
  assert.match(html,/no confirma que falte un documento/);
  assert.match(html,/Texto de la fuente\./);
  assert.match(html,/Texto editado y guardado\./);
  assert.match(html,/Fuentes de respaldo \(1\)/);
});

test('un resultado vacío con cobertura parcial no se presenta como búsqueda completa',()=>{
  const limited={status:'ready',results:[{request_id:'P1',status:'no_matches',supports:[]}],retrieval_warning:'La búsqueda por significado tiene cobertura parcial.',retrieval_progress:{phase:'completed',prepared:12,total:20,pending:8,complete:false,budget_exhausted:true}};
  const html=redactionWorkspace(current,{status:'waiting_review'},limited);
  assert.match(html,/Revisa la limitación de búsqueda indicada/);
  assert.match(html,/8 de 20 fragmentos por preparar/);
  assert.doesNotMatch(html,/Búsqueda terminada\.|No existen fuentes|Documento faltante/);
});

test('la cobertura parcial interrumpida también se comunica sin prometer trabajo en segundo plano',()=>{
  const limited={...mapping,retrieval_warning:'La preparación se interrumpió.',retrieval_progress:{pending:3,total:5,complete:false,cancelled:true}};
  const html=redactionWorkspace(current,{status:'interrupted'},limited);
  assert.match(html,/Búsqueda por significado con cobertura parcial/);
  assert.match(html,/3 de 5 fragmentos por preparar/);
  assert.doesNotMatch(html,/completando en segundo plano|terminará automáticamente/);
});

test('una limitación del recuperador se muestra escapada sin inventar cantidades ni cobertura',()=>{
  const limited={...mapping,retrieval_warning:'Motor <temporal> no disponible.'};
  const html=redactionWorkspace(current,{status:'ready'},limited);
  assert.match(html,/Limitación de la búsqueda/);
  assert.match(html,/Motor &lt;temporal&gt; no disponible/);
  assert.match(html,/Esta limitación no confirma ausencia documental/);
  assert.doesNotMatch(html,/fragmentos por preparar|Búsqueda por significado con cobertura parcial|<temporal>/);
});

test('un índice completo y sin advertencias no muestra una limitación residual',()=>{
  const complete={...mapping,retrieval_progress:{phase:'completed',total:20,prepared:20,pending:0,complete:true,budget_exhausted:false}};
  const html=redactionWorkspace(current,{status:'ready'},complete,drafts,review);
  assert.doesNotMatch(html,/Limitación de la búsqueda|Búsqueda por significado con cobertura parcial|fragmentos por preparar/);
});

test('un pendiente resuelto no se vuelve a presentar como abierto, y escapa contenido de documentos',()=>{
  const clean={requests:[{...review.requests[0],pending:[{...review.requests[0].pending[0],description:'<script>bad</script>',resolution:{action:'resolved',note:'Comprobado'}}]}]};
  const html=redactionWorkspace(current,job,mapping,drafts,clean);
  assert.doesNotMatch(html,/<script>|<strong>Pendiente:<\/strong>/);
  assert.match(html,/&lt;script&gt;bad/);
});

test('polling restaura lectura, selección expandida y foco sin saltar a otra petición',()=>{
  const summary={tagName:'SUMMARY',dataset:{},parentElement:{dataset:{responseId:'P2'}},focus:options=>assert.equal(options.preventScroll,true)};
  const details=[{dataset:{responseId:'P1'},open:true},{dataset:{responseId:'P2'},open:false,querySelector:()=>summary}];
  const scroll=[{dataset:{redactionScroll:'responses'},scrollTop:238},{dataset:{redactionScroll:'context'},scrollTop:126}];
  const frame={contains:()=>true,querySelectorAll:q=>q==='[data-response-id]'?details:scroll};
  const view={querySelector:()=>frame,querySelectorAll:frame.querySelectorAll};
  globalThis.document={activeElement:summary};
  const saved=captureRedactionView(view);details[1].open=true;scroll[0].scrollTop=0;
  restoreRedactionView(view,saved);assert.equal(details[1].open,false);assert.equal(scroll[0].scrollTop,238);assert.equal(scroll[1].scrollTop,126);
  delete globalThis.document;
});

test('en FIAGA un error de borrador con fuentes listas ofrece reintentar sin repetir fuentes',()=>{
  const readySources={status:'ready',results:[
    {request_id:'P1',status:'references_found',supports:[mapping.results[0].supports[0]]},
    {request_id:'P2',status:'no_matches',supports:[]},
    {request_id:'P3',status:'no_matches',supports:[]},
  ]};
  const failedDrafts={status:'partial',results:[
    {request_id:'P1',status:'needs_review',draft:{paragraphs:[{text:'Respuesta.'}]}},
    {request_id:'P2',status:'error',error:'El proceso no pudo terminar. El avance está guardado; vuelva a intentar.'},
  ]};
  const saved={status:'editing',requests:[
    {request_id:'P1',paragraphs:[{text:'Respuesta.'}],pending:[]},
    {request_id:'P2',pre_draft:true,paragraphs:[],pending:[]},
    {request_id:'P3',pre_draft:true,paragraphs:[],pending:[]},
  ]};
  const html=redactionWorkspace(current,{status:'waiting_review'},readySources,failedDrafts,saved,{fiaga:true,selectedRequest:'P2'});
  assert.match(html,/1 solicitud no pudo prepararse/);
  assert.match(html,/data-action="live-resume">Reintentar la solicitud con error/);
  assert.doesNotMatch(html,/data-action="live-collections"/);
  assert.match(html,/class="redaction-retry-button" data-action="live-resume" aria-label="Reintentar preparación de la petición 2"/);
  assert.match(html,/class="fiaga-error-retry"><button type="button" class="redaction-retry-button" data-action="live-resume"/);
});

test('error de fuente por petición usa reintento selectivo y en FIAGA omite Fuentes de consulta',()=>{
  const fullMapping={status:'error',results:[
    {request_id:'P1',status:'references_found',supports:[mapping.results[0].supports[0]]},
    {request_id:'P2',status:'error',summary:'Fallo transitorio en la lectura.',evidence_states:['analysis_error']},
    {request_id:'P3',status:'no_matches',supports:[]},
  ]};
  const html=redactionWorkspace(current,{status:'waiting_review'},fullMapping,{status:'partial',results:[]},{status:'editing',requests:[]},{fiaga:true,selectedRequest:'P2'});
  assert.match(html,/1 solicitud no pudo analizarse/);
  assert.match(html,/data-action="live-retry-failed">Reintentar la solicitud con error/);
  assert.doesNotMatch(html,/data-action="live-collections"/);
  assert.match(html,/class="redaction-retry-button" data-action="live-retry-failed" aria-label="Reintentar preparación de la petición 2"/);
});

test('petición sin respaldos y solo actuación posterior muestra estado específico y Ver pendientes en FIAGA',()=>{
  const single={...current,identification:{requests:[current.identification.requests[0]]}};
  const readySources={status:'ready',results:[{request_id:'P1',status:'no_matches',supports:[],missing:[]}]};
  const saved={status:'editing',requests:[{request_id:'P1',pre_draft:true,paragraphs:[],pending:[
    {id:'p-1',stage:'fulfillment',blocks_approval:false,description:'Tramitar la firma del docente.'},
  ]}]};
  const html=redactionWorkspace(single,{status:'waiting_review'},readySources,{status:'partial',results:[]},saved,{fiaga:true,selectedRequest:'P1'});
  assert.match(html,/Actuación posterior/);
  assert.match(html,/se tramitará en el pool/);
  assert.match(html,/Ver pendientes/);
  assert.doesNotMatch(html,/Por preparar|La respuesta aún no está disponible/);
});

test('errores en borradores ajenos a las peticiones actuales no activan el aviso de reintento',()=>{
  const html=redactionWorkspace(current,{status:'ready'},mapping,drafts,review,{fiaga:true,selectedRequest:'P1'});
  assert.doesNotMatch(html,/source-retry|redaction-retry-button|no pudo prepararse/);
});

test('búsqueda de fuentes interrumpida a medias usa live-resume en el banner y en la tarjeta',()=>{
  const partialMapping={status:'error',results:[
    {request_id:'P1',status:'error',summary:'Corte de conexión durante la lectura.',evidence_states:['analysis_error']},
  ]};
  const html=redactionWorkspace(current,{status:'interrupted'},partialMapping,{status:'idle',results:[]},{status:'idle',requests:[]},{selectedRequest:'P1'});
  assert.match(html,/1 solicitud no pudo analizarse/);
  assert.match(html,/data-action="live-resume">Continuar análisis y reintentar/);
  assert.doesNotMatch(html,/data-action="live-retry-failed"/);
  assert.match(html,/class="redaction-retry-button" data-action="live-resume" aria-label="Reintentar preparación de la petición 1"/);
});

test('en FIAGA permite confirmar pendientes en un clic con barra compacta sobre el visor PDF',()=>{
  const norm={source_id:'doc_norm',chunk_id:'doc_norm:2:1:10',title:'Acuerdo CF 1023 de 2021',page:2,version:1,quote:'Artículo 1. Descuentos.'};
  const ocr1={source_id:'doc_ocr',chunk_id:'doc_ocr:5:1:8',title:'Estatuto Financiero AS 466',page:5,version:1,quote:'Artículo 92. Análisis financiero.'};
  const disc={source_id:'doc_disc',chunk_id:'doc_disc:1:1:4',title:'Informe Patología',page:1,version:1,quote:'IP-2026-075-042'};
  const richMapping={status:'ready',results:[
    {request_id:'P1',status:'needs_evidence',supports:[norm],missing:[]},
    {request_id:'P2',status:'needs_evidence',supports:[ocr1],missing:[]},
    {request_id:'P3',status:'no_matches',supports:[],missing:[]},
  ]};
  const richReview={status:'editing',requests:[
    {request_id:'P1',pre_draft:true,paragraphs:[],available_supports:[norm],pending:[
      {id:'p-val',kind:'norm',reason_code:'validity',state:'confirmation_pending',blocks_approval:true,linked_source_ids:['doc_norm'],description:'Comprobar la vigencia aplicable de «Acuerdo CF 1023 de 2021».'},
    ]},
    {request_id:'P2',pre_draft:true,paragraphs:[],available_supports:[ocr1],pending:[
      {id:'p-ocr-1',kind:'fact',reason_code:'transcription',state:'confirmation_pending',blocks_approval:true,linked_source_ids:['doc_ocr'],description:'Cotejar transcripción OCR de página 5.',why_unresolved:'Pasaje OCR marcado needs_review.'},
      {id:'p-ocr-2',kind:'clarification',reason_code:'transcription',state:'confirmation_pending',blocks_approval:true,linked_source_ids:['doc_ocr'],description:'Contrastar página 25 con su original.'},
    ]},
    {request_id:'P3',pre_draft:true,paragraphs:[],available_supports:[],pending:[
      {id:'p-miss',kind:'document',reason_code:'document_search',state:'document_missing',blocks_approval:true,description:'Aportar acta inexistente de 2028.'},
    ]},
  ]};
  const html=redactionWorkspace(current,{status:'waiting_review'},richMapping,{status:'partial',results:[]},richReview,{fiaga:true,selectedRequest:'P2'});
  assert.match(html,/2 de 3 con fuente/);
  assert.match(html,/Confirmar vigencia/);
  assert.match(html,/Cotejar OCR/);
  assert.match(html,/data-action="fiaga-confirm-pending" data-index="1" data-pending="p-ocr-1"[^>]*>Confirmar OCR/);
  assert.match(html,/data-action="fiaga-confirm-all-pending" data-index="1"[^>]*>Confirmar todos \(2\)/);
  assert.doesNotMatch(html,/data-action="live-pending"|redaction-pending-card/);
  const pendingPos=html.indexOf('class="fiaga-pool-pending"');
  const sourcePos=html.indexOf('class="redaction-sources fiaga-source-panel"');
  assert.ok(pendingPos>0&&sourcePos>pendingPos,'fiaga-pool-pending debe aparecer antes que fiaga-source-panel');

  // Sin soporte documental, no ofrece botón de confirmación ficticia.
  const noSupport=redactionWorkspace(current,{status:'waiting_review'},richMapping,{status:'partial',results:[]},richReview,{fiaga:true,selectedRequest:'P3'});
  assert.match(noSupport,/Sin soporte · Pool/);
  assert.doesNotMatch(noSupport,/data-action="fiaga-confirm-pending"/);

  // Petición ya redactada con pendiente abierto indica conteo sin filtrar descripción no seleccionada.
  const drafted={status:'editing',requests:[
    {request_id:'P1',pre_draft:false,paragraphs:[{text:'Respuesta parcial.',cited_chunk_ids:['doc_disc:1:1:4']}],available_supports:[disc],pending:[
      {id:'p-fact',kind:'fact',reason_code:'fact_confirmation',state:'confirmation_pending',blocks_approval:true,linked_source_ids:['doc_disc'],description:'Confirmar diferencia de código IP-2026-075-042.'},
    ]},
  ]};
  const onOther=redactionWorkspace(current,{status:'waiting_review'},{status:'ready',results:[{request_id:'P1',supports:[disc]}]},{},drafted,{fiaga:true,selectedRequest:'P2'});
  assert.match(onOther,/Ver fuentes \(1\) · 1 pendiente/);
  assert.doesNotMatch(onOther,/Confirmar diferencia de código IP-2026-075-042/);
  const onSame=redactionWorkspace(current,{status:'waiting_review'},{status:'ready',results:[{request_id:'P1',supports:[disc]}]},{},drafted,{fiaga:true,selectedRequest:'P1'});
  assert.match(onSame,/data-action="fiaga-confirm-pending" data-index="0" data-pending="p-fact"[^>]*>Confirmar/);
  assert.match(onSame,/Con nota/);

  // Botón contextual "Buscar en SECOP" solo aparece en pendientes contractuales/SECOP, no en normas ni OCR.
  const secopCase={...current,identification:{requests:[
    {id:'P1',title:'Convenio CO1.PCCNTR.5104655',label:'1',description:'Confirmar objeto del convenio CO1.PCCNTR.5104655.'},
    {id:'P2',title:'Ley 30 de 1992',label:'2',description:'Informar requisitos de Ley 30 de 1992.'},
  ]}};
  const secopReview={status:'editing',requests:[
    {request_id:'P1',pre_draft:true,paragraphs:[],available_supports:[disc],pending:[
      {id:'p-secop',kind:'fact',reason_code:'fact_confirmation',state:'confirmation_pending',blocks_approval:true,description:'Aclarar objeto del convenio CO1.PCCNTR.5104655.'},
    ]},
    {request_id:'P2',pre_draft:true,paragraphs:[],available_supports:[norm],pending:[
      {id:'p-val',kind:'norm',reason_code:'validity',state:'confirmation_pending',blocks_approval:true,description:'Comprobar la vigencia aplicable de «Ley 30 de 1992».'},
    ]},
  ]};
  const onContract=redactionWorkspace(secopCase,{status:'waiting_review'},{status:'ready',results:[{request_id:'P1',supports:[disc]},{request_id:'P2',supports:[norm]}]},{},secopReview,{fiaga:true,selectedRequest:'P1'});
  assert.match(onContract,/data-action="fiaga-external-search" data-provider="secop_ii"[^>]*>Buscar en SECOP/);
  const onNorm=redactionWorkspace(secopCase,{status:'waiting_review'},{status:'ready',results:[{request_id:'P1',supports:[disc]},{request_id:'P2',supports:[norm]}]},{},secopReview,{fiaga:true,selectedRequest:'P2'});
  assert.doesNotMatch(onNorm,/data-action="fiaga-external-search"/);

  // En peticiones contractuales ya redactadas (sin pendientes abiertos), ofrece acceso discreto a SECOP II;
  // en peticiones normativas redactadas, mantiene el panel limpio sin botón SECOP.
  const draftedContractReview={status:'editing',requests:[
    {request_id:'P1',pre_draft:false,paragraphs:[{text:'El contrato CO1.PCCNTR.5104655 fue liquidado.',cited_chunk_ids:['doc_disc:1:1:4']}],available_supports:[disc],pending:[]},
    {request_id:'P2',pre_draft:false,paragraphs:[{text:'Según el artículo 70 de la Ley 30 de 1992.',cited_chunk_ids:['doc_norm:2:1:10']}],available_supports:[norm],pending:[]},
  ]};
  const draftedContract=redactionWorkspace(secopCase,{status:'waiting_review'},{status:'ready',results:[{request_id:'P1',supports:[disc]},{request_id:'P2',supports:[norm]}]},{},draftedContractReview,{fiaga:true,selectedRequest:'P1'});
  assert.match(draftedContract,/class="fiaga-secop-shortcut"[\s\S]*data-action="fiaga-external-search" data-provider="secop_ii"[^>]*>Consultar contrato en SECOP II/);
  const draftedNorm=redactionWorkspace(secopCase,{status:'waiting_review'},{status:'ready',results:[{request_id:'P1',supports:[disc]},{request_id:'P2',supports:[norm]}]},{},draftedContractReview,{fiaga:true,selectedRequest:'P2'});
  assert.doesNotMatch(draftedNorm,/data-action="fiaga-external-search"/);

  // Durante una actualización dirigida a una sola petición (p. ej. al incorporar SECOP II),
  // las demás conservan su respuesta visible y solo la petición afectada muestra progreso.
  const targetedHtml=redactionWorkspace(
    secopCase,
    {status:'running',stage:'sources',target_request_ids:['P1']},
    {status:'running',results:[{request_id:'P2',supports:[norm]}],request_states:{P1:'searching',P2:'completed'}},
    {status:'stale',stale:true,results:[]},
    {status:'editing',requests:[
      {request_id:'P1',pre_draft:true,stale:true,paragraphs:[],available_supports:[disc],pending:[{id:'p-secop',kind:'fact',reason_code:'fact_confirmation',blocks_approval:true,description:'Aclarar código.'}]},
      {request_id:'P2',pre_draft:false,stale:true,paragraphs:[{text:'Según el artículo 70 de la Ley 30 de 1992.',cited_chunk_ids:['doc_norm:2:1:10']}],available_supports:[norm],pending:[]},
    ]},
    {fiaga:true,selectedRequest:'P1'},
  );
  assert.match(targetedHtml,/1 de 2 respuestas preparadas/);
  assert.match(targetedHtml,/Actualizando la petición 1 con el nuevo respaldo/);
  assert.match(targetedHtml,/id="request-0"[\s\S]*Buscando fuentes[\s\S]*id="request-1"[\s\S]*Por revisar/);
  assert.match(targetedHtml,/Según el artículo 70 de la Ley 30 de 1992\./);
  assert.doesNotMatch(targetedHtml,/Por actualizar/);

  // Hallazgos #06 y #07: confirmación rápida rechaza soportes ajenos, excluye faltantes
  // y contradicciones de "Confirmar todos" y fija data-pending-ids + data-revision visibles.
  const actaA={source_id:'doc_acta_a',chunk_id:'doc_acta_a:1:1:3',role:'document',title:'Acta A',page:1,version:1,quote:'Contenido del Acta A'};
  const strictReview={status:'editing',requests:[
    {request_id:'P1',revision:4,pre_draft:true,paragraphs:[],available_supports:[actaA,ocr1],pending:[
      {id:'p-missing-b',kind:'document',reason_code:'document_search',state:'document_missing',blocks_approval:true,description:'Aportar Acta B'},
      {id:'p-ocr-missing',kind:'fact',reason_code:'transcription',state:'confirmation_pending',blocks_approval:true,linked_chunk_ids:['doc_other:9:1:4'],description:'Cotejar OCR de pasaje ausente'},
      {id:'p-contra-1',kind:'fact',reason_code:'fact_confirmation',basis:'contradiction',state:'confirmation_pending',blocks_approval:true,linked_source_ids:['doc_ocr'],description:'Contradicción 100 vs 300'},
      {id:'p-contra-2',kind:'fact',reason_code:'fact_confirmation',basis:'contradiction',state:'confirmation_pending',blocks_approval:true,linked_source_ids:['doc_ocr'],description:'Contradicción fecha A vs B'},
    ]},
  ]};
  const strictHtml=redactionWorkspace(current,{status:'waiting_review'},{status:'ready',results:[{request_id:'P1',supports:[actaA,ocr1]}]},{},strictReview,{fiaga:true,selectedRequest:'P1'});
  assert.doesNotMatch(strictHtml,/data-pending="p-missing-b"[^>]*>Confirmar/);
  assert.doesNotMatch(strictHtml,/data-pending="p-ocr-missing"[^>]*>Confirmar/);
  assert.doesNotMatch(strictHtml,/data-action="fiaga-confirm-all-pending"/);
  assert.match(strictHtml,/data-pending="p-contra-1" data-revision="4"/);

  // "Confirmar todos" solo aparece en comprobaciones rutinarias elegibles e incluye IDs y revisión visibles.
  const bulkReview={status:'editing',requests:[
    {request_id:'P1',revision:7,pre_draft:true,paragraphs:[],available_supports:[ocr1],pending:[
      {id:'p-ocr-a',kind:'fact',reason_code:'transcription',state:'confirmation_pending',blocks_approval:true,linked_source_ids:['doc_ocr'],description:'Cotejar OCR 1'},
      {id:'p-ocr-b',kind:'fact',reason_code:'transcription',state:'confirmation_pending',blocks_approval:true,linked_source_ids:['doc_ocr'],description:'Cotejar OCR 2'},
    ]},
  ]};
  const bulkHtml=redactionWorkspace(current,{status:'waiting_review'},{status:'ready',results:[{request_id:'P1',supports:[ocr1]}]},{},bulkReview,{fiaga:true,selectedRequest:'P1'});
  assert.match(bulkHtml,/data-action="fiaga-confirm-all-pending" data-index="0" data-pending-ids="p-ocr-a,p-ocr-b" data-revision="7">Confirmar todos \(2\)/);
});
