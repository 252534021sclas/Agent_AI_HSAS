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
const shots=path.join(dir,'documentation',original?'comparison':'responsive/functional')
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
test('Original HSAS pages and hosted phone sessions',{timeout:400000},async t=>{
 const base=await start(t)
 const reference=original?await start(t,original):null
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
 const desktop=await view(base)
 const ref=original?await view(reference):null
 async function shot(p,key,route,suffix){
  await p.goto((p===ref?reference:base)+route,{waitUntil:'load',timeout:45000})
  await p.evaluate(()=>document.fonts.ready);await p.waitForTimeout(1300)
  const tailwind=await p.evaluate(()=>getComputedStyle(document.querySelector('.flex')).display)
  assert.equal(tailwind,'flex','Tailwind failed on '+route)
  await p.screenshot({path:path.join(shots,key+'-'+suffix+'.png'),animations:'disabled'})
  return p.evaluate(()=>[...document.querySelectorAll('nav,h1,h2,h3,form,button[id]')].filter(el=>el.getBoundingClientRect().y<850).map(el=>{
    const s=getComputedStyle(el),box=el.getBoundingClientRect()
    return [el.id||el.tagName,Math.round(box.x),Math.round(box.y),Math.round(box.width),s.fontFamily,s.backgroundColor,s.color]
  }))
 }
 async function compare(name,route){
  console.log('checking',name);const before=ref?await shot(ref,name,route,'original'):null
  const after=await shot(desktop,name,route,'restored')
  if(before){
   const diff=await desktop.evaluate(async images=>{
    const bytes=await Promise.all(images.map(async data=>{
     const image=new Image();image.src='data:image/png;base64,'+data;await image.decode()
     const canvas=document.createElement('canvas');canvas.width=image.width;canvas.height=image.height
     const ctx=canvas.getContext('2d');ctx.drawImage(image,0,0)
     return new Uint32Array(ctx.getImageData(0,0,image.width,image.height).data.buffer)
    }))
    return (100*bytes[0].filter((px,i)=>px!==bytes[1][i]).length/bytes[0].length).toFixed(3)
   },['original','restored'].map(label=>fs.readFileSync(path.join(shots,name+'-'+label+'.png')).toString('base64')))
   console.log('comparison',name,'changed pixels',diff+'%','layout match',JSON.stringify(before)===JSON.stringify(after))
  }
 }
 await compare('login','/login')
 await compare('signup','/signup')
 for(const [role,route,key,prompt] of roles){
  if(ref)assert.equal((await ref.request.post(reference+'/login',{data:credentials(role)})).status(),200)
  await desktop.goto(base+'/login')
  await desktop.click('[data-role="'+role+'"]')
  await desktop.fill('#username',role)
  await desktop.fill('#password','test-only-password')
  await desktop.click('button[type=submit]')
  await desktop.waitForURL(base+route)
  await compare(key,route)
  const phone=await view(base,375)
  await phone.goto(base+'/login')
  await phone.click('[data-role="'+role+'"]')
  await phone.fill('#username',role)
  await phone.fill('#password','test-only-password')
  await phone.click('button[type=submit]')
  await phone.waitForURL(base+route)
  await phone.waitForLoadState('load');await phone.waitForTimeout(900)
  if(key==='patient'){
   await phone.click('#agentSettings summary')
   await phone.locator('#agentPrefs button:enabled').waitFor()
   const selection=phone.locator('#agentPrefs [name=select_doctor]')
   const originalSelection=await selection.isChecked()
   for(const flag of [!originalSelection,originalSelection]){
    await selection.setChecked(flag)
    const saved=phone.waitForResponse(r=>r.url().endsWith('/agent/preferences')&&r.request().method()==='PUT')
    await phone.click('#agentPrefs button')
    assert.equal((await (await saved).json()).preferences.select_doctor,flag)
    await phone.locator('#agentFeedback').getByText('Saved.').waitFor()
    assert.equal((await (await desktop.request.get(base+'/api/appointments/agent/preferences')).json()).preferences.select_doctor,flag)
   }
   assert.equal(await phone.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true)
   await phone.click('#agentSettings summary')
  }
  if(key==='doctor'){
   await phone.locator('details:has(#agentClinical) summary').click()
   await phone.selectOption('#agentClinical [name=kind]','inpatient')
   await phone.waitForFunction(()=>document.querySelector('#agentClinical [name=department]').options.length>1)
   assert.equal(await phone.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true)
  }
  const toggle=key==='patient'?'#chatMobileToggle':key==='admin'?'#adminChatToggle':'#chatToggle'
  await phone.click(toggle)
  const field=phone.locator(key==='admin'?'#adminChatInput':'#chatInput')
  await field.fill(prompt)
  const reply=phone.waitForResponse(r=>r.url()===base+'/chat/'+key)
  await phone.click(key==='admin'?'#adminChatSend':'#chatSend')
  const data=await (await reply).json()
  assert.ok(data.table?.rows?.length, key+' table')
  await phone.locator('#adminChatMessages table,#chatMessages table').first().waitFor()
  const dimensions=await phone.evaluate(()=>{
    const box=document.querySelector('#chatMessages,#adminChatMessages')
    box.scrollTop=box.scrollHeight
    const panel=document.querySelector('#chatPanel,#adminChatPanel')
    return [box.clientHeight,box.scrollHeight,panel.clientWidth,innerWidth]
  })
  assert.ok(dimensions[0]>50&&dimensions[1]>=dimensions[0]&&dimensions[2]<=dimensions[3])
  await phone.screenshot({path:path.join(shots,key+'-phone.png'),animations:'disabled'})
  await phone.setViewportSize({width:360,height:420})
  await field.focus()
  await phone.waitForTimeout(400)
  const rect=await field.boundingBox()
  const layout=await phone.evaluate(()=>[document.documentElement.scrollWidth,innerWidth,visualViewport.height])
  console.log('phone',key,layout,'input',Math.round(rect.y+rect.height))
  assert.ok(rect.width>100 && rect.y>=0&&rect.y+rect.height<=421&&rect.x>=0&&rect.x+rect.width<=361)
  assert.ok(await phone.evaluate(()=>window.hsasBack()))
  await field.waitFor({state:'hidden'})
  if(key==='patient'){
   await phone.click(toggle)
   for(const [question,expected] of [['book appointment','department'],['Cardiology','choose a doctor'],['1','Available slots'],['1','Confirm booking'],['yes','booked successfully']]){
    const response=phone.waitForResponse(r=>r.url()===base+'/chat/patient')
    await field.fill(question)
    await phone.click('#chatSend')
    assert.ok((await (await response).json()).reply.includes(expected))
    await phone.locator('#chatMessages').getByText(expected,{exact:false}).last().waitFor({state:'attached'})
   }
   const webList=await (await desktop.request.get(base+'/api/appointments')).json()
   assert.ok(webList.some(x=>x.booking_source==='chatbot'&&x.status==='Booked'))
   console.log('mobile chatbot booking visible to browser')
  }
  await phone.goto(base+'/logout')
  assert.equal((await phone.request.get(base+'/api/v1/me')).status(),401)
  await phone.close()
 }
 const phone=await view(base,390)
 for(const p of [phone,desktop])await p.request.post(base+'/login',{data:credentials('Administrator')})
 await phone.goto(base+'/admin-dashboard',{waitUntil:'load'})
 await phone.locator('#totalAlerts').click()
 await phone.waitForURL(base+'/inventory')
 for(const [route,prompt,endpoint] of [['/appointment','show all appointments today','/api/role-chatbot'],['/diagnostics','show pending tests','/chat/diagnostic'],['/patient-flow','show bed availability','/chat/patient-flow'],['/inventory','show low stock','/api/role-chatbot']]){
  await phone.goto(base+route,{waitUntil:'load'})
  await phone.click('#chatbotToggle')
  await phone.fill('#chatInput',prompt)
  const reply=phone.waitForResponse(r=>r.url()===base+endpoint)
  await phone.click('#sendMessage')
  const d=await (await reply).json()
  assert.equal(d.success,true,route)
  assert.ok(d.table?.rows?.length)
  await phone.locator('#chatMessages table').first().waitFor()
  console.log('module',route,d.table?.rows?.length)
  await phone.click('#closeChatbot')
 }
 await desktop.goto(base+'/inventory',{waitUntil:'load'})
 const inventory=await (await phone.request.get(base+'/api/inventory')).json()
 const item=inventory[0]
 for(const [writer,reader,count] of [[desktop,phone,1731],[phone,desktop,1732]]){
  const change=await writer.request.put(base+'/api/inventory/'+item.id+'/update',{data:{stock_level:count}})
  assert.ok((await change.json()).success)
  await reader.waitForFunction(value=>document.body.innerText.includes(value),String(count),{timeout:20000})
  console.log('synced',count)
 }
 assert.deepEqual(issues,[])
})