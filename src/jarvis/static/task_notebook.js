'use strict';
// Private bookmarks are loaded only while the user opens this dialog.
// Only the prompt may return to Agents, through its existing assisted-draft path.
function mountTaskNotebook({container,prompt,busy,answer,restore}){
  function button(text,onclick,style='quiet'){
    const el=node('button',text,style);
    el.type='button';
    el.onclick=onclick;
    return el;
  }
  const save=button('Save task',openSave,'agent-link');
  const browse=button('Saved tasks',openList,'agent-link');
  save.id='agent-save-task';
  browse.id='agent-saved-tasks';
  save.disabled=true;
  save.title='Keep this draft on this laptop';
  for(const el of [save,browse])el.setAttribute('aria-haspopup','dialog');
  container.append(save,browse);

  function sync(length=Array.from(prompt.value).length){
    save.disabled=busy()||!prompt.value.trim()||length>12000;
    browse.disabled=busy();
  }
  function panel(title){
    const dialog=node('dialog');
    dialog.id='task-notebook';
    dialog.setAttribute('aria-labelledby','task-notebook-title');
    const heading=node('h2',title);
    heading.id='task-notebook-title';
    const top=node('header');
    top.append(heading,button('Close',()=>dialog.close()));
    const info=node('p','','notebook-info');
    info.setAttribute('role','status');
    const body=node('div',undefined,'notebook-body');
    dialog.append(top,info,body);
    document.body.append(dialog);
    const close=()=>dialog.close();
    window.addEventListener('pagehide',close);
    dialog.onclose=()=>{
      window.removeEventListener('pagehide',close);
      dialog.remove();
    };
    dialog.showModal();
    return {dialog,info,body};
  }
  function detail(label,text){
    const block=node('details');
    block.append(node('summary',label),node('pre',text));
    return block;
  }
  function openSave(){
    if(!state.token||save.disabled||busy()||$('task-notebook'))return;
    const draft=prompt.value;
    const reply=answer()||'';
    const {dialog,body,info}=panel('Save task');
    const title=node('input');
    title.spellcheck=false;
    title.id='agent-task-title';
    title.autocomplete='off';
    title.placeholder='Give this task a name';
    title.required=true;
    title.maxLength=100;
    title.value=Array.from(draft.trim().split(/\r?\n/)[0].replace(/\s+/g,' ')).slice(0,65).join('');
    const name=node('label','Project or task title');
    name.htmlFor=title.id;
    const include=node('input');
    include.type='checkbox';
    include.autocomplete='off';
    include.checked=false;
    const includeLabel=node('label',undefined,'notebook-include');
    includeLabel.append(include,node('span','Include the final answer for reference'));
    const form=node('form');
    form.autocomplete='off';
    form.append(name,title,detail('Review task text',draft));
    if(reply){
      if(Array.from(reply).length<=32768){
        form.append(includeLabel,detail('Review final answer',reply));
      }else{
        form.append(node('p','This answer exceeds 32,768 characters. You can still save the task.','muted'));
      }
    }
    form.append(node('p','Saved on this laptop in a private file. Remove passwords, keys and sensitive text before saving. Devices and permissions stay out of the saved task.','muted'));
    const submit=node('button','Save on laptop','primary');
    submit.type='submit';
    form.append(submit);
    body.append(form);
    title.focus();title.select();
    form.onsubmit=async e=>{
      e.preventDefault();
      if(!state.token||!dialog.open||submit.disabled)return;
      if(!title.value.trim()){info.textContent='Enter a title.';title.focus();return;}
      if(busy()||draft!==prompt.value||include.checked&&answer()!==reply){
        info.textContent='The task changed. Close this window and reopen Save task.';return;
      }
      submit.disabled=true;
      info.textContent='Saving…';
      try{
        await api('task-notebook',{title:title.value.trim(),prompt:draft,answer:include.checked?reply:''});
        if(!dialog.open||!state.token)return;
        info.textContent='Saved on this laptop. Find it under Saved tasks.';
        body.replaceChildren(button('Done',()=>dialog.close(),'primary'));
        body.firstChild.focus();
      }catch(error){
        info.textContent=error.message;
        submit.disabled=false;
      }
    };
  }
  async function openList(){
    if(!state.token||busy()||$('task-notebook'))return;
    const {dialog,body,info}=panel('Saved tasks');
    info.textContent='Loading saved tasks…';
    let records;
    try{records=await api('task-notebook');}
    catch(error){info.textContent=error.message;return;}
    if(!dialog.open||!state.token)return;
    const search=node('input');
    search.type='search';
    search.spellcheck=false;
    search.id='agent-saved-search';
    search.placeholder='Search titles, prompts and answers';
    search.setAttribute('aria-label',search.placeholder);
    search.autocomplete='off';
    search.oninput=render;
    const list=node('div',undefined,'notebook-list');
    body.append(search,list);
    function render(){
      const term=search.value.trim().toLowerCase();
      const rows=records.items.filter(row=>!term||[row.title,row.prompt,row.answer].some(value=>value.toLowerCase().includes(term)));
      info.textContent=term?rows.length+' matching • '+records.items.length+' saved':records.items.length+' of '+records.limit+' saved on this laptop';
      list.replaceChildren();
      if(!rows.length){
        list.append(node('p',term?'No matching tasks. Try another word.':'Choose Save task beside your draft to keep it here.','muted'));
      }
      for(const row of rows){
        const card=node('article');
        const date=node('time',new Date(row.saved).toLocaleString(),'muted');
        date.dateTime=row.saved;
        const title=node('h3',row.title);
        const excerpt=Array.from(row.prompt.trim().slice(0,292));
        card.append(title,date,node('p',excerpt.slice(0,145).join('')+(excerpt.length>145?'…':'')));
        const full=detail('Full task',row.prompt);
        const request=full.querySelector('pre');
        const hint=node('p','Restored drafts can’t start builds. Review the text, then type or paste only your own instructions into an empty Agents editor.','muted notebook-build-hint');
        const select=button('Select request text',()=>{
          if(!state.token||!dialog.open||!full.open)return;
          const selection=window.getSelection();
          if(!selection){info.textContent='Select the request text manually.';return;}
          selection.selectAllChildren(request);
          info.textContent='Request selected. Use Copy if you want it on your clipboard.';
        });
        full.append(hint,select);
        card.append(full);
        if(row.answer)card.append(detail('Saved answer',row.answer));
        const actions=node('div',undefined,'notebook-actions');
        const load=button('Restore draft',()=>{
          if(!state.token||!dialog.open)return;
          if(busy()){info.textContent='Finish your current task first.';return;}
          if(prompt.value&&prompt.value!==row.prompt&&!window.confirm('Replace the current draft with this saved task? Any unsaved changes to the draft will be lost.'))return;
          dialog.close();
          restore(row.prompt);
        },'primary');
        const remove=button('Delete',async()=>{
          if(!state.token||!dialog.open||remove.disabled)return;
          if(!window.confirm('Delete “'+row.title+'” from Saved tasks? This removes its saved text permanently.'))return;
          remove.disabled=load.disabled=true;
          try{
            await api('task-notebook/delete',{id:row.id,confirm:true});
            if(!dialog.open||!state.token)return;
            records.items=records.items.filter(x=>x.id!==row.id);
            render();
            info.textContent='Task deleted. '+info.textContent;
            search.focus();
          }catch(error){
            info.textContent=error.message;
            remove.disabled=load.disabled=false;
          }
        },'quiet notebook-remove');
        actions.append(load,remove);
        card.append(actions);
        list.append(card);
      }
    }
    render();
    search.focus();
  }
  return {sync};
}
