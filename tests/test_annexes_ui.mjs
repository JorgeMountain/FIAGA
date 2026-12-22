import test from 'node:test';
import assert from 'node:assert/strict';
import {annexMarkup,caseDownload,syncAnnexes} from '../src/pqrs_claro/static/recorrido/annexes.js';
import {bindPoolAnnexes} from '../src/pqrs_claro/static/recorrido/fiaga-annexes.js';
import {draftSettings} from '../src/pqrs_claro/static/recorrido/draft-settings.js';
import {caseView} from '../src/pqrs_claro/static/recorrido/fiaga-case.js';
import {createOffice} from '../src/pqrs_claro/static/office.js';

const detail={case_id:'demo',stage:'initial_review',revision:6,review_imported:true,
  draft:'Borrador',requests:[{id:'P1',text:'Presupuesto',answer:'Respuesta de prueba'}]};
const secop={source_id:'uno',filename:'contratos.xlsx',title:'Contratos',kind:'secop',suggested:true,
  size:4096,reason:'Soporta el listado',labels:['P1','P2'],download_url:'/api/cases/demo/office/annexes/uno'};
const budget={source_id:'dos',filename:'presupuesto.pdf',title:'Presupuesto',size:34,kind:'budget'};
const data={stage:detail.stage,revision:detail.revision,attachment_options:[secop,budget],
  attachment_source_ids:['uno'],annex_notices:[{label:'P3',message:'Falta el informe <final>.'}]};

test('Borrador enlaza los puntos, los faltantes y el Excel de entrega sin remarcar sugerencias',()=>{
  const html=draftSettings({...data,case_id:'demo',metadata:{},attachment_source_ids:[]},'Administrador');
  assert.match(html,/0 seleccionados · 1 aviso/);
  assert.match(html,/Sugerido/);
  assert.match(html,/P1<\/span><span>P2/);
  assert.match(html,/4 KiB/);
  assert.match(html,/Soporta el listado/);
  assert.match(html,/P3<\/b> · Falta el informe &lt;final&gt;/);
  assert.match(html,/Excel SECOP II para entrega/);
  assert.match(html,/hoja «Revisión IA» es de uso interno/);
  assert.match(html,/href="\/api\/cases\/demo\/office\/annexes\/uno"/);
  assert.doesNotMatch(html,/ checked|<final>/);
  const none=draftSettings({...data,metadata:{},attachment_options:[],attachment_source_ids:[]},'Admin');
  assert.match(none,/Falta el informe/);
  assert.match(none,/No hay archivos disponibles/);
});

test('la vista no enlaza destinos externos ni descargas asociadas con otro expediente',()=>{
  for(const url of ['https://fuera.invalid/', '//fuera.invalid/', 'javascript:alert(1)',
    '/api/cases/otro/office/annexes/uno','/api/sources/a/original?case_id=otro','/api/cases/demo/../otro','/api/\\otro']){
    assert.equal(caseDownload(url,'demo'),'');
  }
  const item={...secop,download_url:'javascript:alert(1)',labels:['<punto>'],reason:'<script>',filename:'"><img>'};
  const html=annexMarkup({attachment_options:[item]},[],{caseId:'demo'});
  assert.doesNotMatch(html,/href=|<img>|<punto>|<script>/);
  assert.match(html,/&lt;punto&gt;/);
});

test('los límites de archivos y tamaño permiten desmarcar, corregir o deshacer',()=>{
  const options=Array.from({length:21},(_,i)=>({source_id:String(i),size:1}));
  const inputs=options.map(item=>({dataset:{attachment:item.source_id}}));
  const root={querySelectorAll:()=>inputs,querySelector:()=>null};
  const ids=options.slice(0,20).map(item=>item.source_id);
  syncAnnexes(root,{attachment_options:options},ids);
  assert.equal(inputs[19].disabled,false);
  assert.equal(inputs[20].disabled,true);
  options[0].size=200*1024*1024;
  syncAnnexes(root,{attachment_options:options},['0']);
  assert.equal(inputs[1].disabled,true);
  syncAnnexes(root,{attachment_options:options},[]);
  assert.equal(inputs[1].disabled,false);
  assert.equal(syncAnnexes(root,{attachment_options:[]},['0']),false);
  assert.equal(inputs[0].disabled,false);
  syncAnnexes(root,{attachment_options:[]},[]);
  assert.equal(inputs[0].disabled,true);
});

