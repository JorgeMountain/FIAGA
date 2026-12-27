import {esc} from './views.js';

export function queueRetryPayload(job) {
  if (job.status !== 'error' || job.stage !== 'queue' || job.stale || !job.error) return null;
  return {
    version: job.version,
    retry_analysis: job.retry_analysis === true,
    retry_failed_only: job.retry_failed_only === true,
  };
}

export function preparationErrorNotice(job, queueRetry) {
  if (!job.error) return '';
  const button = queueRetry
    ? '<button type="button" class="primary" data-action="live-retry-start">Reintentar preparación</button>'
    : '';
  return `<div class="alert" role="alert">${esc(job.error)} ${button}</div>`;
}

export function secondaryChecksNote(checks) {
  if (!checks?.length) return '';
  const items = checks.map(check => {
    const state = check.resolution?.status === 'resolved' ? 'Resuelto' : 'Abierto';
    return `<li><strong>${state}</strong> · ${esc(check.description)}</li>`;
  }).join('');
  return `<details class="pending-disclosure"><summary>Cotejo de fuentes complementarias</summary>
    <p>La respuesta cuenta con respaldo independiente. Estos cotejos corresponden a otros documentos consultados.</p>
    <ul>${items}</ul></details>`;
}

const fieldStates = new Map([
  ['sin_verificar', 'Sin verificar'],
  ['requiere_revision', 'Requiere revisión'],
  ['cita_candidata', 'Cita por verificar'],
  ['dato_parcial', 'Dato parcial'],
  ['dato_reportado', 'Dato reportado'],
  ['verificar_giros', 'Verificar con el comprobante de tesorería'],
  ['conciliar', 'Pendiente de conciliación'],
]);
const searchStates = new Map([
  ['completed', 'Completada'],
  ['no_new_candidates', 'Sin nuevos fragmentos'],
  ['no_new_evidence', 'Sin evidencia nueva sobre el ejercicio del cargo. Se conservó la evaluación previa.'],
  ['retained', 'Se conservó la primera evaluación'],
  ['failed', 'No se completó. Se conservó la primera evaluación'],
]);
const validCount = value => Number.isSafeInteger(value) && value >= 0;
const number = new Intl.NumberFormat('es-CO');

