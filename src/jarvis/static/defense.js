'use strict';

// No untrusted markup is rendered. The browser can only offer named controls.
window.jarvisDefense=(()=>{
  const get=id=>$('sec-'+id);
  const show=(id,text)=>{get(id).textContent=text;};
  const opt=(id,fn)=>{get(id).onclick=fn;};
  const actions={
    'ai.pause':['Pause remote AI','Stops active remote AI tasks and blocks new remote and agent-client requests until resumed or JARVIS restarts. Pending agent proposals will be discarded. Remote document checks stop too. Existing pairings, benchmarks and mining jobs are unchanged.'],
    'ai.resume':['Resume remote AI','Allow new tasks from authorized agents and remote providers. Interrupted tasks will stay stopped.'],
    'network.off':['Disconnect PC','Turns off all NetworkManager-managed interfaces on this computer. Remote sessions and transfers can drop. Unmanaged connections may remain active. Only continue if you are physically at this PC. Use local network settings to reconnect if this window becomes unavailable.'],
    'network.on':['Reconnect PC','Re-enable NetworkManager. Saved networks may reconnect automatically. Do this only when you are ready to reconnect.'],
  };
  const scenes={
    device:['General check','If you see ongoing unauthorized activity, disconnect Wi-Fi and Ethernet on this PC.','Keep the time and a description of what happened. Avoid deleting evidence.','Use a trusted device for account recovery or to contact your security team.'],
    control:['Unexpected control','If someone else appears to control this PC, disconnect Wi-Fi and unplug Ethernet now.','Avoid entering passwords or approving prompts on this device.','Contact the responsible support team from another device. Note the time and what moved or changed.'],
    account:['Unfamiliar sign-in','From a trusted device, open the provider’s official account recovery page directly.','Change the password, sign out other sessions and enable two-factor authentication.','Check recovery details and recent account activity for changes you did not make.'],
    files:['Files changing','If unexpected file changes are continuing, disconnect this PC from the network.','Leave offline backups disconnected. Avoid deleting files or overwriting backups.','Record what changed and when. Contact a trusted technician or your security team from another device.'],
  };
  const extra={pc:'System health',network:'Network',devices:'Devices',alerts:'Alerts'};
  const areas=['device','network','devices','alerts','site','drills'];
  let area='device';
  const measures={
    ssh_failed:['Failed SSH','Last 15 min'],ssh_accepted:['Accepted SSH','Last 15 min'],
    login_sessions:['Sessions','System logins'],tcp_current:['TCP sessions','Includes local'],
    cpu_pct:['CPU','Short sample'],ram_pct:['Memory','In use']
  };
  const issues={
    missing_alt:'Images without alt text attributes',missing_labels:'Controls missing labels',
    broken_links:'Broken in-page links',duplicate_ids:'Repeated IDs',missing_title:'Missing page title',
    missing_lang:'Missing language',missing_h1:'Missing main heading',missing_viewport:'Missing viewport',
    missing_description:'Missing description',heading_skips:'Heading levels skipped',unclosed_tags:'Unclosed structural tags'
  };
  const events={emergency:'Emergency check',page:'Page checked',explain:'Page advice',cancel:'Stop assessment',assessment:'Assessment'};
  const messages={busy:'Another chat, model load or task is active. Your work is still running. Try again when it finishes.',
    pending:'Finish the pending approval before starting local AI.',
    missing:'Local Qwen 4 is unavailable. The observations and protective controls still work.',
    error:'The local model could not finish. Check Models or try again.',cancelled:'Assessment stopped.'};
  const clock=t=>new Date(t*1000).toLocaleTimeString();
  let active=false,timer=null,refreshing=null,last=null,sample=null;
  let action=null,changing=false,run=null,previous=null,upload=0,sequence=0,shown=0;
  const ai=get('ai');
  const control=get('confirm');
  get('start').prepend(uiIcon('emergency',19));
  get('refresh').prepend(uiIcon('refresh',15));
  for(const [key,[label]] of Object.entries(scenes)){
    const btn=node('button',label,'quiet');btn.type='button';btn.dataset.scene=key;
    btn.onclick=()=>start(key);get('picks').append(btn);
  }
  function pane(view){
    area=view;
    for(const key of areas){
      get(key+'-pane').hidden=key!==view;
      get(key).setAttribute('aria-pressed',String(view===key));
    }
    if(view!=='device')unschedule();else if(active)void refresh();
    window.jarvisProtection?.activate(active&&view);
    window.jarvisDevices?.activate(active&&view==='devices');
    window.jarvisDrills?.activate(active&&view==='drills');
  }
  function details(id,rows){
    get(id).replaceChildren(...rows.flatMap(([label,value])=>[node('dt',label),node('dd',value)]));
  }
  function paintControls(){
    const disabled=changing||!last;
    get('remote').disabled=disabled;
    get('net').disabled=true;
    if(!last)return;
    const paused=last.remote_paused,net=last.network;
    show('remote',actions[paused?'ai.resume':'ai.pause'][0]);
    show('remote-info',paused?'Paused for this service session. Compute is separate.':
      'Available to authorized connections. Pause to stop remote AI tasks.');
    show('net',actions[net.enabled===false?'network.on':'network.off'][0]);
    get('net').disabled=disabled||!net.permitted||net.enabled===null||(!net.enabled&&!last.isolated_here);
    show('net-info',net.enabled===null?'Unavailable. Use this PC’s network settings.':
      !net.enabled?'Managed networking is off. You can also reconnect in system settings.':
      net.permitted?'Enabled. Disconnect affects managed interfaces only.':'Enabled. Use system settings to disconnect.');
  }
  function render(s,n){
    if(n<shown)return;
    shown=n;last=s;
    show('error','');
    show('updated','Sampled '+clock(s.time));
    get('indicators').replaceChildren(...Object.entries(measures).map(([key,[title,subtitle]])=>{
      const cell=node('article'),v=s.signals[key],pct=key.endsWith('_pct');
      const value=node('strong',v==null?'Unavailable':String(v)+(pct?'%':''),v==null?'sec-na':'');
      const delta=s.changes[key];
      if(delta&&v!=null)value.append(node('small',(delta>0?'+':'')+delta+(pct?' pp':'')));
      cell.append(node('h4',title),value,node('span',subtitle));return cell;
    }));
    show('model',s.installed?'Qwen 4 installed':'Local AI unavailable');
    details('state',[['Agent task',s.remote_running?'Remote active':s.agent_running?'Local active':'Idle'],
      ['Chat or model load',s.chat_busy?'Active':'Idle'],['Chat approvals',String(s.approvals)]]);
    get('events').replaceChildren(...s.activity.slice(0,5).map(row=>{
      const item=node('li');item.append(node('span',(actions[row.action]?.[0]||events[row.action]||'Action')+' · '+row.outcome),node('time',clock(row.time)));return item;
    }));
    if(!s.activity.length)get('events').append(node('li','No actions in this session.'));
    show('audit',s.audit_available?'':'Private audit log unavailable. Controls require a writable security folder.');
    paintControls();
  }
  function unschedule(){clearTimeout(timer);timer=null;}
  function visible(){return active&&!document.hidden&&!$('shell').hidden&&!get('device-pane').hidden;}
  function schedule(){
    unschedule();
    if(visible())timer=setTimeout(refresh,15000);
  }
  function refresh(){
    if(!visible())return;
    if(refreshing)return refreshing;
    unschedule();
    const n=++sequence;
    get('refresh').disabled=true;
    refreshing=api('defense').then(s=>render(s,n)).catch(()=>{
      if(n<shown)return;
      last=null;paintControls();
      get('indicators').replaceChildren();
      get('state').replaceChildren();
      for(const id of ['net-info','remote-info','model'])show(id,'Unavailable');
      show('error','Current observations unavailable. Check the local service and refresh. Any previous readings are stale.');
      show('updated','Unavailable');
    }).finally(()=>{refreshing=null;get('refresh').disabled=false;schedule();});
    return refreshing;
  }
  function displayAdvice(answer){
    // Allow short bold labels only. All markup, links and other model output remain text.
    const parts=answer.split(/\*\*([^*\r\n]{1,160})\*\*/g);
    get('answer').replaceChildren(...parts.map((part,i)=>
      i%2?node('strong',part):document.createTextNode(part)));
  }
  function pending(value){
    get('stop').hidden=!value;
    get('stop').disabled=false;
    get('explain').disabled=value||!sample;
    get('file').disabled=value&&run?.topic==='page';
    // Changing the situation must update immediate guidance even during inference.
  }
  function nextSteps(topic){
    get('first').hidden=false;
    get('steps').replaceChildren(...scenes[topic].slice(1).map(t=>node('li',t)));
    for(const btn of get('picks').children)btn.setAttribute('aria-pressed',String(btn.dataset.scene===topic));
  }
  async function stop(automatic=false){
    const task=run;
    if(task&&automatic!==true)task.next=null;
    if(!task)return;
    task.stop=true;get('stop').disabled=true;show('ai-state','Stopping assessment…');
    if(!task.id||task.cancelled)return;
    task.cancelled=true;
    try{await api('defense/cancel',{id:task.id});}
    catch(_){if(run===task){task.cancelled=false;get('stop').disabled=false;show('ai-state','Could not confirm cancellation. Check Agents.');}}
  }
  async function request(topic){
    const page=topic==='page';
    if(run||!active||(page&&!sample))return;
    const task=run={topic,id:'',stop:false,cancelled:false};
    const n=++sequence;
    previous=topic;
    get((page?'site':Object.hasOwn(extra,topic)?topic:'device')+'-answer').append(ai);
    ai.hidden=false;
    show('answer','');show('ai-state','Preparing local assessment…');
    get('retry').hidden=true;pending(true);
    try{
      const ticket=page?await api('defense/explain',{sample}):await api('defense/emergency',{scenario:topic});
      if(ticket.snapshot)render(ticket.snapshot,n);
      if(ticket.status!=='running'){
        show('ai-state',messages[ticket.status]||messages.error);
        get('retry').hidden=false;return;
      }
      task.id=ticket.id;
      if(task.stop)await stop(true);
      else show('ai-state','Qwen 4 is assessing local counts. Advice only. No actions will run.');
      while(run===task){
        const result=await api('defense/result',{id:task.id});
        if(result.status==='running'){await new Promise(resolve=>setTimeout(resolve,350));continue;}
        if(result.status==='done'&&result.answer){
          show('ai-state','Qwen 4 · '+(page?'Page quality':extra[topic]||scenes[topic][0])+' · '+new Date().toLocaleTimeString()+'. Verify this advice independently.');
          displayAdvice(result.answer);
        }else{
          show('ai-state',messages[result.status]||messages.error);
          get('retry').hidden=false;
        }
        break;
      }
    }catch(_){
      show('ai-state',page?'Page advice unavailable. Check Agents and choose the file again.':'Local assessment unavailable. Check Agents for any task still running.');
      get('retry').hidden=page;
    }finally{
      if(run===task){
        run=null;pending(false);
        // At most one replacement. A cancelled task cannot overwrite the next answer.
        if(active&&task.next&&!get('device-pane').hidden&&!state.approval)void request(task.next);
        else void refresh();
      }
    }
  }
  function start(topic='device'){
    if(!active)return;
    pane('device');
    const mode=Object.hasOwn(scenes,topic)?topic:'device';
    nextSteps(mode);
    if(!run)return request(mode);
    if(run.topic!==mode||run.next){
      get('device-answer').append(ai);
      run.next=mode;
      if(!run.stop)void stop(true);
    }
  }
  async function prepare(kind){
    if(changing||!last||!active)return;
    changing=true;paintControls();show('action','');
    try{
      const ticket=await api('defense/prepare',{action:kind});
      if(!active||state.approval||!$('approval').hidden)return;
      action=ticket;
      show('confirm-title',actions[kind][0]+'?');show('explain-control',actions[kind][1]);
      show('yes',actions[kind][0]);control.showModal();get('no').focus();
    }catch(e){show('action',e.message);}
    finally{changing=false;paintControls();}
  }
  async function apply(){
    if(changing||!action||!control.open||!active)return;
    const ticket=action;action=null;control.close();changing=true;paintControls();
    show('action','Applying your decision…');
    try{
      const result=await api('defense/confirm',{...ticket,confirmed:true});
      show('action',result.cancelling?'Remote work is stopping. No new remote AI tasks can start.':'Setting changed. Check the updated status above.');
    }catch(e){show('action',e.message);}
    finally{
      if(refreshing)await refreshing;
      await refresh();changing=false;paintControls();
    }
  }
  async function checkPage(){
    const seq=++upload,file=get('file').files[0];
    sample=null;get('result').hidden=true;get('explain').disabled=true;
    if(previous==='page'&&!run)ai.hidden=true;
    show('file-state','');
    if(!file)return;
    try{
      if(!file.size||file.size>512*1024||!/[.]html?$/i.test(file.name))throw Error();
      show('file-state','Checking the saved markup on this computer…');
      const html=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
      if(seq!==upload)return;
      const result=await api('defense/page',{html});
      if(seq!==upload)return;
      sample=result.sample;
      const rows=Object.entries(issues).map(([key,label])=>[label,result.issues[key]]);
      const total=rows.reduce((sum,[,v])=>sum+v,0);
      show('total',total+' item'+(total===1?'':'s')+' to check');
      details('issues',rows);
      for(const value of get('issues').querySelectorAll('dd'))if(value.textContent==='0')value.className='sec-na';
      get('result').hidden=false;get('explain').disabled=!!run;
      show('file-state','Completed locally. The file was not saved.');
    }catch(_){if(seq===upload)show('file-state','Could not check this page. Choose a valid UTF-8 .html or .htm file up to 512 KiB.');}
    finally{if(seq===upload)get('file').value='';}
  }
  function activate(on){
    active=!!on;
    pane(area);
    if(!on){unschedule();action=null;if(run)run.next=null;if(control.open)control.close();}
  }
  opt('start',()=>start());opt('retry',()=>Object.hasOwn(scenes,previous)?start(previous):request(previous));
  opt('stop',stop);opt('refresh',()=>{void refresh();void window.jarvisProtection?.refresh();});
  for(const key of areas)opt(key,()=>pane(key));
  opt('dismiss',()=>{get('first').hidden=true;});
  opt('remote',()=>prepare(last.remote_paused?'ai.resume':'ai.pause'));
  opt('net',()=>prepare(last.network.enabled?'network.off':'network.on'));
  opt('yes',apply);opt('no',()=>control.close());control.onclose=()=>{action=null;};
  opt('explain',()=>request('page'));get('file').onchange=checkPage;
  opt('archive',async()=>{
    try{
      const {reports}=await api('defense/archive');
      get('reports').replaceChildren(...reports.map(r=>node('li',r.title+' · '+r.status+' · '+r.updated.slice(0,10))));
      if(!reports.length)get('reports').append(node('li','No earlier reports found.'));
    }catch(_){show('reports','Earlier reports unavailable.');}
  });
  document.addEventListener('visibilitychange',()=>{unschedule();if(visible())void refresh();});
  get('fallback').hidden=true;get('panel').hidden=false;
  function advice(key){
    if(!Object.hasOwn(extra,key)||!active)return;
    if(!run)return request(key);
    const target=run.topic==='page'?'site':Object.hasOwn(extra,run.topic)&&run.topic!=='pc'?run.topic:'device';
    pane(target);
    ai.scrollIntoView({block:'center'});
  }
  return {start,stop,activate,advice,isAiPaused:()=>last?.remote_paused??null};
})();
