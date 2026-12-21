import {esc} from './views.js';
import {documentTarget} from './document-decision.js';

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
    code,tone:'error',label:'Problema de lectura o análisis',shortLabel:'Error de análisis',checkOnly:false,
    help:'Reintenta el análisis para recuperar la información. No necesitas aportar una confirmación.',
    example:'',
  };
  if(code==='fulfillment')return {
    code,tone:'info',label:'Actuación posterior',shortLabel:'Actuación posterior',checkOnly:false,
    help:'Registra el respaldo cuando esta actuación se haya realizado. Puede hacerse después de revisar el contenido.',
    example:'Indica qué se realizó y dónde queda registrado.',
  };
  if(code==='validity')return {
    code,tone:'verify',label:'Verificar vigencia',shortLabel:'Confirmar vigencia',checkOnly:true,
    help:'La norma fue localizada en el catálogo, pero FIAGA no la asume vigente sin revisión humana. Confirma si sigue vigente o si existe una modificación aplicable.',
    example:'Indica qué fuente confirma la vigencia y por qué aplica a esta petición.',
  };
  if(code==='transcription')return {
    code,tone:'ocr',label:'Cotejar texto OCR',shortLabel:'Cotejar OCR',checkOnly:true,
    help:'Este pasaje proviene de un PDF escaneado leído automáticamente (OCR). Compáralo con la imagen original antes de incorporarlo a la respuesta.',
    example:'Indica que contrastaste el texto OCR con la imagen original y confirmaste su exactitud.',
  };
  if(code==='extraction_error')return {
    code,tone:'ocr',label:'Revisar lectura incompleta',shortLabel:'Revisar original',checkOnly:true,
    help:'La lectura automática del archivo quedó incompleta. Abre el original para comprobar el dato antes de responder.',
    example:'Indica qué dato verificaste directamente en el documento original.',
  };
  if(code==='provenance')return {
    code,tone:'verify',label:'Revisar un archivo',shortLabel:'Revisar archivo',checkOnly:true,
    help:'Abre el original y comprueba su procedencia y contenido. Si ya está disponible, no necesitas volver a subirlo.',
    example:'Describe qué comprobaste sobre el origen y el contenido del archivo.',
  };
  if(code==='issued_version')return {
    code,tone:'verify',label:'Identificar la versión',shortLabel:'Confirmar versión',checkOnly:true,
    help:'Consulta el original para distinguir una versión oficial expedida de un documento de trabajo.',
    example:'',
  };
  if(code==='source_identity')return {
    code,tone:'discrepancy',label:'Confirmar identificación',shortLabel:'Confirmar archivo',checkOnly:true,
    help:'Se detectó una diferencia entre el nombre del archivo, la portada o el registro. Confirma si el documento corresponde exactamente al caso solicitado.',
    example:'Explica cómo confirmaste que el documento corresponde al caso y cuál código es el correcto.',
  };
  if(code==='applicability')return {
    code,tone:'verify',label:'Confirmar aplicabilidad',shortLabel:'Confirmar aplicación',checkOnly:true,
    help:'Comprueba si la regla o antecedente encontrado aplica exactamente a la persona, periodo y asunto de esta petición.',
    example:'Indica por qué esta referencia aplica al asunto, persona y periodo solicitados.',
  };
  if(code==='document_search'||p.kind==='document')return {
    code:'document_search',tone:'missing',label:'Aportar un documento',shortLabel:'Falta documento',checkOnly:false,
    help:'Usa un documento disponible o solicita/sube el archivo que permita comprobar este punto.',
    example:'Explica qué parte del documento resuelve lo solicitado.',
  };
  if(code==='fact_confirmation')return {
    code,tone:'discrepancy',label:'Confirmar dato',shortLabel:'Confirmar dato',checkOnly:false,
    help:'Contrasta el dato o discrepancia señalada con la fuente disponible o solicita confirmación a la dependencia responsable.',
    example:'Indica qué información comprobaste en la fuente o con el área responsable y cómo resuelve este punto.',
  };
  return {
    code,tone:'verify',label:'Completar información',shortLabel:'Confirmar punto',checkOnly:false,
    help:'Busca la información en una fuente disponible. Si no está, sube o solicita un documento que la respalde.',
    example:'Indica qué información comprobaste en el fragmento y cómo responde a este punto.',
  };
}