export function fieldCoverageNote(finding, scope = {}) {
  if (!finding || [scope, finding].some(item => item.stale || item.scope_revoked || item.status === 'stale')) return '';
  const {field_review: review, second_search: search} = finding;
  const matrix = review?.matrix;
  const searchStatus = searchStates.get(search?.status);
  if (!matrix && !searchStatus) return '';

  const summary = [];
  if (validCount(matrix?.period_rows)) summary.push(`Filas del periodo: ${number.format(matrix.period_rows)}`);
  if (validCount(matrix?.secop_matches)) {
    summary.push(`Coincidencias con SECOP II: ${number.format(matrix.secop_matches)}`);
    if (!matrix.secop_matches) summary.push('Sin coincidencias para conciliar');
    else {
      if (validCount(matrix.value_conflicts)) summary.push(`Diferencias de valor: ${number.format(matrix.value_conflicts)}`);
      if (validCount(matrix.date_conflicts)) summary.push(`Diferencias de fecha de firma: ${number.format(matrix.date_conflicts)}`);
    }
  }
  const sap = matrix?.sap_review;
  if (sap && ['contracts','projects','linked_contracts','sap_references','payment_documents','accounting_receipts','inside_dates','outside_dates','receipt_contracts','direct_payments','direct_sap_receipts'].every(k=>validCount(sap[k]))
      && sap.linked_contracts <= sap.contracts && sap.receipt_contracts <= sap.linked_contracts
      && sap.inside_dates + sap.outside_dates <= sap.accounting_receipts && sap.direct_sap_receipts <= sap.accounting_receipts) {
    const count = k => number.format(sap[k]);
    summary.push(`Cruce con SAP y Tesorería. Contratos vinculados a proyectos o claves internas (${count('contracts')}), proyectos (${count('projects')}), referencias SAP (${count('sap_references')}) y documentos de pago (${count('payment_documents')}).`);
    if (sap.accounting_receipts) {
      summary.push(`Se encontraron ${count('accounting_receipts')} números de comprobante en egresos de proyectos vinculados a ${count('receipt_contracts')} ${sap.receipt_contracts === 1 ? 'contrato' : 'contratos'}. Coincidencias por documento de SAP (${count('direct_sap_receipts')}). Fechas contables dentro de la ejecución publicada (${count('inside_dates')}) y fuera (${count('outside_dates')}).`);
    }
    summary.push(`Soportes de giro directo para cotejar (${count('direct_payments')}). Los egresos del proyecto pueden corresponder a terceros. Verificar los comprobantes originales antes de sumar.`);
  }
  const projects = matrix?.project_review;
  if (projects && ['pointed','confirmed','unresolved'].every(k=>validCount(projects[k]))
      && projects.confirmed+projects.unresolved===projects.pointed && projects.pointed) {
    summary.push(`Referencias a terceros cotejadas en las matrices de contratos y pagos (${number.format(projects.confirmed)} de ${number.format(projects.pointed)}). Verificar por separado los aportes al convenio.`);
  }
  const dossier = matrix?.dossier_review;
  if (dossier && validCount(dossier.contracts) && dossier.contracts &&
      validCount(dossier.documents) && dossier.documents >= dossier.contracts) {
    summary.push(`Documentos del expediente con identificador oficial único (${number.format(dossier.documents)}), contratos distintos (${number.format(dossier.contracts)}).`);
    if (validCount(dossier.start_confirmations) && dossier.start_confirmations>0 && dossier.start_confirmations<=dossier.documents) {
      summary.push(`Coincidencias de fecha de inicio del contrato (${number.format(dossier.start_confirmations)}). Cotejar el acta de inicio por separado.`);
    }
  }
  const treasury = matrix?.treasury_review;
  if (treasury?.unavailable) summary.push('Tesorería pendiente de consulta. Revisar las fuentes.');
  else if (treasury && ['receipts_checked','payment_documents_checked','original_receipts','verified_payments',
      'advances','refunds','reversals','cancellations','beneficiaries','ambiguous'].every(k=>validCount(treasury[k]))
      && treasury.verified_payments<=treasury.original_receipts &&
      treasury.receipts_checked + treasury.payment_documents_checked>0) {
    summary.push(`Tesorería. Se buscaron ${number.format(treasury.receipts_checked)} números de comprobante y ${number.format(treasury.payment_documents_checked)} referencias de documentos de pago. Originales identificados (${number.format(treasury.original_receipts)}), giros verificados (${number.format(treasury.verified_payments)}), beneficiarios (${number.format(treasury.beneficiaries)}).`);
    if (!treasury.verified_payments) summary.push('El total girado sigue sin determinarse.');
    if (treasury.advances + treasury.refunds + treasury.reversals + treasury.cancellations + treasury.ambiguous) {
      summary.push(`Anticipos (${number.format(treasury.advances)}), devoluciones (${number.format(treasury.refunds)}), reversos (${number.format(treasury.reversals)}), anulaciones (${number.format(treasury.cancellations)}) y casos ambiguos (${number.format(treasury.ambiguous)}).`);
    }
  }
  const archive = matrix?.archive_review;
  if (archive && validCount(archive.large_books) && validCount(archive.large_rows) &&
      archive.large_books > 0 && archive.large_rows >= archive.large_books) {
    summary.push(`Hay ${number.format(archive.large_rows)} filas con referencias coincidentes fuera del tramo indexado en ${number.format(archive.large_books)} libros. Verificar en las hojas originales antes de atribuir importes o pagos.`);
  }
  if (archive && validCount(archive.partial) && archive.partial > 0) {
    summary.push(`Hay ${number.format(archive.partial)} originales con referencias coincidentes en extractos parciales. Cotejar cada original antes de usarlo como soporte.`);
  }
  if (archive && validCount(archive.request) && archive.request > 0) {
    summary.push(`Solicitudes de transferencia interna con referencias coincidentes (${number.format(archive.request)}). Requieren comprobar la ejecución y el destinatario.`);
  }
  if (archive && validCount(archive.locator) && archive.locator > 0) {
    summary.push(`Otras ${number.format(archive.locator)} referencias solo permiten localizar documentos. No acreditan pagos.`);
  }
  if (archive && validCount(archive.name) && archive.name > 0) {
    summary.push(`El Archivo general contiene ${number.format(archive.name)} archivos adicionales con códigos coincidentes en el nombre. Su contenido está pendiente de lectura.`);
  }
  const hints = matrix?.financial_review;
  if (hints && [hints.references,hints.extracts,hints.pending].every(validCount) && hints.extracts > 0) {
    summary.push(`Cotejar ${number.format(hints.extracts)} extractos financieros por número de contrato. Referencias coincidentes (${number.format(hints.references)}), pendientes de clasificación (${number.format(hints.pending)}). Verificar fecha, entidad y comprobante antes de atribuir giros.`);
  }
  const items = Object.entries(review?.fields || {}).map(([key, field]) => {
    if (typeof field?.label !== 'string' || !field.label.trim()) return '';
    const {reported_rows: count, rows} = field;
    const coverage = validCount(count) && validCount(rows) && count <= rows && rows === matrix?.period_rows
      ? ` · ${number.format(count)} de ${number.format(rows)} ${rows === 1 ? 'fila' : 'filas'} con dato` : '';
    let state = field.state;
    if (state === 'dato_reportado' && (!coverage || !rows || count !== rows)) state = 'sin_verificar';
    if (key === 'paid') state = 'verificar_giros';
    const label = fieldStates.get(state) || 'Sin verificar';
    return `<li><strong>${esc(field.label)}</strong>${coverage} · ${label}</li>`;
  }).join('');
  const searchInfo = [searchStatus];
  if (searchStatus && validCount(search.added_candidates)) searchInfo.push(`Fragmentos nuevos: ${number.format(search.added_candidates)}`);
  if (search?.status === 'completed' && validCount(search.added_supports)) searchInfo.push(`Nuevos respaldos: ${number.format(search.added_supports)}`);
  if (!summary.length && !items && !searchStatus) return '';
  return `<details class="pending-disclosure" data-redaction-disclosure="fields-${esc(finding.request_id || finding.id)}">
    <summary>Cobertura por campo</summary>
    ${summary.length ? `<p>${summary.join(' · ')}</p>` : ''}
    ${items ? `<ul>${items}</ul>` : ''}
    ${review?.fields?.paid ? '<p>Un valor reportado en la matriz o en SECOP II no acredita el pago.</p>' : ''}
    ${searchStatus ? `<p><strong>Segunda búsqueda</strong> · ${searchInfo.join(' · ')}</p>` : ''}
  </details>`;
}

