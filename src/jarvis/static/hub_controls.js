'use strict';
// Loaded when needed. No sessions, links, guest credentials or prompts in storage.
(()=>{
  const panel=node('dialog');panel.id='desktop-hub';panel.setAttribute('aria-labelledby','hub-title');
  const header=node('header'), title=node('h2'), body=node('main'), status=node('p','','hub-status');
  title.id='hub-title';status.id='hub-status';status.setAttribute('role','status');
  const close=button('close','Close',()=>panel.close());
  panel.append(header,body,status);document.body.append(panel);
  let epoch=0,busy=false,timer,observing=false,view='',monitor=null;
  function current(id){return id===epoch&&panel.open&&state.token&&!$('shell').hidden;}
  function say(message='',error=false){
    status.textContent=message;status.classList.toggle('error',error);
  }
  function button(id,label,run,style='quiet'){
    const item=node('button',label,style);item.type='button';item.id='hub-'+id;
    item.onclick=()=>{if(!busy||id==='close')run();};return item;
  }
  function group(tag,cls,items){
    const el=node(tag,undefined,cls);el.append(...items);return el;
  }
  const line=(...items)=>group('div','hub-line',items);
  const card=(...items)=>group('section','',items);
  const desc=text=>node('p',text);
  function cleanup(){
    epoch++;busy=false;observing=false;monitor=null;clearTimeout(timer);
    body.replaceChildren();body.removeAttribute('aria-busy');say();
  }
  panel.onclose=()=>{if(!panel.open)cleanup();};
  function exit(){
    if(panel.open)panel.close();
    cleanup();
  }
  window.addEventListener('pagehide',exit);
  $('lock').addEventListener('click',exit);
  const observer=new MutationObserver(()=>{
    if(panel.open&&($('shell').hidden||!$('approval').hidden))exit();
  });
  for(const el of [$('approval'),$('shell')])observer.observe(el,{attributes:true,attributeFilter:['hidden']});
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden&&panel.open&&(observing||$('hub-password')))exit();
    else if(!document.hidden&&panel.open&&monitor&&!busy)server();
  });
  async function request(action,fields,done,loading='Checking…'){
    if(busy||!current(epoch))return;
    const ticket=epoch;busy=true;clearTimeout(timer);
    const controls=[...body.querySelectorAll('button:enabled,input:enabled,select:enabled')];
    controls.forEach(item=>item.disabled=true);
    body.setAttribute('aria-busy','true');say(loading);
    try{
      const response=await api('desktop/'+action,fields);
      if(!current(ticket))return;
      say();done(response);
    }catch(e){
      if(!current(ticket))return;
      say(e.message||'The laptop did not respond. Try again.',true);
      if(!body.childElementCount)body.append(button('retry','Try again',view==='kits'?kits:server));
    }finally{
      if(current(ticket)){
        busy=false;controls.forEach(item=>item.disabled=false);body.removeAttribute('aria-busy');
        if(monitor&&action==='copy-password')schedule(monitor);
      }
    }
  }
  function confirmDialog(question,detail,proceed,run,back){
    clearTimeout(timer);observing=false;monitor=null;say();
    body.replaceChildren(card(node('h3',question),desc(detail),
      line(button('back','Go back',back),button('confirm',proceed,run,'primary'))));
    $('hub-back').focus();panel.scrollTop=0;
  }
  function server(){
    cleanup();request('status',{},showServer,'Checking the guest server…');
  }
  function changePassword(data){
    clearTimeout(timer);observing=false;monitor=null;say();
    const fields=[];
    function field(id,label){
      const input=node('input');input.type='password';input.autocomplete='new-password';
      input.autocapitalize='none';input.spellcheck=false;input.minLength=14;input.maxLength=80;
      input.id='hub-'+id;fields.push(input);
      const row=node('label',label);row.append(input);return row;
    }
    function save(){
      const [a,b]=fields;
      if(!/^[!-~]{14,80}$/.test(a.value)){say('Use 14–80 letters, numbers or punctuation marks without spaces.',true);a.focus();return;}
      if(a.value!==b.value){say('The passwords do not match. Please retype the second one.',true);b.focus();return;}
      const password=a.value;a.value=b.value='';
      request('password',{password},next=>{
        showServer(next);say('Password saved. Sharing is still off.');
      },'Saving the guest password…');
    }
    body.replaceChildren(card(node('h3',data.password_set?'Replace guest password':'Set a guest password'),
      desc('Use a unique password of 14–80 characters without spaces. Anyone with the link and this password can chat while sharing is on.'),
      field('password','New guest password'),field('repeat','Repeat password'),
      line(button('save','Save password',save,'primary'),button('back','Cancel',server))));
    fields[0].focus();
  }
  function showSessions(){
    cleanup();observing=true;
    const container=node('div',undefined,'hub-sessions');
    const caption=node('h3','Active guest chats','hub-space');
    const update=button('refresh-chats','Refresh',showSessions);
    body.replaceChildren(line(caption,update,button('back','Back',server)),
      desc('Live only. Leave this view to clear the messages from this window.'),container);
    panel.scrollTop=0;
    request('sessions',{},data=>{
      if(!data.sessions.length)container.append(desc('Nobody is chatting right now.'));
      const models={lead:'Laptop leads',parallel:'Parallel',worker1:'Worker1',laptop:'Laptop'};
      data.sessions.forEach((item,i)=>{
        const box=card(node('strong','Chat '+(i+1)+' · '+models[item.model]+' · '+item.status));
        for(const message of item.messages){
          box.append(node('strong',message.role==='user'?'Guest':'Model'),
            node('p',message.content,'hub-message'));
          if(message.query)box.append(desc('Web query · '+message.query));
        }
        container.append(box);
      });
      // Expire the displayed snapshot even if the operator leaves it open.
      timer=setTimeout(()=>{if(observing)server();},60000);
    },'Reading active sessions…');
  }
  function schedule(data){
    clearTimeout(timer);
    const waiting=(data.state==='active'&&!data.url&&!data.problem)||['activating','deactivating'].includes(data.state);
    if(!document.hidden)timer=setTimeout(()=>{
      if(!panel.open||document.hidden||busy||monitor!==data)return;
      request('status',{},showServer,waiting?'Checking the link…':'');
    },waiting?3500:60000);
  }
  function showServer(data){
    clearTimeout(timer);observing=false;monitor=data;
    const on=data.state==='active',off=['inactive','failed'].includes(data.state);
    const label=on?(data.url?'Sharing is on':'Getting the link ready…'):off?
      (data.state==='failed'?'Sharing stopped unexpectedly':'Sharing is off'):
      ({activating:'Starting…',deactivating:'Stopping…'}[data.state]||'Server unavailable');
    const statusLine=node('h3',label,'hub-space'+(on&&data.url?' hub-on':''));
    const info=card(line(statusLine,button('refresh','Refresh',server)),
      desc('Guests can chat with the laptop and Worker1. Your saved chats, files and computer controls stay private.'));
    if(data.problem)info.append(desc(data.problem));
    if(data.url){
      const value=node('span',data.url,'hub-value');value.id='hub-link';
      const copy=button('copy-link','Copy link',async()=>{
        const ticket=epoch;
        try{await navigator.clipboard.writeText(data.url);if(current(ticket))say('Guest link copied. Send the password separately.');}
        catch{if(current(ticket))say('Select the address above and copy it manually.',true);}
      });
      info.append(value,line(copy));
    }
    const change=button('change',data.password_set?'Change password':'Set guest password',()=>changePassword(data),data.password_set?'quiet':'primary');
    const password=card(node('h3','Guest password'));
    if(data.password_error)password.append(desc('Check the guest password file permissions on the laptop.'));
    if(data.password_set)password.append(desc('Confirm on the laptop to copy the current password. Keep the confirmation window open while pasting.'));
    const actions=line();
    if(data.password_set)actions.append(button('copy-password','Copy on laptop',()=>request('copy-password',{},
      ()=>say('Confirm on the laptop. The clipboard clears on close or after 60 seconds if unchanged.'),'Opening the laptop prompt…')));
    if(off&&!data.password_error)actions.append(change);
    password.append(actions);
    const start=()=>confirmDialog('Start public sharing?',
      'Anyone with the link and password can use the models for up to four hours. The guest page tells visitors you can see active chats. Closing this window leaves sharing on.',
      'Start sharing',()=>request('start',{},showServer,'Starting the guest server…'),server);
    const stop=()=>confirmDialog('Disconnect all guests?',
      'Stopping ends access for everyone, including people waiting for an answer.',
      'Stop sharing',()=>request('stop',{},showServer,'Stopping the guest server…'),server);
    if(off){
      if(data.password_set)info.append(line(button('start','Start sharing',start,'primary')),desc('Public link · Password required · Stops after 4 hours'));
      else if(!data.password_error)info.append(desc('Set a guest password below to get started.'));
    }else{
      if(on)info.append(desc('Stops after four hours. Stop sharing to change the password.'));
      const controls=line(button('stop','Stop sharing',stop,'quiet hub-danger'));
      if(on)controls.append(button('sessions','View active chats',showSessions));
      info.append(controls);
    }
    body.replaceChildren(info,password);panel.scrollTop=0;
    schedule(data);
  }
  function anywhere(){
    const steps=node('ol');
    for(const text of ['Copy text from a browser, email or document.','Press Super + Alt + J on the laptop. Super is the Windows key.','Click Paste, drop selected text or open an email, webpage or text file. Preview what JARVIS will read.','Copy the answer or open an email draft. You choose the recipients and send it yourself.'])steps.append(node('li',text));
    body.replaceChildren(card(node('h3','Work with text from another app'),steps,
      line(button('launch','Open on laptop',()=>request('ask',{},()=>say('Look for Ask JARVIS on the laptop.'),'Opening Ask JARVIS…'),'primary'))));
  }
  function builds(paths=[]){exit();if(selectWorkspace('chat',{focus:false}))openBuildShelf(paths);}
  function kitReady(data,kind,tools){
    const mod=kind==='mod';
    const actions=line(button('builds','My builds',()=>builds([data.entry]),'primary'));
    if(!mod&&tools.blender)actions.append(blender());
    const ask=button('continue','Ask JARVIS to edit',()=>{
      const error=continueShelfBuild(data.entry);
      if(error){say(error,true);return;}
      exit();$('prompt').focus();
    });
    body.replaceChildren(card(node('h3','Your project is ready'),node('span',data.entry,'hub-value'),
      desc(mod?'Open the folder in My builds. Edit HelloMod.java, then follow README.md to rebuild the JAR.':
        'In My builds, open the project folder. Open Grove.blend in Blender to edit the scene. Grove.obj contains the mesh.'),
      actions,line(ask,button('back','New project',kits))));
    if(!mod&&tools.blender)body.append(exportControls(data.folder));
    panel.scrollTop=0;
  }
  function exportControls(folder){
    const source=node('select'),preset=node('select'),detail=desc('');
    source.id='hub-scene-source';preset.id='hub-scene-preset';
    source.add(new Option('Blender scene · Grove.blend','scene'));
    source.add(new Option('Edited mesh · Grove.obj','mesh'));
    for(const [key,label] of [['glb','GLB · Games and web'],['obj','OBJ · Other 3D editors'],['stl','STL · 3D printing']]){
      preset.add(new Option(label,key));
    }
    const file=node('label','Export from'),format=node('label','File type');
    file.append(source);format.append(preset);
    function explain(){
      detail.textContent={
        glb:source.value==='scene'?'Static model with supported materials. Pack textures into the scene first.':'Static model from the OBJ mesh, without external materials.',
        obj:'Geometry, normals and UVs, with Z up. No external materials.',
        stl:'Binary geometry. One scene unit becomes 1,000 mm. Check scale and printability in a slicer.'
      }[preset.value];
    }
    preset.onchange=source.onchange=explain;explain();
    const save=button('scene-export','Export a copy',()=>{
      request('scene-export',{folder,source:source.value,preset:preset.value},result=>{
        body.replaceChildren(card(node('h3','Export checked in Blender'),
          node('span',result.entry,'hub-value'),
          desc(result.objects+' mesh '+(result.objects===1?'object':'objects')+' · '+result.triangles.toLocaleString()+' triangles'),
          line(button('result','Find export in My builds',()=>builds([result.entry]),'primary'),
            button('again','Another format',()=>openExport(folder)))));
        panel.scrollTop=0;
      },'Exporting a copy and checking it in Blender…');
    },'primary');
    return card(node('h3','Export 3D model'),desc('Save your changes first. JARVIS reads the selected file from '+folder+'.'),
      file,format,detail,line(save));
  }
  function openExport(folder){
    body.replaceChildren(exportControls(folder),line(button('builds','My builds',()=>builds([folder+'/Grove.obj']))));
    say();panel.scrollTop=0;
  }
  function blender(){return button('blender','Open Blender',()=>request('blender',{},()=>say('Opening Blender on the laptop. Choose File → Open to load a scene.'),'Starting Blender…'));}
  function kits(){
    cleanup();view='kits';title.textContent='Start a project';
    request('kits',{},tools=>{
      body.append(card(node('h3','Minecraft mods'),
        desc('Create a private Forge or Fabric mod, add recipes to a mod or check a CurseForge pack.'),
        line(button('workshop','Open mod workshop',()=>workshop(),'primary'))));
      for(const [kind,label,detail,action] of [
        ['mod','Minecraft mod example','A small Fabric 26.1 starter with source and a test JAR.','Copy example'],
        ['scene','3D scene','An editable Blender scene with four objects and an OBJ mesh.','Create scene']
      ]){
        const create=button(kind,action,()=>request('kit',{kind},data=>kitReady(data,kind,tools),'Creating an editable copy…'),'primary');
        const actions=line(create);
        if(!tools[kind]){create.disabled=true;create.textContent='Starter unavailable';}
        if(kind==='scene'&&tools.blender)actions.append(blender());
        const starter=card(node('h3',label),desc(detail),actions);
        if(kind==='mod'){create.className='quiet';body.append(starter);}
        else body.insertBefore(starter,body.children[1]);
      }
      body.append(line(button('builds','Find my builds',builds)));
    },'Checking installed tools…');
  }
  let workshopLoading;
  async function workshop(folder=''){
    cleanup();view='mods';title.textContent='Minecraft mods';
    const ticket=epoch;
    if(!workshopLoading)workshopLoading=new Promise((resolve,reject)=>{
      const js=node('script');js.src='/mod_workshop.js';js.onload=resolve;js.onerror=reject;
      document.head.append(js);
    });
    try{
      await workshopLoading;
      if(!current(ticket))return;
      await window.mountModWorkshop({folder,body,panel,card,line,desc,say,builds,exit,kits,workshop,current:()=>current(ticket)});
    }catch(error){
      if(!current(ticket))return;
      if(!window.mountModWorkshop)workshopLoading=null;
      body.replaceChildren(line(button('back','Back to projects',kits),button('retry','Try again',()=>workshop(folder))));
      say(error.message||'Refresh JARVIS to open the workshop.',true);
    }
  }
  function open(key,folder){
    if(!state.token||state.approval||$('shell').hidden||document.querySelector('dialog:modal'))return;
    cleanup();view=key;
    const [name,icon,run]={
      mods:['Minecraft mods','projects',()=>workshop(folder)],
      scene:['Export 3D model','projects',()=>openExport(folder)],
      kits:['Start a project','projects',kits],ask:['Ask anywhere','pages',anywhere],
      server:['Share with friends','share',server]
    }[key];
    title.textContent=name;header.replaceChildren(uiIcon(icon,22),title,close);
    panel.showModal();run();panel.scrollTop=0;
  }
  window.openDesktopHub=open;
})();
