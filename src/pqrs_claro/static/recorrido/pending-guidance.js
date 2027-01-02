import {esc} from './views.js';
import {documentTarget,pendingSupports} from './document-decision.js';

function plainText(value){
  return String(value||'').normalize('NFD').replace(/[\u0300-\u036f]/g,'').toLowerCase();
}

export function inferReasonCode(p={}){
  if(p.state==='analysis_error')return 'analysis_error';
  if(p.stage==='fulfillment'&&p.blocks_approval===false)return 'fulfillment';
  const text=plainText(p.description||'');
  if(/(?:cotej\w*|contrast\w*|revis\w*).{0,100}(?:ocr|transcripcion)/.test(text))return 'transcription';
  if(p.reason_code&&p.reason_code!=='specific_gap')return p.reason_code;
  if(text.includes('extraccion')||text.includes('completar la lectura'))return 'extraction_error';
  if(text.includes('transcripcion')||/\bocr\b/.test(text))return 'transcription';
  if(text.includes('vigencia'))return 'validity';
  if(/version.{0,40}(expedid|firmad|oficial)|es un borrador/.test(text))return 'issued_version';
  if(/procedencia|quien verifico|registro de verificacion/.test(text))return 'provenance';
  if(/discrepancia|diferencia.{0,50}(identificador|codigo|numero)|portada/.test(text))return 'source_identity';
  if(text.includes('aplicab')||text.includes('asunto, persona y periodo'))return 'applicability';
  return p.kind==='document'?'document_search':'fact_confirmation';
}

// Orienta la acción sin convertir un candidato en un respaldo confirmado.
export function pendingGuidance(p={}){
  const code=inferReasonCode(p);
  if(code==='analysis_error')return {
    code,label:'Problema de lectura o análisis',shortLabel:'Error de análisis',
    actionLabel:'',defaultNote:'',allowNote:false,
    help:'Reintenta el análisis para recuperar la información. No necesitas aportar una confirmación.',
    example:'',
  };
  if(code==='fulfillment')return {
    code,label:'Actuación posterior',shortLabel:'Actuación posterior',
    actionLabel:'',defaultNote:'',allowNote:false,
    help:'Registra el respaldo cuando esta actuación se haya realizado. Puede hacerse después de revisar el contenido.',
    example:'Indica qué se realizó y dónde queda registrado.',
  };
  if(code==='validity')return {
    code,label:'Verificar vigencia',shortLabel:'Confirmar vigencia',
    actionLabel:'Confirmar vigencia',
    defaultNote:'Confirmo tras revisión que esta norma se encuentra vigente y es aplicable a la petición.',
    allowNote:false,
    help:'Confirma si esta disposición sigue vigente y aplica al caso.',
    example:'Indica qué fuente confirma la vigencia y por qué aplica a esta petición.',
  };
  if(code==='transcription')return {
    code,label:'Cotejar texto OCR',shortLabel:'Cotejar OCR',
    actionLabel:'Confirmar OCR',
    defaultNote:'Cotejé la transcripción OCR contra la imagen original del documento y confirmo su exactitud.',
    allowNote:false,
    help:'Compara el texto leído por OCR con la imagen original.',
    example:'Indica que contrastaste el texto OCR con la imagen original.',
  };
  if(code==='extraction_error')return {
    code,label:'Revisar lectura incompleta',shortLabel:'Revisar original',
    actionLabel:'Confirmar original',
    defaultNote:'Verifiqué el contenido directamente en el documento original.',
    allowNote:true,
    help:'Consulta el original para comprobar el dato antes de responder.',
    example:'Indica qué dato verificaste en el original.',
  };
  if(code==='provenance')return {
    code,label:'Revisar un archivo',shortLabel:'Revisar archivo',
    actionLabel:'Confirmar archivo',
    defaultNote:'',
    allowNote:false,
    help:'Abre el original y comprueba su procedencia y contenido.',
    example:'Describe qué comprobaste sobre el origen y el contenido del archivo.',
  };
  if(code==='issued_version')return {
    code,label:'Identificar la versión',shortLabel:'Confirmar versión',
    actionLabel:'Versión expedida',
    defaultNote:'',
    allowNote:false,
    help:'Consulta el original para distinguir una versión expedida de un documento de trabajo.',
    example:'',
  };
  if(code==='source_identity')return {
    code,label:'Confirmar identificación',shortLabel:'Confirmar archivo',
    actionLabel:'Confirmar',
    defaultNote:'Verifiqué el documento original y confirmo que corresponde al asunto consultado.',
    allowNote:true,
    help:'Confirma que el documento y su código corresponden al caso solicitado.',
    example:'Explica cómo confirmaste que el archivo corresponde al caso.',
  };
  if(code==='applicability')return {
    code,label:'Confirmar aplicabilidad',shortLabel:'Confirmar aplicación',
    actionLabel:'Confirmar',
    defaultNote:'Confirmo que esta referencia aplica al asunto, persona y periodo solicitados.',
    allowNote:true,
    help:'Comprueba que la referencia aplica al asunto, persona y periodo preguntados.',
    example:'Indica por qué esta referencia aplica a esta petición.',
  };
  if(code==='document_search'||p.kind==='document')return {
    code:'document_search',label:'Aportar un documento',shortLabel:'Falta soporte',
    actionLabel:'Confirmar documento',
    defaultNote:'Confirmo que el documento disponible corresponde al soporte solicitado.',
    allowNote:true,
    help:'Usa un documento disponible o sube el archivo que permita comprobar este punto.',
    example:'Explica qué parte del documento resuelve lo solicitado.',
  };
  return {
    code:'fact_confirmation',label:'Confirmar dato',shortLabel:'Confirmar dato',
    actionLabel:'Confirmar',
    defaultNote:'Confirmo el dato señalado tras revisar el respaldo documental.',
    allowNote:true,
    help:'Contrasta el dato con la fuente disponible antes de redactar.',
    example:'Indica qué información comprobaste en la fuente y cómo responde a este punto.',
  };
}

