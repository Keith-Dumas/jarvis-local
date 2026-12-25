'use strict';

// Only the final review button can send a file. Hidden views never poll workers.
(()=>{
  const panel=$('utility-panel'), form=$('utility-form'), file=$('utility-path'), device=$('utility-device');
  const preview=$('utility-preview'), review=$('utility-review'), run=$('utility-run');
  const cancel=$('utility-cancel'), refresh=$('utility-refresh'), jobView=$('utility-job');
  const error=$('utility-error'), status=$('utility-message'), access=$('utility-access');
  const names={paused:'Paused',expired:'Expired',blocked:'Blocked'};
  panel.querySelector('.utility-icon').append(uiIcon('pages',21));
  panel.querySelector('.utility-chevron').append(uiIcon('next'));
  refresh.prepend(uiIcon('refresh',15));
  let ticket=null, job=null, devices=[], reading=false, writing='', loaded=false, active=false;
  let poll, expiration, revision=0, edit=0, reconcile=false;
  const running=()=>job?.state==='running';
  const receiver=item=>item.id==='local'?'Laptop':item.label+' · '+item.id;
  const selected=()=>devices.find(d=>d.id===device.value&&d.state==='ready');
  const inView=()=>panel.open&&!$('compute-view').hidden&&!$('shell').hidden&&!document.hidden&&!!state.token;
  const matches=()=>ticket&&ticket.path===file.value&&ticket.device===device.value&&selected()?.label===ticket.label;

  function controls(){
    const busy=running()||!!writing;
    preview.disabled=busy||reading||!loaded||!selected()||!file.value.trim()||!!ticket;
    file.disabled=running()||writing==='run'||writing==='cancel';
    device.disabled=file.disabled||!loaded;
    refresh.disabled=reading||!!writing;
    cancel.disabled=!!writing;
    run.disabled=busy||reading||!loaded||!matches();
  }
  function invalidate(){
    ++edit;
    clearTimeout(expiration);
    ticket=null;
    review.hidden=true;
    for(const field of ['file','destination','size','hash','sharing','run'])$('utility-'+field).textContent='';
    controls();
  }
  function changed(){
    invalidate();
    error.textContent='';
    status.textContent='';
  }
  function showTicket(data,path){
    const target=selected();
    if(!target||data.device!==target.id||data.label!==target.label||!data.id||
       !Number.isSafeInteger(data.bytes)||!/^[0-9a-f]{64}$/.test(data.sha256))
      throw new Error('The device or file changed. Check status and preview again.');
    ticket={...data,path};
    const remote=target.id!=='local';
    review.dataset.remote=String(remote);
    $('utility-file').textContent=path;
    $('utility-destination').textContent=receiver(target);
    $('utility-size').textContent=data.bytes.toLocaleString()+' bytes · '+(data.kind==='jsonl'?'JSONL':'Text');
    $('utility-hash').textContent=data.sha256;
    $('utility-sharing').textContent=remote?
      'This sends the entire file over SSH to the selected PC for an in-memory check. Only send files you trust this PC to read. The worker returns counts and a digest.':
      'This file stays on your laptop. The check reads the file without changing it, importing it or training a model.';
    run.textContent=remote?'Send to '+target.label:'Run locally';
    review.hidden=false;
    $('utility-review-title').focus();
    expiration=setTimeout(()=>{
      invalidate();
      status.textContent='Preview expired. Preview the file again to continue.';
    },120000);
  }
  function renderReport(report){
    const counts=node('dl',undefined,'utility-counts');
    function metric(label,value,warn=false){
      const pair=node('div');
      pair.append(node('dt',label),node('dd',value.toLocaleString(),warn?'conflict':''));
      counts.append(pair);
    }
    metric('Lines',report.lines);
    metric('Blank lines',report.blank_lines);
    metric('Repeated lines',report.duplicate_lines);
    metric('Words',report.words);
    if(report.kind==='jsonl'){
      metric('Invalid JSON lines',report.invalid_json,report.invalid_json>0);
      metric('Possible examples',report.examples);
    }
    const meaning='Repeated lines count exact nonblank copies after the first.'+
      (report.kind==='jsonl'?' Possible examples match a chat or prompt/response format. They may include duplicates. This check never approves training data.':'');
    const sizes=report.bytes.toLocaleString()+' bytes original · '+report.compressed_bytes.toLocaleString()+' bytes estimated with zlib. No compressed file was saved.';
    const hash=node('details');
    hash.append(node('summary','SHA-256 digest'),node('code',report.sha256));
    $('utility-report').append(counts,node('p',meaning,'muted'),node('p',sizes,'muted'),hash);
  }
  function renderJob(next){
    const before=job;
    job=next;
    jobView.hidden=!job;
    cancel.hidden=!running();
    if(!job||job.state!==before?.state||job.id!==before?.id)$('utility-report').replaceChildren();
    if(!job)return;
    jobView.dataset.state=job.state;
    const action={running:'Checking',done:'Last check complete',cancelled:'Cancelled',failed:'Check failed'};
    if(before?.id===job.id&&before.state===job.state)return;
    const elapsed=job.seconds<1?Math.round(job.seconds*1000)+' ms':job.seconds.toFixed(1)+' s';
    $('utility-job-title').textContent=action[job.state]+' · '+receiver({label:job.label,id:job.device})+
      (running()?'…':' · '+elapsed);
    if(job.state==='done')renderReport(job.report);
    if(job.error||job.state==='failed'){
      $('utility-report').append(node('p',job.error||'Check status before trying again.','conflict'));
    }
  }
  function apply(data){
    if(!Array.isArray(data.devices)||!data.devices.some(d=>d.id==='local'))throw new Error('Missing device status.');
    if(JSON.stringify(devices)!==JSON.stringify(data.devices)){
      const prior=device.value;
      devices=data.devices;
      device.replaceChildren(...devices.map(item=>{
        const ready=item.state==='ready';
        const option=new Option(receiver(item)+(ready?'':' · '+(names[item.state]||'Unavailable')),item.id);
        option.disabled=!ready;
        return option;
      }));
      device.value=prior;
      if(!selected())device.value='local';
    }
    access.textContent=data.stopped?'Remote checks are stopped. Laptop checks still work. “Allow Compute again” restores access without starting any jobs.':
      data.remote_paused?'Remote access is paused in Security. Laptop checks still work.':'';
    access.hidden=!access.textContent;
    renderJob(data.job);
    loaded=true;
  }
  function schedule(){
    clearTimeout(poll);
    if(active&&loaded&&running()&&!writing)poll=setTimeout(()=>read(),1200);
  }
  async function read(){
    if(!active)return;
    if(writing){reconcile=true;return;}
    if(reading)return;
    const turn=++revision;
    reading=true;
    controls();
    try{
      const data=await api('utilities');
      if(turn!==revision)return;
      apply(data);
    }catch(err){
      if(turn!==revision)return;
      loaded=false;
      error.textContent='Could not verify document checks. Use Check status to reconnect.';
    }finally{
      if(turn===revision){reading=false;controls();schedule();}
    }
  }
  function reload(){
    changed();
    loaded=false;
    void read();
  }
  async function submit(action){
    if(!active||!inView()||writing)return;
    const path=file.value, current=edit;
    let body;
    if(action==='preview'){
      if(preview.disabled)return;
      if(!/\.(txt|md|csv|jsonl)$/i.test(path)||path!==path.trim()||
         path.split('/').some(part=>!part||part.startsWith('.'))){
        error.textContent='Enter a relative workspace path ending in .txt, .md, .csv or .jsonl.';
        return;
      }
      body={action,path,device:device.value};
    }else if(action==='run'){
      if(run.disabled||!matches())return;
      body={action,id:ticket.id,confirmed:true};
      invalidate();
    }else if(action==='cancel'&&running()){
      body={action,id:job.id};
    }else return;
    ++revision;
    clearTimeout(poll);
    reading=false;
    writing=action;
    error.textContent='';
    status.textContent={preview:'Checking file on laptop…',run:'Starting check…',cancel:'Requesting cancellation…'}[action];
    controls();
    try{
      const data=await api('utilities',body);
      if(action==='preview'&&(edit!==current||!inView()))return;
      status.textContent='';
      if(action==='preview')showTicket(data,path);
      else{
        apply(data);
        if(inView()&&job)$('utility-job-title').focus();
      }
    }catch(err){
      if(action==='preview'&&edit!==current)return;
      status.textContent='';
      error.textContent=err.message;
      // A missing reply can mean the server already started this action.
      // Reconcile with GET only. Never replay a run or cancellation.
      if(action!=='preview'){loaded=false;reconcile=true;}
    }finally{
      writing='';
      controls();
      if(reconcile){reconcile=false;void read();}
      else schedule();
    }
  }
  function visibility(){
    const visible=inView();
    if(active===visible)return;
    active=visible;
    clearTimeout(poll);
    ++revision;
    reading=false;
    invalidate();
    if(active){
      $('utility-workspace').textContent=$('workspace').textContent||'~/JarvisWorkspace';
      reload();
    }
  }
  file.addEventListener('input',changed);
  device.addEventListener('change',changed);
  form.onsubmit=event=>{event.preventDefault();void submit('preview');};
  run.onclick=()=>submit('run');
  cancel.onclick=()=>submit('cancel');
  refresh.onclick=reload;
  $('utility-discard').onclick=()=>{changed();file.focus();};
  panel.addEventListener('toggle',visibility);
  document.addEventListener('visibilitychange',visibility);
  const observer=new MutationObserver(visibility);
  for(const element of [$('compute-view'),$('shell')])observer.observe(element,{attributeFilter:['hidden']});
  // Stop and allow actions use the existing Compute API. Re-read only after a change.
  let stopped=!$('compute-reset').hidden;
  new MutationObserver(()=>{
    if(stopped!==!$('compute-reset').hidden){
      stopped=!$('compute-reset').hidden;
      if(active)reload();
    }
  }).observe($('compute-reset'),{attributeFilter:['hidden']});
})();
