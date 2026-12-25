import test from 'node:test';
import assert from 'node:assert/strict';
import {pendingCards} from '../src/pqrs_claro/static/recorrido/live-pending-view.js';

const row={
  case_id:'c1',request_id:'P1',revision:3,
  pending:[{id:'i',description:'Confirmar matrícula',kind:'fact',reason_code:'fact_confirmation'}],
  information_request:{
    request_id:'P1',revision:3,text:'Confirmar </textarea><script>texto</script>',
    questions:[{affected_claim:'Matrícula <pendiente>'}],
    evidence:[{source_id:'s1',title:'Soporte <X>',page:2,location_kind:'page'}]
  }
};
test('la consulta interna presenta texto y soportes escapados y solo permite aportar',()=>{
  const html=pendingCards(row,3);
  assert.match(html,/Consulta a la dependencia/);
  assert.match(html,/textarea readonly/);
  assert.match(html,/Matrícula &lt;pendiente&gt;/);
  assert.match(html,/Soporte &lt;X&gt;/);
  assert.match(html,/\/api\/sources\/s1\/original\?case_id=c1/);
  assert.match(html,/data-action="live-evidence" data-index="3"/);
  assert.doesNotMatch(html,/<script>/);
});
test('se oculta la consulta cuando cambian la revisión, los permisos o el punto',()=>{
  for(const changed of [{revision:4},{stale:true},{request_id:'P2'}]){
    assert.doesNotMatch(pendingCards({...row,...changed},3),/Consulta a la dependencia/);
  }
});