const reasons={
  invalid_passage_range:'La ubicación elegida queda fuera del fragmento o tiene las líneas invertidas.',
  unknown_candidate:'La IA seleccionó un fragmento que no estaba entre las fuentes disponibles.',
  candidate_not_selected_in_supports:'El pasaje no quedó vinculado a los soportes de la afirmación.',
  empty_passage:'La ubicación seleccionada no contiene texto.',
  passage_too_long:'El pasaje seleccionado es demasiado extenso.',
  incompatible_coverage_use:'El tipo de fuente no permite respaldar esa afirmación de la forma propuesta.',
  quote_not_literal_in_candidate:'La cita propuesta no coincide con el texto de la fuente.',
  invalid_evidence_contract:'La evaluación no cumplió las comprobaciones de respaldo.',
};
const codes={
  provider_authentication:'El proveedor rechazó la configuración de acceso.',
  provider_rate_limit:'El proveedor alcanzó un límite de uso.',
  provider_timeout:'El proveedor tardó demasiado en responder.',
  provider_connection:'No se pudo completar la conexión con el proveedor.',
  provider_error:'El proveedor no pudo completar la evaluación.',
  invalid_response_schema:'La IA devolvió una evaluación con un formato no válido.',
  incomplete_response:'La evaluación de la IA quedó incompleta.',
};

