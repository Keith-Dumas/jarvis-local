'use strict';
// A pairing receipt stays in this dialog's memory. Never put it in a URL,
// persistent storage, the chat draft, a console message or a model request.
(()=>{
  function button(text,click,cls='quiet'){
    const b=node('button',text,cls);b.type='button';b.onclick=click;return b;
  }
  const row=(...children)=>{const r=node('div',undefined,'pc-row');r.append(...children);return r;};
  const hint=text=>node('p',text,'muted');
  const date=seconds=>new Date(seconds*1000).toLocaleString(undefined,{dateStyle:'medium',timeStyle:'short'});
  const labels={
    ai:['Run an AI model','Let this PC answer questions or help build software.','quick_ai.py'],
    docs:['Check documents','Check text for repeated lines or training examples. No AI needed.','quick_docs.py'],
    compute:['Test a PC','Check hardware and run a short compression test. No AI needed.','quick_pc.py']
  };
  const linkName=kind=>kind==='compute'?'jarvis-helper.zip':'jarvis-'+kind+'-helper.zip';
  function open(){
    if(!state.token||$('shell').hidden||state.approval||$('add-pc-dialog'))return;
    cancelSelectionLoad();
    const owner=state.token, panel=node('dialog'), content=node('div'), title=node('h2','Add PC');
    title.id='pc-wizard-title';title.tabIndex=-1;panel.id='add-pc-dialog';
    panel.setAttribute('aria-labelledby',title.id);
    const step=node('div','','pc-step'),status=node('p','','pc-feedback');
    status.setAttribute('role','status');
    const close=button('Close',()=>{if(!close.disabled)panel.close();});
    panel.addEventListener('cancel',event=>{if(close.disabled)event.preventDefault();});
    const header=row(title,close);header.classList.add('pc-title');
    panel.append(header,step,content,status);document.body.append(panel);
    let current=0,busy=false,info,disposable=null;
    const live=()=>panel.open&&state.token===owner&&!$('shell').hidden;
    const cleanup=()=>{
      if(disposable){URL.revokeObjectURL(disposable);disposable=null;}
    };
    function clear(phase){
      ++current;cleanup();content.replaceChildren();status.textContent='';
      step.textContent=phase;step.hidden=!phase;panel.scrollTop=0;
      title.focus({preventScroll:true});
    }
    function lock(flag,writing=false){
      busy=flag;close.disabled=flag&&writing;
      content.inert=flag;
      content.setAttribute('aria-busy',String(flag));
    }
    async function run(message,call,done,onFailure){
      if(busy||!live())return;
      const id=current;
      lock(true);status.textContent=message;status.classList.remove('conflict');
      try{
        const value=await call();
        if(id===current&&live()){lock(false);status.textContent='';done(value);}
      }catch(err){
        if(id===current&&live()){
          onFailure?.();
          status.classList.add('conflict');status.textContent=err.message||'Check your connection and try again.';
          status.scrollIntoView({block:'nearest'});
        }
      }finally{if(live())lock(false);}
    }
    const apiCall=body=>{
      if(['prepare','accept','forget','enable','cancel'].includes(body?.action))lock(true,true);
      return api('pc-setup',body);
    };
    function start(){
      clear('');
      content.append(button('Refresh setup',start));
      run('Checking setup…',()=>apiCall(),data=>{
        info=data;clear('');
        if(info.waiting?.length){
          content.append(node('h3','Finish setup'));
          for(const pc of info.waiting){
            if(!Object.hasOwn(labels,pc.kind))continue;
            const card=node('article');
            card.append(node('strong',pc.label),hint(labels[pc.kind][0]+' · Pair by '+date(pc.accept_until)),
              row(button('Get kit again',()=>{
                const data={action:'recover',kind:pc.kind,name:pc.name,revision:pc.revision,confirmed:true};
                run('Opening your existing kit…',()=>apiCall(data),result=>kit(pc.kind,pc.label,result));
              }),button('Choose pairing file',()=>importStep(pc.kind,pc.name),'primary')),
              button('Cancel setup',()=>cancelKit(pc),'pc-link'));
            content.append(card);
          }
        }
        content.append(node('h3','What should the other PC do?'),hint('Choose one job to start. Both PCs need Linux and a private network. You’ll confirm the connection on both.'));
        if(info.paused)content.append(hint('Remote AI is paused. You can prepare a kit now. Choose Security → This PC → Resume remote AI before connecting.'));
        for(const kind of ['ai','docs','compute']){
          if(!info.roles.includes(kind))continue;
          const [name,detail]=labels[kind];
          const b=button('',()=>setup(kind),'pc-option');
          b.setAttribute('aria-label',name);
          const wrap=node('span');
          wrap.append(node('strong',name),node('small',detail));
          b.append(uiIcon(kind==='ai'?'computers':kind==='docs'?'pages':'projects',21),wrap,node('span','›'));
          content.append(b);
        }
        content.append(button('I have a pairing file',()=>importStep(null),'pc-link'));
        if(info.paired.length)content.append(button('Manage paired PCs',manage,'pc-link'));
      });
    }
    function cancelKit(pc){
      clear('Cancel a waiting setup');
      content.append(node('h3',pc.label),hint(labels[pc.kind][0]+' · Pair by '+date(pc.accept_until)),
        node('code',pc.fingerprint),
        node('p','This deletes the waiting key on this computer. You’ll need a new kit to pair it. Existing connections stay in place.'),
        hint('Already installed the helper? Keep its ZIP and use JARVIS Local → Remove this helper there. Cancelling here leaves its files and SSH permission in place.'),
        row(button('Keep setup',start),button('Delete waiting key',()=>{
          const data={action:'cancel',kind:pc.kind,name:pc.name,revision:pc.revision,confirmed:true};
          run('Cancelling setup…',()=>apiCall(data),result=>{
            clear('Setup cancelled');
            content.append(node('p',result.message),button('Back to Add PC',start,'primary'));
          });
        })));
    }
    function setup(kind){
      clear('Step 1 of 3 · This computer');
      const name=node('input');name.id='pc-wizard-name';name.maxLength=52;
      name.placeholder='For example, Office PC';name.autocomplete='off';name.spellcheck=false;
      const days=node('select');
      for(const v of [1,7,14,30])days.add(new Option(v===1?'1 day':v+' days',String(v)));
      days.value='7';
      const field=(label,control)=>{const l=node('label');l.append(node('span',label),control);return l;};
      content.append(node('h3',labels[kind][0]),field('Name the other PC',name));
      const profile=node('select');
      if(kind==='ai'){
        profile.add(new Option('Choose a model',''));
        for(const [key,text] of Object.entries(info.profiles))profile.add(new Option(text,key));
        content.append(field('Installed model',profile),
          hint('You’ll need a dedicated Linux account, a working llama-server and matching GGUF model files there. This kit doesn’t download weights.'));
      }else{
        content.append(hint('Use a regular account on the other PC. The installer requires Python 3.11 or later and an SSH server.'));
      }
      content.append(field('Allow access for',days),hint('The kit contains a public key and a small installer. It allows only this job. Creating it won’t contact the other PC.'));
      if(kind!=='ai'&&info.stopped)content.append(hint('Compute is stopped. Choose Compute → Allow Compute again before connecting a worker.'));
      const create=button('Create setup kit',()=>{
        const label=name.value.trim();
        if(!label){name.focus();status.textContent='Enter a name for the other PC.';return;}
        if(kind==='ai'&&!profile.value){profile.focus();status.textContent='Choose the model installed on that PC.';return;}
        const clean=label.normalize('NFKD').toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-+|-+$/g,'');
        const id=('pc-'+(clean||'helper')).slice(0,26).replace(/-+$/,'');
        const data={kind,name:id,label,days:Number(days.value),action:'prepare',confirmed:true};
        if(kind==='ai')data.profile=profile.value;
        run('Creating your private kit…',()=>apiCall(data),result=>kit(kind,label,result));
      },'primary');
      content.append(row(button('Back',start),create));
      name.focus();
    }
    function kit(kind,label,result){
      clear('Step 2 of 3 · Other computer');
      const blob=new Blob([Uint8Array.from(atob(result.zip_base64),c=>c.charCodeAt(0))],{type:'application/zip'});
      disposable=URL.createObjectURL(blob);
      const link=node('a','Download setup kit','pc-download');
      link.href=disposable;link.download=linkName(kind);
      const list=node('ol');
      list.append(node('li','Move the latest ZIP privately to '+label+'. Both PCs need the same private network. The other PC needs OpenSSH Server.'),
        node('li','On '+label+', find JARVIS Local in Applications. Right-click → Pair this PC and choose the ZIP.'),
        node('li','Compare the laptop key with the key below. Only approve your own kit if they match.'),
        node('li','Choose Open folder there. Bring only jarvis-pair.json back to this computer privately.'));
      const fallback=node('details');
      fallback.append(node('summary','Using the source download on the other PC?'),
        hint('Instead of Pair this PC, open a terminal in a new private folder with the original ZIP. Check its exact name and run this as a regular user. Compare the key before approving.'));
      const cmd=node('code','python3 -I '+linkName(kind));
      const copyBtn=button('Copy command',async()=>{
        const text='python3 -I '+linkName(kind);
        try{
          await navigator.clipboard.writeText(text);
          status.textContent='Copied.';
        }catch(e){
          status.textContent='Select the command above and copy it manually.';
        }
      });
      const code=node('code',result.fingerprint);
      fallback.append(cmd,copyBtn);
      content.append(node('h3','Set up '+label),link,list,hint('This computer\u2019s key'),code,
        hint(kind==='docs'?'This computer\u2019s IP: '+result.hub_ip+'. Confirm it matches the other PC.':'Compare the key on both PCs to confirm they match.'),
        hint(kind==='ai'?'Type INSTALL to let this PC run AI models.':'Type ALLOW to let this PC help.'),
        hint('Pair by '+date(result.accept_until)+'. Keep the ZIP for removal.'),
        row(button('Back to Add PC',start),button('Choose pairing file',()=>importStep(kind,result.name),'primary')),fallback);
    }
    function importStep(expected,expectedName){
      clear('Step 3 of 3 · This computer');
      const file=node('input');file.type='file';file.accept='.json,application/json';
      file.setAttribute('aria-label','Pairing file');
      file.onchange=()=>{
        if(!file.files.length||busy)return;
        const source=file.files[0];file.value='';
        run('Checking the pairing file here…',async()=>{
          if(!source.size||source.size>4096)throw Error('Choose the small jarvis-pair.json file from the new PC.');
          const receipt=await source.text();let kind;
          try{kind=JSON.parse(receipt)?.kind;}catch(_){}
          if(typeof kind!=='string'||!info.roles.includes(kind)||expected&&kind!==expected)
            throw Error('This is not the matching pairing file. Select jarvis-pair.json from this setup.');
          const view=await apiCall({action:'preview',kind,receipt});
          if(expectedName&&expectedName!==view.name)throw Error('That file is for another PC. Choose the file for this setup.');
          return {kind,receipt,view,expectedName};
        },verify);
      };
      content.append(node('h3','Choose jarvis-pair.json'),hint('Use the file created on the other PC. You’ll see its identity before connecting.'),file,button('Back',start));
    }
    function verify({kind,receipt,view,expectedName}){
      clear('Step 3 of 3 · Confirm the PC');
      const confirm=node('input');confirm.type='checkbox';
      const check=node('label',undefined,'pc-check');check.append(confirm,node('span','The key matches the one on the other PC.'));
      const retry=hint('Check the other PC is awake, on the same private network, and running SSH. Confirm the address and key again before retrying. If anything differs, stop. You can reopen Add PC to check the list.');
      retry.hidden=true;
      const accept=button('Connect and test',()=>{
        if(!confirm.checked)return;
        retry.hidden=true;
        const data={kind,action:'accept',receipt,revision:view.revision,confirmed:true};
        run('Connecting and checking this PC…',()=>apiCall(data),result=>finish(result.message,kind),()=>{
          confirm.checked=false;accept.disabled=true;accept.textContent='Retry connection';retry.hidden=false;
        });
      },'primary');
      accept.disabled=true;confirm.onchange=()=>{accept.disabled=!confirm.checked;};
      content.append(node('h3',view.label),hint(view.target+' \u00b7 '+labels[kind][0]),
        hint('Access ends '+date(view.expires)+'.'),hint('Other PC key'),node('code',view.fingerprint),check,
        hint(kind==='docs'?'The test sends a short fictional document.':kind==='ai'?'The test checks the model without sending a chat.':'The test reads hardware status. No job starts.'),
        retry,row(button('Back',()=>importStep(kind,expectedName)),accept));
    }
    function finish(message,kind){
      clear('Complete');
      content.append(node('h3','PC list updated'),node('p',message));
      if(kind){
        const next={
          ai:'In Agents, choose One remote agent and select this PC. Ask “What is 17 + 25?” and choose Run task.',
          docs:'In Compute → Document checks, choose a sample file and select this PC under Run on. Choose Preview check before sending.',
          compute:'If this PC reports CPU temperature and has at least four logical threads, try Compute \u2192 Offline benchmark. Choose Compression, two threads and Queue test.'
        };
        content.append(node('h3','Try it'),hint(next[kind]),hint('Delete both copies of jarvis-pair.json. Keep the original ZIP for Remove this helper. Source users should keep the extracted setup folder.'));
      }
      content.append(button('Done',()=>panel.close(),'primary'));
      window.dispatchEvent(new CustomEvent('jarvis-pc-added',{detail:{paired:!!kind}}));
    }
    function manage(){
      clear('Paired with Add PC');
      content.append(hint('Pause a PC in My PCs before forgetting it. Removing the connection here leaves the other PC’s files in place.'));
      for(const p of info.paired){
        const item=node('article'),tag=labels[p.kind];
        item.append(node('h3',p.label),hint(tag[0]+' · '+(p.enabled?'Enabled':'Inactive')+' · '+date(p.expires)));
        if(p.kind==='docs'){
          item.append(button(p.enabled?'Pause document checks':'Resume document checks',()=>{
            run('Saving…',()=>apiCall({action:'enable',enabled:!p.enabled,confirmed:true,kind:p.kind,name:p.name,revision:p.revision}),result=>finish(result.message));
          }));
        }
        if(!p.enabled)item.append(button('Forget this PC',()=>{
          clear('Confirm removal');
          content.append(node('h3','Forget '+p.label+'?'),hint('This removes the local connection and its dedicated key. On the other PC, right-click JARVIS Local → Remove this helper (ZIP users) or run the command below from the JARVIS-setup folder (source users) to remove its grant.'),
            node('code','python3 -I '+tag[2]+' --remove'),
            row(button('Cancel',manage),button('Forget connection',()=>{
              run('Removing the local connection…',()=>apiCall({action:'forget',kind:p.kind,name:p.name,revision:p.revision,confirmed:true}),result=>finish(result.message));
            },'primary')));
        }));
        content.append(item);
      }
      content.append(button('Back',start));
    }
    function exit(){if(panel.open)panel.close();}
    panel.addEventListener('close',()=>{
      ++current;cleanup();info=null;content.replaceChildren();panel.remove();
      $('lock').removeEventListener('click',exit,true);
      window.removeEventListener('pagehide',exit);
    },{once:true});
    $('lock').addEventListener('click',exit,true);
    window.addEventListener('pagehide',exit);
    panel.showModal();start();
  }
  window.addPC={open};
})();

