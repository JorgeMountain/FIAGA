import {annexMarkup,annexSummary,caseDownload,syncAnnexes,toggleAttachment} from './annexes.js';
import {esc} from './views.js';

// Use the same source IDs, order and size limits as the complete annex picker.
export function contributionOptions(options, requestId, caseId) {
  const files = options.filter(item => item.kind === 'contribution' && item.request_ids?.includes(requestId));
  return files.map(item => {
    const name = esc(item.filename || item.title);
    const duplicate = files.some(other => other !== item && other.filename === item.filename);
    const url = duplicate && caseDownload(item.download_url, caseId);
    return `<div class="integration-option">
      <label><input type="checkbox" data-attachment="${esc(item.source_id)}"> Incluir ${name} como anexo</label>
      ${url ? `<a href="${esc(url)}" download>Verificar archivo</a>` : ''}
    </div>`;
  }).join('');
}

const editable=stage=>stage==='initial_review'||stage==='final_review';
const visible=(detail,actor)=>!detail.scope_revoked&&(detail.stage==='approved'
  ? Boolean(detail.document_zip_url) : actor==='admin'&&editable(detail.stage));

export function poolAnnexPanel(detail,actor){
  const approved=detail.stage==='approved';
  if(!visible(detail,actor))return '';
  return `<section class="panel panel-body pool-annexes" data-pool-annexes aria-label="Anexos del oficio">
    <h2>${approved?'Anexos del paquete':'Anexos del oficio'}</h2>
    <div data-annex-content></div>
    <p data-annex-status role="status">Consultando anexos…</p>
  </section>`;
}