test('el pool presenta los anexos al administrador y ofrece el ZIP tras la aprobación',()=>{
  for(const stage of ['initial_review','final_review']){
    assert.match(caseView({...detail,stage},'admin',[]),/data-pool-annexes/);
    assert.doesNotMatch(caseView({...detail,stage},'operador',[]),/data-pool-annexes/);
  }
  for(const stage of ['pool','integration'])assert.doesNotMatch(caseView({...detail,stage},'admin',[]),/data-pool-annexes/);
  const approved={...detail,stage:'approved',document_url:'/api/cases/demo/pool/document',
    document_zip_url:'/api/cases/demo/pool/document.zip'};
  assert.match(caseView(approved,'operador',[]),/document\.zip" download>Descargar paquete con anexos/);
  assert.doesNotMatch(caseView({...approved,scope_revoked:true},'admin',[]),/document\.zip|data-pool-annexes/);
  assert.doesNotMatch(caseView({...approved,document_zip_url:null},'admin',[]),/Descargar paquete con anexos/);
  assert.doesNotMatch(caseView({...detail,scope_revoked:true},'admin',[]),/data-pool-annexes/);
});

function poolMock(api,onSaved=()=>{},snapshot=detail,actor='admin'){
  const input={matches:()=>true,dataset:{attachment:'uno'},checked:true};
  const save={},reset={},status={};
  const content={replaceChildren(){},querySelectorAll:()=>[input],
    querySelector:key=>({'[data-annex-save]':save,'[data-annex-reset]':reset}[key])};
  const panel={isConnected:true,querySelector:key=>key==='[data-annex-content]'?content:status};
  const state=bindPoolAnnexes({querySelector:()=>panel},snapshot,actor,api,onSaved);
  return {state,content,save,reset,input,status,panel};
}

test('el pool guarda solo al confirmar, acepta desmarcar todo y usa la revisión nueva al guardar otra vez',async()=>{
  const calls=[],updates=[];
  const server=structuredClone(data);
  const h=poolMock(async(path,body,method)=>{
    calls.push({path,body,method});
    if(!body)return structuredClone(server);
    server.revision++;
    server.attachment_source_ids=body.attachment_source_ids;
    server.annex_notices=[];
    return {...detail,draft:'Actualizado',revision:body.revision+1};
  },updated=>updates.push(updated));
  await Promise.resolve();
  assert.match(h.content.innerHTML,/href="\/api\/cases\/demo\/pool\/annexes\/uno"/);
  assert.equal(h.save.disabled,true);
  h.input.checked=false;h.content.onchange({target:h.input});
  assert.equal(h.state.changed,true);
  assert.equal(calls.length,1);
  h.reset.onclick();
  assert.equal(h.input.checked,true);
  h.input.checked=false;h.content.onchange({target:h.input});
  const saving=h.save.onclick();
  assert.equal(h.state.saving,true);
  await h.save.onclick();
  await saving;
  assert.equal(calls.length,3);
  assert.deepEqual(calls[1],{path:'/api/cases/demo/pool/annexes',method:'PUT',
    body:{actor_id:'admin',revision:6,attachment_source_ids:[]}});
  assert.equal(updates[0].draft,'Actualizado');
  assert.equal(calls[2].body,undefined);
  assert.doesNotMatch(h.content.innerHTML,/Falta el informe/);
  assert.equal(h.state.changed,false);
  h.input.checked=true;h.content.onchange({target:h.input});await h.save.onclick();
  assert.equal(calls[3].body.revision,7);
});

test('un archivo vencido exige confirmar incluso una selección vacía sin tocar casillas',async()=>{
  for(const ids of [[],['uno']]){
    const calls=[];
    const h=poolMock(async(_,body)=>{
      if(!body)return {...data,revision:6+calls.length,needs_confirmation:!calls.length,attachment_source_ids:ids};
      calls.push(body);
      return {...detail,revision:7};
    });
    await Promise.resolve();
    assert.equal(h.state.changed,false);
    assert.equal(h.state.needsConfirmation,true);
    assert.equal(h.save.disabled,false);
    assert.equal(h.reset.disabled,true);
    assert.match(h.status.textContent,/confirma la selección/);
    await h.save.onclick();
    assert.deepEqual(calls,[{actor_id:'admin',revision:6,attachment_source_ids:ids}]);
    assert.equal(h.state.needsConfirmation,false);
    assert.equal(h.save.disabled,true);
  }
});

test('las respuestas tardías o en conflicto no sustituyen la edición local',async()=>{
  const updated=[];
  for(const late of [false,true]){
    const h=poolMock(async(_,body)=>{
      if(!body)return structuredClone(data);
      if(!late)throw Object.assign(new Error(),{status:409});
      return {...detail,revision:7};
    },result=>updated.push(result));
    await Promise.resolve();
    h.input.checked=false;h.content.onchange({target:h.input});
    const promise=h.save.onclick();
    if(late)h.panel.isConnected=false;
    await promise;
    assert.equal(h.state.changed,true);
    assert.equal(h.input.checked,false);
    if(!late)assert.match(h.status.textContent,/expediente cambió/);
  }
  assert.deepEqual(updated,[]);
  const stale=poolMock(async()=>({...data,revision:8}));
  await Promise.resolve();
  assert.match(stale.status.textContent,/expediente cambió/);
  assert.equal(stale.content.onchange,null);
});

test('aprobado solo muestra los adjuntos seleccionados en modo de consulta',async()=>{
  const h=poolMock(async()=>({...data,stage:'approved'}),undefined,
    {...detail,stage:'approved',document_zip_url:'/api/cases/demo/pool/document.zip'},'operador');
  await Promise.resolve();
  assert.match(h.content.innerHTML,/contratos.xlsx/);
  assert.doesNotMatch(h.content.innerHTML,/presupuesto.pdf|data-annex-save|data-attachment|Falta el informe|Soporta el listado/);
});

test('Oficio adopta la selección inicial del servidor y respeta la decisión de retirar todos al recargar',async()=>{
  const storage=new Map();
  globalThis.sessionStorage={getItem:key=>storage.get(key),setItem:(key,value)=>storage.set(key,value)};
  try{
    const create=()=>createOffice({api:async()=>structuredClone(data),render(){}});
    const office=create();
    office.setCase({id:'demo'});
    await office.load();
    assert.deepEqual(office.state.form.attachment_source_ids,['uno']);
    office.state.form.attachment_source_ids=[];
    office.state.form.metadata.subject='Edición local';
    await office.load();
    const restored=create();
    restored.setCase({id:'demo'});
    await restored.load();
    assert.deepEqual(restored.state.form.attachment_source_ids,[]);
    assert.equal(restored.state.form.metadata.subject,'Edición local');
  }finally{delete globalThis.sessionStorage;}
});

test('la numeración del panel sigue el orden de los archivos del oficio',()=>{
  const html=annexMarkup(data,['dos','uno'],{readOnly:true});
  assert.ok(html.includes('Anexo 1 · </span>Presupuesto'));
  assert.ok(html.includes('Anexo 2 · </span>Contratos'));
  assert.ok(html.indexOf('Anexo 1')<html.indexOf('Anexo 2'));
  const number={};
  const input={dataset:{attachment:'dos'},closest:()=>({querySelector:()=>number})};
  const root={querySelectorAll:()=>[input],querySelector:()=>null};
  syncAnnexes(root,data,['uno','dos']);
  assert.equal(number.textContent,'Anexo 2 · ');
  syncAnnexes(root,data,[]);
  assert.equal(number.textContent,'');
});
