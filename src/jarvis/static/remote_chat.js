'use strict';
// A temporary text conversation with one enrolled SSH peer. No regular chat state.
(()=>{
  const endpoint='prompt-studio/';
  const button=(text,id,style='quiet')=>{
    const b=node('button',text,style);b.type='button';b.id=id;return b;
  };
  const call=(method,body,options)=>api(endpoint+method,body,options);
  const usable=d=>d?.enabled===true&&d.online===true&&!d.busy&&typeof d.revision==='string'&&d.revision.length>0;
  function contextFor(turns,text){
    const messages=[{role:'user',content:text}];
    let length=text.length;
    for(let i=turns.length-1;i>=0&&messages.length<11;i--){
      const [prompt,reply]=turns[i];
      length+=prompt.content.length+reply.content.length;
      if(length>8000)break;
      messages.unshift(prompt,reply);
    }
    return {messages,skipped:turns.length-(messages.length-1)/2};
  }

  function open(){
    if(!state.token||$('shell').hidden||$('remote-chat'))return;
    if(state.approval||state.busy){notice('Finish or stop the current turn before opening remote chat.');return;}
    clearWebSearch();
    const panel=node('dialog');panel.id='remote-chat';panel.setAttribute('aria-labelledby','remote-chat-heading');
    const head=node('header',undefined,'rc-line');
    const title=node('h2','Chat on another PC');title.id='remote-chat-heading';
    const close=button('Close','remote-close');
    head.append(title,close);
    const info=node('p','The selected PC gets this chat and supported settings. No tools, files or laptop model. Closing clears the conversation.','rc-info');
    const bar=node('div',undefined,'rc-line rc-devices');
    const picker=node('select');picker.id='remote-device';picker.setAttribute('aria-label','Replying PC');
    const refresh=button('Refresh','remote-refresh');
    const clear=button('Clear chat','remote-clear');
    const reasoning=localReasoning.picker('remote-reasoning');
    bar.append(picker,reasoning,refresh,clear);
    const health=node('div',undefined,'rc-health');
    const availability=node('span');
    const manage=button('PC roles','remote-compute');
    const power=node('span',undefined,'rc-power');
    manage.setAttribute('aria-haspopup','dialog');
    health.append(availability,power,manage);
    const log=node('div',undefined,'rc-log');log.id='remote-log';log.setAttribute('role','log');
    log.setAttribute('aria-label','Temporary conversation');log.tabIndex=0;
    const empty=node('div',undefined,'rc-empty');
    empty.append(uiIcon('computers',34),node('strong','Start a private conversation'),node('span','Your regular JARVIS chat stays separate.'));
    log.append(empty);
    const status=node('p',undefined,'rc-status');status.id='remote-status';status.setAttribute('role','status');
    const form=node('form');form.autocomplete='off';
    const input=node('textarea');input.id='remote-input';input.rows=3;input.maxLength=8000;
    input.placeholder='Type a message…';input.setAttribute('aria-label','Message for the selected PC');
    input.setAttribute('aria-describedby','remote-context');input.spellcheck=false;
    const foot=node('div',undefined,'rc-line');
    const hint=node('small');hint.id='remote-context';
    const stop=button('Stop','remote-stop');
    const send=button('Send','remote-send','primary');send.type='submit';
    foot.append(hint,stop,send);form.append(input,foot);
    panel.append(head,info,bar,health,log,status,form);
    document.body.append(panel);

    let devices=[],paused=false,loading=false,loadError='',turns=[],pinned=null;
    let task=null,disposed=false;
    const current=()=>devices.find(d=>d.id===picker.value);
    const pinnedTo=d=>!pinned||(d?.id===pinned.id&&d?.revision===pinned.revision);
    const live=()=>!disposed&&panel.open&&Boolean(state.token)&&!$('shell').hidden;
    let shownPC;
    function sync(){
      const d=current();
      reasoning.classList.toggle('reasoning-unsupported',d?.reasoning_control!==true||loading||paused||!!loadError);
      const reserved=/reserv|dedicat|compute|mining/i.test(d?.reason||'');
      const ready=!loading&&!loadError&&!paused&&pinnedTo(d)&&usable(d)&&!pcActions.has(d.id);
      const counts=contextFor(turns,input.value.trim());
      const forgotten=counts.skipped;
      const prior=turns.length-forgotten;
      hint.textContent=task?'Waiting for the selected PC…':
        forgotten?'Sending '+prior+' recent exchanges. '+forgotten+' older '+(forgotten===1?'exchange omitted.':'exchanges omitted.'):
        input.value.length.toLocaleString()+' / 8,000 · Enter sends';
      hint.classList.toggle('rc-omitted',Boolean(forgotten)&&!task);
      picker.disabled=loading||!!task||!!pinned||!devices.length||paused;
      refresh.disabled=loading||!!task;
      clear.disabled=loading||!!task||(!turns.length&&!input.value.length);
      send.disabled=!ready||!!task||!input.value.trim()||input.value.length>8000;
      send.title=ready?'Send only to '+d.label:'Choose an available PC';
      input.readOnly=!!task;
      stop.hidden=!task;stop.disabled=Boolean(task?.stopping);send.hidden=!!task;
      manage.hidden=!!task;
      manage.disabled=loading;
      if (shownPC!==d) {
        shownPC=d;
        power.replaceChildren();
        const control=pcPowerButton(d,'remote',refreshPeer,text=>{status.textContent=text;sync();});
        if(control)power.append(control);
      }
      power.hidden=loading||!!task||!!loadError||paused||!pinnedTo(d)||!power.firstChild;
      health.classList.toggle('rc-ready',ready);
      if(loading)availability.textContent='Checking enrolled PCs…';
      else if(loadError)availability.textContent=loadError;
      else if(paused)availability.textContent='Remote access is paused. '+pcResumeHint;
      else if(d&&pcActions.has(d.id))availability.textContent='Changing model state…';
      else if(!pinnedTo(d))availability.textContent='The selected PC changed. Clear this chat before choosing another connection.';
      else if(!d)availability.textContent=devices.length?'Choose a PC for this chat.':'No enrolled PCs. Choose PC roles to add one.';
      else if(ready)availability.textContent=(task?'Replying':'Ready')+' · '+(d.model||d.label);
      else if(reserved)availability.textContent='Reserved for Compute. Choose '+(power.hidden?'PC roles → ':'')+'Load AI → Confirm AI.';
      else if(d.busy)availability.textContent='This PC is busy. Refresh when it is free.';
      else if(d.reason==='Expired')availability.textContent='Expired. Renew this PC’s registration before using it.';
      else availability.textContent=!d.enabled?'AI is paused. Check this PC under PC roles.':d.reason||'This PC is offline. Check its connection and refresh.';
    }
    async function discover(){
      if(loading||task||!live())return;
      const prior=picker.value||pinned?.id, previous=current();
      loading=true;loadError='';sync();
      try{
        const list=await call('devices',{});
        if(!live())return;
        paused=!!list.paused;
        devices=paused?[]:(list.devices||[]).filter(d=>typeof d?.id==='string'&&d.id&&d.id!=='local'&&d.id!=='laptop');
        picker.replaceChildren();
        const retained=devices.find(d=>d.id===prior);
        const choose=!pinned&&!!input.value.trim()&&(!retained||retained.revision!==previous?.revision);
        if(!devices.length||choose||prior&&!retained){
          picker.add(new Option(!devices.length?'No PC available':'Choose another PC',''));
        }
        for(const d of devices)picker.add(new Option(d.label||d.id,d.id));
        picker.value=choose?'':retained?prior:prior?'':(devices.find(usable)||devices[0])?.id||'';
      }catch{
        if(!live())return;
        loadError='Could not check PCs. Refresh to try again.';
      }finally{
        loading=false;
        if(live())sync();
      }
    }
    function message(author,content,role,rate){
      const row=node('article',undefined,'rc-turn rc-'+role);
      const label=node('div',undefined,'rc-line');
      label.append(node('strong',author));
      if(Number.isFinite(rate)&&rate>0)label.append(node('small',rate.toFixed(1)+' tok/s'));
      row.append(label,node('p',content));log.append(row);
      log.scrollTop=log.scrollHeight;
      return row;
    }
    function cancel(op,leaving=false){
      op.stopping=true;
      clearTimeout(op.timer);
      if(!op.id||op.cancelled)return;
      op.cancelled=true;
      const body={id:op.id};
      // A tab lock immediately clears state.token and reloads the document.
      if(leaving&&state.token){
        fetch('/api/'+endpoint+'cancel',{method:'POST',keepalive:true,
          headers:{Authorization:'Bearer '+state.token,'Content-Type':'application/json'},body:JSON.stringify(body)}).catch(()=>{});
      }else if(state.token)void call('cancel',body).catch(()=>{});
    }
    function failed(op,reason){
      if(!live()||op!==task)return;
      op.row.remove();input.value=op.text;task=null;
      empty.hidden=turns.length>0;
      status.textContent=reason;
      sync();input.focus();
    }
    async function poll(op){
      if(!live()||op!==task||op.stopping||document.hidden||op.checking)return;
      op.checking=true;
      try{
        const result=await call('status',{id:op.id});
        if(!live()||op!==task||op.stopping)return;
        if(result.status==='running'){
          op.timer=setTimeout(()=>poll(op),850);
          return;
        }
        if(result.status!=='done'||typeof result.answer!=='string'||!result.answer.trim()){
          failed(op,result.status==='cancelled'?'Stopped.':result.message||'The PC did not return a reply. Refresh to check the connection.');
          return;
        }
        turns.push([{role:'user',content:op.text},{role:'assistant',content:result.answer}]);
        pinned={id:op.device.id,revision:op.device.revision};
        message(op.device.label,result.answer,'assistant',result.tokens_per_second);
        task=null;status.textContent='';sync();input.focus();
      }catch{
        if(!live()||op!==task)return;
        cancel(op);failed(op,'Lost contact with the selected PC. Refresh before trying again.');
      }finally{op.checking=false;}
    }
    form.onsubmit=async event=>{
      event.preventDefault();
      if(!live()||task||send.disabled)return;
      const d=current(),text=input.value.trim();
      if(!text||text.length>8000||!usable(d)||!pinnedTo(d)||loading||paused||loadError)return;
      const {messages}=contextFor(turns,text);
      empty.hidden=true;
      const op={device:d,text,row:message('You',text,'user')};
      task=op;input.value='';status.textContent='';sync();
      try{
        const result=await call('chat',{device:d.id,revision:d.revision,messages},{
          canStart:()=>live()&&task===op&&!op.stopping
        });
        if(typeof result.id!=='string'||!result.id)throw Error('The PC did not accept the message.');
        op.id=result.id;
        if(!live()||task!==op||op.stopping){cancel(op);return;}
        void poll(op);
      }catch(error){failed(op,error.message||'Could not start this chat. Refresh and try again.');}
    };
    input.oninput=sync;
    input.onkeydown=event=>{
      if(event.key==='Enter'&&!event.shiftKey&&!event.isComposing){
        event.preventDefault();if(!send.disabled)form.requestSubmit();
      }
    };
    picker.onchange=()=>{status.textContent='';sync();};
    refresh.onclick=discover;
    clear.onclick=()=>{
      turns=[];pinned=null;input.value='';status.textContent='';
      empty.hidden=false;log.replaceChildren(empty);sync();input.focus();
    };
    stop.onclick=()=>{
      if(!task)return;
      cancel(task);failed(task,'Stop requested. Your message is back in the editor.');
    };
    function resume(){
      if(!document.hidden&&task?.id){clearTimeout(task.timer);void poll(task);}
    }
    function dispose(event){
      if(disposed)return;
      disposed=true;
      if(task){cancel(task,event?.type==='pagehide'||event?.type==='click');task.text='';}
      task=null;turns=[];input.value='';log.replaceChildren();
      document.removeEventListener('visibilitychange',resume);
      window.removeEventListener('pagehide',dispose);
      $('lock').removeEventListener('click',dispose,true);
      if(panel.open)panel.close();
      panel.remove();
    }
    async function refreshPeer(){
      if(!live()||task)return;
      status.textContent='';
      await discover();
      if(live()&&!task&&document.activeElement===document.body)input.focus();
    }
    manage.onclick=()=>openComputerRoles(refreshPeer);
    close.onclick=()=>dispose();
    panel.addEventListener('close',dispose,{once:true});
    panel.oncancel=e=>{e.preventDefault();dispose();};
    document.addEventListener('visibilitychange',resume);
    window.addEventListener('pagehide',dispose);
    $('lock').addEventListener('click',dispose,true);
    panel.showModal();
    if(panel.scrollHeight<=panel.clientHeight)input.focus({preventScroll:true});
    else close.focus({preventScroll:true});
    panel.scrollTop=0;void discover();
  }
  function mount(){
    if($('open-remote-chat'))return;
    for(const [target,id,label] of [
      ['#model-chat .mc-info','open-remote-chat','Use another PC'],
      ['#compute-view .workspace-heading .compute-actions','compute-remote-chat','Chat on another PC']
    ]){
      const entry=button(label,id);
      entry.setAttribute('aria-haspopup','dialog');
      entry.setAttribute('aria-label','Chat on another PC');
      entry.title='Chat on another PC';
      entry.prepend(uiIcon('computers',16));
      if(id==='open-remote-chat'){
        entry.onclick=()=>{
          if(!$('model-chat').open||entry.hidden)return;
          $('mc-close').click();
          if(!$('model-chat').open)open();
        };
        document.querySelector(target)?.append(entry);
      }else{
        entry.onclick=open;
        document.querySelector(target)?.prepend(entry);
      }
    }
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',mount,{once:true});
  else mount();
})();
