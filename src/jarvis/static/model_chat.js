'use strict';
// Temporary, text-only threads. Never read the main chat, its draft, or its attachments.
(()=>{
  const dialog=$('model-chat'), input=$('mc-input'), log=$('mc-log'), turns=$('mc-turns');
  const send=$('mc-send'), stop=$('mc-stop'), save=$('mc-save'), bar=$('mc-devices');
  const choices=[...$('mc-modes').querySelectorAll('button')];
  const styles=[$('mc-independent'),$('mc-parallel')];
  const reasoning=localReasoning.picker('mc-reasoning');
  $('mc-budget').before(reasoning);
  const icons={one:'computers',three:'agents',shared:'compute'};
  const copy={
    one:['Ask the laptop','Get one answer from Qwen 4. It loads when you send your first message.'],
    three:['Compare replies','The selected models answer at once. Each sees your messages and its own replies.'],
    parallel:['Get a combined answer','The selected models answer at once. Only the laptop compares the drafts and writes a summary.'],
    shared:['One answer across three PCs','Experimental. The same Qwen 4 35B runs across the laptop, GPU PC and CPU PC. Startup can take several minutes. Close to release the PCs and restore the GPU PC.']
  };
  $('open-model-chat').prepend(uiIcon('computers',17));
  $('mc-send').append(uiIcon('up',17));
  const getModel=node('button','Open Models','quiet');
  getModel.type='button';getModel.hidden=true;
  $('mc-manage').textContent='PC roles';
  $('mc-manage').setAttribute('aria-haspopup','dialog');
  $('mc-manage').before(getModel);
  for(const b of choices)b.prepend(uiIcon(icons[b.dataset.mode],20));
  const shared=()=>mode==='shared';
  const parallel=()=>mode==='three'&&$('mc-parallel').checked;
  const prefix=m=>m==='shared'?'shared-chat/':'team-chat/';
  const live=()=>dialog.open&&state.token&&!$('shell').hidden;
  const label=d=>d.id==='local'?'Laptop':(d.label||d.id).split(' · ')[0];
  const usable=d=>d.enabled&&d.online&&!d.busy&&d.revision;
  const errorText=e=>e.message||'Cannot reach JARVIS. Check the connection and try again.';
  let mode='one', epoch=0, ready=false, checking=false, owner='', operation=null;
  let peers=[], selected=[], threadPeers=[], reconfirmPeers=false, history=[], confirmAction=null, clock=null, releasing=null;
  let laptop={id:'local',model:'Qwen 4'}, sharedReasoning=false;
  function noticeHere(text='',problem=false){
    $('mc-alert').textContent=text;
    $('mc-alert').classList.toggle('mc-error',problem);
  }
  function sync(){
    const busy=!!operation, confirming=!!confirmAction;
    const canSend=ready&&!checking&&!busy&&!confirming&&!releasing&&!selected.some(pc=>pcActions.has(pc.id));
    reasoning.classList.toggle('reasoning-unsupported',shared()&&!sharedReasoning);
    $('mc-budget').hidden=shared();
    $('mc-budget').disabled=busy||confirming||!!releasing||checking;
    send.hidden=busy;
    stop.hidden=!busy;
    stop.disabled=!!operation?.stopping;
    send.disabled=!canSend||!input.value.trim()||input.value.length>input.maxLength||
      (shared()&&!owner&&!$('mc-consent').checked);
    input.readOnly=busy;
    $('mc-form').hidden=confirming;
    $('mc-confirm').hidden=!confirming;
    $('mc-handoff').hidden=!shared()||!ready||!!owner||busy;
    $('mc-new').hidden=!turns.childElementCount&&!owner;
    $('mc-new').disabled=confirming||busy;
    $('mc-style').hidden=mode!=='three';
    if(mode==='three'){
      for(const radio of styles)radio.disabled=busy||confirming||!!owner||!!releasing;
      $('mc-style-hint').textContent=busy||owner?'New chat to change style':
        !selected.length?'Select a PC':(selected.length+1)+(parallel()?' replies + laptop summary':' separate replies');
    }
    $('mc-refresh').hidden=mode==='one'||busy||confirming||(shared()&&!!owner)||checking||!!releasing;
    $('mc-manage').hidden=busy||confirming||checking||!!releasing||(shared()&&!!owner);
    getModel.hidden=$('mc-manage').hidden||mode!=='one'||ready;
    const other=$('open-remote-chat');
    if(other)other.hidden=mode!=='one'||busy||!!owner||!!input.value||confirming;
    save.hidden=!turns.childElementCount;
    save.disabled=busy;
    $('mc-empty').hidden=!!turns.childElementCount;
    for(const b of choices){
      b.setAttribute('aria-pressed',String(b.dataset.mode===mode));
      b.disabled=busy||confirming||!!releasing;
    }
    for(const checkbox of bar.querySelectorAll('input'))checkbox.disabled=busy||confirming||!!owner||checking||(checkbox.dataset.unavailable==='true'&&!checkbox.checked);
    for(const button of bar.querySelectorAll('.pc-direct-power'))button.hidden=busy||confirming||checking||!!releasing;
    const excess=input.value.length-input.maxLength;
    $('mc-count').classList.toggle('mc-over',excess>0);
    input.setAttribute('aria-describedby',excess>0?'mc-privacy mc-count':'mc-privacy');
    $('mc-count').textContent=busy?Math.floor((Date.now()-operation.start)/1000)+'s elapsed':
      excess>0?'Shorten by '+excess.toLocaleString()+(excess===1?' character':' characters')+' to send':
      input.value.length>500?input.value.length.toLocaleString()+' / '+input.maxLength.toLocaleString():'Enter to send';
  }
  function device(d,status,ok){
    const item=node('div',undefined,'mc-device');
    item.dataset.ready=String(ok);
    if(d.id!=='local'&&d.id!=='shared')item.dataset.remote='true';
    item.append(node('strong',label(d)),node('span',status));
    const capacity=[16384,32768].includes(d.context_tokens)?d.context_tokens.toLocaleString()+' context tokens':'';
    item.title=[d.label,d.model,capacity,d.reason].filter(Boolean).join(' · ');
    return item;
  }
  function showPeers(paused){
    bar.replaceChildren(device(laptop,laptop.model||'Qwen 4',laptop.online!==false));
    function update(){
      ready=!paused&&laptop.online!==false&&selected.length>0&&selected.length<=2&&!reconfirmPeers&&selected.every(usable);
      const unavailable=selected.find(d=>!usable(d));
      let reason='';
      if(paused)reason='Remote access is paused. '+pcResumeHint;
      else if(laptop.online===false)reason='The laptop model is unavailable. Check Models in Settings.';
      else if(owner&&reconfirmPeers)reason='A PC is missing or its registration changed. Refresh when it returns, or choose One model to keep your draft.';
      else if(!peers.length)reason='Choose PC roles to add another computer.';
      else if(unavailable)reason=label(unavailable)+' · '+(unavailable.reason||'Choose PC roles to check this computer.');
      else if(reconfirmPeers)reason='The PC list or a registration changed. Select the PCs for this draft.';
      else if(!selected.length)reason='Select one or two PCs to join the laptop.';
      else if(peers.length>selected.length&&peers.find(d=>!usable(d)))reason='Offline or busy PCs are left out.';
      dialog.dataset.peers=String(selected.length);
      noticeHere(reason,!ready);
      sync();
    }
    for(const d of peers){
      const item=device(d,d.reason==='Expired'?'Expired':!d.enabled?'Paused':d.busy?'Busy':!d.online?'Offline':d.model||'Ready',!!usable(d));
      const power=!paused&&pcPowerButton(d,'mc',refreshPeers(),(text,error)=>{noticeHere(text,error);sync();});
      const row=power?node('div',undefined,'mc-peer'):bar;
      if(peers.length>1||reconfirmPeers||!selected.includes(d)){
        const wrap=node('label'), box=node('input');
        box.type='checkbox';box.checked=selected.includes(d);box.dataset.unavailable=String(!usable(d));
        box.setAttribute('aria-label','Include '+label(d));
        box.onchange=()=>{
          if(box.checked&&selected.length===2){
            box.checked=false;noticeHere('Deselect one PC before adding another.');return;
          }
          reconfirmPeers=false;
          selected=box.checked?[...selected,d]:selected.filter(a=>a!==d);
          update();
        };
        wrap.append(box,item);row.append(wrap);
      }else row.append(item);
      if(power){row.append(power);bar.append(row);}
    }
    update();
  }
  async function discover(){
    const key=++epoch;
    sharedReasoning=false;
    ready=false;checking=true;noticeHere();bar.replaceChildren();sync();
    try{
      if(releasing){
        bar.textContent='Restoring normal chat on the PCs…';
        await releasing;
        if(!live()||epoch!==key)return;
      }
      if(mode==='one'){
        ready=[...$('model').options].some(o=>o.value==='jarvis-qwen4-abliterated:latest');
        bar.append(device(laptop,ready?'Qwen 4 35B · Loads automatically':'Qwen 4 35B missing',ready));
        if(!ready)noticeHere('This mode requires native Qwen 4 SC117. See Help → Set up external AI models → Native Qwen 4, or use Personal chat with Ollama.',true);
      }else if(shared()){
        bar.textContent='Checking shared mode…';
        const info=await api('shared-chat/status',{});
        if(!live()||epoch!==key)return;
        sharedReasoning=info.reasoning_control===true;
        ready=!!info.available&&['idle','error'].includes(info.state);
        bar.replaceChildren(device({id:'shared',label:'Qwen 4 35B'},'Laptop + GPU PC + CPU PC',ready));
        if(!ready)noticeHere(info.why||info.error||info.stage||'Shared mode is unavailable. Choose One model to continue.',true);
      }else{
        bar.textContent='Checking your PCs…';
        const info=await api('team-chat/devices',{});
        if(!live()||epoch!==key)return;
        const editing=!!owner||!!input.value.trim();
        peers=info.devices;
        laptop=info.laptop;
        // A refresh can replace a PC without changing its name. Keep an
        // unsent draft pinned to each registration until explicitly reselected.
        // During a conversation, only the original registrations may resume it.
        // A temporarily missing PC must not disappear from the expected roster.
        const expected=owner?threadPeers:selected;
        const retained=peers.filter(d=>expected.some(p=>p.id===d.id&&p.revision===d.revision));
        if(owner)reconfirmPeers=retained.length!==expected.length;
        else if(editing&&retained.length!==selected.length)reconfirmPeers=true;
        const eligible=peers.filter(usable);
        selected=reconfirmPeers||editing?retained:eligible.length<=2?eligible:[];
        showPeers(info.paused);
      }
    }catch(e){
      if(live()&&epoch===key){bar.textContent='Check failed';noticeHere(errorText(e),true);}
    }finally{
      if(live()&&epoch===key){checking=false;sync();}
    }
  }
  function showIntro(){
    const [title,detail]=copy[parallel()?'parallel':mode];
    $('mc-intro').textContent=title;
    $('mc-detail').textContent=detail;
  }
  function choose(next){
    if(next!==mode)$('mc-independent').checked=true;
    mode=next;peers=[];selected=[];reconfirmPeers=false;history=[];owner='';turns.replaceChildren();
    $('mc-consent').checked=false;
    $('mc-illustration').replaceChildren(uiIcon(icons[mode],34));
    showIntro();
    $('mc-privacy').textContent=mode==='one'?'Temporary · Laptop only · No Inbox or tools':
      shared()?'Temporary · Uses three PCs · No Inbox or tools':'Temporary · Selected PCs only · No Inbox or tools';
    input.maxLength=shared()?24000:8000;
    input.placeholder=mode==='three'?'Ask the selected models…':shared()?'Ask the shared model…':'Ask Qwen…';
    dialog.dataset.mode=mode;
    void discover();
  }
  // A reply is always rendered as text. No generated markup, links or commands run here.
  function newTurn(text){
    const section=node('section',undefined,'mc-turn');
    const question=node('p',text,'mc-question');
    const replies=node('div',undefined,'mc-replies');
    section.append(question,replies);turns.append(section);
    const roster=shared()?[{id:'shared',label:'Shared Qwen 4'}]:[laptop,...selected];
    if(parallel())roster.push({id:'synthesis',label:'Laptop summary'});
    const cards=new Map();
    for(const d of roster){
      const card=node('article'), header=node('header'), rate=node('small'), body=node('p');
      if(d.id==='synthesis')card.className='mc-synthesis';
      header.append(node('strong',label(d)),rate);
      card.append(header,body);replies.append(card);
      cards.set(d.id,{card,body,rate});
    }
    return {text,draft:input.value,section,cards,start:Date.now(),key:epoch,mode,parallel:parallel(),failures:0};
  }
  function render(op,rows){
    for(const r of rows){
      const slot=op.cards.get(r.id);
      if(!slot)continue;
      const {card,body,rate}=slot;
      const loading=['running','loading','starting'].includes(r.status);
      const text=r.answer||r.message||(r.status==='waiting'?(selected.length===2?'Waiting for the three replies…':'Waiting for both replies…'):
        loading?'Loading…':r.status==='cancelled'?'Stopped':'No answer returned.');
      if(body.textContent!==text)body.textContent=text;
      card.dataset.status=r.status;
      const stats=[];
      if(r.tokens_per_second>0)stats.push(Number(r.tokens_per_second).toFixed(1)+' tok/s');
      if(r.seconds>0)stats.push(Number(r.seconds).toFixed(1)+'s');
      if(r.omitted)stats.push(r.omitted+(r.omitted===1?' earlier turn omitted':' earlier turns omitted'));
      if(rate.textContent!==stats.join(' · '))rate.textContent=stats.join(' · ');
    }
  }
  function finish(op,text,error=false,retry=false){
    if(operation!==op)return;
    clearInterval(clock);clearTimeout(op.timer);
    operation=null;
    void window.quickPower?.refresh();
    if(retry)input.value=op.draft;
    for(const {body,card} of op.cards.values()){
      if(['done','error','cancelled'].includes(card.dataset.status))continue;
      card.dataset.status='error';body.textContent=op.stopping?'Stopped':'Reply interrupted';
    }
    if(!op.id)op.section.remove();
    noticeHere(text,error);
    sync();
    if(!confirmAction&&live()&&document.activeElement===stop)input.focus();
  }
  function postClose(m,id,leaving=false){
    if(!id||!state.token)return;
    const path=prefix(m)+(m==='shared'?'close':'forget');
    if(leaving){
      fetch('/api/'+path,{method:'POST',keepalive:true,
        headers:{Authorization:'Bearer '+state.token,'Content-Type':'application/json'},
        body:JSON.stringify({id})}).catch(()=>{});
    }else if(m!=='shared')return api(path,{id});
    else{
      // The launcher must finish stopping its workers and restoring the GPU
      // before another model can safely start. Never forward the next draft.
      releasing=(async()=>{
        let info=await api(path,{id});
        const deadline=Date.now()+150000;
        while(info.state==='closing'&&Date.now()<deadline&&state.token){
          await new Promise(resolve=>setTimeout(resolve,1000));
          info=await api('shared-chat/status',{id});
        }
        if(info.state==='error'||info.state==='closing')throw Error(info.error||'PC cleanup is still in progress.');
      })().finally(()=>{releasing=null;});
      return releasing;
    }
  }
  function schedule(op,delay=500){
    clearTimeout(op.timer);
    if(operation===op&&!document.hidden)op.timer=setTimeout(()=>poll(op),delay);
  }
  async function poll(op){
    if(operation!==op||!op.id||op.polling||!live())return;
    op.polling=true;
    try{
      const data=await api(prefix(op.mode)+'status',{id:op.id});
      if(operation!==op||!live())return;
      op.failures=0;
      if(op.mode==='shared'){
        const stage=data.stage||'Connecting the PCs…';
        if(data.state==='ready'&&data.answer){
          history.push({role:'user',content:op.text},{role:'assistant',content:data.answer});
          if(history.length>20)history.splice(0,2);
          render(op,[{id:'shared',status:'done',answer:data.answer,seconds:(Date.now()-op.start)/1000}]);
          finish(op,'Shared model ready for a follow-up.');return;
        }
        if(['idle','error'].includes(data.state)){
          owner='';$('mc-consent').checked=false;
          finish(op,op.stopping?'Stopped.':data.error||'Session ended. Send again to reconnect.',!op.stopping,true);
          return;
        }
        render(op,[{id:'shared',status:'running',message:stage,answer:data.answer}]);
        noticeHere(op.stopping?'Releasing the PCs…':stage);
      }else{
        render(op,data.results);
        const summary=data.results.find(r=>r.id==='synthesis');
        const answers=data.results.filter(r=>r.id!=='synthesis');
        const count=answers.filter(r=>r.status==='done').length;
        if(data.status!=='running'){
          const problem=!['done','cancelled'].includes(data.status);
          let msg='';
          if(data.status==='cancelled')msg='Stopped.';
          else if(!count)msg='No model finished. Check the replies above.';
          else if(op.parallel&&summary?.status!=='done')msg='No laptop summary. You can still read the individual replies above.';
          else if(data.status==='partial')msg=op.parallel?'The laptop used the available replies. Some models did not answer.':
            'Some models did not reply. You can keep chatting or start a new chat.';
          finish(op,msg,problem,!count);return;
        }
        const queued=answers.some(r=>r.id==='local'&&r.status==='waiting');
        noticeHere(op.stopping?'Stopping…':queued?'Loading the laptop model. Your message is queued.':
          summary?.status==='running'?'The laptop is combining the replies…':
          count?count+' of '+answers.length+' answers ready':'Waiting for the first answer…');
      }
      schedule(op,Date.now()-op.start>20000?1200:500);
    }catch(e){
      if(operation!==op)return;
      if(++op.failures<4){
        noticeHere('Reconnecting to the same reply…');schedule(op,1200*op.failures);
      }else{
        finish(op,errorText(e)+' Start a new chat to reconnect.',true,true);
      }
    }finally{op.polling=false;}
  }
  async function requestStop(op){
    op.stopping=true;sync();noticeHere('Stopping…');
    if(!op.id)return;
    try{await api(prefix(op.mode)+'cancel',{id:op.id});}
    catch(e){if(operation===op){op.stopping=false;sync();noticeHere(errorText(e),true);}}
    if(operation===op)schedule(op,0);
  }
  function sharedMessages(text){
    const messages=[{role:'user',content:text}];
    let length=Array.from(text).length;
    for(let i=history.length-2;i>=0&&messages.length<21;i-=2){
      length+=Array.from(history[i].content).length+Array.from(history[i+1].content).length;
      if(length>24000)break;
      messages.unshift(history[i],history[i+1]);
    }
    return messages;
  }
  $('mc-form').onsubmit=async event=>{
    event.preventDefault();
    const text=input.value.trim();
    if(!text||!live()||send.disabled||operation)return;
    const op=newTurn(text);
    operation=op;input.value='';sync();noticeHere('Loading automatically…');
    render(op,[...op.cards.keys()].map(id=>({id,status:id==='synthesis'?'waiting':'loading'})));
    log.scrollTop=log.scrollHeight;
    clock=setInterval(()=>{if(!document.hidden)sync();},1000);
    const body=shared()?{messages:sharedMessages(text),...(owner?{id:owner}:{confirmed:true})}:
      {devices:selected.map(({id,revision})=>({id,revision})),message:text,
        ...(op.parallel?{parallel:true}:{}),...(owner?{previous:owner}:{})};
    try{
      const result=await api(prefix(mode)+(shared()?'ask':'start'),body,{
        canStart:()=>operation===op&&op.key===epoch&&live()&&!op.stopping
      });
      if(!result.id)throw Error(result.error||'Could not start a reply.');
      op.id=result.id;
      if(operation!==op||op.key!==epoch||!live()){
        void postClose(op.mode,op.id,true);return;
      }
      if(!owner&&mode==='three')threadPeers=body.devices;
      owner=op.id;
      void window.quickPower?.refresh();
      if(op.stopping)await requestStop(op);
      void poll(op);
    }catch(e){
      if(operation!==op)return;
      if(e.name==='AbortError'){finish(op,e.message,false,true);return;}
      if(op.mode==='shared'&&owner&&!op.id){
        // A timed-out session requires another explicit handoff. Keep the
        // unsent draft available without automatically sending it anywhere.
        try{
          const current=await api('shared-chat/status',{});
          if(operation!==op)return;
          if(current.state==='idle'||current.state==='error'){
            owner='';$('mc-consent').checked=false;
            finish(op,'Shared chat ended. Confirm again to resume this conversation.',true,true);
            return;
          }
        }catch{/* Report the original error. */}
      }
      finish(op,errorText(e),true,true);
    }
  };
  function promptReset(action){
    if(confirmAction)return;
    const hasChat=!!(operation||owner||turns.childElementCount);
    if(!hasChat&&!input.value){void reset(action);return;}
    confirmAction=action;
    const target=choices.find(b=>b.dataset.mode===action);
    if(target&&input.value){
      $('mc-confirm-text').textContent=(hasChat?'Clear this temporary chat and move':'Move')+
        ' this unsent draft to '+target.querySelector('span').textContent+
        '? Only the draft moves. It stays on this laptop until you send it.';
      $('mc-proceed').textContent=hasChat?'Clear chat and move draft':'Move draft';
      sync();$('mc-keep').focus();return;
    }
    const end=action==='close'?'Close':action==='manage'?getModel.textContent:'Start a new chat';
    $('mc-confirm-text').textContent=end+' and clear this temporary chat? '+
      (operation?'This also stops the current reply.':'Save text first if you want a copy.');
    $('mc-proceed').textContent=action==='close'?'Close and clear':'Clear and continue';
    sync();$('mc-keep').focus();
  }
  function keep(){
    confirmAction=null;sync();
    (operation?stop:input).focus();
  }
  function dispose(leaving=false){
    epoch++;
    const op=operation;
    clearTimeout(op?.timer);clearInterval(clock);
    confirmAction=null;operation=null;
    const id=op?.id||owner;
    owner='';history=[];turns.replaceChildren();peers=[];selected=[];threadPeers=[];
    $('mc-consent').checked=false;
    return postClose(mode,id,leaving);
  }
  async function reset(action){
    const close=action==='close'||action==='manage';
    const erase=close||action==='new';
    const pending=dispose();
    if(erase)input.value='';
    if(close){
      bar.replaceChildren();noticeHere();dialog.close();
      if(action==='manage'){
        selectWorkspaceSection('settings','models');
      }
    }else{
      ready=false;checking=true;sync();
      noticeHere(releasing?'Restoring normal chat on the PCs…':'Clearing chat…');
    }
    const key=epoch;
    let warning='';
    if(pending){
      try{await pending;}
      catch(e){warning='Could not confirm cleanup. '+errorText(e);}
    }
    if(epoch!==key)return;
    if(close){if(warning)notice(warning);void window.quickPower?.refresh();return;}
    if(live()){
      choose(action==='new'?mode:action);
      if(warning)noticeHere(warning,true);
      input.focus();
    }
  }
  $('mc-new').onclick=()=>promptReset('new');
  $('mc-close').onclick=()=>promptReset('close');
  $('mc-keep').onclick=keep;
  $('mc-proceed').onclick=()=>void reset(confirmAction);
  getModel.onclick=()=>promptReset('manage');
  function refreshPeers(){
    const key=epoch;
    return async()=>{
      if(!live()||operation||key!==epoch||mode==='one')return;
      if(shared())$('mc-consent').checked=false;
      await discover();
      if(live()&&!operation&&document.activeElement===document.body)input.focus();
    };
  }
  $('mc-manage').onclick=()=>openComputerRoles(refreshPeers());
  $('mc-refresh').onclick=discover;
  for(const radio of styles)radio.onchange=()=>{showIntro();sync();};
  for(const b of choices)b.onclick=()=>{
    if(b.dataset.mode!==mode)promptReset(b.dataset.mode);
  };
  save.onclick=()=>{
    const text=[...turns.children].map(row=>['You\n'+row.querySelector('.mc-question').textContent,
      ...[...row.querySelectorAll('article')].map(card=>card.querySelector('strong').textContent+'\n'+card.querySelector('p').textContent)
    ].join('\n\n')).join('\n\n────────\n\n');
    const link=node('a');
    link.href=URL.createObjectURL(new Blob([text+'\n'],{type:'text/plain;charset=utf-8'}));
    link.download='JARVIS-'+(parallel()?'parallel':mode)+'-'+new Date().toISOString().slice(0,10)+'.txt';
    link.click();setTimeout(()=>URL.revokeObjectURL(link.href),30000);
  };
  stop.onclick=()=>{if(operation)void requestStop(operation);};
  $('mc-consent').onchange=sync;
  input.oninput=sync;
  input.onkeydown=e=>{
    if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){
      e.preventDefault();if(!send.disabled)$('mc-form').requestSubmit();
    }
  };
  dialog.oncancel=e=>{e.preventDefault();if(confirmAction)keep();else promptReset('close');};
  function leave(){
    if(!dialog.open)return;
    dispose(true);input.value='';bar.replaceChildren();noticeHere();dialog.close();
  }
  window.addEventListener('pagehide',leave);
  $('lock').addEventListener('click',leave,true);
  document.addEventListener('visibilitychange',()=>{
    if(!document.hidden&&operation?.id)schedule(operation,0);
  });
  window.openModelChat=()=>{
    if(!state.token||$('shell').hidden||dialog.open)return;
    if(state.approval||state.busy){notice('Finish or stop the current reply before opening model chat.');return;}
    if($('sidebar').classList.contains('open')){setWorkspaceMenu(false);$('menu').focus();}
    clearWebSearch();
    dialog.showModal();
    choose('one');
    if(matchMedia('(pointer:fine)').matches)input.focus();
    else choices[0].focus();
  };
  $('open-model-chat').onclick=window.openModelChat;
})();
