import {supportOptions,supportPicker} from './pending-supports.js?v=pending-guide1';
import {esc} from './views.js';
import {pendingAction,pendingContext,pendingGuidance} from './pending-guidance.js?v=secop-ext2';
export const isLater=p=>p.stage==='fulfillment'&&p.blocks_approval===false;
export const isOpen=p=>!p.resolution||p.resolution.action==='open';
export const when=value=>value?new Intl.DateTimeFormat('es-CO',{dateStyle:'short',timeStyle:'short'}).format(new Date(value)):'';

function informationRequest(row,index) {
  const item=row.information_request;
  if(!item||row.stale||item.revision!==row.revision||item.request_id!==row.request_id)return '';
  const evidence=item.evidence.map(source=>{
    const url='/api/sources/'+encodeURIComponent(source.source_id)+'/original?case_id='+encodeURIComponent(row.case_id);
    const page=source.page?' · '+(source.location_kind==='section'?'sección ':'página ')+esc(source.page):'';
    return `<li><a href="${url}" target="_blank" rel="noopener">${esc(source.title)}${page}</a></li>`;
  });
  return `<details class="pending-inquiry" data-redaction-disclosure="inquiry-${esc(row.request_id)}">
    <summary>Consulta a la dependencia</summary>
    <p>Revisa y copia este borrador interno. FIAGA no lo envía ni adjunta documentos.</p>
    <textarea readonly rows="8" aria-label="Borrador de consulta a la dependencia">${esc(item.text)}</textarea>
    <h4>Aspectos por completar en esta respuesta</h4>
    <ul>${item.questions.map(q=>`<li>${esc(q.affected_claim)}</li>`).join('')}</ul>
    ${evidence.length?`<h4>Fuentes para contrastar</h4><ul>${evidence.join('')}</ul>`:''}
    <p>Cuando llegue el respaldo, FIAGA volverá a evaluar esta petición y conservará tus ediciones. Revisa el resultado antes de aprobar.</p>
    <button type="button" data-action="live-evidence" data-index="${index}">Aportar respuesta de la dependencia</button>
  </details>`;
}

export function pendingCards(row,index) {
  if(!row?.pending?.length)return '';
  const button=(action,p,label,primary=false)=>'<button type="button" class="'+(primary?'primary':'')+'" data-action="live-pending" data-index="'+index+'" data-pending="'+esc(p.id)+'" data-decision="'+action+'">'+label+'</button>';
  const pending=row.pending.filter(isOpen),done=row.pending.filter(p=>!isOpen(p));
  const blocking=pending.filter(p=>p.blocks_approval!==false);
  const render=(p,i)=>{
    const open=isOpen(p),guide=pendingGuidance(p),action=pendingAction(row,p);
    return '<article class="pending-task '+(open?'':'is-done')+'"><div class="pending-task-top"><span class="pending-task-number" aria-hidden="true">'+(open?i+1:'✓')+'</span><span class="pending-kind">'+(open?guide.label:p.resolution.action==='not_applicable'?'No corresponde':'Resuelto')+'</span>'+(isLater(p)?'<span class="pending-optional">Actuación posterior</span>':'')+'</div><h4>'+esc(p.description)+'</h4>'+(open?(p.state==='analysis_error'||isLater(p)?'<p>'+esc(guide.help)+'</p>':'')+(p.why_unresolved?'<details data-redaction-disclosure="pending-'+esc(p.id)+'"><summary>Por qué se necesita</summary><p>'+esc(p.why_unresolved)+'</p></details>':'')+'<div class="pending-task-actions">'+(row.stale?'':p.state==='analysis_error'?'<button type="button" data-action="live-resume" data-retry-analysis="true">Reintentar análisis</button>':button(action,p,action==='provenance_reviewed'||action==='document_choice'?'Revisar archivo':'Resolver punto',true))+'</div>':'<p>'+esc(p.resolution.note)+'</p><small>'+esc(p.resolution.by)+' · '+esc(when(p.resolution.at))+'</small><div class="pending-task-actions">'+button('detail',p,'Ver decisión')+button('open',p,'Reabrir')+'</div>')+'</article>';
  };
  const message=row.stale?'Las fuentes cambiaron. Actualiza la preparación antes de guardar decisiones.':row.pre_draft&&blocking.length?'Resuelve '+(blocking.length===1?'este punto':'estos '+blocking.length+' puntos')+' para que comience la redacción.':row.pre_draft?'Las confirmaciones necesarias están guardadas. La preparación continuará automáticamente.':'Comprueba estos puntos antes de aprobar la respuesta.';
  return '<section class="pending-workspace" aria-label="Pendientes de esta respuesta"><div class="pending-overview"><div><h3>'+(pending.length?'Pendientes por resolver':'Pendientes resueltos')+'</h3><span>'+done.length+' de '+row.pending.length+' resueltos</span></div><progress max="'+row.pending.length+'" value="'+done.length+'" aria-label="Pendientes resueltos"></progress><p>'+message+'</p></div>'+informationRequest(row,index)+pending.map(render).join('')+(done.length?'<details class="pending-completed" data-redaction-disclosure="done-'+esc(row.request_id)+'"><summary>Ver '+done.length+' '+(done.length===1?'punto resuelto':'puntos resueltos')+'</summary>'+done.map(render).join('')+'</details>':'')+'<button class="text-button" data-action="live-pending-history" data-index="'+index+'">Historial de decisiones</button></section>';
}

