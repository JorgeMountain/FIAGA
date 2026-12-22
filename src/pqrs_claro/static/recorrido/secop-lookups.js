import {esc} from './views.js';

const officialHosts=new Set(['community.secop.gov.co','www.secop.gov.co','secop.gov.co','www.datos.gov.co','datos.gov.co']);
const labels=new Map([
  ['verified','ID verificado'],
  ['ambiguous','Contrato por identificar'],
  ['not_found','Sin coincidencias'],
  ['unavailable','Servicio no disponible'],
  ['timeout','Tiempo agotado'],
  ['queue_timeout','Plazo agotado en cola'],
  ['circuit_open','Servicio en pausa'],
  ['missing_criteria','Faltan datos para consultar'],
]);
const localTime=new Intl.DateTimeFormat('es-CO',{dateStyle:'medium',timeStyle:'medium',timeZone:'America/Bogota'});
const number=new Intl.NumberFormat('es-CO');
const validCount=value=>Number.isSafeInteger(value)&&value>=0;
// Las fechas del filtro son días civiles inclusivos, sin conversión de huso horario.
const calendarDate=value=>typeof value==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(value)?value.split('-').reverse().join('/'):'Sin fecha';

export function secopLink(value,label='Abrir registro oficial'){
  try{
    const url=new URL(value);
    if(url.protocol!=='https:'||url.username||url.password||url.port||!officialHosts.has(url.hostname))return '';
    return `<a href="${esc(url.href)}" target="_blank" rel="noopener noreferrer">${esc(label)} ↗</a>`;
  }catch{return '';}
}

const fichas=(value,singular,plural)=>validCount(value)?`${number.format(value)} ${value===1?'ficha '+singular:'fichas '+plural}`:'';

function classificationDetail(review,totals,hasExcel){
  const {excluded,pending,reviewed,initial_count,added,removed,model,processes}=review;
  const outcome=[totals,fichas(excluded,'excluida','excluidas'),fichas(pending,'pendiente','pendientes')];
  const changes=[fichas(initial_count,'inicial','iniciales'),fichas(added,'agregada','agregadas'),fichas(removed,'retirada','retiradas')];
  const activity=[
    fichas(reviewed,'leída por IA','leídas por IA'),
    validCount(processes)&&`${number.format(processes)} ${processes===1?'proceso de compra enlazado':'procesos de compra enlazados'}`,
    typeof model==='string'&&esc(model),
  ];
  return `<div class="secop-classification">
    <strong>Clasificación preliminar del inventario</strong>
    <p>${outcome.filter(Boolean).join(' · ')}</p>
    ${changes.every(Boolean)?`<p>${changes.join(' · ')}</p>`:''}
    <p class="secop-meta">${activity.filter(Boolean).join(' · ')}</p>
    ${hasExcel?'<p>La hoja «Revisión IA» del Excel de trabajo es de uso interno. Elige el archivo para entrega en Anexos.</p>':''}
  </div>`;
}

function listingCoverage(entry,hasExcel){
  const {nit,start,end,scope,count,scanned,pages,years,complete,provisional,classification}=entry.listing;
  const finished=complete===true&&entry.attempted!==false;
  const received=finished||entry.attempted!==false&&(pages>0||count>0||scanned>0);
  const classified=received&&validCount(classification?.pending);
  const totals=received&&fichas(count,'incluida','incluidas');
  const reviewed=received&&(classified?fichas(scanned,'consultada','consultadas'):fichas(scanned,'revisada','revisadas'));
  const remaining=classified?classification.pending:reviewed&&validCount(count)&&scanned>count?scanned-count:0;
  const pending=remaining&&fichas(remaining,'por clasificar','por clasificar');
  const pageCount=received&&validCount(pages)?`${number.format(pages)} ${pages===1?'página consultada':'páginas consultadas'}`:'';
  const coverage=finished?'Paginación completa del filtro':received?'Cobertura parcial':'Cobertura sin comprobar';
  const annual=received&&Array.isArray(years)?years.filter(row=>validCount(row?.year)&&validCount(row.count)):[];
  const state=entry.status==='verified'?'':entry.status==='ambiguous'?'Filtro por confirmar':labels.get(entry.status)||'Verificación pendiente';
  const title=[
    'Listado institucional',classified&&scope,totals,classified&&'Clasificación preliminar',classified&&pending,
    !finished&&coverage,provisional&&'Corte provisional',state,entry.incomplete&&'Evidencia incompleta',
  ].filter(Boolean).join(' · ');
  const html=`<div class="secop-coverage">
    <p><strong>NIT ${esc(nit)}</strong> · Del ${calendarDate(start)} al ${calendarDate(end)}</p>
    ${provisional?'<p>Se usó la fecha del escrito porque falta confirmar la fecha de radicación.</p>':''}
    ${scope&&!classified?`<p>${esc(scope)}</p>`:''}
    <p>${[coverage,pageCount,classified&&reviewed].filter(Boolean).join(' · ')}</p>
    ${classified?classificationDetail(classification,totals,hasExcel):reviewed?`<p>${[reviewed,totals,pending].filter(Boolean).join(' · ')}</p>`:''}
    ${annual.length?`<table aria-label="Fichas incluidas en el inventario de SECOP II por año">
      <thead><tr><th scope="col">Año</th><th scope="col">Fichas incluidas</th></tr></thead>
      <tbody>${annual.map(row=>`<tr><th scope="row">${row.year}</th><td>${number.format(row.count)}</td></tr>`).join('')}</tbody>
    </table>`:''}
    <p class="secop-limits">El filtro solo cubre registros publicados en SECOP II. No acredita la totalidad de los convenios institucionales ni los pagos realizados.</p>
  </div>`;
  return {title,html,finished:finished&&!provisional&&!remaining};
}

