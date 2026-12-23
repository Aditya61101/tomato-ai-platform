import http from 'node:http'
import {readFileSync} from 'node:fs'
const files = new Map(['index.html','app.js','style.css'].map((name,i)=>[
  i?'/'+name:'/',[readFileSync(new URL(name,import.meta.url)),['text/html','text/javascript','text/css'][i]]
]))
const port=Number(process.env.PORT||8080)
const server=http.createServer((req,res)=>{
  res.setHeader('Cache-Control','no-store')
  res.setHeader('Content-Security-Policy',"default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
  res.setHeader('X-Content-Type-Options','nosniff')
  const file=files.get(req.url)
  if(file){res.setHeader('Content-Type',file[1]+'; charset=utf-8');return res.end(file[0])}
  if(!/^\/admin\/[a-zA-Z0-9_/-]+(\?.*)?$/.test(req.url)||!['GET','POST','PATCH'].includes(req.method)){
    res.writeHead(404);return res.end()
  }
  const upstream=http.request({hostname:'127.0.0.1',port:Number(process.env.CONTROL_PORT||8001),path:req.url,method:req.method,
    headers:{authorization:req.headers.authorization||'','content-type':'application/json',
      ...(req.headers['idempotency-key']?{'idempotency-key':req.headers['idempotency-key']}:{})}},
    response=>{res.writeHead(response.statusCode,{'content-type':'application/json'});response.pipe(res)})
  upstream.setTimeout(20000,()=>upstream.destroy())
  upstream.on('error',()=>{if(!res.headersSent)res.writeHead(502);res.end()})
  req.pipe(upstream)
}).listen(port,'127.0.0.1',()=>console.log('Tomato console http://127.0.0.1:'+server.address().port))
