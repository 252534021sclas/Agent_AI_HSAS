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
test('Responsive layout matrix',{timeout:900000},async t=>{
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

 const sizes=[320,360,375,390,412,430,480,600,768,1024,1280,1440,1920]
 const snapshots=process.env.HSAS_SHOTS==='1'
 const file=path.join(shots,snapshots?'screens.json':'measurements.json')
 const results=process.env.HSAS_PAGES&&fs.existsSync(file)?JSON.parse(fs.readFileSync(file)).filter(r=>!process.env.HSAS_PAGES.split(',').includes(r.key)):[]
 const pages=[['','/','home'],['','/login','login'],['','/signup','signup'],['','/login?staff=1','staff'],...roles,
 ...['appointment','patient-flow','diagnostics','inventory'].map(k=>['Administrator','/'+k,k]),['','/connection','launcher']]
 for(const [role,url,key] of pages){
  if(process.env.HSAS_PAGES&&!process.env.HSAS_PAGES.split(',').includes(key))continue
  const p=await view(base,360)
  if(role)assert.equal((await p.request.post(base+'/login',{data:credentials(role)})).status(),200)
  if(key==='launcher')await p.route(base+'/**',route=>{
   const name=new URL(route.request().url()).pathname
   return route.fulfill({path:path.join(original||dir,'mobile_app/www',name===url?'index.html':name)})
  })
  await p.goto(base+url,{timeout:45000})
  assert.equal(new URL(p.url()).pathname,url.split('?')[0])
  await p.evaluate(()=>document.fonts.ready)
  await p.waitForTimeout(600)
  if(key!=='launcher')assert.ok(await p.evaluate(()=>document.querySelector('style')&&[...document.querySelectorAll('.flex')].some(e=>getComputedStyle(e).display==='flex')),key)
  for(const width of original||snapshots?[360,1440]:sizes)for(const height of original||snapshots?[width===360?800:900]:[Math.round(width*1.65),Math.round(width*.625)]){
   await p.setViewportSize({width,height})
   await p.waitForTimeout(70)
   const data=await p.evaluate(()=>{
    const root=document.documentElement
    const label=e=>e.id||e.tagName+'.'+String(e.className).split(' ').slice(0,2).join('.')
    const bad=new Set()
    if(root.scrollWidth>root.clientWidth+1)for(const el of document.querySelectorAll('body *')){
     if(el.getBoundingClientRect().right>root.clientWidth+1&&!el.closest('.hsas-scroll,.overflow-x-auto'))bad.add(label(el))
     if(bad.size>6)break
    }
    const controls=[...document.querySelectorAll('button,a,input,select,textarea')].filter(e=>e.offsetWidth&&!e.closest('table'))
    const clipped=controls.filter(e=>e.matches('a,button')&&e.scrollWidth>e.clientWidth+2&&e.clientWidth>0).map(label)
    const overlap=controls.filter(e=>{
     const n=e.nextElementSibling
     if(!n?.matches('a,button,input,select,textarea')||!n.offsetWidth)return false
     const a=e.getBoundingClientRect(),b=n.getBoundingClientRect()
     return Math.min(a.right,b.right)>Math.max(a.left,b.left)+1&&Math.min(a.bottom,b.bottom)>Math.max(a.top,b.top)+1
    }).map(label)
    return {overflow:root.scrollWidth-root.clientWidth,bad:[...bad],clipped,overlap,tables:[...document.querySelectorAll('table')].filter(e=>e.offsetWidth>e.parentElement.clientWidth+1&&!['scroll','auto'].includes(getComputedStyle(e.parentElement).overflowX)).length}
   })
   results.push({key,width,height,...data})
   if((width===360&&height>width)||(width===1440&&height<width))await p.screenshot({path:path.join(shots,key+width+'.png'),animations:'disabled'})
   if(!original&&!snapshots&&width===360&&height>width&&await p.locator('nav').count()){
    await p.click('#hsasMenu')
    assert.ok(await p.evaluate(()=>document.querySelector('#hsasDrawer').open&&hsasBack()))
   }
   if(!original&&!snapshots&&role&&[360,768].includes(width)){
    await p.click('#chatToggle,#adminChatToggle,#chatMobileToggle,#chatbotToggle')
    await p.waitForTimeout(300)
    const chat=await p.evaluate(()=>{
     const panel=document.querySelector('#chatPanel,#adminChatPanel,#chatbotContainer')
     const input=panel.querySelector('input,textarea'),msg=panel.querySelector('#chatMessages,#adminChatMessages')
     input.focus()
     const r=input.getBoundingClientRect(),box=panel.getBoundingClientRect()
     return [box.left>=-1&&box.right<=innerWidth+1,r.bottom<=innerHeight+1&&r.top>=0,msg.clientHeight>0,msg.scrollWidth<=msg.clientWidth+1,hsasBack()]
    })
    if(chat.includes(false))data.chat=chat
    results.at(-1).chat=chat
   }
  }
  await p.close()
  const fail=results.filter(r=>r.key===key&&failed(r))
  console.log(key,fail.length,JSON.stringify(fail[0]||{}))
  fs.writeFileSync(path.join(shots,'measurements.json'),JSON.stringify(results,null,2))
 }
 function failed(r){return r.overflow>1||r.clipped.length||r.overlap.length||r.tables||r.chat?.includes(false)}
 if(!original){assert.deepEqual(issues,[]);assert.equal(results.filter(failed).length,0)}
})

