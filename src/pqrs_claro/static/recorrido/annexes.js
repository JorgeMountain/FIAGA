import {esc} from './views.js';

const maxFiles=20;
const maxBytes=200*1024*1024;
const kinds=new Map([
  ['original','Documento original'],['report','Informe'],['budget','Presupuesto'],
  ['table','Tabla'],['secop','Excel SECOP II para entrega'],['contribution','Aporte de trámite'],
]);
const format=new Intl.NumberFormat('es-CO',{maximumFractionDigits:1});
const bytes=item=>Number.isSafeInteger(item?.size)&&item.size>=0?item.size:0;
const point=label=>/^\d+(?:\.\d+)*\.?$/.test(label)?`Punto ${label}`:label;
const size=value=>value<1024?`${value} B`:value<1024*1024?`${format.format(value/1024)} KiB`:`${format.format(value/1024/1024)} MiB`;

export function caseDownload(url,caseId){
  if(typeof url!=='string'||!url.startsWith('/api/')||/[\\\s]/.test(url))return '';
  const parsed=new URL(url,'https://fiaga.invalid');
  if(parsed.pathname!==url.split(/[?#]/)[0])return '';
  if(caseId){
    if(parsed.pathname.startsWith('/api/cases/')&&!parsed.pathname.startsWith(`/api/cases/${encodeURIComponent(caseId)}/`))return '';
    if(parsed.searchParams.getAll('case_id').some(id=>id!==caseId))return '';
  }
  return url;
}

export function annexSummary(ids,notices=[]){
  const count=ids.length;
  const note=notices.length?` · ${notices.length} ${notices.length===1?'aviso':'avisos'}`:'';
  return `${count} ${count===1?'seleccionado':'seleccionados'}${note}`;
}

function selectionInfo(options,ids){
  const selected=new Set(ids);
  const available=options.filter(item=>selected.has(item.source_id));
  const total=available.reduce((sum,item)=>sum+bytes(item),0);
  const missing=available.length<selected.size;
  const exceeded=selected.size>maxFiles||total>maxBytes;
  const message=missing?'Hay archivos que dejaron de estar disponibles. Desmárcalos para continuar.':
    exceeded?'La selección supera el límite del paquete. Retira algún archivo.':
    `${selected.size} de ${maxFiles} archivos · ${size(total)} de 200 MiB`;
  const numbers=new Map(ids.map((id,i)=>[id,i+1]));
  return {selected,numbers,total,message,invalid:missing||exceeded};
}

function unavailable(item,info){
  return !info.selected.has(item.source_id)&&
    (item.unavailable||info.selected.size>=maxFiles||info.total+bytes(item)>maxBytes);
}

function optionMarkup(item,info,{readOnly,pool,caseId,office}){
  const {source_id:id,title,filename,suggested,labels,reason,kind}=item;
  const checked=info.selected.has(id);
  const name=title||filename||'Archivo sin título';
  const tags=[kinds.get(kind),suggested&&!readOnly&&'Sugerido',...(Array.isArray(labels)?labels.map(point):[])].filter(Boolean);
  const meta=[filename&&filename!==name&&filename,Number.isSafeInteger(item.size)&&size(bytes(item))].filter(Boolean);
  const download=pool&&!item.unavailable
    ?caseDownload(`/api/cases/${encodeURIComponent(caseId)}/pool/annexes/${encodeURIComponent(id)}`,caseId)
    :caseDownload(item.download_url,caseId);
  const tag=readOnly?'div':'label';
  return `<li class="annex-item">
    <${tag} class="annex-choice">${readOnly?'':`<input type="checkbox" data-attachment="${esc(id)}"${office?` id="office-attachment-${esc(id)}"`:''}${checked?' checked':''}${unavailable(item,info)?' disabled':''}>`}
      <span class="annex-description">
        <strong><span data-annex-number>${checked?`Anexo ${info.numbers.get(id)} · `:''}</span>${esc(name)}</strong>
        ${meta.length?`<span class="annex-file">${esc(meta.join(' · '))}</span>`:''}
        ${tags.length?`<span class="annex-labels">${tags.map(label=>`<span>${esc(label)}</span>`).join('')}</span>`:''}
        ${reason&&!readOnly?`<span>${esc(reason)}</span>`:''}
      </span>
    </${tag}>
    ${download?`<a href="${esc(download)}" download aria-label="Descargar ${esc(filename||name)}">Descargar ${kind==='secop'?'Excel para entrega':'archivo'}</a>`:''}
  </li>`;
}

export function annexMarkup(data,ids,{readOnly=false,pool=false,office=false,caseId}={}){
  const options=data.attachment_options||[];
  const notices=readOnly?[]:data.annex_notices||[];
  const info=selectionInfo(options,ids);
  const rows=readOnly?options.filter(item=>info.selected.has(item.source_id)):[...options];
  // Los ya elegidos siguen el orden del oficio. El resto conserva el orden de los puntos.
  const position=item=>info.numbers.get(item.source_id)??(item.suggested?maxFiles+1:maxFiles+2);
  rows.sort((a,b)=>position(a)-position(b));
  for(const id of info.selected){
    if(!options.some(item=>item.source_id===id)){
      rows.push({source_id:id,title:'Archivo seleccionado que ya no está disponible',unavailable:true});
    }
  }
  return `<div class="annex-manager">
    ${readOnly?'':'<p>Revisa las sugerencias. Solo se incluirán en el paquete los archivos marcados.</p>'}
    ${notices.length?`<div class="annex-notices"><strong>Por revisar</strong><ul>${notices.map(note=>
      `<li>${note.label?`<b>${esc(point(note.label))}</b> · `:''}${esc(note.message)}</li>`).join('')}</ul></div>`:''}
    ${readOnly?'':`<p role="status" data-annex-total>${info.message}</p>`}
    ${rows.some(item=>item.kind==='secop')&&!readOnly?'<p class="annex-explainer">El Excel para entrega es distinto del Excel de trabajo de Fuentes. La hoja «Revisión IA» es de uso interno.</p>':''}
    ${rows.length?`<ul class="annex-list">${rows.map(item=>optionMarkup(item,info,{readOnly,pool,caseId,office})).join('')}</ul>`:
      `<p>${readOnly?'No se incluyeron anexos.':'No hay archivos disponibles para anexar.'}</p>`}
  </div>`;
}

// Conserva el orden guardado, incluso al editar otra casilla o retirar una fuente que ya no existe.
export function toggleAttachment(ids,input){
  const selected=new Set(ids);
  if(input.checked)selected.add(input.dataset.attachment);
  else selected.delete(input.dataset.attachment);
  return [...selected];
}

export function syncAnnexes(root,data,ids,locked=false){
  const options=data.attachment_options||[];
  const info=selectionInfo(options,ids);
  const available=new Map(options.map(option=>[option.source_id,option]));
  for(const input of root.querySelectorAll('[data-attachment]')){
    const id=input.dataset.attachment;
    input.checked=info.selected.has(id);
    const number=input.closest?.('.annex-choice')?.querySelector('[data-annex-number]');
    if(number)number.textContent=input.checked?`Anexo ${info.numbers.get(id)} · `:'';

    input.disabled=locked||unavailable(available.get(id)||{source_id:id,unavailable:true},info);
  }
  const summary=root.querySelector('[data-annex-summary]');
  const text=annexSummary(ids,data.annex_notices);
  if(summary&&summary.textContent!==text)summary.textContent=text;
  const total=root.querySelector('[data-annex-total]');
  if(total&&total.textContent!==info.message)total.textContent=info.message;
  return !info.invalid;
}
