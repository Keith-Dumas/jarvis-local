'use strict';

// The model may suggest four display preferences. All controls, styles and
// preview content are authored here. A reply never becomes markup or CSS.
(()=>{
  const choices={
    theme:['dark','light','system'],
    accent:['blue','teal','amber','violet'],
    density:['comfortable','compact'],
    text:['standard','large']
  };
  const labels={theme:'Theme',accent:'Accent',density:'Spacing',text:'Text size'};
  const keys=Object.keys(choices);
  const defaults=Object.fromEntries(keys.map(k=>[k,choices[k][0]]));
  const name=s=>s[0].toUpperCase()+s.slice(1);
  const media=matchMedia('(prefers-color-scheme: light)');
  const resolved=value=>value==='system'?(media.matches?'light':'dark'):value;
  const storage='jarvis-appearance';
  function parse(raw){
    if(typeof raw!=='string'||raw.length>512)return null;
    try{
      const value=JSON.parse(raw);
      if(!value||typeof value!=='object'||Array.isArray(value))return null;
      const entries=Object.entries(value);
      // Valid keys and values never include commas. Reject repeated keys,
      // which would otherwise be silently overwritten by JSON.parse().
      if(!entries.length||raw.split(',').length!==entries.length)return null;
      for(const [k,v] of entries){
        if(!keys.includes(k)||!choices[k].includes(v))return null;
      }
      return value;
    }catch{return null;}
  }
  function read(key){
    try{return localStorage.getItem(key);}catch{return null;}
  }
  const saved=read('jarvis-theme');
  let current={...defaults,...parse(read(storage)),theme:choices.theme.includes(saved)?saved:workspaceTheme};
  let previous=parse(read(storage+'-undo'));
  if(!previous||Object.keys(previous).length!==keys.length)previous=null;
  let draft={...current},task=null;
  function paint(element,values){
    element.dataset.jaAccent=values.accent;
    element.dataset.jaDensity=values.density;
    element.dataset.jaText=values.text;
    element.dataset.theme=resolved(values.theme);
  }
  function apply(){
    workspaceTheme=resolved(current.theme);
    applyWorkspaceTheme();
    paint(document.documentElement,current);
  }
  function persist(){
    try{
      const {theme,...look}=current;
      localStorage.setItem('jarvis-theme',theme);
      localStorage.setItem(storage,JSON.stringify(look));
      if(previous)localStorage.setItem(storage+'-undo',JSON.stringify(previous));
      else localStorage.removeItem(storage+'-undo');
      return true;
    }catch{return false;}
  }
  apply();
  // Keep the existing sun/moon toggle as an explicit override of System.
  $('theme-toggle').addEventListener('click',()=>{current.theme=workspaceTheme;});
  media.addEventListener('change',()=>{
    if(current.theme==='system')apply();
    if(dialog.open)paint(preview,draft);
  });

  function button(id,text,style='quiet'){
    const el=node('button',text,style);
    el.type='button';el.id='customize-'+id;
    return el;
  }
  const open=button('open','Customize JARVIS');
  open.prepend(uiIcon('spark',17));
  document.querySelector('#settings-view .workspace-heading').append(open);
  const shortcut=button('sidebar','Appearance','workspace-link');
  shortcut.prepend(uiIcon('spark',19));
  shortcut.title='Preview themes, accent colours, spacing and text size';
  workspaceButtons.get('activity').after(shortcut);
  for(const trigger of [open,shortcut]){
    trigger.setAttribute('aria-haspopup','dialog');
    trigger.setAttribute('aria-controls','customize-dialog');
  }
  const dialog=node('dialog');
  dialog.id='customize-dialog';dialog.setAttribute('aria-labelledby','customize-title');
  const head=node('div',undefined,'ja-row');
  const title=node('h2','Customize JARVIS');title.id='customize-title';
  const close=button('close',undefined);
  close.setAttribute('aria-label','Close customization');
  close.append(uiIcon('close'));close.onclick=()=>dialog.close();
  head.append(title,close);
  const form=node('form',undefined,'ja-request');
  const label=node('label','Describe a look or choose settings below');
  const input=node('input');
  input.type='text';input.id='customize-request';input.maxLength=500;input.autocomplete='off';
  input.placeholder='Try “Dark teal, compact layout, larger text”';
  label.htmlFor=input.id;
  const ask=button('suggest','Ask Qwen 4','primary');
  ask.type='submit';ask.disabled=true;
  const stop=button('stop','Stop suggestion');stop.hidden=true;
  const privacy=node('p','Only your request goes to the local model. No tools or file access.','ja-muted');
  privacy.id='customize-privacy';input.setAttribute('aria-describedby',privacy.id);
  form.append(label,input,ask,stop,privacy);
  const body=node('div',undefined,'ja-grid');
  const fields=node('div',undefined,'ja-options');
  const radios=[];
  for(const key of keys){
    const group=node('fieldset');
    group.append(node('legend',labels[key]));
    const row=node('div',undefined,'ja-choices');
    for(const value of choices[key]){
      const option=node('label');
      const radio=node('input');
      radio.type='radio';radio.name='ja-'+key;radio.value=value;
      radio.id='customize-'+key+'-'+value;
      option.append(radio);
      if(key==='accent'){
        const dot=node('span',undefined,'ja-swatch');
        dot.dataset.color=value;option.append(dot);
      }
      option.append(node('span',name(value)));
      radio.onchange=()=>{
        cancel();
        draft[key]=value;
        render('Preview only. Apply to save.');
      };
      radios.push({key,radio});
      row.append(option);
    }
    group.append(row);fields.append(group);
  }

  const panel=node('div');
  const preview=node('div');preview.id='customize-preview';
  const sample=node('div',undefined,'ja-sample');
  sample.append(uiIcon('logo',21),node('strong','JARVIS'),node('span','Preview'));
  preview.append(sample,node('p','Where are we meeting?','ja-question'),
    node('p','Fernlight Bridge at nine.'),node('span','View source','ja-link'));
  const changes=node('ul');changes.id='customize-changes';changes.setAttribute('aria-label','Proposed changes');
  changes.setAttribute('aria-live','polite');
  panel.append(preview,changes);
  body.append(fields,panel);
  const status=node('p',undefined,'ja-muted');status.id='customize-status';status.setAttribute('role','status');
  const footer=node('div',undefined,'ja-footer');
  const undo=button('undo','Undo');
  const reset=button('reset','Reset defaults');
  const save=button('apply','Apply changes','primary');
  footer.append(reset,undo,save);
  dialog.append(head,form,body,status,footer);
  document.body.append(dialog);

  function render(message){
    paint(preview,draft);
    for(const {key,radio} of radios)radio.checked=draft[key]===radio.value;
    const changed=keys.filter(k=>current[k]!==draft[k]);
    changes.replaceChildren(...changed.map(k=>node('li',labels[k]+' · '+name(current[k])+' → '+name(draft[k]))));
    if(!changed.length)changes.append(node('li','Matches your current appearance.'));
    undo.disabled=!previous;
    save.disabled=!!task||!changed.length;
    ask.hidden=!!task;stop.hidden=!task;
    input.disabled=!!task;
    ask.disabled=!input.value.trim();
    status.textContent=message;
  }
  function commit(values,backup,message){
    cancel();
    previous=backup;
    current={...values};
    draft={...current};
    apply();
    render(persist()?message:'Applied for this tab. Browser storage is unavailable.');
  }
  save.onclick=()=>commit(draft,current,'Appearance saved in this browser.');
  undo.onclick=()=>{if(previous)commit(previous,null,'Previous appearance restored.');};
  reset.onclick=()=>{cancel();draft={...defaults};render('Default preview. Apply to reset your appearance.');};
  input.oninput=()=>{ask.disabled=!input.value.trim();};
  function cancel(){
    const run=task;
    task=null;
    if(run?.id)stopJob(run.id);
  }
  function stopJob(id){
    api('agents/cancel',{id}).catch(()=>{
      if(dialog.open&&!task)status.textContent='Check Agents to see if your request is still running.';
    });
  }
  stop.onclick=()=>{
    cancel();render('Suggestion stopped. You can choose the settings yourself.');input.focus();
  };
  form.onsubmit=async event=>{
    event.preventDefault();
    const request=input.value.trim();
    if(task||!dialog.open||!request||request.length>500)return;
    const run=task={id:''};
    render('Asking local Qwen 4… You can still change the options manually.');
    stop.focus({preventScroll:true});
    try{
      const ticket=await api('customize/propose',{request});
      if(typeof ticket.id!=='string'||!ticket.id)throw new Error();
      run.id=ticket.id;
      if(task!==run){stopJob(run.id);return;}
      while(task===run){
        const job=await api('agents/job?id='+encodeURIComponent(run.id)+'&wait=1');
        if(task!==run||!dialog.open)return;
        if(job.status==='running'){
          await new Promise(resolve=>setTimeout(resolve,250));
          continue;
        }
        if(!['done','cancelled'].includes(job.status))throw new Error();
        task=null;run.finished=true;
        if(job.status==='cancelled'){render('Suggestion stopped.');return;}
        const proposal=parse(job.answer);
        if(!proposal){render('No valid display settings returned. Adjust the options below or try again.');return;}
        draft={...draft,...proposal};
        render('Qwen 4 preview. Review the changes before applying.');
        return;
      }
    }catch{
      if(task!==run)return;
      task=null;run.finished=true;
      if(dialog.open)render('Qwen 4 is unavailable or busy. You can still choose settings manually.');
    }finally{
      if(run.finished&&dialog.open&&dialog.scrollHeight>dialog.clientHeight){
        footer.scrollIntoView({block:'end'});
      }
    }
  };
  open.onclick=shortcut.onclick=()=>{
    if(dialog.open||state.approval||$('shell').hidden||document.querySelector('dialog:modal'))return;
    // Closing mobile navigation restores the workspace. Let Escape return
    // keyboard focus to the menu toggle instead of a hidden sidebar button.
    if($('sidebar').classList.contains('open')){
      setWorkspaceMenu(false);
      $('menu').focus();
    }
    cancel();draft={...current};input.value='';
    render('Changes apply to this browser only.');
    dialog.showModal();dialog.scrollTop=0;
  };
  dialog.onclose=()=>{if(!dialog.open){cancel();input.value='';}};
  new MutationObserver(()=>{
    if(dialog.open&&!$('approval').hidden)dialog.close();
  }).observe($('approval'),{attributes:true,attributeFilter:['hidden']});
})();
