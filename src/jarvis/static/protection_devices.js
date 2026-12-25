'use strict';

// The inventory is local. Only an explicit Check can contact a paired computer.
window.jarvisDevices=(()=>{
  const pane=$('sec-devices-pane');
  const readings=new Map();
  const selected=new Map();
  const pcCards=new Map();
  const states=new Map([
    ['enabled','Paired'],['expired','Pairing expired'],['paused','Paused'],
    ['remote_paused','Remote access paused'],['busy','Team busy'],['dedicated','Reserved for Compute']
  ]);
  let active=false,pending=false,inventory=null,draft=null,timer=null,batch=null,reloadOnReturn=false;

  function element(tag,id,text,css){
    const el=node(tag,text,css);
    el.id='sec-devices-'+id;
    return el;
  }
  function button(label,fn,css='quiet',id){
    const el=node('button',label,css);
    if(id)el.id='sec-devices-'+id;
    el.type='button';
    el.onclick=fn;
    return el;
  }
  function line(...children){
    const el=node('div',undefined,'sec-line');
    el.append(...children);
    return el;
  }
  const stamp=time=>new Date(time*1000).toLocaleString();
  const reload=button('Refresh list',refresh,'quiet','refresh');
  reload.prepend(uiIcon('refresh',15));
  const ask=button('Ask local Qwen',()=>window.jarvisDefense.advice('devices'),'primary','ask');
  const status=element('p','status');
  status.setAttribute('role','status');
  const peers=node('div');
  peers.id='sec-peers';
  const selectAll=button('Select all',toggleAll,'quiet','select-all');
  selectAll.title='Select or clear all enabled paired PCs';
  const checkSelected=button('Check selected',runSelected,'primary','check-selected');
  const stop=button('Stop remaining',stopRemaining,'quiet','stop');
  stop.title='Finish the check in progress and skip the rest.';
  const meter=element('progress','progress');
  meter.setAttribute('aria-label','PC checks completed');
  const results=element('p','results');
  results.setAttribute('role','status');
  const group=element('div','group');
  group.append(line(selectAll,checkSelected,meter,stop),
    node('p','Checks run one at a time. Leaving Devices or hiding this tab skips the remaining PCs.'));
  const pcs=node('section',undefined,'sec-card');
  pcs.append(line(node('h3','Paired PCs'),reload),
    node('p','Each PC needs the optional Security Center helper for health checks. Refresh list reads saved pairings locally.'),
    group,results,peers);
  const input=element('input','file');
  input.type='file';
  input.accept='.csv,text/csv';
  input.onchange=preview;
  const label=node('label','Preview a router CSV');
  label.htmlFor=input.id;
  const guide=element('p','guide','Export the client list from your router. Use UTF-8 with a MAC address column and optional device names. Up to 256 devices and 256 KiB.');
  input.setAttribute('aria-describedby',guide.id);
  const imported=element('span','imported');
  const save=button('Save snapshot',saveSnapshot,'primary','save');
  const cancel=button('Cancel',cancelPreview,'quiet','cancel');
  const previewBox=element('div','preview');
  const changes=element('p','changes');
  previewBox.append(node('h4','Preview · unsaved'),changes,
    node('p','Save within three minutes to replace the previous list. JARVIS keeps recognized devices even when absent.'),
    line(save,cancel));
  const summary=element('p','summary');
  const list=element('div','list');
  const filter=element('select','filter');
  filter.setAttribute('aria-label','Filter router devices');
  for(const [value,text] of [['all','All devices'],['unknown','Unknown'],['known','Known'],['missing','Missing']]){
    filter.add(new Option(text,value));
  }
  filter.onchange=renderList;
  const router=node('section',undefined,'sec-card');
  router.append(line(node('h3','Router snapshot'),imported),
    node('p','The list reflects the export only. No devices are scanned. Unknown means you haven’t recognized this address. Private addresses may change. Recognition only adds a label.'),
    label,guide,input,previewBox,line(summary,filter),list);
  const advice=node('section',undefined,'sec-card');
  advice.append(line(node('h3','Device guidance'),ask),
    node('p','Uses saved device counts and PC checks under five minutes old. Names and addresses stay out of the prompt.'));
  pane.append(pcs,advice,element('div','answer'),status,router);

  const visible=()=>active&&!document.hidden&&!pane.hidden&&!$('shell').hidden;
  const eligible=()=>inventory?.peers.filter(pc=>pc.state==='enabled')||[];
  const chosen=pc=>selected.has(pc.id)&&selected.get(pc.id)===pc.revision;
  function controls(){
    reload.disabled=pending||!!draft;
    input.disabled=ask.disabled=pending||!!draft||!inventory;
    save.disabled=cancel.disabled=pending||!draft;
    for(const btn of list.querySelectorAll('.sec-device-recognize'))btn.disabled=pending;
    peerControls();
  }
  function peerControls(){
    const total=eligible().length;
    group.hidden=total<2;
    selectAll.textContent=total&&selected.size===total?'Clear selection':'Select all';
    checkSelected.textContent='Check selected ('+selected.size+')';
    selectAll.disabled=pending||!!draft;
    checkSelected.disabled=selectAll.disabled||!selected.size;
    selectAll.hidden=checkSelected.hidden=!!batch;
    stop.hidden=meter.hidden=!batch;
    stop.disabled=!batch||batch.stopped||batch.sent>=batch.total;
    for(const {pc,check,pick} of pcCards.values()){
      check.disabled=pending||!!draft||pc.state!=='enabled';
      if(pick){
        pick.checked=chosen(pc);
        pick.disabled=check.disabled;
      }
    }
  }
  function message(text,error=false){
    status.classList.toggle('sec-warning',error);
    status.textContent=text;
    if(error&&active)status.scrollIntoView({block:'nearest'});
  }
  async function perform(label,fn){
    if(pending)return;
    pending=true;
    controls();
    message(label);
    try{message(await fn());}
    catch(error){message(error.message||'Could not complete the request. Try refreshing the list.',true);}
    finally{
      pending=false;
      controls();
      if(reloadOnReturn&&active){
        reloadOnReturn=false;
        if(!draft)void refresh();
      }
    }
  }

  function ages(){
    for(const el of peers.querySelectorAll('time[data-checked]')){
      const checked=Number(el.dataset.checked);
      const seconds=Math.floor(Date.now()/1000)-checked;
      const age=seconds<60?'under 1 min ago':Math.floor(seconds/60)+' min ago';
      const stale=seconds<0||seconds>=300;
      el.classList.toggle('sec-warning',stale);
      el.textContent=(stale?'Stale · ':'')+'Last checked '+stamp(checked)+' · '+(seconds<0?'Check the clock':age);
    }
  }
  function schedule(){
    clearInterval(timer);
    if(active&&!document.hidden&&peers.querySelector('time[data-checked]')){
      ages();
      timer=setInterval(ages,15000);
    }
  }
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden)stopRemaining();
    schedule();
  });
  window.addEventListener('pagehide',stopRemaining);

  function renderPCs(){
    const rows=inventory.peers;
    for(const [id,result] of readings){
      if(!rows.some(pc=>pc.id===id&&pc.revision===result.revision&&pc.state==='enabled'))readings.delete(id);
    }
    const many=eligible().length>1;
    peers.replaceChildren();
    pcCards.clear();
    if(!rows.length)peers.append(node('p','No PCs paired. Add one in Settings → Computers.'));
    for(const pc of rows){
      const row=node('article',undefined,'sec-pc');
      const name=pc.label||pc.id;
      const allowed=pc.state==='enabled';
      const title=node(many&&allowed?'label':'div',undefined,'sec-pc-label');
      const pick=many&&allowed?node('input',undefined,'sec-peer-pick'):null;
      if(pick){
        pick.type='checkbox';
        pick.setAttribute('aria-label','Select · '+name);
        pick.onchange=()=>{
          if(pick.checked)selected.set(pc.id,pc.revision);
          else selected.delete(pc.id);
          peerControls();
        };
        title.append(pick);
      }
      const details=node('span');
      details.append(node('strong',name),node('span',states.get(pc.state)||'Unknown pairing state'));
      title.append(details);
      const check=button('Check',()=>checkPC(pc),'quiet sec-peer-check');
      const view=node('div');
      pcCards.set(pc.id,{pc,check,pick,view});
      row.append(line(title,check),view);
      paintReading(pc.id);
      peers.append(row);
    }
    schedule();
    peerControls();
  }
  function paintReading(id){
    const {pc,check,view}=pcCards.get(id);
    const result=readings.get(id);
    check.textContent=result?.posture?'Check again':'Check';
    check.setAttribute('aria-label',check.textContent+' · '+(pc.label||id));
    if(result?.posture){
      const time=node('time');
      time.dataset.checked=result.time;
      time.dateTime=new Date(result.time*1000).toISOString();
      view.replaceChildren(time,window.jarvisProtection.posture(result.posture));
    }else view.replaceChildren(node('p',result?.error||'Status unknown · No check in this tab.',result?.error?'sec-warning':''));
  }
  async function readPC({id,revision}){
    try{
      const result=await api('defense/peer',{name:id,revision});
      readings.set(id,{...result,revision});
      return true;
    }catch(error){
      readings.set(id,{revision,error:'Status unknown · '+error.message});
      return false;
    }finally{
      paintReading(id);
      schedule();
    }
  }
  function checkPC(pc){
    if(!visible()||draft||pending||!eligible().includes(pc))return;
    return perform('',async()=>{
      results.classList.remove('sec-warning');
      results.textContent='Checking '+(pc.label||pc.id)+'…';
      const done=await readPC(pc);
      results.classList.toggle('sec-warning',!done);
      results.textContent=done?'Read-only check complete. No settings changed.':'Check unavailable. See the PC below.';
      if(done)window.jarvisProtection.badge();
      return '';
    });
  }
  function toggleAll(){
    if(pending||draft)return;
    const rows=eligible();
    const clear=selected.size===rows.length;
    selected.clear();
    if(!clear)for(const pc of rows)selected.set(pc.id,pc.revision);
    peerControls();
  }
  function stopRemaining(){
    if(!batch||batch.stopped||batch.sent>=batch.total)return;
    batch.stopped=true;
    stop.disabled=true;
    results.textContent='Finishing the current check. Remaining PCs will be skipped.';
  }
  function runSelected(){
    if(pending||draft||!visible())return;
    // Freeze the selected enrollment revisions. The server verifies each one again
    // under the current permissions. Never substitute another PC or retry a request.
    const queue=eligible().filter(chosen).map(({id,revision,label})=>({id,revision,label}));
    if(!queue.length)return;
    const keyboard=checkSelected.matches(':focus-visible');
    return perform('',async()=>{
      batch={total:queue.length,sent:0,stopped:false};
      meter.max=queue.length;
      meter.value=0;
      let failed=0,done=0;
      results.classList.remove('sec-warning');
      try{
        for(const pc of queue){
          if(batch.stopped||!visible())break;
          batch.sent++;
          peerControls();
          if(keyboard&&batch.sent===1&&!stop.disabled)stop.focus({preventScroll:true});
          results.textContent='Checking '+batch.sent+' of '+batch.total+' · '+(pc.label||pc.id);
          if(!await readPC(pc))failed++;
          meter.value=++done;
        }
        const skipped=queue.length-done;
        results.classList.toggle('sec-warning',!!failed);
        results.textContent=(skipped?'Stopped':'Finished')+' · '+(done-failed)+' checked'+
          (failed?' · '+failed+' unavailable':'')+(skipped?' · '+skipped+' skipped':'');
        if(done>failed)window.jarvisProtection.badge();
        return '';
      }finally{
        batch=null;
        selected.clear();
      }
    }).then(()=>{
      if(keyboard&&visible()&&document.activeElement===document.body)selectAll.focus({preventScroll:true});
    });
  }

  function renderList(){
    const rows=(draft||inventory)?.devices||[];
    const old=new Map(inventory?.devices.map(d=>[d.key,d]));
    const mode=filter.value;
    const cards=[];
    for(const d of rows){
      if(mode==='missing'&&d.listed||mode==='known'&&!d.known||mode==='unknown'&&d.known)continue;
      const previous=old.get(d.key);
      let change=d.listed?'Listed':'Missing';
      if(draft&&d.listed)change=!previous?'Added':!previous.listed?'Returned':'Listed';
      const card=node('article',undefined,'sec-router-device');
      const detail=node('div');
      const name=node('h4',d.name);
      name.dir='auto';
      const meta=node('p','…'+d.suffix+' · '+change+(d.listed?'':' · Last listed '+stamp(d.last_seen)));
      detail.append(name,meta);
      const tag=node('span',d.known?'Known':'Unknown',d.known?'sec-recognized':'sec-unmarked');
      card.append(detail,tag);
      if(!draft){
        const btn=button(d.known?'Unmark':'Recognize',()=>recognize(d,btn),'quiet sec-device-recognize');
        btn.setAttribute('aria-label',btn.textContent+' · '+d.name+' · '+d.suffix);
        btn.disabled=pending;
        card.append(btn);
      }
      cards.push(card);
    }
    if(rows.length&&!cards.length)cards.push(node('p','No devices match this filter.'));
    list.replaceChildren(...cards);
  }
  function renderRouter(){
    imported.textContent=!inventory?'':inventory.imported?'Saved '+stamp(inventory.imported):'No saved list';
    previewBox.hidden=!draft;
    changes.textContent=draft?draft.added+' added · '+draft.missing+' missing · '+draft.returned+' returned':'';
    const rows=(draft||inventory)?.devices||[];
    const listed=rows.filter(d=>d.listed);
    const known=listed.filter(d=>d.known).length;
    summary.textContent=rows.length?listed.length+' listed · '+known+' known · '+(listed.length-known)+' unknown':'';
    filter.hidden=!rows.length;
    renderList();
  }
  function update(data){
    inventory=data;
    draft=null;
    selected.clear();
    results.textContent='';
    renderPCs();
    renderRouter();
  }
  function refresh(){
    if(draft)return;
    return perform('Reading local device list…',async()=>{
      try{update(await api('defense/devices'));}
      catch(error){
        inventory=null;
        selected.clear();
        results.textContent='';
        readings.clear();
        pcCards.clear();
        peers.replaceChildren(node('p','Local registrations unavailable.'));
        schedule();
        renderRouter();
        throw error;
      }
      return '';
    });
  }
  function preview(){
    const file=input.files[0];
    input.value='';
    if(!file||draft)return;
    return perform('Preparing preview…',async()=>{
      if(file.size>256*1024)throw new Error('Choose a CSV no larger than 256 KiB.');
      let csv;
      try{csv=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());}
      catch{throw new Error('Could not read this file. Choose a UTF-8 CSV.');}
      const proposal=await api('defense/preview',{csv});
      if(proposal.revision!==inventory.revision)throw new Error('The device list changed. Refresh the list and preview again.');
      draft=proposal;
      filter.value='all';
      renderRouter();
      if(active)previewBox.scrollIntoView({block:'nearest'});
      return 'Preview ready. Nothing has been saved.';
    });
  }
  function cancelPreview(){
    draft=null;
    renderRouter();
    controls();
    message('Preview canceled. Saved devices are unchanged.');
    input.focus();
  }
  function saveSnapshot(){
    if(!draft)return;
    return perform('Saving snapshot…',async()=>{
      const ticket=draft.ticket;
      try{update(await api('defense/save',{ticket,confirmed:true}));}
      catch(error){draft=null;renderRouter();throw error;}
      window.jarvisProtection.badge();
      return 'Router snapshot saved locally.';
    });
  }
  function recognize(d,btn){
    if(draft)return;
    const index=[...list.querySelectorAll('button')].indexOf(btn);
    return perform('Saving label…',async()=>{
      update(await api('defense/recognize',{key:d.key,known:!d.known,revision:inventory.revision}));
      window.jarvisProtection.badge();
      return d.known?'Recognition removed.':'Marked as known.';
    }).then(()=>{
      if(!active)return;
      const buttons=list.querySelectorAll('button');
      (buttons[index]||buttons[index-1]||filter).focus({preventScroll:true});
    });
  }
  function activate(on){
    if(active===on)return;
    active=on;
    schedule();
    if(!active){reloadOnReturn=false;stopRemaining();return;}
    if(pending)reloadOnReturn=true;
    else return refresh();
  }
  renderRouter();
  controls();
  return {activate,refresh};
})();
