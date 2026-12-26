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
test('Patient Assistant geometry and language',{timeout:400000},async t=>{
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



 const baseline=!!process.env.NL_BEFORE
 for(const width of [1366,375,800,320]){
  const height=width===1366?768:width===800?375:740
  const p=await view(base,width)
  await p.setViewportSize({width,height})
  assert.equal((await p.request.post(base+'/login',{data:credentials('Patient')})).status(),200)
  await p.goto(base+'/dashboard')
  await p.evaluate(()=>document.fonts.ready)
  await p.waitForTimeout(1200)
  await p.evaluate(()=>scrollTo(0,310))
  if(width<1280)await p.click('#chatMobileToggle')
  await p.waitForTimeout(350)
  async function measure(){
   const m=await p.evaluate(()=>{
    const rect=s=>document.querySelector(s).getBoundingClientRect()
    const panel=rect('#chatPanel'),nav=rect('nav'),title=rect('#chatPanel p'),x=rect('#chatClose'),i=rect('#chatInput'),b=rect('#chatSend'),msg=document.querySelector('#chatMessages')
    return {width:innerWidth,height:innerHeight,top:panel.top,nav:nav.bottom,title:title.top,input:i.bottom,
     fits:panel.left>=0&&panel.right<=innerWidth&&title.top>=0&&title.bottom<=innerHeight&&i.bottom<=innerHeight&&b.right<=innerWidth&&Math.abs(i.top+i.height/2-b.top-b.height/2)<4&&(!x.width||x.left>=title.right)&&
      document.documentElement.scrollWidth<=innerWidth&&msg.scrollWidth<=msg.clientWidth+1&&msg.clientHeight>0&&document.elementFromPoint(title.left+5,title.top+6)?.closest('#chatPanel')!==null}
   })
   console.log(m)
   if(!baseline)assert.ok(m.fits)
  }
  await measure()
  if(!baseline){
   await p.focus('#chatInput')
   const y=await p.evaluate(()=>scrollY)
   for(const phrase of ['book an appointment for fever','throught pain','tomorrow morning']){
    await p.keyboard.type(phrase)
    assert.equal(await p.evaluate(()=>scrollY),y)
    const response=p.waitForResponse(r=>r.url().endsWith('/chat/patient'))
    await p.keyboard.press('Enter')
    const data=await (await response).json()
    assert.match(data.reply,phrase.includes('fever')?/General Medicine/:/ENT/)
    await p.waitForTimeout(450)
    assert.equal(await p.evaluate(()=>scrollY),y)
   }
   assert.equal((await p.request.get(base+'/api/appointments')).status(),200)
   if(width<1280)await p.setViewportSize({width,height:width===800?250:375})
   await p.waitForTimeout(350)
   await measure()
  }
  await p.screenshot({path:path.join(shots,'language-'+width+'.png'),animations:'disabled'})
  await p.close()
 }
 assert.deepEqual(issues,[])
})