export function failedRequests(mapping,requestIds=null){
  return (mapping?.results||[]).filter(r=>r.status==='error'&&(!requestIds||requestIds.has(r.request_id)));
}

export function failedDrafts(drafts,requestIds=null){
  return (drafts?.results||[]).filter(r=>(r.status==='error'||Boolean(r.error))&&(!requestIds||requestIds.has(r.request_id)));
}

export function hasCompleteMapping(mapping,requestIds=null){
  const results=mapping?.results||[];
  if(!requestIds)return results.length>0;
  if(results.length!==requestIds.size)return false;
  const seen=new Set(results.map(r=>r.request_id));
  return seen.size===requestIds.size&&[...requestIds].every(id=>seen.has(id));
}

export function retryFailedAction(mapping,running,{drafts=null,fiaga=false,requestIds=null}={}){
  if(running||mapping?.status==='running'||mapping?.stale)return '';
  const sourceCount=failedRequests(mapping,requestIds).length;
  const collections=fiaga?'':'<button data-action="live-collections">Fuentes de consulta</button>';
  if(sourceCount){
    const complete=hasCompleteMapping(mapping,requestIds);
    const action=complete?'live-retry-failed':'live-resume';
    const label=complete?(sourceCount===1?'Reintentar la solicitud con error':`Reintentar las ${sourceCount} solicitudes con error`):'Continuar análisis y reintentar';
    return `<section class="pre-draft-notice source-retry" role="status"><div class="source-retry-copy"><strong>${sourceCount===1?'1 solicitud no pudo analizarse':`${sourceCount} solicitudes no pudieron analizarse`}</strong><p>Se conservan los análisis terminados. Estos errores se corrigen en el análisis; no requieren una confirmación tuya.</p></div><button type="button" class="primary" data-action="${action}">${label}</button>${collections}</section>`;
  }
  if(drafts&&drafts.status!=='running'&&!drafts.stale){
    const draftCount=failedDrafts(drafts,requestIds).length;
    if(draftCount){
      const label=draftCount===1?'Reintentar la solicitud con error':`Reintentar las ${draftCount} solicitudes con error`;
      return `<section class="pre-draft-notice source-retry" role="status"><div class="source-retry-copy"><strong>${draftCount===1?'1 solicitud no pudo prepararse':`${draftCount} solicitudes no pudieron prepararse`}</strong><p>Se conservan los análisis y borradores terminados; reintentar no repite las solicitudes ya preparadas.</p></div><button type="button" class="primary" data-action="live-resume">${label}</button></section>`;
    }
    if(drafts.status==='failed'){
      return '<section class="pre-draft-notice source-retry" role="status"><div class="source-retry-copy"><strong>No se pudo completar la preparación</strong><p>Se conserva el avance guardado; reintentar no repite las solicitudes ya preparadas.</p></div><button type="button" class="primary" data-action="live-resume">Reintentar preparación</button></section>';
    }
  }
  return '';
}

export function analysisErrorDetail(finding){
  if(finding?.status!=='error')return '';
  const d=finding.analysis_diagnostic;
  const errors=d?.errors||[];
  return `<details class="pending-disclosure"><summary>Por qué falló este análisis</summary><p>${esc(finding.summary||'No se pudo completar la evaluación.')}</p>${d?.code&&codes[d.code]?`<p>${esc(codes[d.code])}</p>`:''}${d?.attempts?`<p>Intentos de evaluación: ${esc(d.attempts)}.</p>`:''}${errors.length?`<ul>${errors.map(e=>`<li>${esc(reasons[e.reason]||'La evaluación requiere corregir sus referencias.')}${Number.isInteger(e.line_start)&&Number.isInteger(e.line_end)?` Líneas del fragmento: ${esc(e.line_start)}–${esc(e.line_end)}${Number.isInteger(e.line_count)?` (contiene ${esc(e.line_count)} líneas)`:''}.`:''}</li>`).join('')}</ul>`:''}<p class="library-note">${d?'El diagnóstico quedó guardado para revisar este intento.':'Este intento anterior solo conserva el mensaje del error. El próximo guardará un diagnóstico detallado.'}</p></details>`;
}
