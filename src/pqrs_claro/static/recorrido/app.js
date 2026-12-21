import {receiveDocument} from './receipt-flow.js';
import {bindWorkActivity} from './work-activity.js';
import {renderManagementTimes} from './management-times.js';
import {actor,request as managementRequest,useFiagaAdministrator} from './management-ui.js?v=phase2';
import {adminReviewUrl, enableAdminReview, fiagaProfile, mountAnalysisFrame} from './fiaga-admin-review.js';
import {useAdminReviewerName} from './session-actor.js';
import {createGmail} from './gmail-inbox.js?v=receipt-choice';
import {createEvidenceUpload} from './evidence-upload.js';
import {createLibrary} from './library.js?v=pending-clarity2';
import {createLive} from './live.js?v=approval-progress1';
import {createCaseBrowser} from './case-browser.js?v=receipt-choice';
import {createPreanalysis} from './preanalysis.js?v=stage-progress1';
import {confirmScope,reopenScope,recordDecision,rejectionForm,scopeStatement} from './quick-confirmation.js';
import {bindSplitPane,focusRequest} from './split-pane.js?v=20260911-scroll';
import {setWorkspaceSection,selectWorkspaceInbox,syncWorkspaceQueue,workspaceHelp} from './workspace-menu.js?v=management-times1';
import {bindOriginal,focusOriginal} from './original-viewer.js?v=20260911-scroll';
import {esc, understanding, responses, office, sourcesView, blocked, paragraphs} from './views.js';
const view=document.querySelector('#view'), drawer=document.querySelector('#drawer'), body=document.querySelector('#drawer-body');
const entryView=new URLSearchParams(location.search).get('view');
const adminReview = entryView==='revision-fiaga';
if(!new URLSearchParams(location.search).get('case'))document.querySelector('.prototype').textContent='Petición de demostración · para trabajar con un documento real, usa «Cargar petición» o «Mis expedientes».';
let homeVisible=false;
let data, state={step:1,scenario:'ready',edits:{},confirm:false,approved:false}, busy=false, opener, timer;
const notice=message=>{clearTimeout(timer);document.querySelector('#notice').textContent=message;timer=setTimeout(()=>document.querySelector('#notice').textContent='',4500);};
const workActivity=bindWorkActivity({view,actor,notice});
function openGeneral(title,html){open(title,html);workActivity.setGeneralDrawer(true);}
const library=createLibrary({open:openGeneral,close:()=>drawer.close(),notice});
const evidence=createEvidenceUpload({open,close:()=>drawer.close(),render:()=>render(),notice,getData:()=>data,changed:dirty=>{state.evidenceDirty=dirty;if(dirty)invalidate();}});
let releaseSplitPane=()=>{};
const live=createLive({open,close:()=>drawer.close(),notice,releaseDemo:()=>releaseSplitPane(),showMail:id=>gmail.showCase(id),onBrowse:showCases,onPreanalysis:showSavedPreanalysis,onPreanalysisNavigation:(markup,nav)=>preanalysis.updateNavigation(markup,nav),onWorkCase:workActivity.setCase,onFiagaHandoff:adminReview ? handoffReviewedDraft : null});
const preanalysis=createPreanalysis({container:view,notice,onWorkCase:workActivity.setCase,onBack:showCases,onStarted:async id=>{preanalysis.leave();showWorkspace();homeVisible=false;history.replaceState(null,'',adminReview ? adminReviewUrl(id,1) : location.pathname+'?case='+encodeURIComponent(id));await live.select(id);}});
async function handoffReviewedDraft(id, work, contentHash) {
  const path='/api/cases/'+encodeURIComponent(id)+'/pool';
  const state=await managementRequest(path);
  if(state.stage==='admin_review'){
    const workspace=await managementRequest('/api/cases/'+encodeURIComponent(id)+'/office/workspace');
    if(workspace.revision!==work.revision)throw new Error('El borrador cambió en otra ventana. Vuelve a cargarlo para revisar la versión guardada.');
    await managementRequest(path+'/import-review',{actor_id:'admin',revision:state.revision,workspace_revision:work.revision,content_hash:contentHash});
  }
  location.replace('/?expediente='+encodeURIComponent(id)+'#faltantes');
}
async function uploadToPool(file,metadata){
  const body=new FormData();body.set('file',file);for(const [key,value] of Object.entries(metadata))if(value)body.set(key,value);
  const response=await fetch('/api/cases',{method:'POST',body});let result=null;try{result=await response.json();}catch{result=null;}
  if(!response.ok||!result)throw new Error(typeof result?.detail==='string'?result.detail:'Revisa los datos del expediente.');return result;
}
async function openReceivedCase(id){
  const current=await managementRequest('/api/cases/'+encodeURIComponent(id));
  const parameter=current.receipt?.workflow==='fiaga'?'expediente':'case';
  location.assign('/?'+new URLSearchParams({[parameter]:id}));
}
const gmail=createGmail({getManager:actor,open,close:()=>drawer.close(),notice,onOpenCase:openReceivedCase,onReceive:async(id,context)=>{
  if(context.mode==='analyze'&&!context.duplicate&&!context.linked)await receiveDocument({caseId:id},{mode:'analyze',manager:context.manager,request:managementRequest});
  if(!caseBrowser.visible())await showCases();
  await caseBrowser.received(id,context.mode==='analyze'&&!context.duplicate&&!context.linked?'analyze':'save');
}});
const caseBrowser=createCaseBrowser({container:view,open,close:()=>drawer.close(),notice,upload:uploadToPool,gmail:()=>gmail.show(),onSelect:openCase,onQueueChange:syncWorkspaceQueue,onViewChange:section=>{
  selectWorkspaceInbox(section);
  if(caseBrowser.visible())history.replaceState(null,'',location.pathname+'?view=cases&section='+encodeURIComponent(section));
}});

