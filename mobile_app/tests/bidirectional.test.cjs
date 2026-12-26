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
test('Bidirectional conversation scrolling',{timeout:400000},async t=>{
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
  if(process.env.CHAT_ONLY&&!process.env.CHAT_ONLY.split(',').includes(key))continue
  const p=await view(base,375)
  assert.equal((await p.request.post(base+'/login',{data:credentials(role)})).status(),200)
  await p.goto(base+route,{timeout:45000})
  await p.evaluate(()=>document.fonts.ready)
  await p.waitForTimeout(1100)
  const field=p.locator('#chatInput,#adminChatInput')
  const toggle=p.locator('#chatMobileToggle,#adminChatToggle,#chatToggle,#chatbotToggle')
  const send=p.locator('#chatSend,#adminChatSend,#sendMessage')
  const y=()=>p.evaluate(()=>scrollY)
  const chat=p.locator('#chatMessages,#adminChatMessages')
  const metrics=()=>chat.evaluate(el=>({top:Math.round(el.scrollTop),max:el.scrollHeight-el.clientHeight,
   height:el.clientHeight,y:scrollY,panel:el.parentElement.offsetHeight,layout:getComputedStyle(el.parentElement).display}))
  const wheel=async delta=>{
   const b=await chat.boundingBox()
   await p.mouse.move(b.x+b.width/2,Math.max(4,Math.min((p.viewportSize().height-8),b.y+Math.min(b.height/2,120))))
   await p.mouse.wheel(0,delta)
   await p.waitForTimeout(220)
  }
  let release
  await p.route(/\/(chat\/[^/]+|api\/role-chatbot)$/,async r=>{
   await new Promise(done=>release=done)
   const reply='Synthetic response '+('long answer '.repeat(24))
   const table={columns:['Visit','Test','Section','Value','Date','Reference'],rows:[Array(6).fill('SYNTHETIC-COLUMN-ABCDE')]}
   await r.fulfill({json:{success:true,response:reply,reply,table,ui:{type:'table',table}}})
  })
  const submit=async()=>{
   release=null
   await field.fill('show my appointments')
   const sent=p.waitForRequest(r=>r.method()==='POST'&&/\/(chat\/[^/]+|api\/role-chatbot)$/.test(r.url()))
   await field.press('Enter')
   await sent
   await p.waitForTimeout(340)
   assert.ok(release)
  }
  const respond=async()=>{
   const count=await chat.getByText('Synthetic response',{exact:false}).count()
   release()
   await chat.getByText('Synthetic response',{exact:false}).nth(count).waitFor({state:'attached'})
   await p.waitForTimeout(450)
  }
  for(const [width,height] of [[1366,768],[375,800],[800,375]]){
   await p.setViewportSize({width,height})
   await p.waitForTimeout(180)
   if(!await field.isVisible())await toggle.click()
   await field.waitFor()
   await p.waitForTimeout(250)
   if(width===1366)await chat.evaluate(el=>{
    for(let i=0;i<65;i++){
     const row=document.createElement('div')
     row.textContent='Synthetic '+i+' '+('message for testing the reading position. '.repeat(3))
     el.append(row)
    }
   })
   await submit()
   const end=await metrics()
   await wheel(-380)
   const up=await metrics()
   await respond()
   const after=await metrics()
   console.log(key,width,'height/max/panel',end.height,end.max,end.panel,end.layout,'send/up/reply/y',end.top,up.top,after.top,after.y)
   if(baseline)continue
   const nearBottom=m=>Math.abs(m.max-m.top)<=2
   const stable=async (top,y,what)=>{
    const m=await metrics()
    assert.ok(Math.abs(m.top-top)<=2&&m.y===y,JSON.stringify({key,width,what,top,y,m}))
   }
   assert.ok(end.max>2500&&end.panel<=height&&nearBottom(end))
   assert.ok(up.top<end.top-180)
   await stable(up.top,end.y,'reply while reading')
   await field.focus()
   await p.keyboard.type('yes type a long sentence')
   for(const k of ['ArrowLeft','Space','Backspace'])await p.keyboard.press(k)
   await p.waitForTimeout(120)
   await stable(up.top,end.y,'typing')
   await field.fill('')
   await p.evaluate(async()=>{
    const poll=window.loadAdminNotifications||window.loadDoctorNotifications||window.loadNotifications||window.loadAppointments||window.loadDiagnostics||window.loadInventory||window.loadPatientFlow||window.loadQueue
    if(poll)await poll()
   })
   await p.waitForTimeout(100)
   await stable(up.top,end.y,'poll')
   await wheel(126)
   assert.ok((await metrics()).top>up.top)
   const latest=p.locator('.hsas-latest')
   assert.equal(await latest.count(),1)
   assert.ok(await latest.isVisible())
   if(width===1366){await latest.focus();await p.keyboard.press('Enter')}
   else await latest.tap()
   assert.ok(nearBottom(await metrics()))
   assert.ok(!await latest.isVisible())
   const horizontal=chat.locator('.hsas-scroll').last()
   assert.ok(await horizontal.evaluate(el=>{el.scrollLeft=90;return el.scrollLeft>0}))
   await wheel(300)
   assert.equal(await y(),end.y)
   await submit()
   await wheel(-75)
   const reading=await metrics()
   assert.ok(reading.max-reading.top>50)
   await respond()
   await stable(reading.top,reading.y,'typing indicator replaced')
   await submit()
   await wheel(-20)
   await respond()
   assert.ok(nearBottom(await metrics()),'near-bottom follow')
   await wheel(-100000)
   assert.equal((await metrics()).top,0)
   await wheel(-300)
   assert.equal(await y(),end.y)
   assert.equal(await chat.getByText(/^Synthetic 0 /).count(),1)
   assert.equal(await chat.getByText(/^Synthetic \d+ /).count(),65)
   if(width!==1366){
    const cdp=await p.context().newCDPSession(p)
    async function swipe(direction){
     const r=await chat.boundingBox()
     const x=Math.round(r.x+0.55*r.width)
     for(let j=0;j<=10;j++){
      const y=Math.round(r.y+r.height*(0.5+direction*(0.32-j*.064)))
      await cdp.send('Input.dispatchTouchEvent',{type:j?'touchMove':'touchStart',touchPoints:[{x,y}]})
      await p.waitForTimeout(26)
     }
     await p.waitForTimeout(130)
     await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]})
     await p.waitForTimeout(300)
    }
    await swipe(1)
    const down=await metrics()
    assert.ok(down.top>15,'touch down '+JSON.stringify(down))
    await swipe(-1)
    assert.ok((await metrics()).top<down.top-10,'touch up')
    await wheel(450)
    const old=await metrics()
    await p.setViewportSize({width,height:width===375?420:260})
    await p.waitForTimeout(220)
    await stable(old.top,old.y,'keyboard open')
    const rect=await field.boundingBox()
    assert.ok(rect.y>=0&&rect.y+rect.height<=p.viewportSize().height)
    await p.setViewportSize({width,height})
    await p.waitForTimeout(200)
    await stable(old.top,old.y,'keyboard close')
    await cdp.detach()
   }
   await chat.evaluate(box=>{
    if(HSASChat.bind(box)!==HSASChat.bind(box))throw Error('duplicate controller')
    const first=box.firstElementChild,old=first.getBoundingClientRect().top
    const f=document.createDocumentFragment()
    const row=document.createElement('div')
    row.textContent='Earlier message'
    f.append(row)
    HSASChat.bind(box).prepend(f)
    if(Math.abs(first.getBoundingClientRect().top-old)>3)throw Error('prepend moved reading position')
   })
   await latest.click()
   assert.ok(nearBottom(await metrics()))
  }
  await p.close()
 }
 assert.deepEqual(issues,[])
})
