// Human-readable display only. Form submissions, URLs and machine values stay intact.
(() => {
  const format = text => text
    .replace(/\b(\d{4})-(\d{2})-(\d{2})(?:T(?=\d\d:))?/g,
      (full,y,m,d) => d+'/'+m+'/'+y+(full.endsWith('T')?' ':''))
    .replace(/\b([01]?\d|2[0-3]):([0-5]\d)(?::[0-5]\d(?:\.\d+)?)?\b(?![:\d]|\s*[ap]m\b)/gi,
      (_,h,m) => String(+h%12||12).padStart(2,'0')+':'+m+(+h>=12?' PM':' AM'));
  function display(node) {
    if(node.nodeType===3) {
      const parent=node.parentElement;
      if(!parent || !/[0-9][:-][0-9]/.test(node.data) ||
         parent.closest('script,style,textarea,code,[contenteditable=true]')) return;
      const value=format(node.data);
      if(value!==node.data){
        if(parent.tagName==='OPTION'&&!parent.hasAttribute('value')) parent.value=parent.text;
        node.data=value;
      }
      return;
    }
    if(node.nodeType!==1 || /^(SCRIPT|STYLE|TEXTAREA)$/.test(node.tagName)) return;
    if(node.tagName==='TABLE' && node.parentElement){
      let box=node.parentElement;
      if(!box.classList.contains('hsas-scroll')){
        if(box.childElementCount>1 || !box.matches('.overflow-x-auto,.overflow-auto')){
          box=document.createElement('div');
          node.before(box);
          box.append(node);
        }
        box.classList.add('hsas-scroll');
        box.tabIndex=0;
      }
    }
    for(const child of [...node.childNodes]) display(child);
  }
  display(document.body);
  new MutationObserver(changes=>{
    for(const item of changes){
      if(item.type==='characterData')display(item.target);
      for(const child of item.addedNodes)display(child);
    }
  }).observe(document.body,{subtree:true,childList:true,characterData:true});

  const root=document.documentElement;
  const nav=document.querySelector('nav');
  const row=nav?.matches('.justify-between')?nav:nav?.querySelector('.justify-between');
  let drawer;
  if(row){
    // Move the existing controls intact so role permissions and handlers stay identical.
    const actions=[...row.children].slice(1);
    const menu=document.createElement('button');
    menu.id='hsasMenu';
    menu.setAttribute('aria-label','Open navigation');
    menu.setAttribute('aria-controls','hsasDrawer');
    menu.setAttribute('aria-expanded','false');
    menu.innerHTML='<svg width="26" height="26" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2"><path d="M3 5h18M3 12h18M3 19h18"/></svg>';
    drawer=document.createElement('dialog');
    drawer.id='hsasDrawer';
    drawer.setAttribute('aria-label','Navigation');
    drawer.innerHTML='<button aria-label="Close navigation">×</button>';
    document.body.append(drawer);
    menu.onclick=()=>{
      drawer.showModal();
      menu.setAttribute('aria-expanded','true');
    };
    drawer.addEventListener('close',()=>menu.setAttribute('aria-expanded','false'));
    drawer.addEventListener('click',e=>{
      if(e.target.closest('button,a')||e.clientX<drawer.getBoundingClientRect().left)drawer.close();
    },true);
    const mobile=matchMedia('(max-width:1023px)');
    function adapt(){
      drawer.close();
      if(mobile.matches){drawer.append(...actions);row.append(menu)}
      else {menu.remove();row.append(...actions)}
    }
    mobile.addEventListener('change',adapt);
    adapt();
  }

  const panel=document.querySelector('#adminChatPanel,#chatPanel,#chatbotContainer');
  const toggle=document.querySelector('#chatMobileToggle,#adminChatToggle,#chatToggle,#chatbotToggle');
  const close=document.querySelector('#adminChatClose,#chatClose,#closeChatbot');
  toggle?.setAttribute('aria-label','Open assistant');
  close?.setAttribute('aria-label','Close assistant');
  document.querySelector('#notifToggle')?.setAttribute('aria-label','Notifications');
  if(toggle?.id==='chatMobileToggle'){
    const wide=matchMedia('(min-width:1280px)');
    wide.addEventListener('change',()=>panel.classList.toggle('hidden',!wide.matches));
  }
  function fit(){
    const v=window.visualViewport;
    if(v?.scale>1.01)return;
    const height=v?.height||innerHeight;
    root.style.setProperty('--available-height',height+'px');
    root.style.setProperty('--view-top',(v?.offsetTop||0)+'px');
    root.classList.toggle('compact-height',height<370);
    const floating=panel?.offsetWidth&&getComputedStyle(panel).position==='fixed';
    root.classList.toggle('chat-active',!!floating);
  }
  fit();
  window.addEventListener('resize',fit);
  window.visualViewport?.addEventListener('resize',fit);
  window.visualViewport?.addEventListener('scroll',fit);
  if(panel)new MutationObserver(fit).observe(panel,{attributes:true,attributeFilter:['class']});
  window.hsasBack=()=>{
    if(drawer?.open){drawer.close();return true}
    const modal=[...document.querySelectorAll('div[id$="Modal"],#notifPanel')].find(el=>el.offsetWidth);
    if(modal){
      // Some original dialogs use inline display, others toggle utility classes.
      const dismiss=window['close'+modal.id[0].toUpperCase()+modal.id.slice(1)];
      if(typeof dismiss==='function')dismiss();
      else modal.classList.add('hidden');
      return true;
    }
    if(panel?.offsetWidth && getComputedStyle(panel).position==='fixed'){
      document.activeElement?.blur();
      close?.click();
      return true;
    }
    return false;
  };
  window.addEventListener('pageshow',e=>{if(e.persisted)location.reload()});
  // Reuse existing cards as shortcuts without adding menus or changing their layout.
  const links = {totalAppointments:'/appointment',occupancyRate:'/patient-flow',
    totalAlerts:'/inventory',labPending:'/diagnostics',cardTodayAppts:'/appointment',
    cardLabPending:'/diagnostics',cardEmergency:'/patient-flow'};
  for(const [id,href] of Object.entries(links)){
    const stat=document.getElementById(id);
    const card=stat?.closest('.card')||stat?.parentElement;
    if(!card || !['/admin-dashboard','/doctor-dashboard'].includes(location.pathname))continue;
    card.tabIndex=0;
    card.setAttribute('role','link');
    card.style.cursor='pointer';
    card.onclick=()=>location.assign(href);
    card.onkeydown=e=>{if(e.target===card&&!card.isContentEditable&&e.key==='Enter')card.click()};
  }

  const settings=document.querySelector('#agentSettings');
  if(settings){
    const form=settings.querySelector('#agentPrefs'),wait=settings.querySelector('#agentWait');
    const feedback=settings.querySelector('#agentFeedback');
    const options={select_doctor:'Choose a doctor for my booking requests',reassign:'Transfer to another doctor',
      reschedule:'Change appointment date or time',waitlist:'Book released slots from my waiting list',
      missed:'Rebook a verified missed visit once',followup:'Book clinician-requested follow-ups and report reviews',
      urgent:'Book clinician-marked urgent visits',inpatient:'Book inpatient consultations',reminders:'Send appointment reminders'};
    function checkbox(container,key,label){
      const box=document.createElement('input'),line=document.createElement('label');
      box.type='checkbox';box.name=key;line.className='flex items-center gap-2 min-h-12';
      line.append(box,label);settings.querySelector(container).append(line);
    }
    Object.entries(options).forEach(([k,v])=>checkbox('#agentPermissions',k,v));
    ['Mon','Tue','Wed','Thu','Fri','Sat','Sun'].forEach((v,i)=>checkbox('#agentDays','day'+(i+1),v));
    let saved;
    async function send(path,method='GET',body){
      const r=await fetch('/api/appointments/agent/'+path,{method,headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
      const data=await r.json();
      if(!r.ok)throw Error(data.message||'Unable to save');
      return data;
    }
    async function load(){
      const data=await send('preferences');
      saved=data.preferences;
      for(const [field,list] of [['doctor_id',data.doctors],['department_id',data.departments]]){
        form.elements[field].replaceChildren(new Option('Any',''),...list.map(([id,name])=>new Option(name,id)));
      }
      for(const [key,value] of Object.entries(saved)){
        if(key==='days')for(let i=1;i<=7;i++)form.elements['day'+i].checked=value.includes(i);
        else if(key in options)form.elements[key].checked=value;
        else form.elements[key].value=value??'';
      }
      settings.querySelector('#agentWaiting').textContent=data.waiting.map(w=>'Waiting list #'+w.id+' · '+w.first_day+' to '+w.last_day).join(' | ');
      form.querySelector('button').disabled=false;
    }
    function action(fn){
      return async e=>{
        e.preventDefault();
        feedback.textContent='Saving…';
        try{await fn();await load();feedback.textContent='Saved.'}
        catch(err){feedback.textContent=err.message}
      };
    }
    form.onsubmit=action(async()=>{
      const data={days:[]};
      for(const k of Object.keys(options))data[k]=form.elements[k].checked;
      for(const k of ['department_id','doctor_id','start','end'])data[k]=form.elements[k].value||null;
      for(let i=1;i<=7;i++)if(form.elements['day'+i].checked)data.days.push(i);
      await send('preferences','PUT',data);
    });
    wait.onsubmit=action(()=>send('waitlist','POST',{...Object.fromEntries(new FormData(wait)),department:saved.department_id}));
    settings.querySelector('#leaveWait').onclick=action(()=>send('waitlist','DELETE'));
    settings.ontoggle=()=>{if(settings.open)load().catch(e=>feedback.textContent=e.message)};
  }

  const clinical=document.querySelector('#agentClinical');
  if(clinical){
    const {kind,department,record}=clinical.elements;
    const feedback=clinical.querySelector('[role=status]');
    const path='/api/appointments/agent/clinical';
    kind.onchange=async()=>{
      record.value='';
      clinical.elements.namedItem('item').parentElement.hidden=kind.value!=='inpatient';
      feedback.textContent='';
      clinical.querySelector('#agentRecord').textContent=({
        urgent:'Consultation ID',diagnostic:'Lab test request ID',inpatient:'Patient flow entry ID',priority:'Waiting-list entry ID'
      })[kind.value]||'Appointment ID';
      department.required=['urgent','inpatient'].includes(kind.value);
      department.parentElement.hidden=!department.required;
      if(department.required&&!department.options.length){
        try{
          const data=await (await fetch(path)).json();
          department.replaceChildren(new Option('Select department',''),...data.departments.map(([id,name])=>new Option(name,id)));
        }catch{feedback.textContent='Unable to load departments.'}
      }
    };
    clinical.onsubmit=async e=>{
      e.preventDefault();
      const button=clinical.querySelector('button');
      button.disabled=true;
      try{
        const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.fromEntries(new FormData(clinical)))});
        const d=await response.json();
        feedback.textContent=d.message||d.status||(d.event?'Event #'+d.event+' '+d.state+' '+(d.result.reference||d.result.reason||''):'Unable to submit');
      }catch{feedback.textContent='Unable to verify instruction. Check activity.'}
      finally{button.disabled=false}
    };
  }
  const loaders={
    '/dashboard':['refreshAll'],
    '/doctor-dashboard':['loadAppointments','loadPatients','loadLabTests','loadDoctorAnalytics','loadDoctorNotifications','loadDoctorLabReadiness','loadDoctorPrescriptions'],
    '/lab-dashboard':['loadAll'],
    '/admin-dashboard':['loadDashboard','loadManagementTables','loadAdminNotifications','loadAdminAppointments','loadUsers'],
    '/appointment':['loadAppointments'],'/inventory':['loadInventory','loadAdvancedPanels'],
    '/diagnostics':['loadDiagnostics'],'/patient-flow':['loadPatientFlow']
  }[location.pathname];
  if(!loaders)return;
  let version, busy=false;
  async function sync(){
    if(busy||document.hidden||document.activeElement?.matches('input,textarea,select')||
       [...document.querySelectorAll('div[id$="Modal"]')].some(el=>el.offsetWidth))return;
    busy=true;
    try{
      const r=await fetch('/api/v1/revision',{cache:'no-store'});
      if(r.status===401){location.replace('/login');return}
      if(!r.ok)return;
      const data=await r.json();
      if(version!==undefined && version!==data.version)
        await Promise.all(loaders.map(k=>window[k]?.()));
      version=data.version;
    }catch(e){/* Retry on the next foreground poll. */}
    finally{busy=false}
  }
  sync();
  setInterval(sync,5000);
  document.addEventListener('visibilitychange',sync);
})();