function trace(entry,caseId,requestId,index){
  const verified=entry.status==='verified';
  const incomplete=verified&&entry.incomplete;
  const status=incomplete?'ID verificado · Evidencia incompleta':entry.refined?'Búsqueda afinada por ID':labels.get(entry.status)||'Verificación pendiente';
  const source=(verified||entry.listing)&&entry.source_id&&caseId&&!['.','..'].includes(entry.source_id);
  const hasExcel=source&&entry.listing?.xlsx===true;
  const listing=entry.listing?listingCoverage(entry,hasExcel):null;
  const time=Date.parse(entry.queried_at);
  const meta=[
    Number.isFinite(time)&&localTime.format(time)+' (Bogotá)',
    Number.isFinite(entry.duration_ms)&&`${entry.duration_ms} ms`,
    entry.attempted===false?'Sin envío':entry.attempted===true?'Consulta enviada':'',
  ].filter(Boolean).join(' · ');
  const sourceUrl=file=>`/api/sources/${encodeURIComponent(entry.source_id)}/${file}?case_id=${encodeURIComponent(caseId)}`;
  const original=source?`<a href="${sourceUrl('original')}" target="_blank" rel="noopener noreferrer">Ver constancia${entry.version?' · v'+esc(entry.version):''} ↗</a>`:'';
  const excel=hasExcel?`<a href="${sourceUrl('secop.xlsx')}" download>Descargar Excel de trabajo</a>`:'';
  const candidates=!listing&&!verified&&Array.isArray(entry.candidates)?entry.candidates.filter(Boolean):[];
  return `<details class="secop-lookup${verified&&!incomplete&&(!listing||listing.finished)?' is-verified':''}" data-redaction-disclosure="secop-${esc(requestId)}-${index}">
    <summary><strong>${esc(listing?.title||status)}</strong>${!listing&&entry.query?' · '+esc(entry.query):''}</summary>
    ${listing?.html||''}
    ${entry.reason?`<p>${esc(entry.reason)}</p>`:''}
    ${meta?`<p class="secop-meta">${esc(meta)}</p>`:''}
    ${verified&&source?`<p>${entry.duplicate?'La constancia conservada coincide con la nueva consulta.':'Constancia incorporada al expediente.'}</p>`:''}
    ${entry.message&&(incomplete||!verified&&!entry.refined)?`<p>${esc(entry.message)}</p>`:''}
    ${candidates.length?`<p>Coincidencias sin incorporar</p><ul>${candidates.map(candidate=>`<li>${esc(candidate.title||candidate.external_id||'Sin ID oficial')}${candidate.reference&&candidate.reference!==candidate.external_id?' · '+esc(candidate.reference):''} ${secopLink(candidate.url)}</li>`).join('')}</ul>`:''}
    <div class="secop-links">${original}${excel}${secopLink(entry.url,listing?'Ver conjunto de datos oficial':'Abrir registro oficial')}</div>
  </details>`;
}

/** Proyecta la preparación guardada. Abrir una pestaña o un detalle no dispara consultas. */
export function secopPanel({caseId,requestId,finding,pending,stale,refineIndex}){
  if(stale||finding?.stale||finding?.scope_revoked)return '';
  const logs=Array.isArray(finding?.secop_lookups)?finding.secop_lookups.filter(e=>e&&(!e.case_id||e.case_id===caseId)):[];
  const waiting=Array.isArray(pending)&&pending.length>0;
  if(!waiting&&!logs.length)return '';
  const queries=waiting?pending.filter(Boolean).join(' · '):'';
  const refine=Number.isInteger(refineIndex)&&logs.some(e=>!e.listing&&!e.refined&&['ambiguous','not_found','missing_criteria'].includes(e.status));
  return `<section class="secop-activity" aria-label="Verificación automática en SECOP II">
    <h4>SECOP II · Consulta automática</h4>
    ${waiting?`<p role="status">Verificando la petición…${queries?' '+esc(queries):''}</p>`
      :logs.map((log,i)=>trace(log,caseId,requestId,i)).join('')}
    ${!waiting&&refine?`<button type="button" class="text-button" data-action="fiaga-external-search" data-provider="secop_ii" data-index="${refineIndex}" data-refine-secop="true">Precisar con un ID oficial</button>`:''}
  </section>`;
}

export function requestSecopPanel(mapping,requestId,caseId,{stale=false,refineIndex}={}){
  if(!mapping||mapping.stale||mapping.status==='stale'||mapping.scope_revoked)return '';
  return secopPanel({
    requestId,caseId,stale,refineIndex,
    finding:mapping.results?.find(row=>row.request_id===requestId),
    pending:mapping.status==='running'?mapping.secop_pending?.[requestId]:null,
  });
}
