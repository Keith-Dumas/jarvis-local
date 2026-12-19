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
  function device(card,d){
    const body=node('div',undefined,'compute-readings');
    const head=node('div',undefined,'compute-row');
    const identity=node('div',undefined,'compute-name');
    const host=d.kind==='host';
    const label=node('div');
    const role=host?'Host':d.dedicated===true?'Worker · Mining only':'Worker';
    label.append(node('small',role),node('h4',d.label||d.id||'Computer'));
    identity.append(uiIcon(host?'logo':'computers',22),label);
    const observed=stamp(d.observed_at);
    const stale=observed&&Date.now()/1000-d.observed_at>45;
    const online=d.state==='online'&&!stale;
    const status=stale&&d.state==='online'?'Stale':online?(d.busy?'Busy':'Online'):
      ({offline:'Offline',disabled:'Paused',expired:'Expired',unsupported:'Unsupported'})[d.state]||'Unavailable';
    head.append(identity,node('span',status,'compute-state'+(online?' online':'')));
    body.append(head);
    const t=d.telemetry;
    if(!online||!t){
      body.append(node('p',stale&&d.state==='online'?'Readings are out of date. Check the connection.':
        reasons[d.state]||reasons.unavailable,'muted'));
    }else{
      const used=Number.isFinite(t.ram_available_mib)?t.ram_total_mib-t.ram_available_mib:null;
      const threads=Number.isInteger(t.threads)&&t.threads>0?' · '+t.threads+' threads':'';
      body.append(component((t.cpu||'CPU')+threads,[
        metric('CPU load',num(t.cpu_pct,'%',1),t.cpu_pct),
        metric('CPU temp',num(t.cpu_c,' °C',1)),
        memory('RAM used',used,t.ram_total_mib)
      ]));
      const gpus=Array.isArray(t.gpus)?t.gpus.filter(Boolean):[];
      if(!gpus.length)body.append(node('p','No GPU readings reported.','muted'));
      for(const gpu of gpus){
        const power=Number.isFinite(gpu.watts)?' · '+num(gpu.watts,' W',1):'';
        body.append(component((gpu.name||'GPU')+power,[
          metric('GPU load',num(gpu.gpu_pct,'%',1),gpu.gpu_pct),
          metric('GPU temp',num(gpu.gpu_c,' °C',1)),
          memory('VRAM used',gpu.vram_used_mib,gpu.vram_total_mib)
        ]));
      }
    }
    const foot=[observed?'Observed '+observed:'',online?uptime(t?.uptime_s):''].filter(Boolean);
    if(foot.length)body.append(node('small',foot.join(' · '),'muted'));
    if(!card.firstChild)card.append(body);
    else card.firstChild.replaceWith(body);
    // Keep each button in place during polling, including keyboard focus.
    if(host){
      if(!card.querySelector('.compute-permit'))card.append(node('p','This device monitors the hub. Tests run on worker PCs.','muted compute-permit'));
      return;
    }
    const footer=card.lastChild!==body?card.lastChild:node('div',undefined,'compute-row compute-permit');
    const metadata=node('div'), expires=stamp(d.expires,true);
    const names=profiles(d).map(key=>jobs[key].name);
    if(online)metadata.append(node('strong',names.join(' · ')||'Monitoring only'));
    if(expires)metadata.append(node('small',(d.state==='expired'?'Expired ':'Key expires ')+expires,'muted'));
    if(!footer.firstChild)footer.append(metadata);
    else footer.firstChild.replaceWith(metadata);
    if(!footer.parentElement)card.append(footer);
    if(d.state==='expired'||!d.id){
      footer.querySelector('button')?.remove();
      return;
    }
    const action=d.state==='disabled'?'resume':'pause', text=action==='pause'?'Pause':'Resume';
    const button=footer.querySelector('button')||node('button',undefined,'quiet');
    button.type='button';
    button.textContent=text;
    button.setAttribute('aria-label',text+' '+(d.label||d.id));
    button.onclick=()=>update(action,{device:d.id});
    if(!button.parentElement)footer.append(button);
  }
  let offeredSetup=false;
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
      'No worker is ready. Add a worker PC or check the devices below.';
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
  function render(data){
    if(!Array.isArray(data?.devices)||typeof data.stopped!=='boolean')throw new Error('Missing Compute status');
    const rows=data.devices.filter(Boolean);
    const pending=window.computeSpare?.active(data.spare)||['checking','starting','running','stopping','unconfirmed'].includes(data.pool?.state)||latest(data).some(job=>testing(job)||job.detail?.startsWith('Stop unconfirmed'));
    const message=!data.stopped?'':pending?
      'New jobs are blocked. Waiting for the workers to confirm they stopped.':
      'Compute is stopped. New jobs stay blocked after a restart until you allow Compute again.';
    if(result.textContent!==message)result.textContent=message;
    result.hidden=!message;
    $('compute-log-warning').hidden=data.log_error!==true;
    showDevices(rows);
    showBenchmark(data.benchmark,rows);
    window.computeEarnings?.render(data);
    window.computePool?.render(data);
    window.computeSpare?.render(data);
    window.computeGpu?.render(data);
    showTrial(data,rows);
    showEvents(data.events,rows);
    current=data;
    warning.hidden=true;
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
        const ticking=window.computeSpare?.active(current?.spare)||['checking','starting','running','stopping','unconfirmed'].includes(current?.pool?.state)||latest(current).some(job=>testing(job)&&!(job.state==='scheduled'&&job.seconds_left>60));
        const delay=action==='resume'?250:uncertain||ticking?2000:12000;
        if(visible())timer=setTimeout(()=>update(),delay);
      }
    }
  }
  refresh.prepend(uiIcon('refresh',15));
  refresh.onclick=()=>update();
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
    if(visible())void update();
  });
  const refreshAll=()=>{
    if(writing)return;
    revision++;reading=false;
    if(visible())void update();
  };
  window.computeView={refresh:refreshAll};
  return {refresh:refreshAll,activate(enabled){
    active=enabled;
    clearTimeout(timer);
    if(active)void update();else {window.computePool?.clear();window.computeSpare?.clear();window.computeGpu?.clear();}
  }};
})();
