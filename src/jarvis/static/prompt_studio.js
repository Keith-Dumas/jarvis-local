'use strict';

// A private drafting surface. The only handoff is an explicit postMessage
// to one local review tab. Never put credentials or draft text in the URL.
(()=>{
  const studio='http://127.0.0.1:8177';
  const models={
    anima:['Anima Aesthetic 1.1','Illustration, expressive linework and colour.'],
    klein:['FLUX.2 Klein 4B','Natural photos and precise edits.'],
    lightning:['SDXL Lightning','Fast sketches and short descriptions.'],
    zimage:['Z-Image Base','Detailed textures, lighting and lettering. Supports negative prompts.'],
    qwen21:['Qwen Image 2.1 · evaluation','Research or evaluation only. Describe the layout, lettering and materials.'],
    wan22:['Wan 2.2 5B','Describe the motion. You can choose a starting image in Frame Studio.'],
    wan21:['Wan 2.1 1.3B','Lighter model for simple movements.'],
    wan14:['Wan 2.2 A14B · full','Full model for detailed motion. 20 steps, CFG 3.5. Allow more time.'],
    wan14fast:['Wan 2.2 A14B · fast','LightX2V v1.1 uses 4 fixed steps. Describe one clear movement.']
  };
  const editHints={
    zimage:'Describe the finished look. Adjust how much the source changes with Strength in Frame Studio.',
    qwen21:'Research or evaluation only. Name the area to change in the reference photo and what to preserve.',
    wan22:'Restyle a video with adjustable strength and steps. Try an 8-step preview.',
    wan14:'For a detailed remix try 20 steps, CFG 3.5. Studio starts at 8 steps.',
    wan14fast:'LightX2V v1.1 uses 4 fixed steps. Remix strength selects 1–4 active steps.'
  };
  const acceptsNegative=new Set(['anima','zimage','wan22','wan21','wan14']);
  const modes={
    image:{title:'Create image',models:['anima','klein','lightning','zimage','qwen21'],
      hint:'Describe the subject, setting and visual style.',
      example:'A tiny observatory above a sea of clouds, warm windows, midnight blue ink and gold leaf.',
      icon:'M3 4h18v16H3zM3 16l5-5 5 5 3-3 5 5M15 8a1 1 0 1 0 2 0 1 1 0 0 0-2 0'},
    photo:{title:'Edit photo',models:['klein','anima','lightning','zimage','qwen21'],
      hint:'Describe what to change and what to keep. Add your photo later in Frame Studio.',
      example:'Turn the cloudy afternoon into golden hour. Keep the existing skyline, framing and reflections.',
      icon:'M11 4H3v17h17v-8M8 16l1-4 10-10 3 3-10 10zM16 5l3 3'},
    video:{title:'Create video',models:['wan22','wan21','wan14','wan14fast'],
      hint:'Describe one shot, what moves and where the camera ends.',
      example:'A paper boat drifts under a stone bridge. The camera follows at water level as sunlight returns.',
      icon:'M3 6h13v12H3zM16 10l5-3v10l-5-3z'},
    remix:{title:'Remix video',models:['wan22','wan21','wan14','wan14fast'],
      hint:'Describe a new look for existing footage. Add the clip later in Frame Studio.',
      example:'Restyle the scene as a hand-painted animation. Keep every gesture, camera move and cut in time.',
      icon:'M3 9a9 9 0 0 1 15-4l2 2m0-5v5h-5M21 15a9 9 0 0 1-15 4l-2-2m0 5v-5h5M10 9l5 3-5 3z'}
  };
  function icon(key,size=18){
    const svg=uiIcon('spark',size);
    svg.firstChild.setAttribute('d',key==='studio'?
      'M3 9V4h5M16 4h5v5m0 6v5h-5M8 20H3v-5M12 6l1.6 4.4L18 12l-4.4 1.6L12 18l-1.6-4.4L6 12l4.4-1.6Z':
      modes[key].icon);
    return svg;
  }
  function element(tag,key,text,cls){
    const el=node(tag,text,cls);
    el.id='prompt-studio-'+key;
    return el;
  }
  function button(key,text,cls='quiet'){
    const el=element('button',key,text,cls);el.type='button';return el;
  }
  function area(key,rows,maxLength){
    const el=element('textarea',key);
    Object.assign(el,{rows,maxLength,autocomplete:'off',spellcheck:false});
    return el;
  }
  function label(input,title,action){
    const row=node('div',undefined,'ps-row');
    const caption=node('label',title);
    caption.htmlFor=input.id;row.append(caption);
    if(action)row.append(action);
    return row;
  }
  const open=button('open','Prompt Studio','workspace-link');
  open.prepend(icon('studio',19));
  workspaceButtons.get('learning').after(open);
  const tools=button('tools','Open Prompt Studio');
  tools.prepend(icon('studio'));
  $('tool-catalog').before(tools);
  const dialog=element('dialog','dialog');
  const header=node('header',undefined,'ps-row');
  const headings=node('div');
  const title=element('h2','title','Prompt Studio');
  headings.append(title,node('p','Turn an idea into an editable prompt for Frame Studio.'));
  const close=button('close');
  close.setAttribute('aria-label','Close Prompt Studio');
  close.append(uiIcon('close',20));
  close.onclick=()=>dialog.close();
  header.append(icon('studio',28),headings,close);
  dialog.setAttribute('aria-labelledby',title.id);
  const tabs=node('div',undefined,'ps-modes');
  tabs.setAttribute('role','group');tabs.setAttribute('aria-label','Creative task');
  for(const [key,item] of Object.entries(modes)){
    const tab=button('mode-'+key,item.title);
    tab.prepend(icon(key));tab.dataset.mode=key;
    tab.onclick=()=>{if(!busy()&&mode!==key)selectMode(key);};
    tabs.append(tab);
  }

  const panels=node('div',undefined,'ps-panels');
  const left=node('section',undefined,'ps-left');
  const right=node('section',undefined,'ps-right');
  const model=element('select','model');
  const modelHint=element('p','model-hint');
  model.setAttribute('aria-describedby',modelHint.id);
  const example=button('example','Try example','ps-link');
  const idea=area('idea',4,1200);
  const count=element('small','count');
  const ideaHint=element('p','idea-hint');
  idea.setAttribute('aria-describedby',ideaHint.id+' '+count.id);
  const writer=element('select','writer');
  const devices=button('devices','Find PCs','ps-link');
  devices.prepend(uiIcon('refresh',14));
  const privacy=element('p','privacy');
  writer.setAttribute('aria-describedby',privacy.id);
  const quick=button('quick','Instant draft','primary');
  quick.prepend(uiIcon('spark',16));
  const start=button('start','Ask Qwen 4');
  const cancel=button('cancel','Stop writing');
  const actions=node('div',undefined,'ps-actions');
  actions.append(quick,start,cancel);
  const ideaLabel=label(idea,'Your idea',example);
  ideaLabel.firstChild.append(count);
  left.append(label(model,'Frame Studio model'),model,modelHint,ideaLabel,idea,ideaHint,
    label(writer,'AI writer',devices),writer,privacy,actions);

  const output=area('prompt',7,2000);
  output.placeholder='Your draft will appear here. You can also paste or write your own.';
  const avoid=area('negative',2,2000);
  avoid.placeholder='Details to avoid, if any';
  const copy=button('copy','Copy','ps-link');
  const copyNegative=button('copy-negative','Copy','ps-link');
  copy.setAttribute('aria-label','Copy prompt');
  copyNegative.setAttribute('aria-label','Copy negative prompt');
  const negativeGroup=node('div',undefined,'ps-negative');
  negativeGroup.append(label(avoid,'Negative prompt',copyNegative),avoid);
  const guide=element('p','guide');
  const send=button('send','Open in Frame Studio','primary');
  send.append(uiIcon('out',16));
  const review=node('p','Only the draft text and model settings go to the local preview. Review before rendering.');
  right.append(label(output,'Prompt',copy),output,negativeGroup,guide,send,review);
  panels.append(left,right);
  const footer=node('footer',undefined,'ps-row');
  const status=element('p','status');
  status.setAttribute('role','status');status.setAttribute('aria-live','polite');
  const clear=button('clear','Clear draft','ps-link');
  footer.append(status,clear);
  dialog.append(header,tabs,panels,footer);
  document.body.append(dialog);

  let mode='image',task=null,transfer=null,session=null,lookup=null;
  const drafts=new Map();
  const pcs=new Map();
  const current=()=>!!(session&&state.token&&dialog.open&&!$('shell').hidden);
  const busy=()=>!!(task||transfer);
  const supportsNegative=()=>!negativeGroup.hidden;
  const valid=(value,limit)=>typeof value==='string'&&value.length<=limit&&!/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]/u.test(value);
  function say(text,problem=false){
    status.textContent=text;
    status.classList.toggle('ps-error',problem);
  }
  function remember(){
    drafts.set(mode,{model:model.value,idea:idea.value,prompt:output.value,
      negative:avoid.value,guide:guide.textContent});
  }
  function update(){
    const locked=busy(),ready=!!idea.value.trim()&&valid(idea.value,1200);
    for(const tab of tabs.children)tab.disabled=locked;
    model.disabled=idea.disabled=output.disabled=avoid.disabled=locked;
    devices.disabled=writer.disabled=locked||!!lookup;
    example.disabled=locked||!!idea.value.trim();
    example.hidden=!!idea.value.trim();
    count.textContent=idea.value.length+' / 1,200';
    quick.disabled=locked||!ready;
    start.disabled=locked||!ready||!!lookup;
    cancel.hidden=!task||task.quick;
    start.hidden=!cancel.hidden;
    copy.disabled=!output.value.trim();
    copyNegative.disabled=!avoid.value.trim();
    send.disabled=locked||!output.value.trim()||!valid(output.value,2000)||
      (supportsNegative()&&!valid(avoid.value,2000));
    clear.disabled=locked||!(idea.value||output.value||avoid.value);
  }
  function changeModel(){
    const editing=mode==='photo'||mode==='remix';
    modelHint.textContent=(editing&&editHints[model.value])||models[model.value][1];
    negativeGroup.hidden=!acceptsNegative.has(model.value);
    if(!supportsNegative())avoid.value='';
    guide.textContent='';
    update();
  }
  function selectMode(key){
    if(model.value)remember();
    if(writer.value!=='local'){writer.value='local';selectWriter();}
    mode=key;
    const saved=drafts.get(mode),info=modes[mode];
    for(const tab of tabs.children)tab.setAttribute('aria-pressed',String(tab.dataset.mode===mode));
    model.replaceChildren(...info.models.map(id=>new Option(models[id][0],id)));
    model.value=saved?.model||info.models[0];
    idea.value=saved?.idea||'';output.value=saved?.prompt||'';avoid.value=saved?.negative||'';
    idea.placeholder=info.example;ideaHint.textContent=info.hint;
    changeModel();
    guide.textContent=saved?.guide||'';
    say('Closing this window clears all drafts.');
  }
  model.onchange=()=>{
    changeModel();
    say(output.value?'Review your draft for the new model or generate another.':'');
  };
  for(const field of [idea,output,avoid])field.oninput=()=>{
    say(field===idea&&output.value?'Your previous prompt is still editable. Draft again to replace it.':'');
    update();
  };
  example.onclick=()=>{
    if(!busy()&&!idea.value.trim()){
      idea.value=modes[mode].example;update();idea.focus();
    }
  };
  clear.onclick=()=>{
    if(busy())return;
    drafts.delete(mode);
    writer.value='local';selectWriter();
    idea.value=output.value=avoid.value=guide.textContent='';
    say('Draft cleared.');update();idea.focus();
  };
  function resetWriter(){
    pcs.clear();
    writer.replaceChildren(new Option('This laptop · Qwen 4','local'));
    selectWriter();
  }
  function selectWriter(){
    const pc=pcs.get(writer.value);
    privacy.textContent=pc?'Only your idea and writing instructions go to '+pc.label+'. Instant drafts stay here.':
      'Instant draft uses no AI. Qwen 4 runs locally and releases the model when done.';
    start.textContent=pc?'Send to '+pc.label:'Ask Qwen 4';
    update();
  }
  writer.onchange=selectWriter;
  devices.onclick=async()=>{
    if(!current()||busy()||lookup)return;
    const key=lookup={};
    resetWriter();
    say('Checking paired PCs…');
    try{
      const data=await api('prompt-studio/devices',{});
      if(key!==lookup||!current())return;
      if(data.paused){say('Remote AI is paused. You can still draft on this laptop.');return;}
      let available=0;
      for(const pc of data.devices){
        if(!pc||typeof pc.id!=='string'||!pc.id||pc.id==='local'||pcs.has(pc.id)||
           typeof pc.label!=='string')continue;
        const reason=pc.enabled!==true?'disabled':pc.online!==true?'offline':pc.busy?'busy':
          typeof pc.revision!=='string'||!pc.revision?'unavailable':'';
        const option=new Option([pc.label,pc.model,reason].filter(Boolean).join(' · '),pc.id);
        option.disabled=!!reason;
        if(!reason){pcs.set(pc.id,pc);available++;}
        writer.add(option);
      }
      say(available?'Choose a PC under AI writer to use it for this draft.':'No paired PCs are ready. You can still draft locally.');
    }catch{
      if(key===lookup&&current())say('Could not check PCs. Local drafting is still available.',true);
    }finally{
      if(key===lookup){lookup=null;update();}
    }
  };

  function stopJob(id,owner){
    api('prompt-studio/cancel',{id}).catch(()=>{
      if(owner&&owner===session&&current()&&!task)say('Could not confirm cancellation. The writer may still be running.',true);
    });
  }
  function stop(){
    const running=task;task=null;
    if(running?.id)stopJob(running.id,running.owner);
  }
  cancel.onclick=()=>{
    stop();update();say('Writing stopped. The previous draft is unchanged.');start.focus();
  };
  async function generate(instant){
    if(!current()||busy()||!idea.value.trim()||!valid(idea.value,1200))return;
    if(instant&&lookup)lookup=null;
    const remote=pcs.get(writer.value);
    if(!instant&&(lookup||(!remote&&writer.value!=='local')))return;
    const data={mode,model:model.value,idea:idea.value.trim()};
    const run=task={quick:instant,owner:session};
    say(instant?'Preparing draft…':remote?'Waiting for '+remote.label+'…':'Qwen 4 is writing…');
    update();
    if(!instant)cancel.focus({preventScroll:true});
    try{
      let result;
      if(instant)result=await api('prompt-studio/quick',data);
      else{
        const ticket=await api('prompt-studio/start',{...data,device:writer.value,revision:remote?.revision||''});
        if(typeof ticket.id!=='string'||!ticket.id)throw Error('Writer unavailable.');
        run.id=ticket.id;
        if(task!==run||!current()){stopJob(run.id,run.owner);return;}
        for(;;){
          result=await api('prompt-studio/status',{id:run.id});
          if(task!==run||!current())return;
          if(result.status!=='running')break;
          await new Promise(resolve=>setTimeout(resolve,700));
          if(task!==run||!current())return;
        }
        run.id=null;
        if(result.status==='cancelled'){say('The writer stopped.');return;}
        if(result.status!=='done')throw Error(result.message||'The writer did not finish. Try an instant draft.');
      }
      if(task!==run||!current())return;
      if(!valid(result.prompt,2000)||!result.prompt.trim()||!valid(result.negative??'',2000))
        throw Error('The draft could not be used. Try a shorter idea.');
      output.value=result.prompt;
      avoid.value=supportsNegative()?result.negative||'':'';
      guide.textContent=typeof result.guide==='string'?result.guide:'';
      const took=Number.isFinite(result.seconds)?' in '+result.seconds+' s':'';
      const speed=result.tokens_per_second;
      const rate=Number.isFinite(speed)&&speed>0?' · '+speed.toFixed(1)+' tokens/s':'';
      say('Draft ready'+took+rate+'. Review the text before opening Frame Studio.');
      if(dialog.scrollHeight>dialog.clientHeight)right.scrollIntoView({block:'nearest'});
    }catch(error){
      if(task!==run||!current())return;
      if(run.id)stopJob(run.id,run.owner);
      say(error.message||'Could not draft this idea. Please try again.',true);
    }finally{
      if(task===run){
        task=null;update();
        if(current()&&document.activeElement===cancel)start.focus({preventScroll:true});
      }
    }
  }
  quick.onclick=()=>generate(true);
  start.onclick=()=>generate(false);
  function copyText(field){
    const owner=session;
    return navigator.clipboard.writeText(field.value).then(()=>{
      if(current()&&owner===session)say('Copied to your clipboard.');
    });
  }
  for(const [control,field] of [[copy,output],[copyNegative,avoid]]){
    control.onclick=async()=>{
      const owner=session;
      try{await copyText(field);}
      catch{
        if(current()&&owner===session){
          field.focus();field.select();say('Text selected. Copy it with your browser or keyboard.');
        }
      }
    };
  }

  const gpu=node('section',undefined,'compute-card');
  gpu.id='frame-compute';gpu.hidden=true;
  const copyBox=node('div');
  const gpuState=node('p',undefined,'muted');
  copyBox.append(node('h3','Video enhancement'),gpuState);
  const enhance=button('enhance','Open Enhance');
  enhance.prepend(icon('studio',16));
  gpu.append(copyBox,enhance);
  $('utility-panel')?.before(gpu);
  window.frameCompute=data=>{
    const pc=data.devices?.find(d=>d.id==='worker1'&&d.switch_role);
    gpu.hidden=!pc;
    if(!pc)return;
    const role=pc.switch_role.mode;
    const ready=role==='compute'&&!data.stopped&&pc.state==='online'&&!pc.busy;
    const tip=ready?'Choose Animation or AI, select a video, then check Use the remote GPU too.':
      role==='ai'?'For both GPUs, switch the GPU PC from AI to Compute below.':
      'The GPU PC is unavailable for rendering. You can still use the laptop.';
    gpuState.textContent=tip+' Only selected frames go to the GPU PC. Audio stays here.';
  };
  enhance.onclick=async()=>{
    if(!state.token||enhance.disabled)return;
    const popup=window.open('about:blank','_blank');
    if(!popup){notice('Allow pop-ups to open Frame Studio.');return;}
    enhance.disabled=true;
    const owner=state.token;
    try{
      await api('prompt-studio/prepare',{});
      if(state.token!==owner||$('shell').hidden){popup.close();return;}
      if(!popup.closed)popup.location.replace(studio+'/jarvis-draft#enhance');
    }catch(error){
      popup.close();notice(error.message||'Open Frame Studio from the desktop.');
    }finally{enhance.disabled=false;}
  };
  function detach(){
    if(!transfer)return;
    clearTimeout(transfer.timeout);
    window.removeEventListener('message',transfer.receive);
    transfer=null;
    update();
  }
  send.onclick=()=>{
    if(!current()||busy()||send.disabled)return;
    if(location.origin!=='http://127.0.0.1:8765'){
      say('This address cannot hand off drafts. Copy your prompt or open JARVIS at http://127.0.0.1:8765.',true);
      return;
    }
    lookup=null;
    const draft={type:'jarvis:draft',version:1,mode,model:model.value,prompt:output.value};
    if(supportsNegative()&&avoid.value.trim())draft.negative=avoid.value;
    const popup=window.open('about:blank','_blank');
    if(!popup){say('Allow pop-ups for JARVIS or copy the prompt manually.',true);return;}
    const handoff=transfer={sent:false};
    handoff.receive=event=>{
      if(transfer!==handoff||!current()||event.origin!==studio||event.source!==popup||
         event.ports.length||event.data?.version!==1||Object.keys(event.data).length!==2)return;
      if(event.data.type==='frame-studio:ready'&&!handoff.sent){
        handoff.sent=true;
        popup.postMessage(draft,studio);
      }else if(event.data.type==='frame-studio:received'&&handoff.sent){
        detach();say('Draft received. Review it in Frame Studio before rendering.');
      }
    };
    window.addEventListener('message',handoff.receive);
    handoff.timeout=setTimeout(()=>{
      if(transfer!==handoff)return;
      detach();say('Frame Studio did not confirm the draft. Check that it is open or copy the text.',true);
    },15000);
    update();say('Opening Frame Studio…');
    api('prompt-studio/prepare',{}).then(()=>{
      if(transfer!==handoff||!current()){popup.close();return;}
      if(popup.closed){detach();say('Preview closed. Your draft is still here.');return;}
      popup.location.replace(studio+'/jarvis-draft');
    }).catch(error=>{
      popup.close();
      if(transfer===handoff){detach();say(error.message||'Open Frame Studio from the desktop or copy the text.',true);}
    });
  };

  function dispose(){
    session=null;lookup=null;stop();detach();
    drafts.clear();pcs.clear();writer.replaceChildren();model.replaceChildren();
    idea.value=output.value=avoid.value=guide.textContent=privacy.textContent=status.textContent='';
    start.textContent='Ask Qwen 4';
  }
  for(const button of [open,tools]){
    button.setAttribute('aria-haspopup','dialog');
    button.setAttribute('aria-controls',dialog.id);
    button.onclick=()=>{
      if(!state.token||$('shell').hidden||state.approval||document.querySelector('dialog:modal'))return;
      if($('sidebar').classList.contains('open')){
        setWorkspaceMenu(false);$('menu').focus();
      }
      dispose();session={};resetWriter();selectMode('image');
      dialog.showModal();dialog.scrollTop=0;
    };
  }
  dialog.onclose=()=>{if(!dialog.open)dispose();};
  window.addEventListener('pagehide',()=>{if(dialog.open){dispose();dialog.close();}});
  new MutationObserver(()=>{
    if(dialog.open&&!$('approval').hidden)dialog.close();
  }).observe($('approval'),{attributes:true,attributeFilter:['hidden']});
})();