export function decisionForm(row,p,action,actor) {
  const resolved=action==='resolved',isDocument=p.kind==='document';
  const options=supportOptions(row,p),guide=pendingGuidance(p);
  let content='';
  if(resolved)content='<section class="pending-guide-step"><h3><span>1</span> Elige cómo aportar el respaldo</h3><p class="pending-help">Puedes usar una fuente que ya está disponible o añadir un archivo.</p><button type="button" id="pending-upload" class="pending-upload-choice">Subir un respaldo nuevo</button>'+(!isDocument&&!row.pre_draft?'<button type="button" id="pending-fact" class="text-button">Aportar información comprobada</button>':'')+supportPicker(options)+'</section><section class="pending-guide-step"><h3><span>2</span> Confirma lo que comprobaste</h3><label class="field">Cómo resuelve este punto<textarea id="pending-note" required maxlength="8000" rows="3" placeholder="'+esc(guide.example)+'"></textarea></label></section>';
  else if(action==='not_applicable')content='<div class="pending-gap"><strong>Indica por qué no corresponde</strong><p>Usa esta opción si el punto no aplica a la petición. La falta de respaldo por sí sola no lo hace innecesario.</p></div><label class="field">Motivo<textarea id="pending-note" required maxlength="8000" rows="3" placeholder="Explica por qué este punto no corresponde a lo solicitado."></textarea></label>';
  else content='<p>El punto volverá a aparecer por resolver. La decisión anterior queda en el historial.</p>';
  return {options,html:'<form id="pending-decision-form" class="pending-guided-form">'+pendingContext(p)+content+'<label class="field">Tu nombre<input id="pending-actor" required maxlength="240" autocomplete="name" value="'+esc(actor)+'"></label><div class="pending-form-footer"><p id="pending-error" role="alert"></p><div class="scope-actions dialog-actions"><button type="button" id="pending-cancel">Volver</button><button class="primary" type="submit" '+(resolved&&!options.length?'disabled':'')+'>'+(resolved?'Guardar confirmación':action==='open'?'Reabrir pendiente':'Guardar motivo')+'</button></div><p class="pending-help">'+(row.pre_draft?'Al resolver los puntos necesarios, la redacción continuará automáticamente.':'Se guarda la decisión para la revisión de esta respuesta.')+' El borrador conserva su revisión y aprobación posterior.</p></div>'+(resolved?'<details class="pending-alternative"><summary>Este pendiente no corresponde</summary><p>Explica por qué no aplica a lo solicitado.</p><button type="button" id="pending-not-applicable" class="text-button">Indicar que no corresponde</button></details>':'')+'</form>'};
}

export function factForm(actor) {
  return '<form id="pending-fact-form"><p>Registra un hecho que conoces o comprobaste. Se conserva como aporte atribuido; después podrás seleccionarlo como respaldo de la decisión.</p><label class="field">Información comprobada<textarea name="text" required maxlength="6000" rows="3"></textarea></label><label class="field">Cómo la comprobaste<textarea name="basis" required maxlength="3000" rows="2"></textarea></label><label class="field">Fecha de la comprobación<input name="observed_at" type="date" required></label><label class="field">Tu nombre<input name="author" required maxlength="240" value="'+esc(actor)+'"></label><p id="pending-error" role="alert"></p><div class="scope-actions dialog-actions"><button type="button" id="pending-cancel">Cancelar</button><button type="submit" class="primary">Guardar aporte</button></div></form>';
}
