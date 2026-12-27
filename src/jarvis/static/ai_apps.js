'use strict';

// Keep only the latest generated definition. The tab's existing login unlocks it.
// Never put a token, job, brief, form value, result or save approval in this entry.
const aiAppDraft=(()=>{
  const slot='jarvis-ai-app-draft-v1';
  const encoder=new TextEncoder();
  async function loginKey(owner){
    const raw=await crypto.subtle.digest('SHA-256',encoder.encode('jarvis-ai-app-draft-v1\n'+owner));
    return crypto.subtle.importKey('raw',raw,'AES-GCM',false,['encrypt','decrypt']);
  }
  function definition(spec,owner){
    const keys=(value,expected)=>value&&Object.keys(value).sort().join(',')===expected;
    if(!keys(spec,'actions,description,fields,title')||
       typeof spec.title!=='string'||typeof spec.description!=='string'||
       !Array.isArray(spec.fields)||!spec.fields.length||spec.fields.length>5||
       !spec.fields.every(field=>keys(field,'label,options,type')&&typeof field.label==='string'&&
          ['choice','text','multiline'].includes(field.type)&&Array.isArray(field.options)&&
          field.options.length<=10&&field.options.every(option=>typeof option==='string'))||
       !Array.isArray(spec.actions)||!spec.actions.length||spec.actions.length>3||
       !spec.actions.every(action=>keys(action,'instruction,label')&&typeof action.label==='string'&&
          typeof action.instruction==='string'))throw Error();
    const text=JSON.stringify(spec);
    const sensitive=/\b(?:password|passcode|passphrase|api[_ -]?key|(?:access[_ -]?)?token|secret|authorization)["']?\s*(?:[:=]|is\b)\s*["']?[^\s"'<>]+|\bsk-[a-z0-9_-]{16,}/i;
    const bytes=encoder.encode(text);
    if(!owner||bytes.length>16384||text.includes(owner)||sensitive.test(text.replace(/\\"/g,'"')))throw Error();
    return bytes;
  }
  function clear(expected){
    try{
      if(!expected||sessionStorage.getItem(slot)===expected)sessionStorage.removeItem(slot);
      return true;
    }catch{return false;}
  }
  $('lock').addEventListener('click',()=>clear(),true);
  if(!state.token)clear();
  async function read(owner){
    let raw;
    try{
      raw=sessionStorage.getItem(slot);
      if(!raw)return null;
      if(raw.length>24000)throw Error();
      const bytes=Uint8Array.from(atob(raw),c=>c.charCodeAt(0));
      const plain=await crypto.subtle.decrypt(
        {name:'AES-GCM',iv:bytes.slice(0,12)},await loginKey(owner),bytes.slice(12));
      const spec=JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(plain));
      definition(spec,owner);
      return {spec,raw};
    }catch{
      if(raw&&owner===state.token)clear(raw);
      return null;
    }
  }
  async function prepare(spec,owner){
    try{
      const bytes=definition(spec,owner);
      const iv=crypto.getRandomValues(new Uint8Array(12));
      const cipher=await crypto.subtle.encrypt({name:'AES-GCM',iv},await loginKey(owner),bytes);
      return btoa(String.fromCharCode(...iv,...new Uint8Array(cipher)));
    }catch{return '';}
  }
  function keep(raw){
    try{
      if(raw)sessionStorage.setItem(slot,raw);
      return !!raw;
    }catch{return false;}
  }
  return {read,prepare,keep,clear};
})();

// App definitions are data. Only these fixed, host-owned controls can request work.
function openAIApp({idea='',id='',reviewId='',onSaved=null}={}){
  if(!state.token||state.approval||$('ai-app')||$('shell').hidden)return;
  const owner=state.token;
  const dialog=node('dialog');
  dialog.id='ai-app';
  function element(tag,key,text,cls){
    const el=node(tag,text,cls);
    el.id='ai-app-'+key;
    return el;
  }
  function button(key,text,run,cls='quiet',icon){
    const el=element('button',key,text,cls);
    el.type='button';
    el.onclick=run;
    if(icon)el.prepend(uiIcon(icon,16));
    return el;
  }
  function label(input,text){
    const el=node('label',text);
    el.htmlFor=input.id;
    return el;
  }
  function area(key,rows,maxLength,placeholder){
    return Object.assign(element('textarea',key),{rows,maxLength,placeholder,autocomplete:'off'});
  }
  function row(...children){
    const el=node('div',undefined,'ai-row');
    el.append(...children);
    return el;
  }
  const title=element('h2','title',id?'Opening app…':'Build an AI app');
  const description=element('p','description',id?'':'Describe the inputs and the result you want. Qwen 4 will build a reusable form on this laptop.');
  const heading=node('div');
  const retention=element('p','retention');
  retention.hidden=true;
  heading.append(title,description,retention);
  const close=button('close','',dismiss,'quiet','close');
  close.setAttribute('aria-label','Close app');
  const header=node('header');
  header.append(uiIcon('spark',24),heading,close);
  dialog.setAttribute('aria-labelledby',title.id);
  const status=element('p','status');
  status.setAttribute('role','status');
  status.setAttribute('aria-live','polite');
  const stop=button('stop','Stop',()=>cancel());
  const footer=node('footer');
  const quickSave=button('quick-save','Save app…',()=>{
    if(validName())planSave();
    else{name.focus();name.select();}
  },'primary','projects');
  quickSave.hidden=true;
  footer.append(status,quickSave,stop);

  const start=element('section','start');
  const brief=area('idea',5,12000,'Make a study coach that takes my notes and a difficulty level. Give it buttons for a quiz and an answer key.');
  brief.value=idea;
  const review=element('p','review','Includes the laptop review as reference. Editing the idea removes the review.');
  const count=element('small','count');
  const design=button('design','Generate app',()=>generate(false),'primary','spark');
  const examples=element('div','examples');
  const presets=[
    ['Study coach','Take my notes and a difficulty level. Make a five-question quiz or explain the hardest concepts with examples.'],
    ['Scene planner','Turn a story idea, cast and drawing style into four comic panels with captions. Also offer a continuity check.'],
    ['Code helper','Take a code snippet and its intended behavior. Explain a likely problem or suggest focused tests with expected results.']
  ];
  for(const [index,[name,text]] of presets.entries()){
    examples.append(button('example-'+index,name,()=>{
      brief.value=text;brief.dispatchEvent(new Event('input'));brief.focus();
    }));
  }
  const demo=button('demo','Try Build Brief',()=>{
    if(busy||brief.value.trim())return;
    render({
      "title": "Build Brief",
      "description": "Turn an app idea into a request for Agents or a list of checks you can run.",
      "fields": [
        {
          "label": "App idea",
          "type": "multiline",
          "options": []
        },
        {
          "label": "Platform",
          "type": "choice",
          "options": [
            "Python desktop",
            "Browser",
            "Rust CLI"
          ]
        }
      ],
      "actions": [
        {
          "label": "Write brief",
          "instruction": "Write a short, directly copyable coding request for the App idea on the selected Platform. Start with the word Create followed by a specific filename. Give the goal, controls, functions, two error cases, and one concrete offline check with an expected outcome. For Python desktop use one standard-library .py file. Keep logic separate from tkinter. Run a headless --self-test on the logic before importing tkinter. No windows, hidden GUI or display in tests. For Rust CLI use main.rs and rustc without Cargo. For Browser use one index.html with embedded styles and scripts. If the idea explicitly needs local AI, specify a trusted desktop process invoking ~/.local/bin/jarvis-ask without a shell. Pass UTF-8 text on stdin and read answer from one JSON object on stdout after checking exit code. Browser AI requires a separate trusted backend. For this case include that local backend in the file list. Keep credentials out of code and use a fake client for offline tests. Request approval for saves and checks. Output only the plain text request, under 180 words."
        },
        {
          "label": "Acceptance tests",
          "instruction": "Write five concrete offline acceptance tests for the App idea on the chosen Platform. For each give a short test name, the exact input or action and the expected outcome. Cover normal use, error handling and edge cases. If the idea needs local AI, use a fake client that returns JSON and include a failure case. For Python desktop include a --self-test of logic without imports of tkinter or a display. List GUI checks as manual steps. For Browser describe clicks and expected results. For Rust CLI use rustc and give command arguments and expected stdout or exit status. Output only the numbered tests in fewer than 230 words."
        }
      ]
    });
    say('Example app · Copy the brief into Agents to build it.');sync();
    inputs[0].focus();
  },'quiet','projects');
  examples.prepend(demo);
  const recovery=element('section','recovery',undefined,'ai-storage');
  recovery.hidden=true;
  const draftTitle=element('h3','draft-title');
  const restore=button('restore','Restore design',()=>{
    if(!current()||busy||!recovered)return;
    draft=recovered.raw;unsaved=true;
    render(recovered.spec);
    say(writable()?'Restored with empty fields. Review and approve a save to keep this app.':
      'Restored with empty fields. Workspace saves are disabled.');
    inputs[0].focus({preventScroll:true});
  },'primary');
  const dismissDraft=button('dismiss','Dismiss',()=>{
    recovery.hidden=true;brief.focus();
  });
  const forget=button('clear','Clear draft',()=>{
    if(!current()||busy||!recovered)return;
    if(!aiAppDraft.clear(recovered.raw)){say('Unable to clear this draft.',true);return;}
    recovered=null;
    recovery.hidden=true;brief.focus();say('Cleared the draft. Saved apps are unchanged.');
  });
  recovery.append(draftTitle,node('p','Restore the design with empty inputs. Generating a new design replaces this draft.'),
    row(restore,dismissDraft,forget));
  const launch=row(node('p','This tab keeps the latest design until you close or lock it. '+
    (state.readOnlyTools?'Workspace saves are disabled.':'Approve a save to keep an app in My builds.')),design);
  start.append(recovery,row(label(brief,'What should your app do?'),count),brief,review,examples,launch);
  const outside=element('details','standalone');
  const example=element('textarea','request');
  example.readOnly=true;
  example.rows=5;
  example.setAttribute('aria-label','Example request for Build here');
  example.value='Create notes.py, a small Python desktop app. Give it a notes box, a Make checklist button and an editable result. Call local Qwen through ~/.local/bin/jarvis-ask with the notes on stdin. Parse the JSON answer, handle errors and keep the window responsive. Separate logic from tkinter. Add and run a headless --self-test using a fake client without opening a display.';
  const copyRequest=button('copy-request','Copy request',async()=>{
    try{
      await navigator.clipboard.writeText(example.value);
      say('Copied. Close this window, paste in Agents and choose Build here.');
    }catch{
      example.focus();example.select();say('Selected the request. Copy it and paste it into Agents.');
    }
  },'quiet','pages');
  outside.append(node('summary','Want a standalone program with AI?'),
    node('p','Use Build here in Agents to write source files. Copy and adapt this example. The installed jarvis-ask client handles the model connection. Check the code before running it on your computer.'),
    example,copyRequest);
  outside.hidden=!!id;
  brief.oninput=()=>{reviewId='';sync();};

  const app=element('section','workspace');
  const left=node('section'),right=node('section');
  const device=element('select','device');
  const devices=button('devices','Find PCs',findPCs,'ai-link','refresh');
  const privacy=element('p','privacy');
  device.setAttribute('aria-describedby',privacy.id);
  const fields=element('div','fields');
  const actions=element('div','actions');
  const used=element('small','used');
  const output=element('pre','output');
  output.tabIndex=0;
  const resultTitle=element('h3','result-title','Result');
  output.setAttribute('aria-labelledby',resultTitle.id);
  const copy=button('copy','Copy result',copyResult,'ai-link','pages');
  const placeholder=element('p','placeholder','Fill in each field and choose an action to see the answer here.');
  const attribution=element('small','attribution');
  const controls=node('div',undefined,'ai-controls');
  left.append(row(label(device,'Run on'),devices),device,privacy,fields,used,actions);
  right.append(row(resultTitle,copy),placeholder,output,attribution);

  const changes=node('section',undefined,'ai-changes');
  const change=area('change',2,6000,'Add a tone selector and a button for a shorter answer.');
  const revise=button('revise','Revise app',()=>generate(true),'quiet','spark');
  change.oninput=sync;
  changes.append(row(label(change,'Change this app'),revise),change,
    node('p','Local Qwen receives the app definition and this change. Your field values and results stay out of the request.'));
  const source=element('details','source');
  const json=element('pre','json');
  json.tabIndex=0;
  const sourceHeading=node('summary','View app instructions and JSON');
  source.append(sourceHeading,json);
  const storage=node('section',undefined,'ai-storage');
  const name=element('input','name');
  Object.assign(name,{type:'text',maxLength:48,autocomplete:'off',spellcheck:false});
  const path=element('code','path');
  name.setAttribute('aria-describedby',path.id);
  name.oninput=sync;
  const save=button('save','Review save',planSave,'primary','projects');
  const options=element('div','options');
  options.append(label(name,'Save a new app'),row(name,save));
  const approve=button('approve','Approve save',saveApp,'primary','check');
  const back=button('back','Back',()=>{endReview();say('Ready. No file saved.');name.focus();});
  const confirmation=element('div','confirmation');
  confirmation.append(node('p','Check the exact contents and file path. This creates one new file. Your inputs and results are excluded.'),row(back,approve));
  storage.append(options,path,confirmation);
  controls.append(right,changes,source,storage);
  app.append(left,controls);
  app.hidden=true;
  start.hidden=!!id;
  const body=element('div','body');
  body.append(header,start,outside,app);
  dialog.append(body,footer);

  let spec=null,inputs=[],plan=null,task=null,busy='',disposed=false;
  let draft='',recovered=null,unsaved=false;
  const pcs=new Map();
  const current=()=>!disposed&&dialog.open&&state.token===owner&&!$('shell').hidden;
  const writable=()=>state.readOnlyTools===false;
  const validName=()=>/^[a-z0-9][a-z0-9-]{0,47}$/.test(name.value);
  const total=()=>inputs.reduce((n,field)=>n+field.value.length,0);
  const validFields=()=>inputs.every(el=>el.value.trim()&&el.value.length<=4000)&&total()<=6000;
  function say(message,error=false){
    status.textContent=message;
    status.classList.toggle('ai-error',error);
  }
  function sync(){
    const locked=!!busy;
    count.textContent=brief.value.length.toLocaleString()+' / 12,000';
    review.hidden=!reviewId||brief.value!==idea;
    examples.hidden=!!brief.value.trim();
    brief.disabled=locked;
    design.disabled=locked||!brief.value.trim()||brief.value.length>12000;
    stop.hidden=!task;
    close.disabled=busy==='save';
    restore.disabled=dismissDraft.disabled=forget.disabled=locked;
    quickSave.hidden=!unsaved||!writable()||locked||!!plan;
    retention.hidden=!unsaved||!!plan;
    if(unsaved){
      retention.textContent=(draft?'Unsaved · Recover this design in this tab until you close or lock it.':
        'Unsaved · Draft recovery unavailable. Closing this preview loses the design.')+
        (writable()?' Save the app to keep it.':' This workspace is read-only.');
    }
    if(!spec)return;
    const peer=pcs.get(device.value);
    const remote=device.value!=='local';
    device.disabled=devices.disabled=locked;
    privacy.textContent=remote&&peer?
      'Each action sends its instructions and your field values to '+peer.label+'. No inbox or chat history.':
      'Only app instructions and field values go to local Qwen 4. No inbox or chat history.';
    for(const input of inputs)input.disabled=locked;
    used.textContent=total().toLocaleString()+' / 6,000 characters';
    used.classList.toggle('ai-error',total()>6000);
    for(const action of actions.children)action.disabled=locked||!validFields()||(remote&&!peer);
    copy.hidden=!output.textContent;
    placeholder.hidden=!copy.hidden;
    change.disabled=locked;
    revise.disabled=locked||!change.value.trim()||change.value.length>6000;
    left.hidden=right.hidden=changes.hidden=options.hidden=!!plan;
    app.classList.toggle('ai-reviewing',!!plan);
    confirmation.hidden=!plan;
    storage.hidden=!writable();
    name.disabled=locked||!!plan;
    save.disabled=locked||!validName()||!writable()||!!plan;
    back.disabled=approve.disabled=locked||!plan;
    if(!plan)path.textContent=validName()?'apps/'+name.value+'.jarvis.json':'Use lowercase letters, numbers and hyphens. Start with a letter or number.';
  }
  function resetDevice(){
    pcs.clear();
    device.replaceChildren(new Option('This laptop · Qwen 4','local'));
  }
  device.onchange=sync;
  async function findPCs(){
    if(!current()||busy||plan)return;
    busy='devices';resetDevice();sync();say('Checking paired PCs…');
    try{
      const data=await api('prompt-studio/devices',{});
      if(!current())return;
      if(data.paused){say('Remote AI is paused. Local Qwen is available.');return;}
      for(const pc of data.devices){
        if(!pc||typeof pc.id!=='string'||!pc.id||pc.id==='local'||pcs.has(pc.id)||typeof pc.label!=='string')continue;
        const reason=!pc.enabled?'disabled':!pc.online?'offline':pc.busy?'busy':!pc.revision?'unavailable':'';
        const option=new Option([pc.label,pc.model,reason].filter(Boolean).join(' · '),pc.id);
        option.disabled=!!reason;
        if(!reason)pcs.set(pc.id,pc);
        device.add(option);
      }
      say(pcs.size?'Choose a paired PC under Run on.':'No paired PCs are ready. You can still use this laptop.');
    }catch{if(current())say('Could not check PCs. Try local Qwen.',true);}
    finally{busy='';sync();}
  }
  async function copyResult(){
    try{
      await navigator.clipboard.writeText(output.textContent);
      if(current())say('Copied the result.');
    }catch{if(current())say('Select the answer to copy it manually.',true);}
  }
  function render(next,entry=''){
    // The server validates the schema. Never treat field labels or generated answers as markup.
    if(!next||typeof next.title!=='string'||!Array.isArray(next.fields)||!next.fields.length||
       !Array.isArray(next.actions)||!next.actions.length)throw Error('Invalid app. Try a more specific request.');
    const controls=next.fields.map((field,i)=>{
      const key='field-'+i;
      let input;
      if(field.type==='choice'){
        input=element('select',key);
        input.add(new Option('Choose…',''));
        for(const option of field.options)input.add(new Option(option,option));
      }else input=field.type==='multiline'?area(key,4,4000,''):Object.assign(element('input',key),{type:'text',maxLength:4000,autocomplete:'off'});
      input.required=true;
      const old=spec?.fields.findIndex(item=>item.label===field.label&&item.type===field.type);
      if(old>=0)input.value=inputs[old].value;
      input.oninput=()=>{
        if(output.textContent)resultTitle.textContent='Last result';
        sync();
      };
      input.onchange=sync;
      return input;
    });
    spec=next;inputs=controls;
    dialog.classList.add('ai-ready');
    title.textContent=spec.title;
    description.textContent=spec.description;
    resetDevice();
    fields.replaceChildren();
    inputs.forEach((input,i)=>fields.append(label(input,spec.fields[i].label),input));
    actions.replaceChildren(...spec.actions.map((action,i)=>
      button('action-'+i,action.label,()=>run(i),i?'quiet':'primary')));
    output.textContent=attribution.textContent=change.value='';
    resultTitle.textContent='Result';
    const slug=spec.title.toLowerCase().replace(/[^a-z0-9]+/g,'-').slice(0,43).replace(/^-|-$/g,'')||'my-app';
    name.value=slug+(entry?'-copy':'');
    start.hidden=outside.hidden=true;app.hidden=false;
    endReview();
    body.scrollTop=0;
  }
  function duration(result){
    const speed=result.tokens_per_second;
    return (Number.isFinite(result.seconds)?' · '+result.seconds+' s':'')+
      (Number.isFinite(speed)&&speed>0?' · '+speed.toFixed(1)+' tokens/s':'');
  }
  function stopJob(job){
    if(!job.id||job.cancelSent||owner!==state.token)return;
    job.cancelSent=true;
    api('prompt-studio/cancel',{id:job.id}).catch(()=>{
      if(current()&&!busy)say('Could not confirm cancellation. The model may still be running.',true);
    });
  }
  function cancel(){
    if(!task)return;
    const job=task;
    task=null;busy='';stopJob(job);
    sync();say('Cancelled. No changes applied.');
  }
  async function request(route,body,message,done){
    if(!current()||busy||plan)return;
    const job=task={};
    busy='model';sync();say(message);
    stop.focus({preventScroll:true});
    try{
      const ticket=await api(route,body,{canStart:()=>task===job&&current()});
      if(typeof ticket.id!=='string'||!ticket.id)throw Error('Could not start this task.');
      job.id=ticket.id;
      if(task!==job||!current()){stopJob(job);return;}
      while(task===job&&current()){
        const result=await api('prompt-studio/status',{id:job.id});
        if(task!==job||!current())return;
        if(result.status==='running'){
          await new Promise(resolve=>setTimeout(resolve,650));continue;
        }
        job.id=null;
        if(result.status==='cancelled'){say('Cancelled.');return;}
        if(result.status!=='done')throw Error(result.message||'The model did not finish.');
        if(route==='apps/design'){
          const raw=await aiAppDraft.prepare(result.spec,owner);
          if(task!==job||!current())return;
          draft=aiAppDraft.keep(raw)?raw:'';
          unsaved=true;
        }
        done(result);
        say('Ready'+duration(result)+'.');
        return;
      }
    }catch(error){
      if(task!==job||!current())return;
      stopJob(job);say(error.message||'Unable to complete this request.',true);
    }finally{
      if(task===job){
        task=null;busy='';sync();
        if(current()&&document.activeElement===stop)(spec?inputs[0]:brief).focus({preventScroll:true});
      }
    }
  }
  function generate(revising){
    const text=revising?change.value:brief.value;
    if(!text.trim()||text.length>(revising?6000:12000))return;
    const review_id=!revising&&reviewId&&text===idea?reviewId:null;
    request('apps/design',{idea:text,spec:revising?spec:null,review_id},
      revising?'Qwen 4 is revising the app…':'Qwen 4 is designing your app…',result=>render(result.spec));
  }
  function run(action){
    const peer=pcs.get(device.value);
    if(!validFields()||(!peer&&device.value!=='local'))return;
    const label=peer?peer.label:'This laptop';
    request('apps/run',{spec,values:inputs.map(el=>el.value),action,device:device.value,revision:peer?.revision||''},
      'Running on '+label+'…',result=>{
        if(typeof result.answer!=='string'||!result.answer.trim())throw Error('The model returned no text.');
        output.textContent=result.answer;
        resultTitle.textContent='Result';
        output.scrollTop=0;
        attribution.textContent=spec.actions[action].label+' · '+label+duration(result);
        const bounds=right.getBoundingClientRect(),view=body.getBoundingClientRect();
        if(bounds.bottom>view.bottom||bounds.top<view.top)right.scrollIntoView({block:'start'});
      });
  }
  function endReview(){
    plan=null;
    json.textContent=JSON.stringify(spec,null,2);
    sourceHeading.textContent='View app instructions and JSON';
    source.open=false;sync();
  }
  async function planSave(){
    if(!current()||!writable()||busy||!spec||plan||!validName())return;
    const entry='apps/'+name.value+'.jarvis.json';
    busy='plan';sync();say('Preparing your save…');
    try{
      const result=await api('apps/save-plan',{spec,name:name.value});
      if(!current())return;
      if(!result.token||!result.digest||result.entry!==entry||typeof result.source!=='string'||!result.source)
        throw Error('Save preview unavailable. Check the file name and try again.');
      plan=result;
      path.textContent=entry;
      json.textContent=result.source;
      sourceHeading.textContent='Exact file contents';
      source.open=true;json.scrollTop=0;
      say('Review this file before approving.');
      body.scrollTop=0;
    }catch(e){if(current())say(e.message,true);}
    finally{
      busy='';sync();
      if(current()){
        if(plan)back.focus({preventScroll:true});
        else{name.focus();name.select();}
      }
    }
  }
  async function saveApp(){
    if(!current()||!writable()||busy||!plan)return;
    const {token,digest,entry}=plan;
    busy='save';sync();say('Saving…');
    try{
      const saved=await api('apps/save',{token,digest,confirm:true});
      if(saved.entry!==entry)throw Error('Check My builds for the saved file.');
      if(!current())return;
      if(draft)aiAppDraft.clear(draft);
      draft='';unsaved=false;
      const base=name.value.replace(/-copy(?:-\d+)?$/,'').slice(0,39);
      const match=name.value.match(/-copy(?:-(\d+))?$/);
      name.value=base+'-copy'+(match?'-'+(Number(match[1]||1)+1):'');
      say('Saved '+entry+' · Open it in Agents → My builds.');
      if(onSaved)Promise.resolve().then(()=>onSaved()).catch(()=>{});
    }catch(e){if(current())say(e.message||'Review the save again.',true);}
    finally{busy='';endReview();if(current())body.scrollTop=0;}
  }
  function dispose(){
    if(disposed)return;
    disposed=true;cancel();
    observer.disconnect();
    window.removeEventListener('pagehide',dismiss);
    dialog.remove();
  }
  function dismiss(){dialog.close();dispose();}
  const observer=new MutationObserver(()=>{
    if(!$('approval').hidden||$('shell').hidden||state.token!==owner)dismiss();
  });
  observer.observe($('approval'),{attributes:true,attributeFilter:['hidden']});
  observer.observe($('shell'),{attributes:true,attributeFilter:['hidden']});
  window.addEventListener('pagehide',dismiss);
  // Close events are queued. Remove this instance before the next open can
  // mistake a closed dialog for a live one, including when Escape is used.
  dialog.oncancel=event=>{
    event.preventDefault();
    if(busy!=='save')dismiss();
  };
  dialog.onclose=dispose;
  document.body.append(dialog);
  sync();dialog.showModal();
  if(!id){
    brief.focus();say('Qwen 4 · This laptop');
    aiAppDraft.read(owner).then(item=>{
      if(!current()||!item||spec)return;
      recovered=item;
      draftTitle.textContent='Unsaved design · '+item.spec.title;
      recovery.hidden=false;
    });
    return;
  }
  busy='load';say('Opening the saved app…');
  api('apps/open',{id}).then(data=>{
    if(!current())return;
    render(data.spec,data.entry);
    say('Ready · '+data.entry);
  }).catch(error=>{
    if(current()){title.textContent='Unable to open app';say(error.message,true);}
  }).finally(()=>{busy='';sync();});
}