async function showSavedPreanalysis(current,navigation,progress){
  homeVisible=true;releaseSplitPane();
  document.body.classList.remove('expediente-page');document.body.classList.add('inbox-page');
  document.querySelector('.steps').hidden=true;document.querySelector('.prototype').hidden=true;
  setWorkspaceSection('live-open');
  history.replaceState(null,'',adminReview ? adminReviewUrl(current.id,0) : location.pathname+'?case='+encodeURIComponent(current.id)+'&view=preanalysis');
  await preanalysis.show(current,{readOnly:true,navigation,progress,onStage:step=>{
    preanalysis.leave();homeVisible=false;showWorkspace();return live.resume(step);
  }});
}

async function openCase(id,options={},caseRecord){
  if(preanalysis.busy())return;
  const current=caseRecord||await managementRequest('/api/cases/'+encodeURIComponent(id));
  if(current.receipt?.workflow==='fiaga'&&!adminReview){
    location.replace('/?'+new URLSearchParams({expediente:id}));return;
  }
  if(!current.identification&&['uploaded','error'].includes(current.status)&&current.management?.owner_id){
    if(live.active()&&live.leave()===false)return;homeVisible=true;releaseSplitPane();
    document.body.classList.add('inbox-page');document.querySelector('.steps').hidden=true;document.querySelector('.prototype').hidden=true;
    setWorkspaceSection('live-open');history.replaceState(null,'',adminReview ? adminReviewUrl(id,0) : location.pathname+'?case='+encodeURIComponent(id)+'&view=preanalysis');
    await preanalysis.show(current);return;
  }
  const params=new URLSearchParams(location.search);
  const viewPreanalysis=params.get('view')==='preanalysis'||adminReview&&params.get('step')==='0';
  preanalysis.leave();showWorkspace();homeVisible=false;await live.select(id,{...options,viewPreanalysis,caseRecord:current});
}

function showInboxSection(section){
  if(caseBrowser.visible()){
    if(!caseBrowser.navigate(section))notice('Espera a que termine la recepción del documento.');
    return;
  }
  return showCases({section});
}
document.querySelectorAll('[data-workspace-section]').forEach(button=>button.onclick=()=>showInboxSection(button.dataset.workspaceSection));
document.querySelector('#workspace-inbox').onclick=()=>showInboxSection('mine');
function showWorkspace(){document.body.classList.remove('inbox-page');document.querySelector('.steps').hidden=false;document.querySelector('.prototype').hidden=false;}
function showCases(options={}){
  if(adminReview){location.assign('/#expedientes');return;}
  if(preanalysis.busy()){notice('Espera a que se confirme el inicio del análisis.');return;}
  if(caseBrowser.busy()){notice('Espera a que termine la recepción del documento.');return;}
  if(live.leave()===false)return;preanalysis.leave();document.body.classList.add('inbox-page');setWorkspaceSection('live-open');releaseSplitPane();homeVisible=true;if(drawer.open)drawer.close();
  document.querySelector('.steps').hidden=true;document.querySelector('.prototype').hidden=true;
  document.querySelector('.demo-badge').textContent='Gestión de Peticiones';document.querySelector('.prototype-status').textContent='Bandeja de PQRS';
  document.querySelector('#case').classList.remove('active');
  history.replaceState(null,'',location.pathname+'?view=cases');window.scrollTo(0,0);
  return caseBrowser.show(options);
}
async function showHome(){
  if(!caseBrowser.visible())await showCases();
  if(caseBrowser.visible()){caseBrowser.showPanel('receipt');setWorkspaceSection('live-new');}
}

