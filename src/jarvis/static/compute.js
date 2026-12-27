'use strict';
// Shared by the two RandomX selectors. Only a worker's explicit grant can
// expand the normal limits. A fixed value is used on read-only status fields.
function setComputeThreads(select,worker,previous,normal,fixed=null){
  const dedicated=worker?.dedicated===true;
  const cap=dedicated&&Number.isSafeInteger(worker.max_threads)?worker.max_threads:6;
  const counts=fixed!==null?[fixed]:[2,4,6,8,10,12].filter(n=>n<=cap);
  const recommended=dedicated&&counts.includes(worker.recommended_threads)?worker.recommended_threads:null;
  const next=counts.includes(previous)?previous:recommended??(counts.includes(normal)?normal:counts[0]);
  if(select.length!==counts.length||counts.some((n,i)=>select.options[i].value!==String(n))){
    select.replaceChildren(...counts.map(n=>new Option(n===1?'Not used':n+' threads',String(n))));
  }
  if(select.value!==String(next))select.value=next===undefined?'':String(next);
  return recommended;
}

// Compute reads hardware on demand. Only an explicit click queues a benchmark.
const computeView=(()=>{
  const panel=$('compute-view'), devices=$('compute-devices'), benchmark=$('compute-benchmark');
  const refresh=$('compute-refresh'), stop=$('compute-stop'), reset=$('compute-reset');
  const result=$('compute-result'), warning=$('compute-warning');
  const jobs={
    compression:{name:'Compression',seconds:15,limit:30,description:'Measures zlib compression speed in MiB/s.'},
    'gpu-copy':{name:'GPU memory copy',seconds:8,limit:25,description:'Measures GPU memory bandwidth in MiB/s. No mining.'},
    randomx:{name:'RandomX',seconds:74,limit:90,description:'Measures offline mining speed in hashes per second. No pool, wallet or payout.'}
  };
  const profiles=row=>Object.keys(jobs).filter(key=>Array.isArray(row?.profiles)&&row.profiles.includes(key));
  const reasons={
    offline:'No response. Check the PC and network, then refresh.',
    disabled:'Paused. Resume this worker to check its sensors and available jobs.',
    expired:'The Compute key has expired. Use Add a worker PC to renew access.',
    unsupported:'This worker does not share hardware readings.',
    unavailable:'Hardware readings are unavailable.'
  };
  const num=(value,suffix='',digits=0)=>Number.isFinite(value)
    ? value.toLocaleString(undefined,{maximumFractionDigits:digits})+suffix : '—';
  const stamp=(seconds,full=false)=>{
    if(!Number.isFinite(seconds)||seconds<=0)return '';
    const date=new Date(seconds*1000);
    if(!Number.isFinite(date.getTime()))return '';
    return full ? date.toLocaleString() : date.toLocaleTimeString();
  };
  const uptime=seconds=>{
    if(!Number.isFinite(seconds)||seconds<0)return '';
    if(seconds<60)return 'Up less than 1 min';
    return seconds<3600?'Up '+Math.floor(seconds/60)+' min':'Up '+Math.floor(seconds/3600)+' h';
  };
  function monitorAccess(d){
    const ends=stamp(d.expires,true);
    const monitoring=stamp(d.monitor_expires,true);
    if(d.monitor_only){
      if(d.monitor_state==='expired')return 'Monitoring permission expired. No jobs allowed.';
      const jobs=d.state==='expired'?'Job access expired. ':'No jobs allowed. ';
      return jobs+(monitoring?'Monitoring access continues until '+monitoring+'.':'');
    }
    if(!monitoring||!ends)return '';
    return 'Job access ends '+ends+'. '+
      (d.monitor_expires>d.expires?'Monitoring continues until ':'Monitoring ends ')+monitoring+'.';
  }

  function metric(label,value,pct){
    const cell=node('div',undefined,'compute-metric');
    cell.append(node('dt',label),node('dd',value));
    // Native meters keep percentages bounded and avoid dynamically injected styles.
    if(Number.isFinite(pct)&&pct>=0&&pct<=100){
      const meter=node('progress');
      meter.max=100;meter.value=pct;meter.setAttribute('aria-hidden','true');
      cell.append(meter);
    }
    return cell;
  }
  function memory(label,used,total){
    if(!Number.isFinite(used)||used<0||!Number.isFinite(total)||total<=0||used>total)
      return metric(label,'—');
    return metric(label,num(used/1024,'',1)+' / '+num(total/1024,' GiB',1),100*used/total);
  }
  function component(name,fields){
    const part=node('div',undefined,'compute-component'), readings=node('dl');
    readings.append(...fields);
    part.append(node('h5',name),readings);
    return part;
  }
  function graphics(gpu){
    const shared=gpu.kind==='integrated';
    const title=gpu.name||(gpu.vendor?gpu.vendor+' GPU':'GPU');
    const power=Number.isFinite(gpu.watts)?' · '+num(gpu.watts,' W',1):'';
    const fields=[];
    // A GPU can be awake without doing work. Never infer load from deep idle.
    if(gpu.suspended===true)fields.push(metric('Power','Asleep'));
    else if(Number.isFinite(gpu.gpu_pct)||!Number.isFinite(gpu.idle_pct))
      fields.push(metric('GPU load',num(gpu.gpu_pct,'%',1),gpu.gpu_pct));
    if(Number.isFinite(gpu.idle_pct))fields.push(metric('Deep idle',num(gpu.idle_pct,'%',1)));
    if(!shared||Number.isFinite(gpu.gpu_c))fields.push(metric('GPU temp',num(gpu.gpu_c,' °C',1)));
    if(!shared)fields.push(memory('VRAM used',gpu.vram_used_mib,gpu.vram_total_mib));
    const part=component(title+power,fields);
    const heading=part.querySelector('h5');
    if(shared){
      heading.append(node('span','Integrated · Shared RAM','compute-chip'));
      part.classList.add('compute-integrated');
    }
    else if(gpu.kind==='discrete'||(!gpu.kind&&Number.isFinite(gpu.vram_total_mib)))
      heading.append(node('span','Dedicated','compute-chip'));
    if(Number.isFinite(gpu.idle_pct))
      part.append(node('small','Deep idle measures time in a low-power state.','muted compute-idle'));
    return part;
  }
  function volume(mib,rate=false){
    if(!Number.isFinite(mib)||mib<0)return '—';
    const units=['KiB','MiB','GiB','TiB'];
    let value=mib,index=1;
    if(value>0&&value<1){value*=1024;index--;}
    while(value>=1024&&index<units.length-1){value/=1024;index++;}
    return (value>0&&value<0.1?'<0.1':num(value,'',1))+' '+units[index]+(rate?'/s':'');
  }
  function storage(drives,host){
    if(!Array.isArray(drives)||!drives.length){
      const text=!host&&!Array.isArray(drives)?'This worker needs a sensor update for drive readings.':
        'No drive readings reported.';
      return node('small',text,'muted');
    }
    const table=node('table',undefined,'compute-storage');
    table.setAttribute('aria-label','Drive activity');
    const head=table.createTHead().insertRow(), body=table.createTBody();
    for(const title of ['Drive','Read','Write']){
      const th=node('th',title);th.scope='col';head.append(th);
    }
    for(const drive of drives){
      const row=body.insertRow(), name=node('th',drive.name||'Drive');
      name.scope='row';
      const kind=drive.kind==='NVMe'?'NVMe SSD':drive.kind;
      name.append(node('small',[kind,volume(drive.size_mib)].filter(Boolean).join(' · '),'muted'));
      row.append(name);
      for(const key of ['read','write']){
        const cell=row.insertCell(), total=drive[key+'_mib'];
        cell.append(volume(drive[key+'_mib_s'],true));
        if(Number.isFinite(total))cell.append(node('small',volume(total)+' total','muted'));
      }
    }
    return table;
  }

  // A model can take tens of seconds to load. Lock only this PC and keep
  // the emergency stop and unrelated workers available throughout the switch.
  const switching=new Map(), switchErrors=new Map();
  const pausedForAI=d=>!!d.role_error||!!d.switch_role&&d.switch_role.mode!=='compute';
  const roleBusy=d=>switching.has(d.id)||d.switch_role?.busy===true;
  async function switchRole(section,d,role,inline){
    if(!(inline?inline.ready():visible())||writing||!section.isConnected||roleBusy(d)||d.busy)return;
    const request={device:d.id,role,revision:d.switch_role.revision,confirmed:true};
    const before=revision;
    switching.set(d.id,role);
    switchErrors.delete(d.id);
    if(visible()&&current){render(current);controls();}
    const message=role==='ai'?'Starting and checking AI on '+(d.label||d.id)+'. This can take a minute.':
      'Stopping AI on '+(d.label||d.id)+'…';
    inline?.begin(message);
    let next;
    try{
      const data=await runPCChange(d.switch_role.agent,message,()=>api('compute/role',request));
      if(!Array.isArray(data?.devices)||typeof data.stopped!=='boolean')throw new Error('Missing device status.');
      next=data;
    }catch(error){
      switchErrors.set(d.id,error.message||'No reply from the worker.');
    }finally{
      switching.delete(d.id);
      // Never replay a failed switch. Read the current state after an error
      // or concurrent update rather than undoing a newer Stop or Reset.
      if(visible()&&!writing){
        if(next&&before===revision&&!reading){
          revision++;
          render(next);
          controls();
        }else refreshAll();
      }
      inline?.finish(next?'Role updated.':'Check the current role before trying again.',!next);
    }
  }
  function roleControls(card,d,inline){
    const role=d.switch_role, previous=card.querySelector('.compute-role');
    const paused=inline?.paused??(d.remote_paused===true);
    if(d.monitor_only||!d.id||!d.role_error&&(d.state==='expired'||!role&&!d.dedicated)){
      previous?.remove();
      return;
    }
    const pending=switching.get(d.id), failure=switchErrors.get(d.id);
    const label=d.label||d.id;
    // Refreshes preserve focus and the exact confirmation being reviewed.
    // A different grant, agent, model or busy state invalidates that review.
    const key=JSON.stringify([label,paused,role?.mode,role?.ready,role?.agent,role?.model,
      role?.revision,role?.expires,role?.busy,d.busy,pending,failure,d.role_error]);
    if(previous?.roleKey===key){
      const detail=previous.querySelector('.compute-role-detail');
      if(detail&&detail.textContent!==(role?.detail||''))detail.textContent=role?.detail||'';
      return;
    }
    const section=node('div',undefined,'compute-role');
    section.roleKey=key;
    if(previous)previous.replaceWith(section);else card.append(section);
    if(failure){
      const error=node('p',failure+' Check the current mode before trying again.','compute-role-error');
      error.setAttribute('role','alert');
      section.append(error);
    }
    if(d.role_error){
      const error=node('p',d.role_error,'compute-role-error');
      error.setAttribute('role','alert');
      section.append(error,node('p','See “Switch a dedicated PC” in COMPUTE.md.','muted'));
      return;
    }
    if(!role||!['compute','pending','ai'].includes(role.mode)||!/^[a-f0-9]{64}$/.test(role.revision)){
      section.append(node('p','Pausing keeps this PC reserved. To enable switching, see “Switch a dedicated PC” in COMPUTE.md.','muted'));
      return;
    }
    if(!inline)section.append(node('strong',role.agent+' · '+role.model));
    const expiry=stamp(role.expires,true);
    if(expiry)section.append(node('p','Role switching expires '+expiry+'.','muted'));
    const detail=node('p',role.detail||'','muted compute-role-detail');
    section.append(detail);
    if(pending||role.busy||d.busy){
      const message=pending==='ai'?'Starting and verifying the AI model. This can take about 45 seconds…':
        pending==='compute'?'Stopping the AI worker and restoring Compute…':'This PC is busy. Wait until it is idle to switch.';
      const notice=node('p',message);
      notice.setAttribute('role','status');
      section.append(notice);
      return;
    }
    const actions=node('div',undefined,'compute-actions');
    if(paused&&!inline)section.append(node('p','Remote AI is paused. '+pcResumeHint,'muted'));
    section.append(actions);
    function add(text,fn,style='quiet'){
      const button=node('button',text,style);
      button.type='button';
      button.onclick=fn;
      actions.append(button);
      return button;
    }
    function review(target,trigger){
      const ai=target==='ai';
      const effect=ai?'Load '+role.model+'. Pause Compute and start the AI service. JARVIS will verify the worker before enabling it.':
        'Unload '+role.model+'. Stop the AI service and reserve this PC for Compute.';
      const prompt=node('p','Only '+label+' will change. '+effect+' No mining starts.');
      const reviewActions=node('div',undefined,'compute-actions');
      actions.hidden=true;
      const confirm=add(ai?'Confirm AI':'Confirm Compute',()=>switchRole(section,d,target,inline),'primary');
      const cancel=add('Cancel',()=>{
        if(inline?.cancel){inline.cancel();return;}
        prompt.remove();
        reviewActions.remove();
        actions.hidden=false;
        trigger.focus();
      });
      reviewActions.append(cancel,confirm);
      section.append(prompt,reviewActions);
      if(cancel.isConnected)cancel.focus();
      else queueMicrotask(()=>{ if(cancel.isConnected)cancel.focus(); });
    }
    function power(target,text,style='quiet'){
      const trigger=add(text,event=>review(target,event.currentTarget),style);
      trigger.title=target==='ai'?'Switch to AI and check this model':'Switch to Compute. No job starts.';
      if(inline?.target===target)review(target,trigger);
    }
    if(role.mode==='compute'){
      if(!paused)power('ai','Load AI','primary');
    }else{
      power('compute',role.mode==='pending'?'Return to Compute':'Unload AI');
      if(!paused)power('ai','Retry AI');
      if(!inline&&role.mode==='ai'&&role.ready)add('Open Agents',()=>selectWorkspace('agents'),'primary');
    }
  }
  function device(card,d,readOnly=false){
    const body=node('div',undefined,'compute-readings');
    const head=node('div',undefined,'compute-row');
    const identity=node('div',undefined,'compute-name');
    const host=d.kind==='host';
    const label=node('div');
    card.setAttribute('aria-label',d.label||d.id||'Computer');
    const role=host?'Host':d.monitor_only?'Monitoring only':d.role_error?'Worker · Role locked':d.switch_role?.mode==='ai'?'Worker · AI mode':
      d.switch_role?.mode==='pending'?'Worker · Switch pending':d.switch_role?.mode==='compute'?'Worker · Compute mode':d.dedicated===true?'Worker · Mining only':'Worker';
    label.append(node('small',role),node('h4',d.label||d.id||'Computer'));
    identity.append(uiIcon(host?'logo':'computers',22),label);
    const observed=stamp(d.observed_at);
    const stale=observed&&Date.now()/1000-d.observed_at>45;
    const sensorState=d.monitor_only?d.monitor_state:d.state;
    // An AI worker can share sensors while Compute jobs remain disabled.
    // Leave the original state untouched for all job and role controls.
    const aiOnly=!d.monitor_only&&d.state==='disabled'&&!d.role_error&&d.switch_role?.mode==='ai';
    const reported=sensorState==='online'||(aiOnly&&d.telemetry&&observed);
    const online=reported&&!stale;
    const status=stale&&reported?'Stale':online?(d.busy?'Busy':'Online'):aiOnly?'Unavailable':
      ({offline:'Offline',disabled:'Paused',expired:'Expired',unsupported:'Unsupported'})[sensorState]||'Unavailable';
    head.append(identity,node('span',status,'compute-state'+(online?' online':'')));
    body.append(head);
    const t=d.telemetry;
    if(online&&t){
      const used=Number.isFinite(t.ram_total_mib)&&Number.isFinite(t.ram_available_mib)
        ?t.ram_total_mib-t.ram_available_mib:null;
      const threads=Number.isInteger(t.threads)&&t.threads>0?' · '+t.threads+' threads':'';
      body.append(component((t.cpu||'CPU')+threads,[
        metric('CPU load',num(t.cpu_pct,'%',1),t.cpu_pct),
        metric('CPU temp',num(t.cpu_c,' °C',1)),
        memory('RAM used',used,t.ram_total_mib)
      ]));
      const gpus=Array.isArray(t.gpus)?t.gpus.filter(Boolean):[];
      if(!gpus.length)body.append(node('p','No GPU readings reported.','muted'));
      for(const gpu of gpus)body.append(graphics(gpu));
      body.append(storage(t.drives,host));
    }else if(d.monitor_only&&sensorState==='disabled'){
      body.append(node('p','Hardware monitoring is paused.','muted'));
    }else if(d.monitor_only&&sensorState==='expired'){
      body.append(node('p','Renew monitoring to see new readings.','muted'));
    }else if(aiOnly||!pausedForAI(d)||sensorState!=='disabled'){
      body.append(node('p',stale&&reported?'Readings are out of date. Check the connection.':
        aiOnly?reasons.unavailable:reasons[sensorState]||reasons.unavailable,'muted'));
    }
    const foot=[observed?'Observed '+observed:'',online?uptime(t?.uptime_s):''].filter(Boolean);
    if(foot.length)body.append(node('small',foot.join(' · '),'muted'));
    const access=monitorAccess(d);
    if(access)body.append(node('small',access,'muted'));
    if(!d.monitor_only&&pausedForAI(d)&&d.state!=='expired'){
      body.append(node('small',d.role_error?'Compute controls are unavailable until setup is repaired.':
        d.switch_role.mode==='pending'?'Both roles are paused until this PC confirms the change.':
        'Compute jobs are paused in AI mode.','muted'));
    }
    if(!card.firstChild)card.append(body);
    else card.firstChild.replaceWith(body);
    if(readOnly)return;
    // Keep each button in place during polling, including keyboard focus.
    if(host){
      if(!card.querySelector('.compute-permit'))card.append(node('p','This device monitors the hub. Tests run on worker PCs.','muted compute-permit'));
      return;
    }
    roleControls(card,d);
    const footer=card.querySelector('.compute-permit')||node('div',undefined,'compute-row compute-permit');
    const metadata=node('div'), expires=stamp(d.expires,true);
    const names=profiles(d).map(key=>jobs[key].name);
    if(online&&!pausedForAI(d)&&!d.monitor_only)metadata.append(node('strong',names.join(' · ')||'Monitoring only'));
    if(expires&&!access)metadata.append(node('small',(d.state==='expired'?'Expired ':'Key expires ')+expires,'muted'));
    if(!footer.firstChild)footer.append(metadata);
    else footer.firstChild.replaceWith(metadata);
    if(!footer.parentElement)card.append(footer);
    if(sensorState==='expired'||!d.id||pausedForAI(d)||roleBusy(d)){
      footer.querySelector('button')?.remove();
      return;
    }
    const action=sensorState==='disabled'?'resume':'pause';
    const text=(action==='pause'?'Pause':'Resume')+(d.monitor_only?' monitoring':'');
    const button=footer.querySelector('button')||node('button',undefined,'quiet');
    button.type='button';
    button.textContent=text;
    button.setAttribute('aria-label',text+(d.monitor_only?' for ':' ')+(d.label||d.id));
    button.onclick=()=>update(d.monitor_only?action+'-monitor':action,{device:d.id});
    if(!button.parentElement)footer.append(button);
  }
  let offeredSetup=false, focusTarget=null;
  function openHardware(){
    if(!selectWorkspace('compute',{focus:false}))return;
    const panel=$('compute-hardware');
    panel.open=true;
    panel.querySelector('summary').focus({preventScroll:true});
    $('workspace-view').scrollTop=0;
  }
  // While a chat is running or a tool dialog is open, keep the current
  // screen and its drafts. This compact view has no job controls.
  function hardwarePreview(dialog,button){
    const section=node('section');
    section.id='pc-live-hardware';
    section.setAttribute('aria-label','Live hardware');
    section.hidden=true;
    button.setAttribute('aria-controls',section.id);
    button.setAttribute('aria-expanded','false');
    dialog.querySelector('.computer-title').after(section);
    const owner=state.token;
    const visible=()=>dialog.open&&!section.hidden&&state.token===owner&&!$('shell').hidden&&!document.hidden;
    let pending=false,timer;
    async function check(){
      clearTimeout(timer);
      if(!visible()||pending)return;
      pending=true;
      try{
        const {devices}=await api('compute');
        if(!visible())return;
        section.replaceChildren(...devices.filter(Boolean).map(row=>{
          const card=node('article',undefined,'compute-card');
          device(card,row,true);
          return card;
        }));
        if(!section.childElementCount)section.textContent='No hardware readings available.';
        else section.prepend(node('small',$('compute-note').textContent,'muted'));
      }catch{
        if(visible())section.textContent='Hardware readings unavailable. Select Refresh to retry.';
      }finally{
        pending=false;
        if(visible())timer=setTimeout(check,12000);
      }
    }
    button.onclick=()=>{
      section.hidden=!section.hidden;
      button.setAttribute('aria-expanded',String(!section.hidden));
      section.textContent=section.hidden?'':'Reading hardware…';
      dialog.scrollTop=0;
      void check();
    };
    document.addEventListener('visibilitychange',check);
    dialog.addEventListener('pc-refresh',check);
    dialog.addEventListener('close',()=>{
      clearTimeout(timer);
      document.removeEventListener('visibilitychange',check);
    },{once:true});
  }
  function focusDevice(id){
    if(!visible()||!id)return;
    $('compute-hardware').open=true;
    focusTarget=id;
    if(!reading&&!writing&&current)focusCard();
  }
  function focusCard(){
    if(!focusTarget||!visible())return;
    const card=Array.from(devices.children).find(c=>c.dataset.key==='pc:'+focusTarget);
    focusTarget=null;
    const target=card||devices;
    target.tabIndex=-1;
    target.focus({preventScroll:true});
    target.scrollIntoView({block:'center'});
  }
  function showDevices(rows){
    const saved=new Map(Array.from(devices.children,card=>[card.dataset.key,card]));
    rows.forEach((d,index)=>{
      const key=d.kind+':'+(d.id||'host');
      const card=saved.get(key)||node('article',undefined,'compute-card');
      card.dataset.key=key;
      device(card,d);
      if(devices.children[index]!==card)devices.insertBefore(card,devices.children[index]||null);
      saved.delete(key);
    });
    for(const card of saved.values())card.remove();
    const online=devices.querySelectorAll('.online').length;
    const anyWorker=rows.some(d=>d.kind==='pc');
    $('compute-count').textContent=anyWorker?online+' of '+rows.length+' online':'No workers added';
    if(!offeredSetup&&!anyWorker)$('compute-setup').open=true;
    offeredSetup=true;
  }
  const estimate=$('compute-estimate');
  const inputs=['hours','network','price','minimum'].map(key=>$('compute-'+key));
  let speed=0;
  function project(){
    // Use local inputs only. Keep focus and edits while sensor readings refresh.
    const preview=$('compute-preview'), projection=$('compute-projection');
    if(inputs.some(input=>!input.validity.valid||!Number.isFinite(input.valueAsNumber))){
      preview.textContent='';
      projection.textContent='Check the four values. Enter between 0 and 24 hours per day.';
      return;
    }
    const [hours,network,price,minimum]=inputs.map(field=>field.valueAsNumber);
    const perDay=speed/(network*1e9)*hours*30*0.6;
    const amount=perDay*30*price;
    preview.textContent='≈ CA$'+amount.toFixed(2)+' gross / 30 days';
    projection.textContent=perDay>0 ?
      'About '+(perDay*30).toFixed(6)+' XMR in 30 days. At this average, reaching '+
      minimum+' XMR would take roughly '+num(Math.ceil(minimum/perDay))+' days.' :
      'At zero hours per day there is no payout.';
  }
  inputs.forEach(input=>input.addEventListener('input',project));
  function showBenchmark(b,rows){
    speed=b?.algorithm==='RandomX (rx/0)'&&Number.isFinite(b.hashes_per_second)?b.hashes_per_second:0;
    estimate.hidden=speed<=0;
    if(!estimate.hidden)project();
    benchmark.hidden=estimate.hidden;
    benchmark.replaceChildren();
    if(benchmark.hidden)return;
    const name=rows.find(d=>d.id===b.device)?.label||b.device;
    const facts=[name,b.algorithm,stamp(b.at,true)].filter(Boolean);
    const metrics=node('dl');
    metrics.append(metric('Hash rate',num(b.hashes_per_second,' H/s',1)),
      metric('Threads',num(b.threads)),metric('Duration',num(b.elapsed_s,' s',1)),
      metric('Peak CPU temp',num(b.peak_cpu_c,' °C',1)));
    benchmark.append(node('h3','Latest RandomX test'),node('p',facts.join(' · '),'muted'),metrics);
  }

  const trialPanel=$('cpu-trial'), worker=$('trial-device'), threads=$('trial-threads');
  const profile=$('trial-profile'), guide=$('trial-guide');
  const queue=$('trial-queue'), cancel=$('trial-stop'), phase=$('trial-state');
  const historyPanel=$('trial-history'), historyRows=$('trial-results');
  const phases={idle:'Ready',scheduled:'Scheduled',cooldown:'Cooldown',queued:'Queued',running:'Running',stopping:'Stopping',
    stopped:'Stopped',interrupted:'Interrupted',completed:'Completed',failed:'Failed'};
  const testing=trial=>['scheduled','cooldown','queued','running','stopping'].includes(trial?.state);
  const workerJobs=data=>Array.isArray(data?.jobs)?data.jobs.filter(job=>job?.device&&Object.hasOwn(phases,job.state)&&job.state!=='idle'):[];
  function latest(data){
    const records=workerJobs(data);
    return records.length?records:data?.trial?[data.trial]:[];
  }
  const jobList=$('compute-jobs'), schedule=$('trial-schedule'), submit=$('schedule-submit');
  const fields=['delay','window','runs','cooldown'].map(name=>$('schedule-'+name));
  const workerLabel=(record,rows)=>rows.find(d=>d.id===record.device)?.label||record.device||'Worker';
  const workload=record=>{
    const name=jobs[record.profile]?.name||'Offline test';
    return record.profile==='gpu-copy'||!Number.isInteger(record.threads)?name:name+' · '+record.threads+' threads';
  };
  let previousHistory='',previousEvents='',uncertain=false;
  function showEvents(events,rows){
    const items=Array.isArray(events)?events.filter(e=>e?.device&&Object.hasOwn(phases,e.state)).slice(0,12):[];
    const entry=items.map(e=>[stamp(e.at,true),workerLabel(e,rows),workload(e),phases[e.state]]);
    const signature=JSON.stringify(entry);
    if(previousEvents===signature)return;
    previousEvents=signature;
    $('compute-events').hidden=!items.length;
    $('compute-events-count').textContent='· Latest '+items.length;
    $('compute-events-list').replaceChildren(...entry.map(([at,name,task,state])=>{
      const row=node('li');
      row.append(node('time',at,'muted'),node('strong',name),node('span',task,'muted'),node('span',state));
      return row;
    }));
  }
  function remaining(job){
    if(!testing(job)||!Number.isFinite(job.seconds_left))return '';
    const seconds=Math.max(0,job.seconds_left);
    if(job.state==='scheduled'&&seconds>=60)return 'Starts in '+num(Math.ceil(seconds/60),' min');
    return num(seconds,job.state==='running'?' s until time limit':' s left');
  }
  function showJobs(items,rows,unconfirmed=false){
    // Retain each worker's own stop button and focus as the clocks tick.
    const previous=new Map(Array.from(jobList.children,row=>[row.dataset.device,row]));
    for(const job of items){
      let row=previous.get(job.device);
      if(!row){
        row=node('div',undefined,'compute-job');
        row.dataset.device=job.device;
        row.setAttribute('role','listitem');
        const button=node('button','Stop test','quiet');
        button.type='button';
        button.onclick=()=>update('cancel-trial',{device:job.device});
        row.append(node('div'),node('div',undefined,'compute-clock'),button);
        jobList.append(row);
      }
      previous.delete(job.device);
      const [body,clock,button]=row.children;
      const name=workerLabel(job,rows);
      const meta=[workload(job)];
      if(job.planned_runs>1)meta.push(job.run_number?'Run '+job.run_number+' of '+job.planned_runs:job.planned_runs+' runs');
      if(job.start_at&&job.end_at)meta.push(stamp(job.start_at,true)+' – '+stamp(job.end_at));
      body.replaceChildren(node('strong',name),node('small',meta.join(' · '),'muted'));
      if(!unconfirmed&&job.detail)body.append(node('p',job.detail));
      const badge=node('span',unconfirmed?'Unconfirmed':phases[job.state],'compute-state');
      badge.dataset.state=unconfirmed?'failed':job.state;
      clock.replaceChildren(badge);
      if(!unconfirmed&&remaining(job))clock.append(node('small',remaining(job)));
      button.setAttribute('aria-label','Stop test on '+name);
      button.hidden=!testing(job);
      button.dataset.stopping=String(!unconfirmed&&job.state==='stopping');
    }
    for(const row of previous.values())row.remove();
    jobList.hidden=!items.length;
  }
  function schedulePlan(){
    const [delayField,windowField,runsField,cooldownField]=fields;
    const runs=Number(runsField.value),cooldown=runs===1?60:cooldownField.valueAsNumber;
    const delay=delayField.valueAsNumber,minutes=windowField.valueAsNumber;
    const job=jobs[profile.value], preview=$('schedule-preview');
    let text='',plan=null;
    if(!worker.value||!job)text='Choose a worker and job first.';
    else if(!delayField.validity.valid)text='Enter a whole number of minutes from 0 to 1,440.';
    else if(!windowField.validity.valid)text='Choose a time window of 1 to 60 whole minutes.';
    else if(![1,2,3].includes(runs))text='Choose 1 to 3 runs.';
    else if(runs>1&&!cooldownField.validity.valid)text='Choose a cooldown of 30 to 900 whole seconds.';
    else{
      const minimum=Math.ceil((runs*(10+job.limit+5)+(runs-1)*cooldown)/60);
      const start=Math.floor(Date.now()/1000)+delay*60,end=start+minutes*60;
      const expires=current?.devices?.find(d=>d.id===worker.value)?.expires;
      if(minutes<minimum)text='Allow at least '+minimum+' minutes for this schedule.';
      else if(Number.isFinite(expires)&&end>=expires)text='Choose a window that ends before the worker key expires.';
      else{
        plan={start_at:start,end_at:end,runs,cooldown};
        text=runs+(runs===1?' run':' runs')+' · '+(delay?stamp(start,true):'Now')+' – '+stamp(end,true);
      }
    }
    if(preview.textContent!==text)preview.textContent=text;
    preview.classList.toggle('invalid',!plan);
    return plan;
  }
  function showHistory(trial,rows){
    const entries=Array.isArray(trial?.history)?trial.history.filter(Boolean).slice(0,5):[];
    const items=entries.map(item=>({
      label:rows.find(d=>d.id===item.device)?.label||item.device||'Worker',
      time:stamp(item.at,true),
      job:item.algorithm==='zlib'?'Compression':item.algorithm==='GPU copy'?'GPU memory copy':'RandomX',
      values:[item.algorithm==='GPU copy'?'—':num(item.threads),item.algorithm==='RandomX (rx/0)'?num(item.hashes_per_second,' H/s',1):num(item.mib_per_second,' MiB/s',1),
        num(item.elapsed_s,' s',1),num(item.algorithm==='GPU copy'?item.peak_gpu_c:item.peak_cpu_c,' °C',1)]
    }));
    const signature=JSON.stringify(items);
    if(signature===previousHistory)return;
    previousHistory=signature;
    const headings=historyPanel.querySelectorAll('thead th');
    historyPanel.hidden=!items.length;
    historyRows.replaceChildren(...items.map(item=>{
      const row=node('tr'), name=node('th',item.label);
      name.scope='row';
      name.append(node('small',item.job),node('time',item.time));
      row.append(name);
      item.values.forEach((value,index)=>{
        const cell=node('td'), field=node('small',headings[index+1].textContent);
        field.setAttribute('aria-hidden','true');
        cell.append(field,value);
        row.append(cell);
      });
      return row;
    }));
  }
  // Preserve the native select while a poll lands during keyboard navigation.
  function options(select,choices,value,placeholder){
    if(!choices.some(d=>d.id===value))value='';
    const items=value?choices:[{id:'',label:placeholder},...choices];
    if(items.length!==select.length||items.some((d,i)=>
      select.options[i].value!==d.id||select.options[i].textContent!==(d.label||d.id))){
      select.replaceChildren(...items.map(d=>new Option(d.label||d.id,d.id)));
    }
    if(select.value!==value)select.value=value;
  }
  let eligible=[],cpuThreads=2;
  const randomChoices=new Map();
  threads.onchange=()=>{
    if(threads.disabled)return;
    const row=eligible.find(d=>d.id===worker.value);
    if(profile.value==='randomx'&&row?.dedicated===true)randomChoices.set(row.id,Number(threads.value));
    else cpuThreads=Number(threads.value);
  };
  function showProfiles(trial,changed=false){
    const busy=testing(trial);
    const target=eligible.find(d=>d.id===worker.value);
    const keys=busy&&Object.hasOwn(jobs,trial.profile)?[trial.profile]:profiles(target);
    const choices=keys.map(key=>({id:key,label:jobs[key].name+' · '+jobs[key].seconds+' s'}));
    const value=busy?trial.profile:changed||!profile.length?'compression':profile.value;
    options(profile,choices,value,'Choose a job');
    const job=jobs[profile.value];
    const dedicated=profile.value==='randomx'&&target?.dedicated===true;
    const fixed=profile.value==='gpu-copy'?1:busy&&[2,4,6,8,10,12].includes(trial.threads)?trial.threads:null;
    const suggested=setComputeThreads(threads,dedicated?target:null,dedicated?randomChoices.get(target.id):cpuThreads,2,fixed);
    guide.textContent=job?'Each run takes '+job.seconds+' seconds after 10 idle seconds. '+job.description:
      target?'Choose a job supported by this worker. Each test runs once after 10 idle seconds.':
      eligible.length?'Choose an online worker to see its available jobs.':
      !jobList.hidden?'No worker is free. Check each job below.':
      'No worker is ready. Add a worker PC or check Live hardware.';
    if(!busy&&suggested)guide.textContent+=' The recommended setting for this PC is '+suggested+' CPU threads.';
  }
  function showTrial(data,rows){
    uncertain=false;
    const records=workerJobs(data),activeJobs=records.filter(testing);
    showJobs(records,rows);
    const trial=records.length?{...data.trial,state:'idle',detail:''}:data.trial;
    trialPanel.hidden=!trial||!Object.hasOwn(phases,trial.state);
    showHistory(trialPanel.hidden?null:trial,rows);
    if(trialPanel.hidden)return;
    const busy=testing(trial);
    eligible=Array.isArray(trial.eligible)?trial.eligible.filter(d=>d?.id&&profiles(d).length&&!activeJobs.some(j=>j.device===d.id)):[];
    const choices=eligible.slice();
    let id=worker.value;
    if(busy&&trial.device){
      id=trial.device;
      if(!choices.some(d=>d.id===id))choices.push({id,label:rows.find(d=>d.id===id)?.label||id});
    }
    // Never silently redirect a pending click to a different PC or profile.
    if(!worker.length&&choices.length===1)id=choices[0].id;
    options(worker,choices,id,choices.length?'Choose a PC':'No available PC');
    showProfiles(trial);
    const summary=activeJobs.length?activeJobs.length+' active · '+eligible.length+' free':
      trial.state!=='idle'?phases[trial.state]:data.stopped?'Stopped':eligible.length?'Ready':'Waiting for worker';
    if(phase.textContent!==summary)phase.textContent=summary;
    phase.dataset.state=trial.state;
    const timeLeft=remaining(trial);
    $('trial-detail').textContent=trial.detail||'';
    $('trial-remaining').textContent=timeLeft;
    $('trial-progress').hidden=!trial.detail&&!timeLeft;
  }

  let timer, active=false, reading=false, writing=false, revision=0, current=null;
  const visible=()=>active&&!panel.hidden&&!document.hidden&&state.token&&!$('shell').hidden;
  function controls(){
    const stopped=current?.stopped===true;
    refresh.disabled=reading||writing;
    stop.disabled=writing;stop.hidden=stopped;
    reset.hidden=!stopped;reset.disabled=writing;
    for(const button of devices.querySelectorAll('button'))button.disabled=writing||!current;
    for(const button of jobList.querySelectorAll('button'))button.disabled=writing||button.dataset.stopping==='true';
    const busy=jobList.hidden&&(testing(current?.trial)||uncertain);
    const enabled=!trialPanel.hidden&&!busy&&!writing&&!stopped&&!uncertain&&!!current&&eligible.length>0;
    worker.disabled=!enabled;
    profile.disabled=!enabled||!worker.value;
    threads.disabled=profile.disabled||!profile.value||profile.value==='gpu-copy';
    $('trial-controls').hidden=!busy&&(!eligible.length||uncertain);
    queue.hidden=busy;cancel.hidden=!busy;
    queue.disabled=profile.disabled||!profile.value||!threads.value;
    cancel.disabled=!busy||writing||current?.trial?.state==='stopping';
    schedule.hidden=busy||!eligible.length||!Array.isArray(current?.jobs);
    for(const field of fields)field.disabled=queue.disabled;
    fields[3].disabled=queue.disabled||fields[2].value==='1';
    submit.disabled=schedule.hidden||writing||!schedulePlan()||queue.disabled;
  }
  const build=$('remote-python-panel'), part=name=>$('remote-python-'+name);
  let ticket=null, checking=false, paused=false, generation=0;
  function checkMessage(message='',output=''){
    part('status').textContent=message;
    part('status').hidden=!message;
    part('output').textContent=output;
    part('output').hidden=!output;
  }
  function checkSelection(){
    return Array.from(part('files').querySelectorAll('input:checked'),b=>b.value);
  }
  function checkButtons(){
    if(!build||build.hidden)return;
    const disabled=paused||checking;
    for(const el of build.querySelectorAll('input,button,select'))el.disabled=disabled;
    part('run').disabled=disabled||!ticket;
    const count=checkSelection().length;
    part('preview').disabled=disabled||!count||count>64;
    part('preview').textContent=count?'Preview '+count+' selected':'Preview selection';
  }
  function discardCheck(){
    if(!build)return;
    ticket=null;
    part('confirm').hidden=true;
    part('manifest').replaceChildren();
  }
  function clearCheck(){
    if(!build)return;
    ++generation;
    discardCheck();
    part('selection').hidden=true;
    part('filter').value='';
    for(const row of part('files').querySelectorAll('label'))row.remove();
    part('root').textContent='';
    checkMessage();
  }
  function renderCheck(info){
    if(!build)return;
    const before=build.hidden;
    build.hidden=!info;
    const blocked=!!info?.blocked;
    if(before===build.hidden&&paused===blocked)return;
    paused=blocked;
    if(build.hidden||paused)clearCheck();
    checkMessage(paused?'Project checks need Ask permissions, remote access and Compute enabled.':'');
    checkButtons();
  }
  function showFiles(info){
    part('filter').value='';
    part('root').textContent=info.workspace;
    for(const row of part('files').querySelectorAll('label'))row.remove();
    const rows=document.createDocumentFragment();
    for(const path of info.files){
      const label=document.createElement('label'), box=document.createElement('input');
      box.type='checkbox';
      box.value=path;
      label.append(box,document.createTextNode(path));
      rows.append(label);
    }
    part('files').append(rows);
    part('selection').hidden=!info.files.length;
    checkMessage(!info.files.length?'No eligible Python files in this workspace.':
      info.truncated?'Showing a limited selection. Use a smaller workspace to see more.':
      'Choose up to 64 files, including the modules your tests import.');
  }
  async function requestCheck(action){
    if(!visible()||checking||paused||build.hidden)return;
    const body={action};
    if(action==='preview'){
      body.paths=checkSelection();
      body.mode=part('mode').value;
    }
    if(action==='run'){
      if(!ticket)return;
      body.ticket=ticket;
      body.confirmed=true;
    }
    discardCheck();
    const id=++generation;
    checking=true;
    checkButtons();
    checkMessage({check:'Checking connection…',list:'Listing local files…',preview:'Checking files locally…',run:'Running on the other PC…'}[action]);
    try{
      const result=await api('compute/build-check',body);
      if(id!==generation||!visible())return;
      if(action==='check')checkMessage(result.online?'Connected. Offline checks are ready.':'The build PC is unavailable.');
      if(action==='list')showFiles(result);
      if(action==='preview'){
        ticket=result.ticket;
        const mode=body.mode==='test'?'Unit tests':'Syntax only';
        part('total').textContent=mode+' · '+result.files.length+' files · '+result.bytes.toLocaleString()+' bytes';
        for(const file of result.files){
          const row=document.createElement('li');
          row.textContent=file.path+' · '+file.bytes.toLocaleString()+' bytes';
          part('manifest').append(row);
        }
        part('confirm').hidden=false;
        checkMessage('Nothing sent yet. This preview expires shortly.');
        part('run').scrollIntoView({block:'nearest'});
      }
      if(action==='run'){
        const labels={passed:'Passed',failed:'Failed',no_tests:'No tests ran',timeout:'Timed out',output_limit:'Output limit reached'};
        checkMessage((labels[result.status]||'Check finished')+' · '+result.seconds+' s',result.output);
      }
    }catch(error){
      if(id===generation)checkMessage(error.message);
    }finally{
      checking=false;
      checkButtons();
    }
  }
  if(build){
    for(const [name,action] of Object.entries({health:'check',list:'list',preview:'preview',run:'run'})){
      part(name).onclick=()=>requestCheck(action);
    }
    part('back').onclick=()=>{discardCheck();checkMessage('Cancelled. No files sent.');checkButtons();};
    part('filter').oninput=()=>{
      const query=part('filter').value.trim().toLowerCase();
      for(const row of part('files').querySelectorAll('label'))row.hidden=!row.textContent.toLowerCase().includes(query);
    };
    part('selection').onchange=event=>{
      if(event.target===part('filter'))return;
      discardCheck();
      checkMessage(checkSelection().length>64?'Select at most 64 files.':'');
      checkButtons();
    };
    build.ontoggle=()=>{if(!build.open){clearCheck();checkButtons();}};
  }
  const researchPanel=$('research-panel'), route=$('research-route'), check=$('research-check');
  let researchBusy=false;
  function renderResearch(info, message=''){
    if(!researchPanel)return;
    const descriptions={
      auto:'Your research PC reads and ranks public pages. Quick searches and single links stay on the laptop.',
      all:'Your research PC handles public searches and page reads. The laptop takes over if the PC is unavailable.',
      local:'The laptop handles all public searches and page reads.'
    };
    researchPanel.hidden=!info||!Object.hasOwn(descriptions,info.mode);
    if(researchPanel.hidden)return;
    const blocked=info.blocked===true;
    const changed=route.value!==info.mode||route.disabled!==blocked;
    route.value=info.mode;
    route.disabled=blocked||researchBusy;
    check.disabled=route.disabled||info.mode==='local';
    $('research-description').textContent=descriptions[blocked?'local':info.mode]+
      ' This setting applies to JARVIS and Model Chat. Only the public query goes to the research PC.';
    const line=$('research-status');
    if(blocked)line.textContent='Remote research paused';
    else if(message||changed)line.textContent=message;
    line.hidden=!line.textContent;
  }
  async function researchAction(action){
    if(researchBusy||!visible())return;
    researchBusy=route.disabled=check.disabled=true;
    const status=$('research-status');
    status.hidden=false;
    status.textContent=action==='check'?'Checking connection…':'Saving…';
    let info=current?.research, message;
    try{
      info=await api('compute/research',{action});
      if(current)current.research=info;
      message=action!=='check'?'Saved':info.online?'Connected · Research PC is ready':'Unavailable · The laptop will handle searches';
    }catch{
      message='Unable to confirm. Refresh Compute to check.';
    }finally{
      researchBusy=false;
      renderResearch(info,message);
    }
  }
  if(researchPanel){
    route.onchange=()=>researchAction(route.value);
    check.onclick=()=>researchAction('check');
  }
  // Keep device status, role switching and Stop immediately usable. Optional
  // panels load alongside the first status GET, never on a background poll.
  const modules=[
    ['computeEarnings','/compute_earnings.js'],['computeGpu','/compute_gpu.js'],
    ['computePool','/compute_pool.js'],['computeSpare','/compute_spare.js']
  ];
  const missing=([name])=>typeof window[name]?.render!=='function';
  let pendingModules=0,moduleWarning;
  function loadModules(){
    if(!visible()||pendingModules||!$('compute-modules'))return;
    const needed=modules.filter(missing);
    if(!needed.length)return;
    pendingModules=needed.length;
    function settled(event){
      if(event.type==='error')event.target.remove();
      if(--pendingModules)return;
      if(modules.some(missing)){
        if(!moduleWarning){
          moduleWarning=node('p','Some Compute panels could not load. Select Refresh to retry.','muted');
          moduleWarning.setAttribute('role','status');
          warning.after(moduleWarning);
        }
      }else{moduleWarning?.remove();moduleWarning=null;}
      // The GET may have finished first. Use its latest snapshot, never
      // repeat a network operation or restore a dismissed confirmation.
      if(visible()&&current&&!reading&&!writing)renderModules(current,availability(current.devices.filter(Boolean)));
    }
    for(const [,path] of needed){
      const script=document.createElement('script');
      script.async=false;
      script.onload=script.onerror=settled;
      script.src=path;
      document.head.append(script);
    }
  }
  function availability(rows){
    // A previously offered job must not survive the beginning of a role change.
    const unavailable=new Set(rows.filter(d=>d.monitor_only||pausedForAI(d)||roleBusy(d)).map(d=>d.id));
    return row=>unavailable.size&&Array.isArray(row?.eligible)
      ? {...row,eligible:row.eligible.filter(item=>!unavailable.has(item?.id))}:row;
  }
  function renderModules(data,available){
    window.computeEarnings?.render(data);
    window.computePool?.render({...data,pool:available(data.pool)});
    window.computeSpare?.render(data);
    window.computeGpu?.render(data);
  }
  // Pending laptop jobs must remain visible even if the panel fails to load.
  const spareActive=row=>window.computeSpare?.active(row)??
    ['testing','checking','starting','running','stopping','unconfirmed'].includes(row?.state);
  function render(data){
    if(!Array.isArray(data?.devices)||typeof data.stopped!=='boolean')throw new Error('Missing Compute status');
    const rows=data.devices.filter(Boolean);
    const pending=spareActive(data.spare)||['checking','starting','running','stopping','unconfirmed'].includes(data.pool?.state)||latest(data).some(job=>testing(job)||job.detail?.startsWith('Stop unconfirmed'));
    const message=!data.stopped?'':pending?
      'New jobs are blocked. Waiting for the workers to confirm they stopped.':
      'Compute is stopped. New jobs stay blocked after a restart until you allow Compute again.';
    if(result.textContent!==message)result.textContent=message;
    result.hidden=!message;
    $('compute-log-warning').hidden=data.log_error!==true;
    renderCheck(data.build_check);
    if(!researchBusy)renderResearch(data.research);
    showDevices(data.remote_paused?rows.map(d=>({...d,remote_paused:true})):rows);
    showBenchmark(data.benchmark,rows);
    window.frameCompute?.(data);
    const available=availability(rows);
    renderModules(data,available);
    showTrial({...data,trial:available(data.trial)},rows);
    showEvents(data.events,rows);
    current=data;
    warning.hidden=true;
    focusCard();
  }
  async function update(action,extra){
    if(!visible()||writing||(!action&&reading))return;
    clearTimeout(timer);
    // A slow read must never overwrite a stop or reset response.
    const id=++revision;
    reading=!action;writing=!!action;
    controls();
    try{
      const data=await api('compute',action?{action,...extra}:undefined);
      if(id===revision)render(data);
    }catch{
      if(id!==revision)return;
      // A missed reply is not evidence of a stopped job. Keep manual stop
      // available and reconcile with GET only. Never retry a queue request.
      const starting=action==='queue'||action==='schedule';
      uncertain=uncertain||latest(current).some(testing)||starting||action==='cancel-trial';
      if(Array.isArray(current?.jobs)){
        const pending=latest(current).filter(testing);
        if(starting&&!pending.some(j=>j.device===extra.device))pending.push({...extra,state:'queued'});
        showJobs(pending,current.devices,true);
      }
      showEvents([],[]);
      window.computePool?.clear();
      window.computeSpare?.clear();
      window.computeGpu?.clear();
      current=null;
      warning.textContent=action?'JARVIS could not confirm this change. Refresh to check the current state.':
        'Device status is unavailable. Check the JARVIS connection and refresh.';
      warning.hidden=false;
      result.hidden=true;$('compute-log-warning').hidden=true;
      trialPanel.hidden=!uncertain;
      historyPanel.hidden=true;previousHistory='';
      phase.textContent='Unconfirmed';phase.dataset.state='failed';
      $('trial-progress').hidden=true;
      devices.replaceChildren();benchmark.hidden=estimate.hidden=true;
      window.computeEarnings?.clear();
      $('compute-count').textContent='No current readings';
    }finally{
      if(id===revision){
        reading=writing=false;
        controls();
        // A test scheduled hours ahead does not need a two-second polling loop.
        const ticking=spareActive(current?.spare)||['checking','starting','running','stopping','unconfirmed'].includes(current?.pool?.state)||latest(current).some(job=>testing(job)&&!(job.state==='scheduled'&&job.seconds_left>60));
        const delay=action==='resume'||action==='resume-monitor'?250:uncertain||ticking?2000:12000;
        if(visible())timer=setTimeout(()=>update(),delay);
      }
    }
  }
  refresh.prepend(uiIcon('refresh',15));
  refresh.onclick=()=>{loadModules();void update();};
  stop.onclick=()=>update('stop');
  reset.onclick=()=>update('reset');
  worker.onchange=()=>{showProfiles(null,true);controls();};
  profile.onchange=()=>{showProfiles(null);controls();};
  const selection=()=>({device:worker.value,profile:profile.value,threads:profile.value==='gpu-copy'?1:Number(threads.value)});
  for(const field of fields)field.oninput=controls;
  schedule.ontoggle=controls;
  submit.onclick=()=>{
    if(schedule.hidden||submit.disabled||!schedule.open)return;
    const plan=schedulePlan();
    if(plan)void update('schedule',{...selection(),...plan});
  };
  queue.onclick=()=>{
    if(!queue.disabled&&!queue.hidden)void update('queue',selection());
  };
  cancel.onclick=()=>update('cancel-trial',Array.isArray(current?.jobs)&&current.trial?.device?{device:current.trial.device}:undefined);
  document.addEventListener('visibilitychange',()=>{
    clearTimeout(timer);
    if(visible()){loadModules();void update();}
  });
  const refreshAll=()=>{
    if(writing)return;
    revision++;reading=false;
    if(visible())void update();
  };
  const roles=node('button','PC roles','quiet');
  roles.id='compute-roles';roles.type='button';roles.setAttribute('aria-haspopup','dialog');
  roles.onclick=()=>openComputerRoles();
  refresh.before(roles);
  for(const id of ['trial-add-pc','utility-add-pc']){
    const trigger=$(id);
    trigger.setAttribute('aria-haspopup','dialog');
    trigger.onclick=()=>window.addPC.open();
  }
  window.computeView={refresh:refreshAll,focusDevice,roleControls,openHardware,hardwarePreview,monitorAccess};
  return {refresh:refreshAll,activate(enabled){
    active=enabled;
    clearTimeout(timer);
    if(active){loadModules();void update();}else {
      focusTarget=null;
      clearCheck();
      // Leaving the page cancels local confirmation, never an in-flight request.
      for(const section of devices.querySelectorAll('.compute-role'))section.remove();
      window.computePool?.clear();window.computeSpare?.clear();window.computeGpu?.clear();
    }
  }};
})();
