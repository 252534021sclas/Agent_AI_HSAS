const {test}=require('node:test')
const assert=require('node:assert/strict')
const {spawn}=require('node:child_process')
const {once}=require('node:events')
const {chromium}=require('@playwright/test')
const path=require('node:path')
const fs=require('node:fs')
const dir=path.resolve(__dirname,'../..')
const python=process.env.HSAS_PYTHON||path.join(dir,'myenvai/Scripts/python.exe')
const original=process.env.HSAS_ORIGINAL
const shots=path.join(dir,'documentation','responsive',original?'before':'after')
fs.mkdirSync(shots,{recursive:true})
const roles=[
 ['Administrator','/admin-dashboard','admin','show inventory status'],
 ['Patient','/dashboard','patient','show my appointments'],
 ['Doctor','/doctor-dashboard','doctor','show my patients'],
 ['Lab','/lab-dashboard','lab','show pending tests']
]
const credentials=role=>({username:role,password:'test-only-password',role})
async function start(t,ref){
 const server=spawn(python,['test_platform.py','--serve',...(ref?['--reference',ref]:[])],{cwd:dir,stdio:['ignore','pipe','ignore']})
 t.after(()=>server.kill())
 const port=Number((await once(server.stdout,'data'))[0].toString().trim())
 return 'http://127.0.0.1:'+port
}
test('Dialog sizing and drawer actions',{timeout:400000},async t=>{
 const base=await start(t,original)
 const browser=await chromium.launch({channel:process.env.HSAS_BROWSER||'chrome',headless:true})
 t.after(()=>browser.close())
 const assets=new Map()
 const issues=[]
 async function view(server,width=1366){
  const page=await browser.newPage({viewport:{width,height:850},isMobile:width<800,hasTouch:width<800})
  page.setDefaultTimeout(18000)
  page.on('response',r=>{if(r.status()>=400)console.log('status',new URL(r.url()).pathname,r.status())})
  page.on('pageerror',e=>{console.log('pageerror',new URL(page.url()).pathname,e.name,e.message.slice(0,75));issues.push(e.name)})
  await page.route('**/*',async route=>{
   const url=route.request().url()
   if(url.startsWith(server+'/'))return route.continue()
   if(!/^https:\/\/(cdn.tailwindcss.com|cdn.jsdelivr.net|fonts.googleapis.com|fonts.gstatic.com|cdnjs.cloudflare.com)\//.test(url))return route.abort()
   if(!assets.has(url))assets.set(url,(async()=>{
    try{
     const r=await page.request.get(url,{timeout:12000})
     if(r.ok())return {body:await r.body(),contentType:r.headers()['content-type'],headers:{'Access-Control-Allow-Origin':'*'}}
    }catch{}
    console.log('asset unavailable',new URL(url).hostname)
   })())
   const asset=await assets.get(url)
   return asset?route.fulfill(asset):route.abort()
  })
  return page
 }


 let count=0
 for(const [role,url,key] of [roles[0],roles[3],...['appointment','diagnostics','inventory'].map(k=>['Administrator','/'+k,k])]){
  const p=await view(base,320)
  await p.request.post(base+'/login',{data:credentials(role)})
  await p.goto(base+url,{timeout:45000})
  await p.evaluate(()=>document.fonts.ready)
  if(key==='admin'){
   await p.click('#hsasMenu')
   await p.locator('#hsasDrawer button').filter({hasText:'Add Doctor'}).click()
   await p.locator('#doctorModal').waitFor()
   assert.equal(await p.evaluate(()=>!document.querySelector('#hsasDrawer').open&&hsasBack()),true)
  }
  for(const [width,height] of [[320,560],[360,320],[768,370]]){
   await p.setViewportSize({width,height})
   await p.waitForTimeout(200)
   const sizes=await p.evaluate(()=>{
    return [...document.querySelectorAll('div[id$="Modal"]')].map(el=>{
     if(['doctorModal','labModal','bedModal','reportModal'].includes(el.id))el.style.display='flex'
     else {el.classList.remove('hidden');el.classList.add('flex')}
     const child=el.firstElementChild
     const r=child.getBoundingClientRect()
     const data=[el.id,Math.round(r.left),Math.round(innerWidth-r.right),Math.round(r.top),Math.round(innerHeight-r.bottom),child.scrollWidth-child.clientWidth]
     hsasBack()
     data.push(el.offsetWidth)
     return data
    })
   })
   for(const [name,left,right,top,bottom,extra,visible] of sizes){
    if(Math.min(left,right,top,bottom)<-1||extra>1||visible)console.log(name,width,left,right,top,bottom,extra,visible)
    else count++
   }
  }
  await p.close()
 }
 console.log('Passed dialog layouts',count)
 assert.equal(count,21)
})