// Show the actual resident native runner, independently of an unsent model choice.
window.pcLaptop=(panel,list)=>{
  const card=node('article',undefined,'computer-device'),info=node('div',undefined,'computer-info');
  const name=node('h3','This laptop'),note=node('p','Checking model…','muted');
  const action=node('button','','quiet');action.type='button';action.hidden=true;
  const warning=node('p','','conflict');
  warning.id='pc-power-warning';warning.hidden=true;warning.setAttribute('role','alert');
  info.append(name,note,warning);card.append(info,action);list.before(card);
  note.setAttribute('role','status');
  const owner=state.token;
  const showWarning=()=>{
    const message=window.quickPower.problem();
    warning.hidden=!message;warning.textContent=message;
  };
  panel.addEventListener('pc-power-warning',showWarning);
  showWarning();
  let timer,busy=false,request=0;
  const shown=()=>owner===state.token&&panel.open&&!$('shell').hidden&&!document.hidden;
  const update=async()=>{
    clearTimeout(timer);
    if(!shown()||busy)return;
    if(powerChanging){action.disabled=true;note.textContent='Changing model…';return;}
    const version=++request;
    try{
      const data=await api('model-state');
      if(!shown()||version!==request||powerChanging)return;
      window.quickPower?.publish(data);
      const active=data.active||data.agent_uses_laptop;
      const loaded=data.idle?.name;
      const intent=window.quickPower.plan(data);
      const target=intent.name;
      name.textContent='This laptop'+(target?' · Qwen 4':'');
      note.textContent=data.error||(active?'In use. Finish the current task first.':
        data.loading?'Loading the model…':loaded?'Ready · '+data.idle.context_tokens.toLocaleString()+' tokens':
        target?'Off · Loads when you send a message.':'No default Qwen model selected.');
      action.textContent=data.loading?'Cancel load':loaded?'Unload':'Load';
      action.disabled=!!(active||intent.locked||powerChanging);
      action.hidden=!intent.usable;
      if(target&&!intent.usable)note.textContent='Native Qwen is missing. Open Help → Set up external AI models → Native Qwen 4.';
      action.onclick=async()=>{
        if(!shown()||busy||action.disabled||powerChanging)return;
        busy=true;action.disabled=true;++request;clearTimeout(timer);cancelSelectionLoad();
        try{await window.quickPower.change(intent);}
        catch(e){
          // A new picker may now cover the toolbar. Report to the current
          // screen rather than writing only to a detached laptop card.
          if(owner===state.token&&!$('shell').hidden)window.quickPower.fault(e.message||'Could not change the model. Try again.');
        }
        finally{busy=false;void update();}
      };
      timer=setTimeout(update,data.loading?700:active?1800:12000);
    }catch(_){
      if(version===request&&shown()){
        note.textContent='Could not check the laptop model.';action.hidden=false;
        action.textContent='Retry';action.disabled=false;action.onclick=()=>void update();
      }
    }
  };
  panel.addEventListener('pc-refresh',()=>void update());
  const resume=()=>{clearTimeout(timer);if(shown())void update();};
  document.addEventListener('visibilitychange',resume);
  panel.addEventListener('close',()=>{
    clearTimeout(timer);document.removeEventListener('visibilitychange',resume);void refreshModelPower();
  },{once:true});
  void update();
};

