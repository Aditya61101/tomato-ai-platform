import {test} from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import vm from 'node:vm'
import {spawn} from 'node:child_process'
import {once} from 'node:events'
import {createServer} from 'node:http'

test('render operator views and escape team data',async()=>{
 const elements={}
 const document={querySelector:k=>elements[k]??={value:'a'},addEventListener(){}}
 const calls=[]
 const fixtures={
  teams:[{id:'a',name:'<script>test</script>',default_routing_policy:'fastest',blocked_topics:[]}],
  metrics:{teams:[{team_id:'a',confirmed_inr:'1',requests:4}],providers:[],requests:4},
  'teams/a/keys':[{active:true,name:'operator',id:'k'}],
  'teams/a/prompts':{items:[{name:'Refund',id:'p'}]},
  'teams/a/evaluations':{items:[{id:'r',spec:{models:['primary']},status:'completed'}]},
  traces:{items:[{request_id:'x',team_id:'a',http_status:200}]}
 }
 const fetch=async(path,opts)=>{
  calls.push([path,opts])
  return {ok:true,json:async()=>fixtures[path.slice(7).split('?')[0]]??{items:[]}}
 }
 const ctx=vm.createContext({document,fetch,AbortSignal})
 vm.runInContext(readFileSync(new URL('app.js',import.meta.url),'utf8'),ctx)
 for(const [view,expected] of Object.entries({Overview:'₹1',Traces:'Inspect',Teams:'Save policy',Prompts:'Refund',Evaluations:'Compare'})){
  await vm.runInContext("token='mock';tab='"+view+"';render()",ctx)
  const html=elements['#page'].innerHTML
  assert.ok(html.includes(expected),view)
  assert.ok(!html.includes('<script>'))
 }
 assert.ok(calls.every(([,opts])=>opts.headers.Authorization==='Bearer mock'))
})

test('loopback server serves assets and proxies admin requests only',async t=>{
 const mock=createServer((req,res)=>res.end(JSON.stringify([req.url,req.headers.authorization])))
 await new Promise((resolve,reject)=>mock.once('error',reject).listen(0,'127.0.0.1',resolve))
 t.after(()=>mock.close())
 const child=spawn(process.execPath,['frontend/server.mjs'],{env:{...process.env,PORT:'0',CONTROL_PORT:String(mock.address().port)}})
 t.after(()=>child.kill())
 const [line]=await once(child.stdout,'data')
 const url=String(line).trim().split(' ').at(-1)
 assert.equal((await fetch(url)).status,200)
 assert.equal((await fetch(url+'/v1/chat/completions')).status,404)
 const result=await fetch(url+'/admin/teams',{headers:{Authorization:'Bearer mock'}})
 assert.deepEqual(await result.json(),['/admin/teams','Bearer mock'])
})
