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
test('Chat scrolling, focus and submissions',{timeout:400000},async t=>{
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


 const baseline=!!process.env.CHAT_BASELINE
 for(const [role,route,key] of [...roles,...['appointment','diagnostics','inventory','patient-flow'].map(name=>['Administrator','/'+name,name])]){
  const p=await view(base,375)
  assert.equal((await p.request.post(base+'/login',{data:credentials(role)})).status(),200)
  await p.goto(base+route,{timeout:45000})
  await p.evaluate(()=>document.fonts.ready)
  await p.waitForTimeout(1100)
  const field=p.locator('#chatInput,#adminChatInput')
  const toggle=p.locator('#chatMobileToggle,#adminChatToggle,#chatToggle,#chatbotToggle')
  const send=p.locator('#chatSend,#adminChatSend,#sendMessage')
  const y=()=>p.evaluate(()=>scrollY)
  for(const [width,height] of [[375,800],[800,375],[1366,768]]){
   await p.setViewportSize({width,height})
   await p.waitForTimeout(300)
   await p.evaluate(()=>scrollTo(0,300))
   await p.waitForTimeout(150)
   const before=await y()
   if(await toggle.isVisible())await toggle.click()
   await field.click()
   await p.waitForTimeout(200)
   const pos=[await y()]
   for(const char of 'yes'){
    await p.keyboard.type(char)
    await p.waitForTimeout(75)
    pos.push(await y())
   }
   for(const key of ['ArrowLeft','Space','Backspace','End']){
    await p.keyboard.press(key)
    pos.push(await y())
   }
   await p.keyboard.type(' please show my appointments and the earliest available slots')
   pos.push(await y())
   console.log(key,width,before,pos.join(','),Math.round((await field.boundingBox()).y))
   if(!baseline){
    assert.ok(pos.every(n=>n===pos[0]))
    assert.equal(await field.inputValue(),'yes please show my appointments and the earliest available slots')
    assert.ok(await field.evaluate(e=>document.activeElement===e&&e.selectionStart===e.value.length))
    if(width===375){
     await p.setViewportSize({width,height:390})
     await p.waitForTimeout(250)
     const rect=await field.boundingBox()
     assert.ok(rect.y>=0&&rect.y+rect.height<=390)
     await p.setViewportSize({width,height})
     await p.waitForTimeout(250)
     assert.equal(await y(),pos[0])
    }
    if(key==='patient'){
     let calls=0
     const count=r=>{if(r.url().endsWith('/chat/patient'))calls++}
     p.on('request',count)
     for(const mode of ['enter','tap']){
      await field.fill('show my appointments')
      const reply=p.waitForResponse(r=>r.url().endsWith('/chat/patient'))
      if(mode==='enter')await field.press('Enter')
      else await send.evaluate(b=>{b.click();b.click()})
      assert.equal((await reply).status(),200)
      await p.waitForTimeout(650)
      assert.equal(await y(),pos[0])
      assert.ok(await p.evaluate(()=>{const b=document.querySelector('#chatMessages');return b.scrollTop>0||b.scrollHeight<=b.clientHeight}))
     }
     assert.equal(calls,2)
     p.off('request',count)
    }
   }
   await field.fill('')
   const closed=await p.evaluate(()=>hsasBack())
   await p.waitForTimeout(250)
   if(!baseline&&closed)assert.equal(await y(),before)
   await p.evaluate(()=>scrollBy(0,-150))
   if(!baseline&&before>0)assert.ok(await y()<before)
  }
  await p.close()
 }
 assert.deepEqual(issues,[])
})
