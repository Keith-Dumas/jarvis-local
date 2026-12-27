'use strict';
// Preview is inert local text. Only a user action may prepare a path-only chat draft.
function openBuildShelf(paths=[]){
  if(!state.token || $('build-shelf'))return;
  const selected=new Set(paths);
  const pageSize=12;
  const dates=new Intl.DateTimeFormat(undefined,{month:'short',day:'numeric',year:'numeric'});
  const times=new Intl.DateTimeFormat(undefined,{dateStyle:'medium',timeStyle:'short'});
  const dialog=node('dialog');
  dialog.id='build-shelf';
  const heading=node('h2','My builds');
  heading.id='build-shelf-heading';
  dialog.setAttribute('aria-labelledby',heading.id);
  dialog.onclose=()=>dialog.remove();
  function button(text,onClick,icon){
    const el=node('button',text,'quiet');
    el.type='button';
    el.onclick=onClick;
    if(icon)el.prepend(uiIcon(icon,16));
    return el;
  }
  const header=node('header');
  const back=button('Back',backToList);
  back.hidden=true;
  const refresh=button('Refresh',load,'refresh');
  const close=button('Close',()=>dialog.close());
  header.append(back,heading,refresh,close);
  const summary=node('div','Loading workspace…','muted');
  const search=node('input');
  search.type='search';
  search.placeholder='Find files or symbols';
  search.setAttribute('aria-label',search.placeholder);
  search.autocomplete='off';
  search.hidden=true;
  const language=node('select');
  language.setAttribute('aria-label','Filter files by language');
  language.onchange=()=>{resetSearch();render();};
  const findCode=button('Search code',searchCode);
  findCode.hidden=true;
  findCode.title='Search all listed Python, Rust, JavaScript and TypeScript files for definitions and imports. Leave blank for an overview.';
  const filters=node('div',undefined,'shelf-search');
  filters.hidden=true;
  filters.append(search,language,findCode);
  let request=0, mapped=false;
  search.oninput=()=>{resetSearch();render();};
  search.onkeydown=event=>{
    if(event.key==='Enter'&&!event.isComposing&&!findCode.hidden){
      event.preventDefault();
      if(!mapped)void searchCode();
    }
  };
  const info=node('p','','shelf-info');
  info.setAttribute('role','status');
  const list=node('div',undefined,'shelf-list');
  const detail=node('section',undefined,'shelf-detail');
  detail.hidden=true;
  const tip=node('p','Checks cover one file. Review the code before running it.','muted');
  dialog.append(header,summary,filters,info,list,detail,tip);
  document.body.append(dialog);
  dialog.showModal();
  close.focus({preventScroll:true});
  let data=null,selection=null,visible=[],shown=0;
  const byId=new Map(), cards=new Map();
  dialog.oncancel=event=>{
    if(selection){event.preventDefault();backToList();}
  };
  void load();

  async function load(){
    if(refresh.disabled)return;
    resetSearch();
    list.replaceChildren();
    cards.clear();
    byId.clear();
    visible=[];
    refresh.disabled=true;
    findCode.disabled=true;
    search.disabled=language.disabled=true;
    info.textContent='Checking workspace files…';
    try{
      data=await api('builds');
      if(!dialog.open||!state.token)return;
      summary.replaceChildren('Workspace ',node('code',data.workspace));
      if(selected.size){
        data.builds.sort((a,b)=>Number(selected.has(b.entry))-Number(selected.has(a.entry)));
        // An old receipt can include a README, a moved file or a source
        // outside the scan limit. Keep the original path available as text.
        const missing=new Set(selected);
        for(const item of data.builds)missing.delete(item.entry);
        if(missing.size){
          const note=node('details',undefined,'shelf-unlisted');
          note.append(node('summary',missing.size+(missing.size===1?' saved path outside this list':' saved paths outside this list')),
            node('p','These files may have moved or be outside the supported file types or scan limit.'));
          for(const path of missing)note.append(node('code',JSON.stringify(path)));
          summary.append(note);
        }
      }
      const types=new Set();
      for(const item of data.builds){
        types.add(item.language);
        item.searchText=[item.name,item.entry,item.language].join(' ').toLowerCase();
        byId.set(item.id,item);
      }
      const priorType=language.value;
      language.replaceChildren(new Option('All languages',''));
      for(const type of [...types].sort())language.add(new Option(type,type));
      if(types.has(priorType))language.value=priorType;
      language.hidden=types.size<2;
      search.hidden=!data.builds.length;
      if(search.hidden)search.value='';
      findCode.hidden=!data.builds.some(x=>['Python','Rust','JavaScript','TypeScript'].includes(x.language));
      filters.hidden=search.hidden;
      render();
    }catch(error){
      list.replaceChildren();
      data=null;
      summary.textContent='Workspace unavailable';
      filters.hidden=search.hidden=true;
      info.textContent=error.message;
    }finally{
      refresh.disabled=findCode.disabled=search.disabled=language.disabled=false;
    }
  }
  function resetSearch(){
    ++request;
    mapped=false;
    findCode.disabled=false;
    language.disabled=false;
    findCode.textContent='Search code';
  }
  async function searchCode(){
    if(selection||!data||!state.token||refresh.disabled||findCode.disabled)return;
    if(mapped){resetSearch();search.value=language.value='';render();search.focus();return;}
    const query=search.value.trim();
    if(query.length>120){info.textContent='Use up to 120 characters for code search.';return;}
    const serial=++request;
    const active=()=>dialog.open&&!!state.token&&serial===request&&!selection;
    findCode.disabled=true;
    info.textContent='Looking for definitions and imports across the workspace…';
    try{
      const result=await api('builds/map',{query});
      if(!active())return;
      mapped=true;
      language.value='';
      language.disabled=true;
      findCode.textContent='All files';
      list.replaceChildren();
      let matches=0;
      for(const match of result.files){
        const item=byId.get(match.id);
        if(!item||item.entry!==match.path)continue;
        list.append(card(item,match));
        ++matches;
      }
      info.textContent=(result.limited?'Partial results. ':'')+
        (matches<result.files.length?'Files changed. Choose Refresh. ':
        matches?'Showing '+matches+' of '+result.scanned+' source files. ':'No code matches. ')+
        'Python, Rust, JavaScript and TypeScript · Definitions and imports only.';
      list.scrollTop=0;
    }catch(error){if(active())info.textContent=error.message;}
    finally{if(serial===request)findCode.disabled=false;}
  }
  function handoff(open){
    if(!dialog.open||!state.token||state.approval)return;
    if($('agent-builder')?.open && state.busy){
      info.textContent='Finish the current build before switching tools.';
      return;
    }
    dialog.close();
    dockShelfTools();
    open();
  }
  function render(){
    if(!data||selection)return;
    const query=search.value.trim().toLowerCase();
    const terms=query.split(/\s+/);
    const type=language.value;
    const items=data.builds.filter(item=>(!type||type===item.language)&&terms.every(t=>item.searchText.includes(t)));
    // Identical visible results need no DOM work, including on a broad prefix.
    const same=items.length&&items.length===visible.length&&items.every((entry,i)=>entry===visible[i])&&
      list.firstElementChild===cards.get(items[0].id);
    visible=items;
    if(!same){
      list.replaceChildren();
      list.scrollTop=0;
      shown=0;
    }
    if(!items.length){
      info.textContent=(data.limited?'Showing a limited selection. ':'')+
        (selected.size&&!query&&!type?'No matching files found. Check the workspace path above.':'');
      const filtering=query||type;
      const empty=node('section',undefined,'shelf-empty');
      empty.append(uiIcon('projects',26),node('h3',filtering?'No matching builds':selected.size?'No supported files found':'No builds here yet'),
        node('p',filtering?(findCode.hidden?'Try another name or language.':'Choose Search code to look for definitions and imports.'):
          selected.size?'Expand the saved paths above to find your files.':'Describe a project and choose Build here. Saved files will appear here.','muted'));
      if(filtering)empty.append(button('Clear filters',()=>{search.value=language.value='';render();search.focus();}));
      if(!filtering&&!selected.size){
        const create=button('Build software',()=>handoff(()=>$('home-build').click()),'projects');
        create.className='primary';
        empty.append(create);
      }
      list.append(empty);
      return;
    }
    if(same)updateCount();
    else more();
  }
  function updateCount(){
    const total=visible.length;
    const count=visible.filter(item=>selected.has(item.entry)).length;
    const order=selected.size&&count?count+' from this reply first · Current versions':'Recently edited first';
    info.textContent=(data.limited?'Limited selection · ':'')+(shown<total?shown+' of ':'')+
      total+' file'+(total===1?'':'s')+' · '+order;
  }
  function more(trigger){
    const fragment=document.createDocumentFragment();
    const end=Math.min(visible.length,shown+pageSize);
    for(;shown<end;shown++){
      const item=visible[shown];
      if(!cards.has(item.id))cards.set(item.id,card(item));
      fragment.append(cards.get(item.id));
    }
    const first=fragment.firstElementChild;
    if(shown<visible.length){
      const increment=Math.min(visible.length-shown,pageSize);
      const next=button('Show '+increment+' more '+(increment===1?'file':'files'),()=>more(next));
      next.classList.add('shelf-more');
      fragment.append(next);
    }
    if(trigger){
      trigger.replaceWith(fragment);
      first.querySelector('button').focus({preventScroll:true});
      first.scrollIntoView({block:'nearest'});
    }else list.append(fragment);
    updateCount();
  }
  function checkLabel(item,checked){
    const label=node('span',item.language==='Godot'?'Check in Godot':'No recent check','shelf-check');
    if(checked){
      const kind={compile:'Compile check',script:'Script',test:'Test runner'}[checked.kind];
      label.textContent=kind+(checked.kind==='compile'?(checked.success?' passed':' failed'):
        (checked.success?' exited successfully':' failed'));
      label.classList.add(checked.success?'passed':'failed');
      if(checked.success)label.prepend(uiIcon('check',15));
    }
    if(typeof item.manual_check==='boolean'){
      const manual=node('span',(item.language==='Python'?'Syntax':'Compile')+
        (item.manual_check?' passed':' failed')+' · this session',
        'shelf-check '+(item.manual_check?'passed':'failed'));
      if(!checked)return manual;
      const both=node('span',undefined,'shelf-meta');
      both.append(label,manual);
      return both;
    }
    return label;
  }
  function backToList(){
    if(!selection)return;
    const {button,message,scroll}=selection;
    selection=null;
    heading.textContent='My builds';
    back.hidden=detail.hidden=true;
    summary.hidden=filters.hidden=list.hidden=tip.hidden=refresh.hidden=false;
    detail.replaceChildren();
    info.textContent=message;
    list.scrollTop=scroll;
    button.focus({preventScroll:true});
  }
  async function previewSource(item,opener,lineNumber=0){
    if(!state.token||selection||refresh.disabled||findCode.disabled)return;
    const view={button:opener,message:info.textContent,scroll:list.scrollTop};
    selection=view;
    heading.textContent='Source preview';
    summary.hidden=filters.hidden=list.hidden=tip.hidden=refresh.hidden=true;
    back.hidden=detail.hidden=false;
    detail.replaceChildren(node('code',item.entry,'shelf-path'));
    info.textContent='Opening local text…';
    dialog.scrollTop=0;
    back.focus({preventScroll:true});
    const current=()=>dialog.open&&selection===view&&!!state.token;
    const read=async endpoint=>{
      const result=await api(endpoint,{id:item.id});
      if(result.id!==item.id||result.entry!==item.entry)throw Error('Refresh My builds before continuing.');
      return result;
    };
    function unavailable(error){
      if(!current())return;
      detail.replaceChildren(node('code',item.entry,'shelf-path'));
      info.textContent=error.message;
      detail.append(button('Refresh My builds',()=>{backToList();void load();},'refresh'));
      back.focus({preventScroll:true});
    }
    try{
      const source=await read('builds/preview');
      if(!current())return;
      const count=source.lines.length;
      const size=count+' line'+(count===1?'':'s');
      info.textContent=item.language+' · '+(source.truncated?'Partial preview · First '+size:size)+' · Read only';
      const meta=node('div',undefined,'shelf-meta');
      function showChecks(manual){
        item.manual_check=manual;
        item.check=source.check;
        const text=item.language==='Godot'?'Project settings only. Open Godot to check the game.':
          source.check||typeof manual==='boolean'?'Results cover the matching file only.':'No matching completed check was found for this version.';
        meta.replaceChildren(checkLabel(item,item.check),node('span',text,'muted'));
        for(const row of new Set([opener.closest('article'),cards.get(item.id)])){
          const previous=row?.querySelector('.shelf-result');
          if(previous)previous.replaceChildren(checkLabel(item,item.check));
        }
      }
      showChecks(source.manual_check);
      const code=node('ol',undefined,'shelf-lines');
      code.setAttribute('aria-label','Source lines for '+item.entry);
      code.tabIndex=0;
      for(const line of source.lines)code.append(node('li',line));
      detail.append(meta,count?code:node('p','This file is empty.','muted'));
      if(lineNumber&&lineNumber<=count){
        const match=code.children[lineNumber-1];
        match.setAttribute('aria-current','true');
        match.scrollIntoView({block:'center'});
        info.textContent+=' · Line '+lineNumber;
      }else if(lineNumber)info.textContent+=' · See line '+lineNumber+' in your editor';
      if(source.truncated)detail.append(node('p','Preview limited to 240 lines or 32 KiB. Open the file in your editor to read more.','muted'));
      if(state.readOnlyTools){
        detail.append(node('p','Workspace writes are disabled in read-only mode.','muted'));
        return;
      }
      if(typeof mountBuildCheck==='function'){
        const container=node('div',undefined,'shelf-checks');
        detail.append(container);
        mountBuildCheck(container,item,showChecks);
      }
      const actions=node('div',undefined,'shelf-next');
      const hint=node('p','Start a new personal chat with just the file path. Add your change before sending.','muted');
      const next=button('Continue in chat',async()=>{
        if(!current()||next.disabled)return;
        next.disabled=true;
        info.textContent='Checking for changes…';
        try{
          // Reconfirm the file after the user finishes reading. Never forward source text.
          const latest=await read('builds/confirm');
          if(!current())return;
          const error=continueShelfBuild(latest.entry);
          if(error){info.textContent=error;next.disabled=false;return;}
          dialog.close();
          $('prompt').focus();
        }catch(error){unavailable(error);}
      });
      next.className='primary';
      actions.append(hint,next);
      detail.append(actions);
    }catch(error){unavailable(error);}
  }
  function card(item,match){
    const path=data.workspace.replace(/\/$/,'')+'/'+item.entry;
    const row=node('article');
    const title=node('div',undefined,'shelf-title');
    const type=node('span',item.language,'shelf-language');
    type.dataset.language=item.language;
    const name=node('h3',item.name);
    const stamp=new Date(item.modified);
    const edited=node('time',dates.format(stamp));
    edited.title=times.format(stamp);
    title.append(type,name,edited);
    const file=node('code',item.entry);
    file.title=path;
    const actions=node('div',undefined,'shelf-actions');
    const label=node('span',undefined,'shelf-result');
    label.append(checkLabel(item,item.check));
    const preview=button('Preview source',()=>previewSource(item,preview));
    const copy=button('Copy path',async()=>{
      try{
        await navigator.clipboard.writeText(path);
        info.textContent='Copied the path for '+item.name+'.';
      }catch(_){
        file.textContent=path;
        const range=document.createRange();
        range.selectNodeContents(file);
        const selection=window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        info.textContent='Path selected. Use the copy command on your device.';
      }
    });
    const show=button('Show in folder',async()=>{
      if(show.disabled||!state.token)return;
      show.disabled=true;
      try{
        await api('builds/reveal',{id:item.id});
        info.textContent='Asked the desktop to show '+item.name+'.';
      }catch(error){
        info.textContent=error.message;
      }finally{show.disabled=false;}
    },'projects');
    show.hidden=!data.reveal;
    actions.append(label,preview,copy,show);
    const how=node('p',undefined,'muted');
    if(/^Mod-[a-z][a-z0-9_]{1,63}-[a-f0-9]{8}\/PrivateMod\.java$/.test(item.entry)){
      name.textContent=item.entry.split('/')[0].slice(4,-9).replaceAll('_',' ');
      const edit=button('Edit mod',()=>{
        handoff(()=>window.openModWorkshop(item.entry.split('/')[0]));
      },'projects');
      edit.className='primary shelf-edit-mod';label.replaceWith(edit);
      how.textContent='Edit recipes and rebuild a copy. Show in folder opens the JAR and source.';
    }else if(/^Dusk-Grove-[0-9a-f]{8}\/Grove\.obj$/.test(item.entry)){
      const edit=button('Export 3D model',()=>{
        handoff(()=>window.openSceneExport(item.entry.split('/')[0]));
      },'projects');
      edit.className='primary';label.replaceWith(edit);
      how.textContent='Export from Grove.blend or the OBJ mesh. Each export saves a fresh file.';
    }else if(['GLB model','STL model'].includes(item.language)){
      label.remove();preview.remove();
      how.textContent=item.language==='GLB model'?'Open this model in a game engine or 3D viewer.':'Check the size and mesh in your slicer before printing.';
    }else if(item.language==='AI app'){
      const launch=button('Open app',()=>openAIApp({id:item.id,onSaved:load}),'projects');
      launch.className='primary';
      launch.setAttribute('aria-haspopup','dialog');
      label.replaceWith(launch);
      how.textContent='Open inside JARVIS. Choose an action to send your inputs to a model.';
    }else if(item.language==='Godot'){
      how.append('If you trust this project, choose Import in Godot 4 and select ',
        node('code','project.godot'),'. Open the project and press ',node('kbd','F5'),' to play.');
    }else if(item.language==='HTML')how.textContent='Open the HTML file in a browser.';
    else if(item.language==='3D mesh')how.textContent='Open Blender and choose File → Import → Wavefront (.obj). For the starter scene, open Grove.blend in this folder.';
    else if(item.entry.endsWith('/HelloMod.java'))how.textContent='Edit this file, then follow README.md in the same folder to rebuild the Fabric mod.';
    else if(item.language==='Python')how.textContent='Open the script in your editor and choose Run with Python 3.';
    else if(item.binary){
      how.append('A program named ',node('code',item.binary),' is in this folder. Check it separately. To run a trusted program, drag it into a terminal and press Enter.');
    }else if(item.language==='Rust')how.textContent='Build this source in a Rust editor to run it. JARVIS compile checks discard the binary.';
    else how.textContent='Open in an editor to review the source. Use the project’s own tools to run it.';
    if(selected.has(item.entry)){
      row.classList.add('shelf-saved');
      title.prepend(node('strong','From this reply','shelf-match'));
    }
    row.append(title,file);
    if(match){
      const labels=node('div',undefined,'shelf-symbols');
      for(const [name,group] of [['Definition',match.symbols],['Import',match.imports]]){
        for(const point of group){
          const jump=button(point.name+' · L'+point.line,()=>previewSource(item,jump,point.line));
          jump.title=name+' · Line '+point.line;
          jump.setAttribute('aria-label',name+' '+point.name+' at line '+point.line);
          jump.dataset.kind=name;
          labels.append(jump);
        }
      }
      if(labels.childElementCount)row.append(labels);
    }
    if(item.language==='Godot'||item.binary)row.append(how);
    else file.title+='\n'+how.textContent;
    row.append(actions);
    return row;
  }
}