export function summarizePendingList(pending=[],{sourceCount=0,fiaga=false}={}){
  const blocking=(pending||[]).filter(p=>!(p.stage==='fulfillment'&&p.blocks_approval===false));
  const guides=blocking.map(pendingGuidance);
  const uniqueTags=[];
  const seen=new Set();
  for(const g of guides){
    if(seen.has(g.code))continue;
    seen.add(g.code);
    uniqueTags.push({code:g.code,shortLabel:g.shortLabel,label:g.label,tone:g.tone});
  }
  const codes=uniqueTags.map(t=>t.code);
  const single=codes.length===1?codes[0]:null;
  let badge='Revisar pendientes';
  let badgeTone='review';
  if(single==='validity'){badge='Confirmar vigencia';badgeTone='verify';}
  else if(single==='transcription'){badge='Cotejar OCR';badgeTone='ocr';}
  else if(single==='extraction_error'){badge='Revisar original';badgeTone='ocr';}
  else if(single==='provenance'){badge='Revisar archivo';badgeTone='verify';}
  else if(single==='issued_version'){badge='Confirmar versión';badgeTone='verify';}
  else if(single==='source_identity'){badge='Confirmar archivo';badgeTone='discrepancy';}
  else if(single==='applicability'){badge='Confirmar aplicación';badgeTone='verify';}
  else if(single==='fact_confirmation'){badge='Confirmar dato';badgeTone='discrepancy';}
  else if(single==='document_search'){badge='Falta soporte';badgeTone='review';}
  else if(blocking.length>1&&sourceCount>0){badge=`Verificar ${blocking.length} puntos`;badgeTone=guides.every(g=>g.checkOnly)?'verify':'discrepancy';}

  let headline='Revisa los puntos necesarios para preparar esta respuesta.';
  if(sourceCount>0){
    if(single==='validity')headline='Norma encontrada en el catálogo. Falta confirmar si sigue vigente antes de incluirla en la respuesta.';
    else if(single==='transcription')headline='Pasaje encontrado en un PDF escaneado (OCR). Compáralo con la imagen original en el panel derecho.';
    else if(single==='extraction_error')headline='Archivo localizado, pero su lectura automática quedó incompleta. Revisa el original en el panel derecho.';
    else if(single==='provenance'||single==='issued_version')headline='Archivo encontrado. Confirma su procedencia o versión oficial antes de citarlo.';
    else if(single==='source_identity'||single==='fact_confirmation')headline='Respaldo encontrado, pero hay un dato o discrepancia que debes confirmar antes de redactar.';
    else if(single==='applicability')headline='Referencia encontrada. Confirma si aplica exactamente a la persona, periodo y asunto solicitados.';
    else headline=`Encontramos ${sourceCount===1?'1 fuente relacionada':`${sourceCount} fuentes relacionadas`}, pero faltan ${blocking.length} verificaciones puntuales antes de redactar.`;
  }else if(blocking.length){
    headline=single==='document_search'
      ?'No se encontró el documento requerido en las fuentes consultadas. Revisa qué soporte falta aportar.'
      :'No se encontró respaldo completo en las fuentes consultadas. Revisa qué información falta confirmar.';
  }
  const nextStep=fiaga
    ?'Consulta el detalle y el pasaje en el panel derecho. Al confirmar la revisión y continuar al borrador, los pendientes pasan a «Faltantes del borrador» para tramitarlos en la pool.'
    :'Usa «Resolver pendientes» para confirmar con la fuente disponible o subir el soporte faltante.';
  return {blockingCount:blocking.length,badge,badgeTone,headline,tags:uniqueTags,nextStep};
}

export function pendingAction(row,p){
  const target=documentTarget(row,p);
  return target&&p.reason_code==='provenance'?'provenance_reviewed':target&&p.reason_code==='issued_version'?'document_choice':'resolved';
}

export function pendingContext(p){
  const guide=pendingGuidance(p);
  return `<div class="pending-task-context"><span class="pending-kind is-${esc(guide.tone)}">${esc(guide.label)}</span><h3>${esc(p.description)}</h3>${p.why_unresolved?`<div class="pending-gap"><strong>Qué falta comprobar</strong><p>${esc(p.why_unresolved)}</p></div>`:''}<p class="pending-guidance">${esc(guide.help)}</p></div>`;
}
