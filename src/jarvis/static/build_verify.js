'use strict';

// A user-selected entry ID is the only input to a plan. Command and scope
// come from the host. Never run code or send a prompt when a file opens.
function mountBuildCheck(container,item,report){
  if(!['Python','Rust'].includes(item.language)||state.readOnlyTools)return;
  const python=item.language==='Python';
  const kind=python?'Python syntax':'Rust compile';
  const start=node('button',python?'Check syntax':'Check compilation','quiet');
  start.type='button';
  start.id='build-check-preview';
  const help=node('small','Single file · No AI needed','muted');
  const result=node('div',undefined,'build-check-details');
  const status=node('p','','build-check-status');
  status.setAttribute('role','status');
  container.append(start,help,status,result);
  const current=()=>container.isConnected&&container.closest('dialog')?.open&&state.token&&!state.readOnlyTools;
  let clock;
  function reset(text){
    clearTimeout(clock);
    result.replaceChildren();
    start.disabled=false;
    status.textContent=text;
    start.focus({preventScroll:true});
  }
  start.onclick=async()=>{
    if(!current()||start.disabled)return;
    start.disabled=true;
    result.replaceChildren();
    status.textContent='Preparing check…';
    try{
      const plan=await api('builds/check-plan',{id:item.id});
      if(!current())return;
      if(plan.id!==item.id||plan.entry!==item.entry||plan.language!==item.language)
        throw Error('Refresh My builds. The selected file changed.');
      const approve=node('button','Approve check','primary');
      const cancel=node('button','Cancel','quiet');
      approve.type=cancel.type='button';
      const actions=node('div',undefined,'shelf-actions');
      actions.append(cancel,approve);
      status.textContent=kind+' check · Approve within '+plan.expires_in+' seconds';
      if(typeof plan.previous==='boolean')result.append(node('small',
        'Last manual check this session '+(plan.previous?'passed.':'failed.'),'muted'));
      result.append(node('p','Only a copy of '+plan.entry+' goes into the offline sandbox. '+
        (python?'Check syntax without running the script.':'Compile a standalone program without running it. External modules and crates are unavailable.')+
        ' No files are saved.'),node('code',plan.argv.join(' ')),actions);
      cancel.onclick=()=>reset('Check cancelled.');
      clock=setTimeout(()=>{if(current())reset('Check expired. Request a new preview.');},plan.expires_in*1000);
      cancel.focus();
      approve.onclick=async()=>{
        if(approve.disabled||!current())return;
        clearTimeout(clock);
        approve.disabled=cancel.disabled=true;
        status.textContent='Checking in the local sandbox…';
        try{
          const data=await api('builds/check',{token:plan.token,digest:plan.digest,confirm:true});
          if(!current())return;
          if(data.stale){reset('Source changed during the check. Refresh My builds.');return;}
          report(data.success);
          const summary=data.success?kind+' check passed. Behavior was not tested.':
            data.stopped?'Check stopped. '+data.stopped+'.':kind+' check failed. Inspect the compiler output.';
          reset(summary);
          if(data.output){
            const out=node('pre',data.output);
            out.tabIndex=0;
            out.setAttribute('aria-label','Compiler output');
            result.append(out);
          }
        }catch(e){if(current())reset(e.message);}
      };
    }catch(e){if(current())reset(e.message);}
  };
}