export function bindPoolAnnexes(workspace,detail,actor,api,onSaved){
  const panel=workspace.querySelector('[data-pool-annexes]');
  if(!panel||!visible(detail,actor))return null;
  const content=panel.querySelector('[data-annex-content]');
  const status=panel.querySelector('[data-annex-status]');
  const path=`/api/cases/${encodeURIComponent(detail.case_id)}/pool/annexes`;
  const readOnly=actor!=='admin'||!editable(detail.stage);
  const review=detail.stage==='final_review' && workspace.querySelector('[data-integration]');
  const quick=review && review.querySelector('[data-quick-actions]');
  const loading=review && review.querySelector('[data-quick-load]');
  const approve=review && review.querySelector('[data-command="approve"]:not(:disabled)');
  let data,ids,save,reset,revision=detail.revision;
  const state={changed:false,saving:false,needsConfirmation:false};
  state.focus=()=>{
    const disclosure=content.querySelector('details');
    if(disclosure)disclosure.open=true;
    (save?.disabled ? reset : save)?.focus();
    panel.scrollIntoView({block:'start'});
  };
  function sync(){
    const saved=data.attachment_source_ids;
    state.changed=saved.length!==ids.length||ids.some((id,index)=>saved[index]!==id);
    const valid=syncAnnexes(content,data,ids,state.saving);
    save.disabled=state.saving||(!state.changed&&!state.needsConfirmation)||!valid;
    save.textContent=state.needsConfirmation?'Confirmar y guardar anexos':'Guardar anexos';
    reset.disabled=state.saving||!state.changed;
    status.textContent=state.saving?'Guardando anexos…':state.needsConfirmation?
      'Un anexo cambió o dejó de estar disponible. Revisa y confirma la selección actual, incluso si decides no incluir archivos.':
      state.changed?'Selección sin guardar.':'';
    if(quick){
      syncAnnexes(review,data,ids,state.saving);
      quick.hidden=!state.changed && !state.needsConfirmation;
      if(approve)approve.disabled=state.changed||state.needsConfirmation||state.saving;
      quick.querySelector('[data-quick-save]').disabled=save.disabled;
      quick.querySelector('[data-quick-save]').textContent=save.textContent;
      quick.querySelector('[data-quick-reset]').disabled=reset.disabled;
      quick.querySelector('[data-quick-status]').textContent=valid ? status.textContent : content.querySelector('[data-annex-total]')?.textContent;
    }
  }
  async function persist(){
    if(save.disabled||state.saving)return;
    state.saving=true;
    sync();
    try{
      const updated=await api(path,{actor_id:'admin',revision:data.revision,attachment_source_ids:ids},'PUT');
      if(!panel.isConnected)return;
      if(updated.case_id!==detail.case_id||updated.stage!==detail.stage)throw new Error('El expediente cambió. Actualiza la página.');
      revision=updated.revision;
      state.needsConfirmation=false;
      state.changed=false;
      onSaved(updated);
      await load(true);
    }catch(error){
      state.saving=false;
      if(panel.isConnected){
        sync();
        status.textContent=error.status===409?'El expediente cambió. La selección se conserva aquí. Actualiza antes de volver a guardar.':error.message;
        if(quick)quick.querySelector('[data-quick-status]').textContent=status.textContent;
      }
    }
  }
  function unavailable(message){
    status.textContent=message;
    if(!loading)return;
    loading.hidden=false;
    loading.querySelector('[role=status]').textContent=message;
    loading.querySelector('button').hidden=false;
    loading.querySelector('button').onclick=()=>load();
  }
  async function load(afterSave=false){
    content.replaceChildren();
    content.onchange=null;
    if(quick){
      if(approve)approve.disabled=true;
      loading.hidden=false;
      loading.querySelector('button').hidden=true;
      loading.querySelector('[role=status]').textContent='Consultando anexos…';
      quick.hidden=true;
      review.onchange=null;
      for(const slot of review.querySelectorAll('[data-quick-annex]'))slot.replaceChildren();
    }
    status.textContent='Consultando anexos…';
    try{
      data=await api(path);
      if(!panel.isConnected)return;
      if(data.revision!==revision||data.stage!==detail.stage){
        unavailable('El expediente cambió. Actualiza la página para revisar los anexos vigentes.');
        return;
      }
      ids=[...data.attachment_source_ids];
      content.innerHTML=`<details open><summary><span data-annex-summary>${annexSummary(ids,readOnly?[]:data.annex_notices)}</span></summary>
        ${annexMarkup(data,ids,{caseId:detail.case_id,pool:true,readOnly})}
        ${readOnly?'':'<div class="actions"><button type="button" data-annex-save class="primary">Guardar anexos</button><button type="button" data-annex-reset>Deshacer selección</button></div>'}
      </details>`;
      status.textContent='';
      if(readOnly)return;
      state.needsConfirmation=data.needs_confirmation===true;
      save=content.querySelector('[data-annex-save]');
      reset=content.querySelector('[data-annex-reset]');
      save.onclick=persist;
      reset.onclick=()=>{ids=[...data.attachment_source_ids];sync();};
      content.onchange=event=>{
        if(!event.target.matches('[data-attachment]')||state.saving)return;
        ids=toggleAttachment(ids,event.target);
        sync();
      };
      if(quick){
        loading.hidden=true;
        for(const slot of review.querySelectorAll('[data-quick-annex]')){
          slot.innerHTML=contributionOptions(data.attachment_options||[],slot.dataset.quickAnnex,detail.case_id);
        }
        review.onchange=content.onchange;
        quick.querySelector('[data-quick-save]').onclick=persist;
        quick.querySelector('[data-quick-reset]').onclick=reset.onclick;
      }
      state.saving=false;
      sync();
      if(afterSave&&!state.needsConfirmation)status.textContent='Anexos guardados. Se actualizó el borrador.';
    }catch(error){
      if(!panel.isConnected)return;
      unavailable(error.message);
      content.innerHTML='<button type="button">Volver a consultar anexos</button>';
      content.querySelector('button').onclick=()=>load();
    }finally{
      state.saving=false;
    }
  }
  void load();
  return state;
}
