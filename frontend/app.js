'use strict'
const $=s=>document.querySelector(s), page=$('#page'), scope=$('#scope'), dialog=$('dialog')
let token='',teams=[],tab='Overview',actions=[]
const esc=x=>String(x??'—').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;')
const money=n=>n==null?'—':'₹'+Number(n).toLocaleString('en-IN',{maximumFractionDigits:8})
const pct=n=>n==null?'—':(100*n).toFixed(1)+'%'
const ms=n=>n==null?'—':Math.round(n)+' ms'
const name=id=>teams.find(t=>t.id===id)?.name||id
const pretty=o=>'<pre>'+esc(JSON.stringify(o,null,2))+'</pre>'
const options=rows=>rows.map(([id,label])=>'<option value="'+esc(id)+'">'+esc(label)+'</option>').join('')
const table=(headers,rows)=>rows.length?'<div class="scroll"><table><thead><tr>'+headers.map(h=>'<th>'+esc(h)+'</th>').join('')+'</tr></thead><tbody>'+rows.map(row=>'<tr>'+row.map(v=>'<td>'+v+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>':'<p>No records yet.</p>'
const panel=(title,body)=>'<div class="panel"><h2>'+esc(title)+'</h2>'+body+'</div>'
const btn=(label,fn)=>'<button type="button" data-action="'+(actions.push(fn)-1)+'">'+esc(label)+'</button>'
const form=(label,fields,fn)=>'<form data-action="'+(actions.push(fn)-1)+'">'+fields+'<button class="primary">'+esc(label)+'</button></form>'
const input=(label,k,v='',required=true)=>'<label>'+esc(label)+'<input name="'+k+'" value="'+esc(v)+'" '+(required?'required':'')+'></label>'
const select=(label,k,rows)=>'<label>'+esc(label)+'<select required name="'+k+'">'+options(rows)+'</select></label>'
const json=o=>'<label>JSON<textarea name="json" rows="10" required>'+esc(JSON.stringify(o,null,2))+'</textarea></label>'
function modal(title,body){$('article').innerHTML='<h2>'+esc(title)+'</h2>'+body;if(!dialog.open)dialog.showModal()}
dialog.onclose=()=>{if(!dialog.open)$('article').replaceChildren()}
async function api(path,method='GET',data,key){
 const response=await fetch('/admin'+path,{method,headers:{Authorization:'Bearer '+token,'Content-Type':'application/json',...(key?{'Idempotency-Key':key}:{})},body:JSON.stringify(data),signal:AbortSignal.timeout(25000)})
 const result=await response.json().catch(()=>null)
 if(!response.ok)throw Error(result?.error?.message||'Request failed (HTTP '+response.status+'). Check permissions and field values.')
 return result
}
async function list(path){
 let rows=[],offset=0
 do{
  const data=await api(path+(path.includes('?')?'&':'?')+'limit=100&offset='+offset)
  rows=rows.concat(data.items);offset=data.next_offset
 }while(offset!=null)
 return rows
}
async function guard(fn){
 if(document.body.inert)return
 document.body.inert=true;$('#notice').textContent=''
 try{await fn()}catch(e){if(page.textContent==='Loading…')page.textContent='Unable to load this view. Try Refresh.';if(dialog.open)alert(e.message);else $('#notice').textContent=e.message}
 finally{document.body.inert=false}
}
document.addEventListener('click',e=>{if(e.target.matches('button[data-action]'))guard(actions[e.target.dataset.action])})
document.addEventListener('submit',e=>{
 if(!e.target.matches('form[data-action]'))return
 e.preventDefault()
 const data=Object.fromEntries(new FormData(e.target))
 guard(()=>actions[e.target.dataset.action](data))
})
async function mutate(path,method,data,key){
 const result=await api(path,method,data,key)
 dialog.close()
 if(path==='/teams')scope.add(new Option(result.name,result.id,true,true))
 if(result?.api_key)modal('Save this key now','<pre>'+esc(result.api_key)+'</pre>')
 await render()
}
async function overview(id){
 const m=await api('/metrics'+(id?'?team_id='+id:''))
 const stats=[['Requests',m.requests],['Confirmed spend',money(m.confirmed_inr)],['Median latency',ms(m.p50_ms)],['P95 latency',ms(m.p95_ms)],['Error rate',pct(m.error_rate)],['Cache hits',pct(m.cache_hit_rate)]]
 const sorted=[...m.teams].sort((a,b)=>b.confirmed_inr-a.confirmed_inr)
 return '<p>Last 24 hours · '+esc(m.errors)+' errors · '+esc(m.fallbacks)+' fallbacks · '+esc(m.unconfirmed_attempts)+' unconfirmed attempts</p><div class="stats">'+stats.map(([k,v])=>'<div class="stat"><small>'+k+'</small><b>'+esc(v)+'</b></div>').join('')+'</div>'+
 panel('Spend by team',sorted.map(t=>'<div class="line">'+esc(name(t.team_id))+' · '+esc(t.requests)+' requests <b>'+money(t.confirmed_inr)+'</b></div><meter min="0" max="'+(Number(sorted[0].confirmed_inr)||1)+'" value="'+Number(t.confirmed_inr)+'"></meter>').join('')||'<p>No traffic yet.</p>')+
 panel('Providers',table(['Provider','Attempts','Confirmed'],m.providers.map(p=>[esc(p.provider),esc(p.accounting_attempts),money(p.confirmed_inr)])))
}
async function traces(id,offset=0){
 const data=await api('/traces?limit=25&offset='+offset+(id?'&team_id='+id:''))
 const move=n=>async()=>{page.innerHTML=await traces(id,n)}
 return panel('Last 24 hours',table(['Local time','Team','Route','HTTP','Latency','Cache','Details'],data.items.map(t=>[
 esc(new Date(t.occurred_at).toLocaleString()),esc(name(t.team_id)),esc(t.route),esc(t.error_code||t.http_status),ms(t.latency_ms),t.cache_hit?'Hit':'—',
 btn('Inspect',async()=>modal('Request trace',pretty(await api('/traces/'+t.request_id+'?team_id='+t.team_id))))]))+
 '<div class="line">'+(offset?btn('Previous',move(offset-25)):'')+(data.next_offset!=null?btn('Next',move(data.next_offset)):'')+'</div>')
}
async function settings(id,base){
 const create=btn('New team',()=>modal('Create team',form('Create',input('Team name','name'),d=>mutate('/teams','POST',d))))
 if(!id)return panel('Teams',create+table(['Team','Routing','Budget','Status',''],teams.map(t=>[esc(t.name),esc(t.default_routing_policy),money(t.budget_inr),t.active?'Active':'Paused',btn('Manage',()=>{scope.value=t.id;return render()})])))
 const t=teams.find(x=>x.id===id),keys=await api(base+'/keys')
 const policies=[...new Set([t.default_routing_policy,'cheapest','fastest','best_quality'])]
 return panel(t.name,form('Save policy',select('Routing','policy',policies.map(v=>[v,v]))+input('INR limit · blank for unlimited','inr',t.budget_inr??'',false)+input('Token limit · blank for unlimited','tokens',t.budget_tokens??'',false)+input('Blocked topics · comma separated','topics',t.blocked_topics.join(', '),false),d=>{
 if(d.tokens&&(!Number.isSafeInteger(+d.tokens)||+d.tokens<0))throw Error('Enter a nonnegative safe integer.')
 return mutate(base,'PATCH',{default_routing_policy:d.policy,budget_inr:d.inr||null,budget_tokens:d.tokens?+d.tokens:null,blocked_topics:d.topics.split(',').map(x=>x.trim()).filter(Boolean)})
 }))+
 panel('API keys',btn('Issue key',()=>modal('Issue key',form('Create',input('Name','name')+input('Requests per minute','rpm',60),d=>mutate(base+'/keys','POST',{name:d.name,rpm:+d.rpm}))))+
 table(['Key','Prefix','RPM','Status',''],keys.map(k=>[esc(k.name),esc(k.prefix),esc(k.rpm),k.active?'Enabled':'Disabled',btn('Edit',()=>modal(k.name,form('Update key',input('RPM','rpm',k.rpm)+select('Status','active',[[k.active,k.active?'Enabled':'Disabled'],[!k.active,k.active?'Disabled':'Enabled']]),d=>mutate(base+'/keys/'+k.id,'PATCH',{active:d.active==='true',rpm:+d.rpm}))))])))+create
}
async function registry(base){
 const prompts=await list(base+'/prompts'),datasets=await list(base+'/datasets')
 const create=kind=>btn('New '+kind,()=>modal('New '+kind,form('Create',input('Name','name')+input('Identifier','identifier'),d=>mutate(base+'/'+kind+'s','POST',d))))
 const edit=(title,path,sample)=>modal(title,form('Publish immutable revision',json(sample),d=>mutate(path,'POST',JSON.parse(d.json))))
 return panel('Prompt registry',create('prompt')+table(['Prompt','Production','Versions'],prompts.map(p=>{
 const path=base+'/prompts/'+p.id
 return [esc(p.name),p.production_version?'v'+Number(p.production_version):'Unset',btn('Manage',async()=>{
 const versions=await list(path+'/versions')
 modal(p.name,btn('New version',()=>edit('New prompt version',path+'/versions',{messages:versions[0]?.messages||[{role:'user',content:'{{question}}'}],variables:versions[0]?.variables||[{name:'question',type:'string'}]}))+versions.map(v=>'<details><summary>Version '+Number(v.version)+'</summary>'+pretty(v)+(v.version===p.production_version?'Production':btn('Promote',()=>confirm('Promote version '+v.version+'?')&&mutate(path+'/promote','POST',{version:v.version,expected_current_version:p.production_version})))+'</details>').join(''))
 })]
 })))+panel('Datasets',create('dataset')+table(['Dataset','Snapshots'],datasets.map(d=>[esc(d.name),btn('Manage',async()=>{
 const path=base+'/datasets/'+d.id+'/snapshots'
 modal(d.name,btn('New snapshot',()=>edit('Labelled cases',path,{cases:[{identifier:'sample',variables:{question:'Example'},expected:'Answer',evaluator_type:'exact_match'}]}))+pretty(await list(path)))
 })])))
}
async function evaluations(base){
 const path=base+'/evaluations',runs=await list(path)
 const launch=async()=>{
  const [ready,keys,prompts,sets]=await Promise.all([api('/evaluations/ready'),api(base+'/keys'),list(base+'/prompts'),list(base+'/datasets')])
  const snapshots=[]
  for(const d of sets)for(const s of await list(base+'/datasets/'+d.id+'/snapshots'))snapshots.push([s.id,d.name+' v'+s.version+' · '+s.case_count+' cases'])
  if(!snapshots.length||!prompts.length||!keys.some(k=>k.active))throw Error('Create a prompt, dataset snapshot and active key first.')
  const key=crypto.randomUUID()
  modal('Compare prompts',form('Review paid run',select('API key','key_id',keys.filter(k=>k.active).map(k=>[k.id,k.name]))+select('Prompt','prompt_id',prompts.map(p=>[p.id,p.name]))+select('Snapshot','snapshot_id',snapshots)+input('Versions','versions','1,2')+input('Models', 'models',Object.keys(ready.models).slice(0,2).join(',')),d=>{
    const body={...d,versions:d.versions.split(',').map(Number),models:d.models.split(',').map(x=>x.trim())}
    if(confirm('Run all selected cases with paid providers? '+body.versions.length*body.models.length+' calls per case before retries.'))return mutate(path,'POST',body,key)
  }))
 }
 async function inspect(id){
  const url=path+'/'+id
  const [run,groups,rows]=await Promise.all([api(url),api(url+'/comparison'),list(url+'/results')])
  modal('Evaluation · '+run.status,btn('Refresh',()=>inspect(id))+
  (['queued','running'].includes(run.status)?btn('Cancel run',()=>confirm('Cancel outstanding work?')&&mutate(url+'/cancel','POST',{})):'')+
  table(['Version','Model','Correct','Accuracy','P95','Cost'],groups.map(g=>[esc(g.prompt_version),esc(g.model),esc(g.correct+'/'+g.expected),pct(g.end_to_end_accuracy),ms(g.p95_latency_ms),money(g.confirmed_inr)]))+
  '<details><summary>Run configuration and accounting</summary>'+pretty({run,groups})+'</details>'+
  table(['Case','Version','Model','Outcome','Trace'],rows.map(r=>[esc(r.case_identifier),esc(r.prompt_version),esc(r.model),esc(r.failure||r.score_reason||(r.correct==null?r.status:r.correct?'Matched':'Incorrect')),btn('Trace',async()=>modal('Request trace',pretty(await api('/traces/'+r.request_id+'?team_id='+scope.value))))])))
 }
 return panel('Evaluation runs',btn('New comparison',launch)+table(['Started','Models','Status',''],runs.map(r=>[esc(new Date(r.created_at).toLocaleString()),esc(r.spec.models.join(', ')),esc(r.status),btn('Compare',()=>inspect(r.id))])))
}
const views=['Overview','Traces','Teams','Prompts','Evaluations']
async function render(){
 actions=[];page.textContent='Loading…'
 const id=scope.value,base='/teams/'+id
 teams=await api('/teams')
 scope.innerHTML=options([['','All teams'],...teams.map(t=>[t.id,t.name])])
 scope.value=teams.some(t=>t.id===id)?id:''
 $('main h1').textContent=tab
 $('nav').innerHTML=views.map(v=>btn(v,()=>{tab=v;return render()}).replace('<button',v===tab?'<button class="selected"':'<button')).join('')
 page.innerHTML=tab==='Overview'?await overview(scope.value):tab==='Traces'?await traces(scope.value):tab==='Teams'?await settings(scope.value,base):!scope.value?panel('Select a team','Choose a team above to manage '+tab.toLowerCase()+'.'):tab==='Prompts'?await registry(base):await evaluations(base)
}
$('#login').onsubmit=e=>{
 e.preventDefault()
 guard(async()=>{
  token=$('#token').value.trim();$('#token').value=''
  await api('/teams')
  $('#login').hidden=true;$('#logout').hidden=false;$('#shell').hidden=false
  await render()
 })
}
$('#logout').onclick=()=>location.reload()
scope.onchange=$('#refresh').onclick=()=>guard(render)