export function pendingBadgeLabel(pending=[]){
  const blocking=(pending||[]).filter(p=>!(p.stage==='fulfillment'&&p.blocks_approval===false));
  if(!blocking.length)return 'Revisar pendientes';
  const codes=[...new Set(blocking.map(inferReasonCode))];
  if(codes.length>1)return 'Revisar pendientes';
  return pendingGuidance(blocking[0]).shortLabel||'Revisar pendientes';
}

export function allowsBulkQuickConfirm(p={}){
  if(!p||p.state==='analysis_error'||p.state==='document_missing')return false;
  if(p.stage==='fulfillment'&&p.blocks_approval===false)return false;
  if(p.kind==='document'||p.basis==='contradiction')return false;
  const code=inferReasonCode(p);
  if(['issued_version','provenance','document_search','analysis_error','fulfillment'].includes(code))return false;
  return true;
}

export function quickConfirmSupport(row,finding,p,selectedChunk=null){
  if(!row||row.stale||!p||p.state==='analysis_error')return null;
  if(p.stage==='fulfillment'&&p.blocks_approval===false)return null;
  const code=inferReasonCode(p);
  if(code==='provenance'||code==='issued_version'){
    const target=documentTarget(row,p);
    if(!target)return null;
    if(code==='issued_version'){
      const allowIssued=target.document_status!=='draft'&&!/\bXXX+/i.test(target.title||'');
      return {mode:'issued_version',source:target,allowIssued};
    }
    return {mode:'provenance_reviewed',source:target};
  }
  const available=pendingSupports(row,p);
  const usable=p.kind==='document'?available.filter(s=>s.role==='document'):available;
  if(!usable.length)return null;
  const findingChunkIds=new Set((finding?.supports||[]).map(s=>s.chunk_id).filter(Boolean));
  const findingSourceIds=new Set((finding?.supports||[]).map(s=>s.source_id).filter(Boolean));
  const pick=list=>{
    if(!list.length)return null;
    return list.find(s=>s.chunk_id===selectedChunk)
      ||list.find(s=>findingChunkIds.has(s.chunk_id))
      ||list[0];
  };
  // Si el pendiente identifica pasajes o fuentes concretas, exigir esa correspondencia exacta.
  if(p.linked_chunk_ids?.length){
    const chosen=pick(usable.filter(s=>p.linked_chunk_ids.includes(s.chunk_id)));
    return chosen?{mode:'resolved',source:chosen}:null;
  }
  if(p.linked_source_ids?.length){
    const chosen=pick(usable.filter(s=>p.linked_source_ids.includes(s.source_id)));
    return chosen?{mode:'resolved',source:chosen}:null;
  }
  // Un documento faltante sin vínculo a una fuente del mapa nunca se confirma con otro archivo.
  if(p.kind==='document'||p.state==='document_missing'||code==='document_search'){
    return null;
  }
  let chosen=null;
  if(findingChunkIds.size){
    chosen=pick(usable.filter(s=>findingChunkIds.has(s.chunk_id)));
  }
  if(!chosen&&findingSourceIds.size){
    chosen=pick(usable.filter(s=>findingSourceIds.has(s.source_id)));
  }
  if(!chosen)return null;
  return {mode:'resolved',source:chosen};
}

const _SECOP_SIGNAL=/\b(?:co1\.pccntr|co1\.bdos|co1\.ntc|secop|contrato|convenio|pedido|orden\s+de\s+compra|ascon|ednof|ceset|econ|licitacion|adicion|prorroga|liquidacion|contratista|upme)\b/;

export function suggestsExternalSecop(item,p){
  if(!item||item.stale||!p||p.state==='analysis_error')return false;
  if(p.stage==='fulfillment'&&p.blocks_approval===false)return false;
  const code=inferReasonCode(p);
  if(code==='validity'||code==='transcription')return false;
  const probe=plainText([
    p.description,p.why_unresolved,item.request?.title,item.request?.description,
    ...(item.finding?.supports||[]).slice(0,4).map(s=>s.title),
  ].filter(Boolean).join(' '));
  return _SECOP_SIGNAL.test(probe);
}

export function suggestsExternalSecopForRequest(item){
  if(!item||item.stale)return false;
  const probe=plainText([
    item.request?.title,item.request?.description,
    ...(item.finding?.supports||[]).slice(0,4).flatMap(s=>[s.title,s.quote?.slice(0,300)]),
  ].filter(Boolean).join(' '));
  return _SECOP_SIGNAL.test(probe);
}

export function pendingAction(row,p){
  const target=documentTarget(row,p);
  return target&&p.reason_code==='provenance'?'provenance_reviewed':target&&p.reason_code==='issued_version'?'document_choice':'resolved';
}

export function pendingContext(p){
  const guide=pendingGuidance(p);
  return `<div class="pending-task-context"><span class="pending-kind">${esc(guide.label)}</span><h3>${esc(p.description)}</h3>${p.why_unresolved?`<div class="pending-gap"><strong>Qué falta comprobar</strong><p>${esc(p.why_unresolved)}</p></div>`:''}<p class="pending-guidance">${esc(guide.help)}</p></div>`;
}