function showManagementTimes(){
  if(preanalysis.busy()||caseBrowser.busy()){notice('Espera a que termine la operación en curso.');return;}
  if(live.leave()===false)return;
  preanalysis.leave();releaseSplitPane();homeVisible=true;
  if(drawer.open)drawer.close();
  document.body.classList.remove('expediente-page');
  document.body.classList.add('inbox-page');
  document.querySelector('.steps').hidden=true;document.querySelector('.prototype').hidden=true;
  document.querySelector('#case').classList.remove('active');
  setWorkspaceSection('workspace-times');
  history.replaceState(null,'',location.pathname+'?view=times');
  window.scrollTo(0,0);
  return renderManagementTimes(view,{beforeRead:workActivity.flush});
}
document.querySelector('#workspace-times').onclick=showManagementTimes;

document.querySelector('#live-new').onclick=showHome;
document.querySelector('#workspace-help').onclick=()=>{openGeneral('Ayuda del espacio de trabajo',workspaceHelp);drawer.querySelector('.eyebrow').textContent='GUÍA DE NAVEGACIÓN';};
document.querySelector('#home-logo').onclick=event=>{
  if(entryView==='library' || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey)return;
  event.preventDefault();showCases();
};
function render(focus=false){
  if(live.active()||homeVisible)return;
  releaseSplitPane();
  view.innerHTML=state.step===1?understanding(data,state):state.step===2?responses(data,state):office(data,state);
  document.querySelectorAll('[data-step]').forEach(b=>{if(+b.dataset.step===state.step)b.setAttribute('aria-current','step');else b.removeAttribute('aria-current');b.disabled=busy;});
  if(state.step===1)bindOriginal(state,page=>{state.originalPage=page;render();focusOriginal();});
  releaseSplitPane=bindSplitPane();
  document.querySelectorAll('[data-live-evidence]').forEach(node=>node.innerHTML=evidence.panel(node.dataset.liveEvidence));
  evidence.decorate();
  const scenario=document.querySelector('#scenario');
  if(scenario){scenario.value=state.scenario;scenario.addEventListener('change',()=>{state.scenario=scenario.value;state.scopeDecision=null;invalidate();render();document.querySelector('#scenario').focus();});}
  document.querySelector('#confirm')?.addEventListener('change',e=>{state.confirm=e.target.checked;document.querySelector('#approve').disabled=!state.confirm||blocked(state);});
  document.querySelector('#approve')?.addEventListener('click',()=>{if(state.confirm&&!blocked(state)){state.approved=true;render();notice('Revisión de prueba confirmada.');}});
  if(focus){document.querySelector('#main').focus();window.scrollTo(0,0);}
}
function invalidate(){state.confirm=false;state.approved=false;}
function go(step){if(busy)return;setWorkspaceSection('case');homeVisible=false;showWorkspace();state.step=step;render(true);}
function open(title,html,{eyebrow}={}){const wasOpen=drawer.open;delete drawer.dataset.initialHistory;drawer.classList.remove('petition-upload-window','cases-delete-window');if(!wasOpen)opener=document.activeElement;drawer.querySelector('.eyebrow').textContent=eyebrow||(html.includes('id="gmail-panel"')?'PETICIONES POR CORREO':'CONTEXTO DE LA RESPUESTA');document.querySelector('#drawer-title').textContent=title;body.innerHTML=html;if(!wasOpen)drawer.showModal();else document.querySelector('#drawer-title')?.focus?.();}
drawer.addEventListener('close',()=>{if(opener?.isConnected&&opener.getClientRects().length)opener.focus();else if(opener?.closest('#workspace-menu'))document.querySelector('#workspace-toggle').focus();else document.querySelector('#main').focus();});
drawer.addEventListener('close',()=>{if(!drawer.open)workActivity.setGeneralDrawer(false);});
document.querySelector('#close').addEventListener('click',()=>drawer.close());
document.querySelectorAll('[data-step]').forEach(b=>b.addEventListener('click',()=>live.active()?live.go(+b.dataset.step):go(+b.dataset.step)));
document.querySelector('#case').addEventListener('click',()=>{if(live.leave()===false)return;go(1);});
document.querySelector('#reset').addEventListener('click',()=>{if(busy)return;if(live.leave()===false)return;state={step:1,scenario:'ready',edits:{},confirm:false,approved:false,evidenceDirty:state.evidenceDirty};render(true);notice('Maqueta reiniciada.');});
document.querySelector('#library').addEventListener('click',()=>library.show());
async function prepare(retry=false){
  if(retry){
    busy=true;
    const button=view.querySelector('[data-action="retry"]');
    button.disabled=true;button.textContent='Reintentando análisis de prueba…';
    document.querySelector('#scenario').disabled=true;
    await new Promise(r=>setTimeout(r,1200));
    state.scenario='ready';invalidate();busy=false;render();
    notice('Análisis de prueba completado. Las otras respuestas se conservaron.');
    return;
  }
  busy=true;document.querySelectorAll('[data-step]').forEach(b=>b.disabled=true);
  view.innerHTML=`<div class="heading"><div><p class="eyebrow">${retry?'REINTENTO DE PRUEBA':'PREPARACIÓN DE PRUEBA'}</p><h1>${retry?'Revisando este punto':'Preparando las respuestas'}</h1><p class="muted">Reproducción visual con resultados guardados; no se está consultando una IA.</p></div></div><div class="loading" role="status" aria-live="polite"><progress aria-label="Preparación de prueba" max="3" value="0"></progress><ul><li id="progress-text">Localizando antecedentes para cada solicitud…</li></ul></div>`;
  const stages=['Antecedentes localizados. Comprobando su alcance…','Respuestas reunidas con sus fuentes…','Preparación de prueba completada.'];
  for(let i=0;i<3;i++){await new Promise(r=>setTimeout(r,550));document.querySelector('progress').value=i+1;document.querySelector('#progress-text').textContent=stages[i];}
  busy=false;state.step=2;if(retry)state.scenario='ready';render(true);
}
function edit(i){
  open(`Editar respuesta ${i+1}`,`<p>Los cambios se conservan durante esta sesión de la maqueta. Editar deja pendiente la evaluación de esta respuesta.</p><label class="field">Texto de la respuesta<textarea id="edit-text">${esc(paragraphs(data.requests[i],state,i).join('\n\n'))}</textarea></label><div class="dialog-actions"><button id="cancel-edit">Cancelar</button><button class="primary" id="save-edit">Guardar edición de prueba</button></div><p id="edit-error" role="alert"></p>`);
  document.querySelector('#cancel-edit').addEventListener('click',()=>drawer.close());
  document.querySelector('#save-edit').addEventListener('click',()=>{const text=document.querySelector('#edit-text').value.trim();if(!text){document.querySelector('#edit-error').textContent='Escribe una respuesta antes de guardar.';return;}if(text===data.requests[i].paragraphs.map(p=>p.text).join('\n\n'))delete state.edits[i];else state.edits[i]=text;invalidate();drawer.close();render();notice('Edición guardada en la maqueta.');});
}
function rejectScope(){
  if(state.scenario!=='pending'||state.edits[1])return;
  open('El antecedente no aplica',rejectionForm(esc));
  const form=document.querySelector('#scope-rejection-form');
  const reason=document.querySelector('#scope-rejection-reason');
  const detail=document.querySelector('#scope-rejection-detail');
  reason.addEventListener('change',()=>{const needed=['other','contradiction'].includes(reason.value);document.querySelector('#scope-detail-field').hidden=!needed;detail.required=needed;});
  document.querySelector('#scope-rejection-cancel').addEventListener('click',()=>drawer.close());
  form.addEventListener('submit',event=>{
    event.preventDefault();
    if(!form.reportValidity()||state.scenario!=='pending'||state.edits[1])return;
    if(['other','contradiction'].includes(reason.value)&&detail.value.trim().length<10){document.querySelector('#scope-rejection-error').textContent='Describe la diferencia concreta para orientar la revisión.';return;}
    const note=reason.options[reason.selectedIndex].text+(['other','contradiction'].includes(reason.value)?': '+detail.value.trim():'');
    recordDecision(state,data.requests[1],'not_applicable',note);drawer.close();render();notice('Decisión de prueba registrada. La solicitud sigue pendiente de revisión.');
  });
}
view.addEventListener('click',e=>{
  if(live.active())return;
  const b=e.target.closest('[data-action]');if(!b||busy)return;const i=+b.dataset.index;
  switch(b.dataset.action){
    case 'original':state.originalSelection=i;state.originalPage=data.requests[i].original_marks?.[0]?.page || 1;render();focusOriginal();break;
    case 'clear-original':state.originalSelection=null;render();document.querySelector('#original-title').focus();break;
    case 'back-to-question':focusRequest(i);break;
    case 'prepare':prepare();break;
    case 'responses':go(2);break;
    case 'office':go(3);break;
    case 'sources':open(`Fuentes de la respuesta ${i+1}`,`<p class="muted">Pasajes usados en la demo validada. El documento de salida no muestra estas referencias de trabajo.</p>${sourcesView(data.requests[i].sources)}`);break;
    case 'edit':edit(i);break;
    case 'restore':delete state.edits[i];invalidate();render();notice('Respuesta validada restaurada.');break;
    case 'scope-support':open('Respaldo y alcance de la solicitud 2',`<p>${esc(scopeStatement)}</p><p class="muted">Confirma únicamente su aplicación a esta solicitud; no equivale a autenticar el documento ni aprobar el oficio.</p>${sourcesView(data.requests[1].sources)}`);break;
    case 'scope-confirm':if(confirmScope(state,data.requests[1])){render();notice('Aplicación confirmada en la maqueta. Registro de prueba guardado.');}break;
    case 'scope-reject':rejectScope();break;
    case 'scope-reopen':if(reopenScope(state,data.requests[1])){render();notice('Decisión reabierta. El historial se conserva.');}break;
    case 'retry':prepare(true);break;
    case 'missing':if(evidence.isConnected()){evidence.uploadForm(data.requests[1].request_id);break;}open('Aportar el documento solicitado',`<p><strong>Programa de Mecánica de Máquinas · 2019-2</strong></p><p>En el sistema integrado, aquí se adjuntaría el archivo o se registraría a quién solicitarlo. El pendiente seguiría abierto hasta que el documento se lea y se compruebe su relación con esta solicitud.</p><p class="muted">La maqueta no carga archivos ni da este pendiente por resuelto. Puedes volver a «Demo validada» en el selector para continuar probando.</p>`);break;
  }
});
try{
  const params=new URLSearchParams(location.search);
  const selectedCase=params.get('case');
  if(adminReview&&selectedCase){
    const state=await managementRequest('/api/cases/'+encodeURIComponent(selectedCase)+'/pool');
    if(state.stage!=='admin_review'||fiagaProfile()!=='admin'){
      location.replace('/?expediente='+encodeURIComponent(selectedCase));
    }else{
      enableAdminReview(selectedCase);
      useFiagaAdministrator();
      useAdminReviewerName();
      const record=await managementRequest('/api/cases/'+encodeURIComponent(selectedCase));
      mountAnalysisFrame(record,state,notice);
      document.title='Revisión del expediente · FIAGA';
      await openCase(selectedCase,{},record);
    }
  }else if(entryView==='library'){
    document.querySelector('.steps').hidden=true;
    document.querySelector('.prototype').hidden=true;
    document.querySelector('.workspace-rail').hidden=true;
    view.innerHTML='<p><a href="/">Volver al inicio de FIAGA</a></p>';
    const back=document.createElement('a');
    back.href='/';back.textContent='Volver a FIAGA';
    document.querySelector('.inbox-identity').replaceChildren(back);
    await library.show();
  }else{
    const response=await fetch('./data.json');
    if(!response.ok)throw new Error('Snapshot unavailable');
    data=await response.json();
    const restoreUrl=location.href;
    await live.init(false);
    if(selectedCase){
      await caseBrowser.initializeIdentity();
      history.replaceState(null,'',restoreUrl);
      await openCase(selectedCase);
    }else if(entryView==='times'){
      await caseBrowser.initializeIdentity();
      await showManagementTimes();
    }else{
      await showCases({section:params.get('section')});
      await evidence.connect();
    }
  }
}catch{
  view.innerHTML='<div class="error-page" role="alert"><h1>No se pudo abrir la vista</h1><button id="reload">Reintentar</button> <a href="/">Volver a FIAGA</a></div>';
  document.querySelector('#reload').addEventListener('click',()=>location.reload());
}