// One power control follows the owner across workspaces and full-size dialogs.
// Read the resident runner first. A stale click must never unload a replacement.
window.quickPower=(()=>{
  const host=document.querySelector('.chrome-actions');
  const group=node('div',undefined,'always-power'),power=node('button',undefined,'quiet');
  const mark=node('span','⏻'),action=node('span','Check'),unit=node('span',' Qwen');
  const pcs=node('button',undefined,'quiet'),error=node('p','','power-error');
  group.id='model-toolbar';group.hidden=true;unit.className='pq-name';
  mark.setAttribute('aria-hidden','true');
  power.id='quick-power';power.type=pcs.type='button';power.append(mark,action,unit);
  pcs.id='quick-pcs';pcs.setAttribute('aria-label','Manage other PCs');
  pcs.title='Other PCs · Load, unload or change roles';
  pcs.setAttribute('aria-haspopup','dialog');pcs.append(uiIcon('computers',17),node('span','PCs','pq-pcs'));
  pcs.onclick=()=>openComputerRoles(()=>{
    if($('shell').dataset.view==='agents')void refreshAgents();
    if($('shell').dataset.view==='compute')window.computeView?.refresh?.();
  });
  error.setAttribute('role','alert');error.hidden=true;
  group.append(power,pcs,error);
  const dialogs={
    'model-chat':'.mc-actions','remote-chat':'header','desktop-hub':'header',
    'prompt-studio-dialog':'header','build-shelf':'header','agent-window':'#agent-window-toggle',
    'add-pc-dialog':'.pc-title','task-notebook':'header','customize-dialog':'.ja-row',
    'prompt-studio-editor':'.ps-editor-bar','getting-started':'.guide-header',
    'ai-app':'header','record-dialog':'#record-close','quick-tokens':'#quick-tokens-title',
    'brief-dialog':':scope > :first-child','answer-evidence-dialog':':scope > :first-child',
    'agent-builder':':scope > h2','chat-inbox-dialog':'#chat-inbox-title',
    'chat-web-dialog':'#chat-web-title','chat-page-dialog':'#chat-page-title'
  };
  let last=null,timer,errTimer,latest=0;
  const stack=[];
  const signedIn=()=>!!state.token&&!$('shell').hidden;
  function mount(){
    const panel=stack.filter(d=>d.open&&d.isConnected).at(-1);
    const header=panel?.querySelector(dialogs[panel.id]);
    if(!header){
      if(group.parentNode!==host)host.insertBefore(group,host.firstChild);
      return;
    }
    if(panel.id==='agent-window'){header.before(group);return;}
    if(['quick-tokens','record-dialog','brief-dialog','answer-evidence-dialog','agent-builder',
        'chat-inbox-dialog','chat-web-dialog','chat-page-dialog'].includes(panel.id)){
      header.before(group);return;
    }
    if(panel.id==='model-chat')header.prepend(group);
    else header.lastElementChild?.before(group);
  }
  function handle(panel){
    if(!Object.hasOwn(dialogs,panel.id))return;
    const i=stack.indexOf(panel);
    if(i>=0)stack.splice(i,1);
    if(panel.open&&panel.isConnected)stack.push(panel);
    mount();
    if(last&&plan(last).usable&&Date.now()-latest>2500)void refresh();
  }
  const changes=new MutationObserver(records=>{
    for(const r of records){
      if(r.type==='attributes')handle(r.target);
    }
  });
  changes.observe(document.body,{subtree:true,attributes:true,attributeFilter:['open']});
  // A dismissed dialog can also be removed from the document without a close event.
  const removed=new MutationObserver(()=>{
    if(group.isConnected)return;
    for(let i=stack.length-1;i>=0;i--)if(!stack[i].isConnected)stack.splice(i,1);
    mount();
  });
  removed.observe(document.body,{childList:true});
  window.addEventListener('pagehide',()=>{clearTimeout(timer);++powerRequest;});
  function plan(data){
    const resident=data.idle?.name;
    const choice=$('shell').dataset.view==='chat'?$('model').value:'';
    const selected=['jarvis-qwen4:latest','jarvis-qwen4-abliterated:latest'].includes(choice)?choice:null;
    const name=data.loading||resident||selected||data.default_model;
    const usable=!!(data.loading||resident||selected||name&&data.installed!==false);
    const locked=state.busy||data.active||data.agent_uses_laptop||
        (data.agent_running&&!data.loading&&!resident);
    return {name,usable,locked,key:data.loading?'cancel':resident?'unload':'load'};
  }
  function show(data){
    if(!signedIn())return;
    clearTimeout(timer);latest=Date.now();last=data;
    const p=plan(data);
    group.hidden=false;
    power.hidden=!p.usable;
    power.disabled=!!(powerChanging||p.locked);
    power.dataset.intent=p.key;
    const label=p.locked?'In use':p.key==='cancel'?'Cancel':p.key==='unload'?'Unload':'Load';
    action.textContent=label;
    const display=p.name==='jarvis-qwen4-abliterated:latest'?'Qwen 4 · Less restrictive':'Qwen 4';
    power.title=p.locked?'Finish the active task before changing models':
      (p.key==='cancel'?'Cancel loading':label)+' '+display+' on this laptop';
    power.setAttribute('aria-label',p.locked?'Laptop model in use':label+' laptop model');
    unit.hidden=p.locked;
    if((p.usable||p.locked)&&!document.hidden){
      timer=setTimeout(refresh,data.loading?650:p.locked?2200:15000);
    }
  }
  function fault(text=''){
    clearTimeout(errTimer);error.textContent=text;error.hidden=!text;
    $('pc-roles')?.dispatchEvent(new Event('pc-power-warning'));
    if(text)errTimer=setTimeout(()=>fault(),6500);
  }
  function publish(data){
    if(!powerChanging&&data&&signedIn()){++powerRequest;show(data);}
  }
  async function refresh(){
    clearTimeout(timer);
    if(!signedIn()||document.hidden||powerChanging)return;
    if($('shell').dataset.view==='chat'&&!state.busy&&!powerChanging){
      await refreshModelPower();return;
    }
    const key=++powerRequest;
    try{const data=await api('model-state');if(key===powerRequest)show(data);}
    catch(_){if(key===powerRequest)unavailable();}
  }
  function unavailable(){
    if(!signedIn()||powerChanging)return;
    ++powerRequest;clearTimeout(timer);
    last=null;group.hidden=power.hidden=power.disabled=false;
    action.textContent='Retry';unit.hidden=true;power.title='Check model status';
    power.setAttribute('aria-label','Retry model status');
    timer=setTimeout(refresh,8000);
  }
  function pending(){
    // Discard the old command while its replacement is being confirmed.
    // A workspace redraw must not re-enable it before the read completes.
    last=null;clearTimeout(timer);power.disabled=true;fault();
    action.textContent='Working…';unit.hidden=true;
    power.setAttribute('aria-label','Changing laptop model');
  }
  async function change(old){
    if(!signedIn()||!old.usable||old.locked||!beginPowerChange())return;
    const owner=state.token;
    try{
      const next=plan(await api('model-state'));
      if(!signedIn()||owner!==state.token)return;
      if(!next.usable||next.locked||old.key!==next.key||old.name!==next.name)
        throw Error('Model status changed. Check the new action.');
      if(old.key==='load')await api('model-load',{model:old.name});
      else await api('model-unload',{model:old.name,intent:old.key});
    }finally{await finishPowerChange();}
  }
  power.onclick=async()=>{
    if(!signedIn()||powerChanging||state.busy)return;
    cancelSelectionLoad();
    if(!last){void refresh();return;}
    try{await change(plan(last));}
    catch(e){if(signedIn())fault(e.message||'Could not change the model.');}
  };
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden)clearTimeout(timer);
    else if(!group.hidden&&(!last||plan(last).usable)&&$('shell').dataset.view!=='chat')void refresh();
  });
  window.addEventListener('focus',()=>{
    if(last&&plan(last).usable&&Date.now()-latest>2500&&$('shell').dataset.view!=='chat')void refresh();
  });
  mount();
  return {publish,refresh,unavailable,pending,plan,change,fault,problem:()=>error.hidden?'':error.textContent,redraw:()=>{if(last&&!powerChanging)show(last);},reset:()=>{
    ++powerRequest;last=null;clearTimeout(timer);fault();group.hidden=true;
  }};
})();
