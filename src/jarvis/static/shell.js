'use strict';
// Navigation owns visibility only. Workflow DOM, drafts and approval state stay
// with their original controllers; no private content is copied or stored here.
const workspaceViews=['home','chat','agents','compute','library','projects','security','memory','learning','activity','settings'];
let workspaceView='home';
let workspaceReady=false;
let sourcesVisible=false;
let homeRequest=0;
const workspaceNav=node('nav',undefined,'workspace-nav');
workspaceNav.id='workspace-nav';workspaceNav.setAttribute('aria-label','Workspace');
const workspaceButtons=new Map();
const existingTabs=new Map(Array.from(document.querySelectorAll('[data-tab]')).map(button=>[button.dataset.tab,button]));
const navAdapters={library:'imports',memory:'memory',activity:'activity'};
const closeMenu=node('button','Close navigation','quiet mobile');closeMenu.id='close-menu';
$('sidebar').insertBefore(closeMenu,$('sidebar').firstChild);
$('new-chat').after(workspaceNav);
$('new-chat').replaceChildren(uiIcon('plus'),node('span','New conversation'));
$('menu').replaceChildren(uiIcon('menu',21));
$('lock').prepend(uiIcon('lock',15));
$('send').replaceChildren(uiIcon('up',21));
conversationFind.setAttribute('aria-label','Find chats');
conversationFind.replaceChildren(uiIcon('search',17));
for(const mark of document.querySelectorAll('.mark'))mark.replaceChildren(uiIcon('logo',30));
document.querySelector('.brand').onclick=event=>{
  if(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey)return;
  event.preventDefault();
  selectWorkspace('home');
};
for(const view of workspaceViews){
  const button=view==='home'?openHome:navAdapters[view]?existingTabs.get(navAdapters[view]):node('button');
  button.textContent=view[0].toUpperCase()+view.slice(1);
  button.prepend(uiIcon(view,19));
  button.className='workspace-link';button.type='button';button.dataset.view=view;
  button.removeAttribute('role');button.removeAttribute('aria-selected');
  button.onclick=()=>selectWorkspace(view);
  workspaceButtons.set(view,button);
}
// Keep everyday destinations in view. All other routes remain searchable,
// and an active route expands its group when opened from Home or history.
const workspaceMore=node('button',undefined,'nav-expander');
workspaceMore.id='workspace-more';
workspaceMore.type='button';
workspaceMore.setAttribute('aria-controls','workspace-secondary');
workspaceMore.setAttribute('aria-expanded','false');
workspaceMore.append(uiIcon('more',19),node('span','More tools'),uiIcon('next',15));
const secondaryNav=node('div');
secondaryNav.id='workspace-secondary';
secondaryNav.hidden=true;
function showMoreTools(open){
  secondaryNav.hidden=!open;
  workspaceMore.setAttribute('aria-expanded',String(open));
  if(!open)workspaceNav.scrollTop=0;
  else if(workspaceNav.scrollHeight>workspaceNav.clientHeight){
    // Bring the expanded list into view without moving the surrounding page.
    workspaceNav.scrollTop+=workspaceMore.getBoundingClientRect().top-workspaceNav.getBoundingClientRect().top;
  }
}
workspaceMore.onclick=()=>showMoreTools(secondaryNav.hidden);
workspaceNav.append(...['home','chat','agents','library','settings'].map(view=>workspaceButtons.get(view)),
  workspaceMore,secondaryNav);
for(const [id,title,views] of [
  ['data','Projects and data',['projects','memory','learning']],
  ['system','System',['compute','security','activity']]
]){
  const group=node('div',undefined,'nav-group nav-'+id);
  group.setAttribute('role','group');
  group.setAttribute('aria-label',title);
  group.append(node('div',title,'section-label'));
  for(const view of views)group.append(workspaceButtons.get(view));
  secondaryNav.append(group);
}
// A shortcut selects the actual destination. It can never submit a form.
const directLinks=node('div',undefined,'direct-links');
directLinks.setAttribute('role','group');
directLinks.id='direct-links';
directLinks.setAttribute('aria-label','Quick access');
const directHeading=node('div','QUICK ACCESS','section-label');
directLinks.append(directHeading);
for(const [title,icon,view,section,description] of [
  ['Inbox','inbox','library','imports','Import files and check their progress'],
  ['Models','logo','settings','models','Choose a language model'],
  ['Tokens','activity','settings','tokens','Set context and reply limits'],
  ['Tools','settings','settings','tools','See what the model can do']
]){
  const item=node('button',undefined,'direct-link');
  item.type='button';
  item.id='go-'+section;
  item.title=description;
  item.setAttribute('aria-label','Open '+title+' · '+description);
  item.dataset.workspace=view;
  item.dataset.section=section;
  item.append(uiIcon(icon,16),node('span',title));
  item.onclick=()=>selectWorkspaceSection(view,section);
  directLinks.append(item);
}
secondaryNav.append(directLinks);
function showDestination(){
  for(const item of directLinks.querySelectorAll('button')){
    item.classList.toggle('current',item.dataset.workspace===workspaceView &&
      workspaceSections[workspaceView]?.selected===item.dataset.section);
  }
}
const conversationLabel=$('sidebar').querySelector(':scope > .section-label');
conversationLabel.id='conversation-label';
// Move each panel once. Navigation never replaces an editor or its review token.
$('library-view').append($('imports'));
$('memory-view').append($('memory'));
$('activity-view').append($('activity'));
$('imports').hidden=false;$('memory').hidden=false;$('activity').hidden=false;
for(const panel of [$('imports'),$('memory'),$('activity')])panel.classList.add('workspace-panel');
$('home-view').append(homeDialog);homeDialog.classList.add('home-workspace');
homeDialog.addEventListener('close',()=>{if(workspaceView==='home')selectWorkspace('chat',{focus:false});});

function workspaceAction(label,fn){const button=node('button',label,'quiet');button.type='button';button.onclick=safely(fn);return button;}
// Controllers retain their original nodes and drafts in dedicated subviews.
const workspaceSections={};
const sectionCategories={
  library:[
    ['browse','Browse',['search','notes']],
    ['inbox','Inbox and files',['imports','organizer','images']],
    ['people','People',['people','instagram']]
  ],
  settings:[
    ['system','System',['runtime','recovery']],
    ['ai','Models and tools',['models','tokens','tools']],
    ['devices','Devices',['computers','phone']]
  ]
};
function addSectionPicker(view,bar,group){
  const categories=sectionCategories[view];
  if(!categories)return;
  const wrap=node('div',undefined,'section-navigation');
  const picker=node('select');
  picker.id=view+'-category';
  picker.setAttribute('aria-label',view[0].toUpperCase()+view.slice(1)+' group');
  picker.setAttribute('aria-controls',bar.id);
  // Returning to a category restores its last section without resetting a
  // draft. Explicit links, history and Quick find select their exact target.
  const choices=new Map();
  group.categories=new Map();
  group.picker=picker;
  for(const [value,label,members] of categories){
    picker.add(new Option(label,value));
    const item={value,last:members[0]};
    choices.set(value,item);
    for(const id of members){
      group.categories.set(id,item);
      group.buttons.get(id).dataset.category=value;
    }
  }
  picker.onchange=()=>{
    if(!selectWorkspaceSection(view,choices.get(picker.value).last,{focus:false})){
      picker.value=group.categories.get(group.selected).value;
    }
  };
  bar.before(wrap);
  wrap.append(picker,bar);
}
function createWorkspaceSections(view,items){
  const bar=$(view+'-tools');bar.classList.add('workspace-subnav');bar.setAttribute('role','tablist');bar.setAttribute('aria-label',view[0].toUpperCase()+view.slice(1)+' sections');
  const group={selected:items[0][0],panels:new Map(),buttons:new Map()};workspaceSections[view]=group;
  for(const [id,label,existing] of items){
    const button=existing||node('button');button.textContent=label;button.type='button';button.className='quiet';button.id=existing?.id||view+'-tab-'+id;button.setAttribute('role','tab');button.setAttribute('aria-controls',view+'-section-'+id);
    const panel=node('section',undefined,'workspace-section');panel.id=view+'-section-'+id;panel.setAttribute('role','tabpanel');panel.setAttribute('aria-labelledby',button.id);
    group.buttons.set(id,button);group.panels.set(id,panel);bar.append(button);$(view+'-view').append(panel);
    button.onclick=()=>selectWorkspaceSection(view,id);
    button.onkeydown=event=>{const keys=Array.from(group.buttons.keys());let index=keys.indexOf(id);if(event.key==='ArrowRight')index=(index+1)%keys.length;else if(event.key==='ArrowLeft')index=(index+keys.length-1)%keys.length;else if(event.key==='Home')index=0;else if(event.key==='End')index=keys.length-1;else return;event.preventDefault();if(selectWorkspaceSection(view,keys[index],{focus:false}))group.buttons.get(keys[index]).focus();};
  }
  addSectionPicker(view,bar,group);
  syncWorkspaceSections(view);return group.panels;
}
function syncWorkspaceSections(view){
  const group=workspaceSections[view];
  const category=group.categories?.get(group.selected);
  if(category){
    category.last=group.selected;
    group.picker.value=category.value;
  }
  for(const [id,panel] of group.panels){
    panel.hidden=id!==group.selected;
    const button=group.buttons.get(id);
    button.hidden=!!category&&group.categories.get(id)!==category;
    button.setAttribute('aria-selected',String(id===group.selected));
    button.tabIndex=id===group.selected?0:-1;
  }
}
function refreshWorkspaceSection(view){
  const section=workspaceSections[view]?.selected;
  if(view==='library'){
    if(section==='search'){
      // Both selectors show the same projects and own independent selections.
      const projects=api('projects/list');
      return Promise.all([loadProjectChoices(projects),loadRecordProjects(projects),refreshImports()])
        .then(()=>updateKnowledgeFilters());
    }
    if(section==='imports')return refreshImports();
    if(section==='organizer')return inboxOrganizer.open();
    if(section==='people')return window.refreshPeopleTimeline();
    if(section==='instagram')return instagramPeople.open();
    if(section==='images')return window.jarvisOcr.open(false);
    if(section==='notes')return refreshContinuity(true);
  }
  if(view==='memory'){
    if(section==='approved')return memories();
    if(section==='review')return Promise.all([refreshProposals(),inboxReview.refresh()]);
    if(section==='accounts')return Promise.all([refreshAuthors(),refreshContinuity(true)]);
    if(section==='history')return refreshContinuity(true);
  }
  if(view==='activity')return section==='audit'?audit():refreshContinuity(true);
  if(view==='settings'){if(section==='models')return refreshModelControls();if(section==='tokens')return refreshTokenSettings();if(section==='tools')return refreshToolCatalog();if(section==='runtime')return refreshRuntime();if(section==='computers'&&typeof refreshComputers==='function')return refreshComputers();if(section==='recovery')return refreshRecovery();}
  if(view==='projects')return window.jarvisProjects.open(false);
  return Promise.resolve();
}
function selectWorkspaceSection(view,id,{refresh=true,focus=true,historyEntry=true}={}){
  const group=workspaceSections[view];if(!group?.panels.has(id))return false;
  if(!selectWorkspace(view,{focus:false,refresh:false,historyEntry:false}))return false;
  if(group.selected!==id)$('workspace-view').scrollTop=0;
  group.selected=id;syncWorkspaceSections(view);showDestination();
  if(workspaceReady&&historyEntry&&(history.state?.jarvisView!==view||history.state?.section!==id)){
    history.pushState({jarvisView:view,section:id},'','/');
  }
  if(focus)group.buttons.get(id).focus({preventScroll:true});
  if(workspaceReady&&refresh)Promise.resolve(refreshWorkspaceSection(view)).catch(error=>notice(error.message));
  return true;
}
// One route from Home, chat setup and Quick find. Scroll the controls into
// view even on a short desktop where the inventory arrives after navigation.
window.openModelAdvice=function(){
  if(!selectWorkspaceSection('settings','models',{focus:false}))return;
  $('model-advisor').scrollIntoView({block:'start'});
  $('advisor-goal').focus({preventScroll:true});
};
function selectLibrarySection(id,options){return selectWorkspaceSection('library',id,options);}
function selectMemorySection(id,options){return selectWorkspaceSection('memory',id,options);}
function selectActivitySection(id,options){return selectWorkspaceSection('activity',id,options);}
const librarySections=createWorkspaceSections('library',[['search','Search',openContinuity],['imports','Imports'],['organizer','Inbox organizer'],['people','People & timeline'],['instagram','Instagram people'],['images','Images / PDFs',$('open-ocr')],['notes','Notes']]);
librarySections.get('search').append(node('h3','Find a message or document'),node('p','Search the text in your files or browse the records below. Choose Inbox and files to add more.','muted'),searchKnowledge,activeKnowledgeFilters,knowledgeResults,$('record-browser'));
$('record-browser').open=true;
librarySections.get('imports').append($('imports'));
librarySections.get('organizer').append(inboxOrganizer.panel);
librarySections.get('people').append($('people-timeline'));
librarySections.get('instagram').append(instagramPeople.panel);
librarySections.get('images').append(window.jarvisOcr.element);
librarySections.get('notes').append(summarySection);summarySection.open=true;
function workspaceIntro(view,title,description){
  const intro=node('div',undefined,'workspace-heading');
  intro.append(node('h2',title),node('p',description,'muted'));
  $(view+'-view').prepend(intro);
}
workspaceIntro('memory','Personal memory','Keep facts across chats. Check suggestions and identify your accounts before saving new memories.');
workspaceIntro('activity','Activity','Follow imports and indexing, pause background work or check which tools ran.');
const memorySections=createWorkspaceSections('memory',[['approved','Approved facts'],['review','Review queue'],['accounts','Accounts'],['history','History']]);
memorySections.get('approved').append($('memory'));$('memory').append(profileSection);profileSection.open=true;
$('memory').querySelector('h2').textContent='Save a fact';
$('memory').querySelector('p').textContent='Give a fact a short name so you can find it again. You can edit or remove it later.';
const factGuide=node('aside',undefined,'memory-next');
factGuide.append(uiIcon('memory',24),node('h3','Learn from your files'),
  node('p','First, confirm your sender names. Then review the facts JARVIS suggests. You decide what to keep.','muted'),
  workspaceAction('Identify my accounts',()=>selectMemorySection('accounts')),
  workspaceAction('See suggestions',()=>selectMemorySection('review')));
$('memory-form').after(factGuide);
const proposalHeading=$('proposal-status').previousElementSibling.previousElementSibling;
const proposalIntro=$('proposal-status').previousElementSibling;
memorySections.get('review').append(proposalHeading,proposalIntro,inboxReview.panel,$('proposal-status'),proposalSearch,proposalCount,$('import-proposals'),proposalPages);
memorySections.get('accounts').append(node('h3','Your imported accounts'),node('p','Confirm which sender is you. Review each suggested fact before saving it.','muted'),ownerAliasForm,$('account-matching'),identityList);$('account-matching').open=true;
memorySections.get('history').append(profileHistory);
if(typeof setupLibraryEntry==='function')setupLibraryEntry();
const activitySections=createWorkspaceSections('activity',[['jobs','Background jobs'],['audit','Tool audit']]);
const processingScope=node('p','','active-filters');processingScope.id='processing-scope';jobSection.insertBefore(processingScope,jobSection.children[1]);
function updateProcessingScope(){const scope=knowledgeScope();processingScope.textContent='Indexing and memory discovery use the Library search scope: '+(scope.query?'words “'+scope.query+'” · ':'')+(activeKnowledgeFilters.textContent.replace(/^Scope:\s*/i,'')||'whole library');}
jobSection.insertBefore(workspaceAction('Change search scope',()=>selectLibrarySection('search')),processingScope.nextSibling);
activitySections.get('jobs').append(jobSection);activitySections.get('audit').append($('activity'));
$('workspace-notice').after(continuityNotice);
continuity.remove();
function showKnowledge(section){
  if(section===profileSection)selectMemorySection('approved');else if(section===summarySection)selectLibrarySection('notes');else if(section===jobSection)selectActivitySection('jobs');else selectLibrarySection('search');
  return refreshContinuity(true).catch(error=>{continuityNotice.textContent=error.message;});
}
$('projects-view').querySelector('.adapter-card').remove();
$('projects-view').append(window.jarvisProjects.element);openProjects.remove();
const settingsSections=createWorkspaceSections('settings',[['runtime','Runtime'],['models','Models'],['tokens','Tokens'],['tools','Tools'],['computers','Computers'],['phone','iPhone'],['recovery','Recovery']]);
for(const [section,label,icon] of [['models','Choose model','compute'],['tokens','Token limits','activity'],['computers','Connect device','computers']]){
  const button=workspaceAction(label,()=>selectWorkspaceSection('settings',section));
  button.prepend(uiIcon(icon,16));
  button.dataset.target=section;
  $('settings-shortcuts').append(button);
}
settingsSections.get('phone').append(phonePanel);
settingsSections.get('computers').append(typeof computerPanel==='undefined'
  ? node('p','Computer setup is unavailable. Restart JARVIS and reload this window.') : computerPanel);
settingsSections.get('runtime').append(runtimePanel);settingsSections.get('models').append(modelsDialog);settingsSections.get('tokens').append(tokenSettings);settingsSections.get('tools').append(toolCatalog);settingsSections.get('recovery').append(recoveryPanel);$('settings-view').append($('settings-files'));openModels.remove();
// The source controller remains the canonical renderer in a shared detail area.
const sourceButton=existingTabs.get('evidence');
sourceButton.textContent='Sources';sourceButton.setAttribute('aria-label','Conversation sources');sourceButton.className='quiet';sourceButton.removeAttribute('role');sourceButton.removeAttribute('aria-selected');
sourceButton.onclick=()=>{if(state.busy){notice('Finish or stop the current turn before opening sources.','navigation');return;}if(selectWorkspace('chat',{focus:false})){sourcesVisible=true;syncWorkspace();$('context-close').focus();
  library().catch(error=>{if(sourcesVisible)notice(error.message);});}};
document.querySelector('#chat-view .header-actions').append(sourceButton);
// Keep the same controls and accessible names when the toolbar contracts.
for(const [action,icon] of [[sourceButton,'pages'],[$('open-agents'),'agents'],
    [$('rename'),'edit'],[$('delete-chat'),'remove'],[$('export'),'download'],
    [$('chat-inbox'),'inbox'],[$('chat-builds'),'projects'],[$('chat-web'),'web'],[$('chat-page'),'link']]){
  action.title ||= action.textContent;
  action.prepend(uiIcon(icon,17));
}
$('open-model-chat').title='Model Chat';
document.querySelector('.tabs').remove();
const contextClose=node('button','Close sources','quiet');contextClose.id='context-close';contextClose.onclick=()=>{sourcesVisible=false;syncWorkspace();sourceButton.focus();};
document.querySelector('.inspector-head').append(contextClose);
document.querySelector('.inspector').setAttribute('aria-label','Conversation sources');
const sourceInspector=document.querySelector('.inspector');
const sourcesSheet=node('dialog');sourcesSheet.className='detail-sheet sources-sheet';sourcesSheet.setAttribute('aria-label','Conversation sources');document.body.append(sourcesSheet);
sourcesSheet.addEventListener('cancel',event=>{event.preventDefault();sourcesVisible=false;syncWorkspace();sourceButton.focus();});
sourcesSheet.addEventListener('close',()=>{if(sourcesSheet.dataset.layoutClose){delete sourcesSheet.dataset.layoutClose;return;}sourcesVisible=false;syncWorkspace();sourceButton.focus();});
for(const dialog of [$('record-dialog'),evidenceDialog,briefDialog])dialog.classList.add('detail-sheet');

function setWorkspaceMenu(open){
  open=open&&matchMedia('(max-width:760px)').matches;
  $('sidebar').classList.toggle('open',open);$('menu').setAttribute('aria-expanded',String(open));
  document.querySelector('.workspace-shell').inert=open;
  if(open){$('sidebar').setAttribute('role','dialog');$('sidebar').setAttribute('aria-modal','true');$('sidebar').setAttribute('aria-label','Workspace navigation');}
  else{$('sidebar').removeAttribute('role');$('sidebar').removeAttribute('aria-modal');$('sidebar').removeAttribute('aria-label');}
  if(open)closeMenu.focus();
}
$('menu').onclick=()=>{if(state.busy){notice('Finish or stop the current turn before opening navigation.','navigation');return;}setWorkspaceMenu(!$('sidebar').classList.contains('open'));};
closeMenu.onclick=()=>{setWorkspaceMenu(false);$('menu').focus();};
document.addEventListener('keydown',event=>{
  if(event.key==='Tab'&&sourcesSheet.open){
    const controls=Array.from(sourcesSheet.querySelectorAll('button:not(:disabled),a[href],input:not(:disabled),textarea:not(:disabled),select:not(:disabled),summary')).filter(element=>element.checkVisibility());
    const first=controls[0],last=controls.at(-1);
    if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus();}
    else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus();}
  }
  if(event.key==='Tab'&&$('sidebar').classList.contains('open')){
    const buttons=Array.from($('sidebar').querySelectorAll('button:not(:disabled),a[href]')).filter(element=>element.checkVisibility());
    const first=buttons[0],last=buttons.at(-1);
    if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus();}
    else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus();}
  }
  if(event.key!=='Escape'||document.querySelector('dialog:modal'))return;
  if($('sidebar').classList.contains('open')){setWorkspaceMenu(false);$('menu').focus();event.preventDefault();}
  else if(sourcesVisible){sourcesVisible=false;syncWorkspace();sourceButton.focus();event.preventDefault();}
});
function syncWorkspace(){
  const previous=$('shell').dataset.view;
  $('shell').dataset.view=workspaceView;
  if(previous!==workspaceView)window.quickPower?.redraw();
  showDestination();
  const title=workspaceView[0].toUpperCase()+workspaceView.slice(1);
  $('view-label').replaceChildren(uiIcon(workspaceView,18),document.createTextNode(title));
  $('chat-view').hidden=workspaceView!=='chat';$('workspace-view').hidden=workspaceView==='chat';
  for(const view of workspaceViews.filter(view=>view!=='chat'))$(view+'-view').hidden=view!==workspaceView;
  for(const [view,button] of workspaceButtons){
    button.classList.toggle('active',view===workspaceView);
    if(view===workspaceView)button.setAttribute('aria-current','page');else button.removeAttribute('aria-current');
  }
  $('conversations').hidden=workspaceView!=='chat';conversationLabel.hidden=workspaceView!=='chat';
  const shown=workspaceView==='chat'&&sourcesVisible;
  const sheet=shown&&matchMedia('(max-width:1180px)').matches;
  if(sheet){if(sourceInspector.parentElement!==sourcesSheet)sourcesSheet.append(sourceInspector);sourceInspector.hidden=false;if(!sourcesSheet.open)sourcesSheet.showModal();}
  else{if(sourcesSheet.open){sourcesSheet.dataset.layoutClose='true';sourcesSheet.close();}if(sourceInspector.parentElement!==document.querySelector('.content-area'))document.querySelector('.content-area').append(sourceInspector);sourceInspector.hidden=!shown;}
  document.querySelector('.content-area').classList.toggle('with-sources',shown&&!sheet);
  sourceButton.setAttribute('aria-expanded',String(sourcesVisible));
  if(shown)renderTurnSources();
}
function selectWorkspace(view,{focus=true,historyEntry=true,refresh=true,emergency=false}={}){
  if(!workspaceViews.includes(view))return false;
  // An explicit emergency check may run beside a chat. All other destinations
  // remain locked until that turn ends. Never cover a pending tool approval.
  const check=emergency&&view==='security'&&workspaceView==='chat'&&!state.approval&&$('approval').hidden;
  const returning=workspaceView==='security'&&view==='chat';
  if(state.busy&&view!==workspaceView&&!check&&!returning){notice('Finish or stop the current turn before changing views.','navigation');$('notice').scrollIntoView({block:'nearest'});return false;}
  if(secondaryNav.contains(workspaceButtons.get(view)))showMoreTools(true);
  else if(workspaceNav.scrollTop)workspaceNav.scrollTop=0;
  if(view!=='chat')clearWebSearch();
  const changed=workspaceView!==view;if(changed){$('workspace-view').scrollTop=0;$('workspace-notice').textContent='';continuityNotice.textContent='';}workspaceView=view;syncWorkspace();setWorkspaceMenu(false);
  if(workspaceReady&&historyEntry&&(changed||!history.state?.jarvisView))history.pushState({jarvisView:view,section:workspaceSections[view]?.selected},'','/');
  if(!workspaceReady){if(focus)$('view-label').focus({preventScroll:true});return true;}
  if(view==='home'){
    if(!homeDialog.open)homeDialog.show();
    const request=++homeRequest;
    refreshHome().catch(error=>{if(request===homeRequest)homeNotice.textContent=error.message;});
  }
  if(view==='chat'&&changed){
    void refreshModelPower();
    // New/open already refresh the list with the selected id. A tab switch
    // must keep pages and search results that have already been loaded.
    if(refresh&&!conversationList.childElementCount)
      conversations().catch(error=>notice(error.message));
  }
  if(refresh&&workspaceSections[view])Promise.resolve(refreshWorkspaceSection(view)).catch(error=>notice(error.message));
  if(view==='security'||changed)window.jarvisDefense?.activate(view==='security');
  if(refresh&&view==='agents')void refreshAgents();
  if(view==='compute'||changed){
    if(typeof computeView!=='undefined')computeView.activate(view==='compute');
    else if(view==='compute')notice('Compute could not load. Refresh this window and try again.');
  }
  if(refresh&&view==='learning')openLearning().catch(error=>notice(error.message));
  if(refresh&&view==='projects')Promise.resolve(refreshWorkspaceSection(view)).catch(error=>notice(error.message));
  if(view==='settings')$('settings-paths').textContent='Workspace: '+$('workspace').textContent+' · Inbox: '+(state.inbox||$('inbox-path').textContent||'Open Library to load the inbox location.');
  if(focus)$('view-label').focus({preventScroll:true});
  return true;
}
function workspaceBusyChanged(busy){
  if(busy){sourcesVisible=false;syncWorkspace();setWorkspaceMenu(false);}
  $('help-button').hidden=busy;
  if(busy&&$('getting-started').open)$('getting-started').close();
  $('active-turn').hidden=!busy;
  $('active-turn').setAttribute('aria-label',state.approval?'Approval needed · return to chat':'Return to active chat');
  $('active-turn').replaceChildren(node('span',state.approval?'Approval needed · return to ':'Return to active '),document.createTextNode('chat'));
}
$('active-turn').onclick=()=>{selectWorkspace('chat',{focus:false});(state.approval?$('deny'):$('stop')).focus();};
const emergencyCheck=workspaceAction('',()=>{
  if(state.approval||!$('approval').hidden){
    notice('A tool is waiting for permission. Deny the request or stop the chat before starting the emergency check.');
    $('deny').focus();
    return;
  }
  if(!selectWorkspace('security',{emergency:true}))return;
  $('workspace-view').scrollTop=0;
  if(!window.jarvisDefense)return notice('Security could not load. Refresh this window and try again.');
  return window.jarvisDefense.start();
});
emergencyCheck.id='security-emergency';
emergencyCheck.title='Start an emergency security check on this computer';
emergencyCheck.setAttribute('aria-label','Emergency check');
emergencyCheck.setAttribute('aria-controls','security-view');
emergencyCheck.append(uiIcon('emergency',18),node('span','Emergency'),node('span',' check'));
$('theme-toggle').before(emergencyCheck);
// If a new tool requests approval during a check, return safely to its controls.
new MutationObserver(()=>{
  if(workspaceView==='security'&&state.approval&&!$('approval').hidden){
    selectWorkspace('chat',{focus:false,historyEntry:false});
    $('deny').focus();
  }
}).observe($('approval'),{attributes:true,attributeFilter:['hidden']});
window.addEventListener('popstate',()=>{
  const view=history.state?.jarvisView;
  const section=history.state?.section;
  const opened=workspaceSections[view]?.panels.has(section)
    ? selectWorkspaceSection(view,section,{historyEntry:false})
    : selectWorkspace(workspaceViews.includes(view)?view:'home',{historyEntry:false});
  if(!opened)history.pushState({jarvisView:workspaceView,section:workspaceSections[workspaceView]?.selected},'','/');
});
function initializeWorkspace(){
  if(workspaceReady)return;workspaceReady=true;
  // Initial data can arrive after the user has already chosen a destination.
  history.replaceState({jarvisView:workspaceView},'','/');selectWorkspace(workspaceView,{focus:false,historyEntry:false});
}
window.addEventListener('jarvis-ready',initializeWorkspace);
if(!$('shell').hidden)initializeWorkspace();
let workspaceTheme='dark';
try{const saved=localStorage.getItem('jarvis-theme');if(['dark','light'].includes(saved))workspaceTheme=saved;}catch{}
function applyWorkspaceTheme(){
  document.documentElement.dataset.theme=workspaceTheme;
  $('theme-toggle').replaceChildren(uiIcon(workspaceTheme==='dark'?'sun':'moon',19));
  $('theme-toggle').title=workspaceTheme==='dark'?'Light theme':'Dark theme';
  $('theme-toggle').setAttribute('aria-label','Switch to '+(workspaceTheme==='dark'?'light':'dark')+' theme');
}
$('theme-toggle').onclick=()=>{workspaceTheme=workspaceTheme==='dark'?'light':'dark';applyWorkspaceTheme();try{localStorage.setItem('jarvis-theme',workspaceTheme);}catch{}};
applyWorkspaceTheme();syncWorkspace();
window.addEventListener('resize',()=>{if(!matchMedia('(max-width:760px)').matches)setWorkspaceMenu(false);syncWorkspace();});

// Build navigation from the actual tabs. Quick find never executes model tools,
// reads the user's records or opens a second modal over an approval.
function installQuickFind(){
  const button=node('button',undefined,'quiet');
  button.id='quick-find';
  button.setAttribute('aria-label','Quick find');
  button.setAttribute('aria-keyshortcuts','Control+k Meta+k');
  button.append(uiIcon('search',16),node('span','Find a feature'),node('kbd','Ctrl K'));
  $('theme-toggle').before(button);
  const dialog=node('dialog');
  dialog.id='quick-dialog';
  dialog.setAttribute('aria-label','Quick find');
  const field=node('div',undefined,'quick-field');
  const input=node('input');
  input.type='text';
  input.autocomplete='off';
  input.placeholder='Try “import files”, “GPU” or “choose a model”…';
  input.setAttribute('aria-label','Find a page or setting');
  input.setAttribute('role','combobox');
  input.setAttribute('aria-autocomplete','list');
  input.setAttribute('aria-controls','quick-options');
  input.setAttribute('aria-expanded','true');
  const close=iconButton('Close quick find','close',()=>dialog.close());
  field.append(uiIcon('search',20),input,close);
  const options=node('div');
  options.id='quick-options';
  options.setAttribute('role','listbox');
  options.setAttribute('aria-label','Destinations');
  const status=node('div',undefined,'muted');
  status.setAttribute('role','status');
  dialog.append(field,options,status);
  document.body.append(dialog);
  const aliases={
    modelchat:'use both parallel independent ask talk chat with compare all three 3 multiple models at once together one shared large big single model pcs computers answers responses replies simultaneous',
    home:'start dashboard guide first setup', search:'find files messages documents records imported inbox chats archive lookup sources',
    projects:'work decision next steps', approved:'save a fact edit delete forget remember profile',
    jobs:'index progress pause resume background work',tools:'privacy permissions functions access allow',
    notes:'summaries summary',
    organizer:'sort files inbox ingestion',people:'contacts timeline messages people link dates',instagram:'contacts senders',images:'ocr scan read extract text document photo image pdf',
    review:'proposals suggestions',accounts:'aliases identities',audit:'history',
    models:'choose change select ai model qwen inference load unload switch local provider',tokens:'many available check number change adjust set use model increase decrease tps context speed limits reply replies output max maximum window length size performance',
    recovery:'backups restore',learning:'train training ai model qwen fine tune adapters examples feedback',
    runtime:'check inspect why model slow hardware gpu cuda ram usage cpu running unload computer specs',chat:'personal private local conversations load qwen',
    hardware:'check show pcs computers devices usage load cpu processor ram memory gpu integrated graphics igpu vram video dedicated temperature drives disk storage ssd nvme reads writes speed stats monitor sensors',
    newchat:'start create fresh blank new conversation', savedchats:'view all find previous old open reopen history conversations',
    pcs:'turn on off load unload power cancel start stop ai laptop qwen models switch change pc roles gpu compute servers',
    'add-pc':'add pair join another pc computer new worker connect linux setup',
    computers:'manage pcs pair connect register verification ssh enable pause setup devices',
    security:"emergency check hacked hacking i think i'm i’m im being been attack compromised suspicious alert intrusion protect defense defence defend network app incident response security",
    compute:'hub python build checks offline tests web research search PC monitor worker setup temperature sensors compression zlib memory copy benchmark mining RandomX hash rate earnings rates pool POL SOL wallet spare laptop GPU',
    builds:'find my saved builds apps programs software source code compile python rust godot workspace files recheck run syntax open folder',
    notebook:'take notes restore saved tasks task history saved answers draft notebook bookmarks',
    aiapps:'make create ai app local model qwen integrate text tools form app builder',
    builder:'new build here make create develop app application program script write code files coding software game website python rust local qwen',
    agents:'worker1 coding delegate team peer review parallel worker second pc laptop leads live agent window openai chatgpt api key codex claude subscription plan saved teams',
    phone:'usb ondevice mobile connect setup wifi',imports:'add data scan archives uploads inbox import files zip drop chatgpt instagram exports',
    server:'share with friends manage server model chat guest password rotate copy visitors website link active sessions',
    ask:'ask anywhere email browser copy paste app desktop shortcut',
    frameeditor:'create make generate edit video animation movie timeline improve upscale enhance comics panels photos studio remix',
    mods:'Forge CurseForge modpack addon JAR modding edit',
    kits:'start new project starter game mod Minecraft Fabric Blender 3D modeling',
    promptstudio:'create generate image pictures prompt studio reimagine rewrite image photo video remix animation frame studio anime flux klein anima wan',
    customize:'personalize personalise customize customise change look and feel of jarvis accent colors colours spacing font text size density layout interface theme light dark mode',
    quality:'html website checks accessibility page quality',
    websearch:'search web internet online public duckduckgo browse',
    webpage:'open read webpage page website link url internet network web lan',
    advisor:'recommend a model best hardware fit gpu vram ram quant quantization type recommendations',guide:'guide tips troubleshoot',modelsetup:'connect external AI models gguf setup download ollama import llama providers codex chatgpt claude API',
  };
  function openEditor(){
    // Pass only the editor mode. Never transfer the search text or a draft.
    const words=input.value.toLowerCase().split(/[^a-z]+/);
    const has=(...terms)=>terms.some(term=>words.includes(term));
    const mode=has('comic','comics','panels')?'comic':
      has('enhance','upscale','improve','timeline')?'enhance':
      has('remix')?'remix':has('video','movie','animation')?'video':
      has('photo','photos')?'image':'enhance';
    window.openFrameEditor(mode);
  }
  function chatPanel(controlId){
    if(!selectWorkspace('chat',{focus:false}))return;
    const control=$(controlId);
    if(control.hidden||control.disabled){
      notice(control.hidden?'Web tools are unavailable in this session.':'Finish loading the chat or clear the existing attachment first.');
      $('prompt').focus();
      return;
    }
    control.click();
  }
  const all=[];
  for(const [view,nav] of workspaceButtons){
    const title=nav.textContent;
    all.push({view,title,group:'',run:()=>view==='agents' ? $('open-agents').click() : selectWorkspace(view)});
    if(view==='home'){
      for(const [id,icon,title] of [['pcs','agents','My PCs'],['add-pc','agents','Add PC'],['server','agents','Share with friends'],['kits','projects','Start a project'],['ask','pages','Ask anywhere']]){
        all.push({view:icon,id,title,group:'Home',run:()=>$('home-'+id).click()});
      }
      all.push({view:'projects',id:'mods',title:'Minecraft mod workshop',group:'Create',run:()=>window.openModWorkshop()});
      all.push({view:'pages',id:'guide',title:'Getting started',group:'Help',run:()=>$('help-button').click()});
    }
    if(view==='chat'){
      all.push({view,id:'newchat',title:'New chat',group:'Chat',run:freshPersonalChat});
      all.push({view,id:'websearch',title:'Web search',group:'Chat',run:()=>chatPanel('chat-web')});
      all.push({view,id:'webpage',title:'Web / LAN',group:'Chat',run:()=>chatPanel('chat-page')});
      all.push({view,id:'savedchats',title:'Saved chats',group:'Chat',run:showAllConversations});
      all.push({view:'chat',id:'modelchat',title:'Model Chat',group:'Chat',run:hsafe(launchModelChat)});
    }
    if(view==='compute')all.push({view,id:'hardware',title:'Live hardware',group:'Compute',run:()=>window.computeView.openHardware()});
    if(view==='agents'){
      // Jump to a review surface or an empty editor. Never grant or run an action.
      all.push({view,id:'builder',title:'Build software',group:'Agents',run:()=>$('home-build').click()});
      for(const [id,label,target] of [['builds','My builds','agent-my-builds'],['notebook','Saved tasks','agent-saved-tasks'],['aiapps','Build AI app','agent-build-app']]){
        all.push({view,id,title:label,group:'Agents',run:()=>{
          if(!selectWorkspace('agents',{focus:false}))return;
          const control=$(target);
          if(!control||control.disabled){notice('Finish the current task first.');return;}
          control.focus();
          control.click();
        }});
      }
    }
    if(view==='agents')all.push({view:'spark',id:'frameeditor',title:'Video, photo & comic editor',group:'Advanced editing',run:openEditor});
    if(view==='agents')all.push({view:'spark',id:'promptstudio',title:'Create image',group:'Prompt Studio',run:()=>$('prompt-studio-open')?.click()});
    if(view==='settings')all.push({view:'spark',id:'customize',title:'Appearance',group:'Customize JARVIS',
      run:()=>$('customize-sidebar')?.click()});
    if(view==='security')for(const [key,label] of [['network','Network and router safeguards'],['devices','Devices and paired PCs'],['alerts','Alerts and SSH sign-ins'],['drills','Security drills · compare local AI decisions']]){
      all.push({view,id:'protection-'+key,title:label,group:title,run:()=>{if(selectWorkspace('security'))$('sec-'+key).click();}});
    }
    if(view==='security')all.push({view,id:'quality',title:'Website checks',group:title,
      run:()=>{if(selectWorkspace('security'))$('sec-site')?.click();}});
    if(view==='settings')all.push({view,id:'advisor',title:'Recommend a model',group:'Models',run:window.openModelAdvice});
    if(view==='settings')all.push({view:'pages',id:'modelsetup',title:'Set up external AI models',group:'Help',run:()=>openModelGuide()});
    for(const [id,tab] of workspaceSections[view]?.buttons||[]){
      all.push({view,id,title:tab.textContent,group:title,run:()=>{
        if(view==='library'&&id==='search')openHomeSearch();
        else selectWorkspaceSection(view,id);
      }});
    }
  }
  let selected=0,matches=[];
  function highlight(index){
    const total=matches.length;
    if(!total)return;
    options.children[selected]?.setAttribute('aria-selected','false');
    selected=(index+total)%total;
    const row=options.children[selected];
    row.setAttribute('aria-selected','true');
    input.setAttribute('aria-activedescendant',row.id);
    row.scrollIntoView({block:'nearest'});
  }
  function choose(item){
    if(!item||state.busy)return;
    dialog.close();
    item.run();
  }
  // Only offer a near match for the name of an existing page. A suggestion
  // never sends a message, approves an action or searches private records.
  function closeSpelling(word,title){
    if(word.length<5||word.length>32||Math.abs(word.length-title.length)>1)return false;
    if(word.length>title.length)[word,title]=[title,word];
    let i=0;
    while(i<word.length&&word[i]===title[i])i++;
    if(word.length!==title.length)return word.slice(i)===title.slice(i+1);
    if(word.slice(i+1)===title.slice(i+1))return true;
    return word[i]===title[i+1]&&word[i+1]===title[i]&&word.slice(i+2)===title.slice(i+2);
  }
  function filter(){
    const query=input.value.trim().toLowerCase().replace(/[?!.,]+$/,'');
    const words=query.split(/\s+/).filter(word=>!['how','do','i','a','an','my','the','to','can','where','is','me','want','please','jarvis'].includes(word));
    matches=all.filter(item=>{
      const label=[item.title,item.group,aliases[item.id||item.view]].join(' ').toLowerCase();
      return words.every(word=>label.includes(word));
    });
    if(!matches.length&&words.length===1){
      matches=all.filter(item=>closeSpelling(words[0],item.title.toLowerCase()));
    }
    // Exact destination names win. An unambiguous first-run intent such as
    // Inbox opens Imports, while “sort files” still leads to the organizer.
    if(query){
      const intent=words.join(' ');
      // Match the requested action, not the first group containing “model”.
      let target;
      if(['inbox','import','import files'].includes(intent))target='imports';
      else if(/^(check )?(hardware|gpu|cpu|ram|igpu|ssd)( load| usage)?$/.test(intent))target='hardware';
      else if(words.includes('load')||words.includes('unload')||/^turn (on|off) /.test(intent))target='pcs';
      else if(/^(web|internet|search web|search online|search internet)$/.test(intent))target='websearch';
      else if(/^(search|find) (imported )?(messages?|documents?|records?)$/.test(intent))target='search';
      else if(words.includes('ai')&&words.includes('app'))target='aiapps';
      else if(['make','build','write','create','develop'].includes(words[0])&&words.some(word=>['app','application','program','script','code','software','game','website'].includes(word)))target='builder';
      else if(/^(change|choose|switch|select) (ai )?models?$/.test(intent))target='models';
      else if(intent==='software'&&query.includes('my '))target='builds';
      const score=item=>item.title.toLowerCase()===query?3:
        target&&item.id===target?2:item.title.toLowerCase().startsWith(query)?1:0;
      matches.sort((a,b)=>score(b)-score(a));
    }
    options.replaceChildren();
    input.removeAttribute('aria-activedescendant');
    matches.forEach((item,i)=>{
      const row=node('div');
      row.setAttribute('role','option');
      row.setAttribute('aria-selected','false');
      row.id='quick-option-'+i;
      row.append(uiIcon(item.view),node('span',item.title),node('small',item.group));
      row.onclick=()=>choose(item);
      options.append(row);
    });
    status.textContent=matches.length?'↑ ↓ to navigate · Enter to open · Esc to close':'No matching pages. Try “Tokens” or “Inbox”.';
    highlight(0);
  }
  function open(){
    if($('shell').hidden||state.busy||document.querySelector('dialog:modal'))return;
    if($('sidebar').classList.contains('open'))closeMenu.click();
    input.value='';
    dialog.showModal();
    filter();
    input.focus();
  }
  button.onclick=open;
  input.oninput=filter;
  input.onkeydown=event=>{
    if(event.isComposing)return;
    if(event.key==='ArrowDown')highlight(selected+1);
    else if(event.key==='ArrowUp')highlight(selected-1);
    else if(event.key==='Enter')choose(matches[selected]);
    else return;
    event.preventDefault();
  };
  document.addEventListener('keydown',event=>{
    if(!(event.ctrlKey||event.metaKey)||event.key.toLowerCase()!=='k'||event.altKey||$('shell').hidden)return;
    event.preventDefault();
    if(dialog.open)dialog.close();
    else if(!event.repeat){
      if($('getting-started').open)$('getting-started').close();
      open();
    }
  });
}
installQuickFind();

// Help follows the same navigation rules as Quick find. Opening a topic never
// starts a scan, changes a setting, submits a message or approves an action.
let openModelGuide;
function installGettingStarted(){
  const button=workspaceAction('',open);
  button.id='help-button';
  button.title='Getting started (?)';
  button.setAttribute('aria-label','Help');
  button.setAttribute('aria-keyshortcuts','?');
  button.setAttribute('aria-haspopup','dialog');
  button.hidden=state.busy;
  const symbol=node('span','?');
  symbol.setAttribute('aria-hidden','true');
  button.append(symbol,node('span','Help'));
  $('theme-toggle').before(button);

  const dialog=node('dialog');
  dialog.id='getting-started';
  dialog.setAttribute('aria-labelledby','guide-title');
  const header=node('div',undefined,'guide-header');
  const title=node('h2','Getting started');
  title.id='guide-title';
  const close=iconButton('Close help','close',()=>dialog.close());
  header.append(title,close);
  const topics=node('div',undefined,'guide-topics');
  const find=workspaceAction('Find a page',()=>{dialog.close();$('quick-find').click();});
  find.className='text-action';
  find.prepend(uiIcon('search',16));
  find.append(node('kbd','Ctrl K'));
  const footer=node('div',undefined,'guide-footer');
  footer.append(find,node('span','Esc to close','muted'));
  dialog.append(header,topics,footer);
  document.body.append(dialog);

  function link(label,view,id){
    return workspaceAction(label,()=>{
      dialog.close();
      if(id)selectWorkspaceSection(view,id);
      else selectWorkspace(view);
    });
  }
  function topic(icon,label,description,...actions){
    const section=node('details');
    section.name='jarvis-guide';
    const summary=node('summary');
    summary.append(uiIcon(icon),node('span',label),uiIcon('next',16));
    const body=node('div',undefined,'guide-body');
    body.append(typeof description==='string'?node('p',description):description);
    if(actions.length){
      const links=node('div',undefined,'guide-links');
      links.append(...actions);
      body.append(links);
    }
    section.append(summary,body);
    topics.append(section);
    return section;
  }

  const example='What do you remember about me? Show the sources for each fact.';
  const chat=node('p','Pick a model below your message or leave it on Auto. Enter sends, Shift + Enter adds a line and Stop ends a reply. Qwen prepares when selected and loads on send if needed. Use Load, Cancel or Unload at the top of the page to control your laptop model. Choose Keep Qwen ready on AC in Chat → Voice to extend the normal 30-minute idle time. Windows above 131,072 tokens can stay ready for up to 3 minutes in the original chat if memory permits.');
  const sample=node('span','“'+example+'”','guide-example');
  chat.append(sample);
  const start=workspaceAction('',()=>{
    dialog.close();
    if(!selectWorkspace('chat',{focus:false}))return;
    const prompt=$('prompt');
    if(!sample.hidden&&!prompt.value&&!state.transcriptLoading){
      prompt.value=example;
      prompt.dispatchEvent(new Event('input',{bubbles:true}));
    }
    prompt.focus();
  });
  start.className='primary';
  const compare=workspaceAction('Model Chat',()=>{dialog.close();return launchModelChat();});
  chat.append(node('span','Model Chat is temporary. Together compares replies from the laptop and the PCs you select. Parallel also gives a laptop summary. Save text before closing to keep a copy.','guide-example'));
  const first=topic('chat','Start a chat',chat,start,compare);
  const launchHome=(title,key)=>workspaceAction(title,()=>{dialog.close();$('home-'+key).click();});
  topic('computers','Use another PC',
    'Each Add PC kit allows one job. Open My PCs or PC roles where you’re working. On PCs set up for both roles, Load AI starts the model and Unload AI frees the PC for Compute without starting a job. On a server, Start AI and Stop AI leave other services alone. Pause only blocks new tasks.',
    launchHome('My PCs','pcs'),launchHome('Add PC','add-pc'));
  topic('spark','Make an image, game mod or 3D scene',
    'Use Minecraft mods for a Forge or Fabric recipe. Start a project offers a Fabric example and a Blender scene. Open saved files from Home → My builds.',
    launchHome('Create image','create'),launchHome('Minecraft mods','mods'),launchHome('Start a project','kits'));
  topic('pages','Use text from email or a browser',
    'Copy the text, then press Super + Alt + J on the laptop. Select Paste and check the text. Copy the result back into your app when ready.',
    launchHome('Ask anywhere','ask'));
  topic('share','Share models with friends',
    'Start sharing only when you want guests to chat. Send the guest link and password separately. Stop sharing to disconnect everyone. Your personal chat and files stay private.',
    launchHome('Share with friends','server'));
  topic('settings','Choose a model and token limits',
    'Use Tokens in Chat or Laptop tokens in Model Chat. To check hardware or change defaults, open Settings → Models and tools. Context includes instructions, history, sources, tools and your reply. For more source material, lower the reply limit. Check the available window before saving. The tok/s counter tracks reply speed.',
    link('Model settings','settings','models'),link('Adjust tokens','settings','tokens'));
  const connect=node('div',undefined,'model-guide');
  const routes=[
    ['Ollama · local chat','Models','settings','models',[
      'Install Ollama on this computer. If it is stopped, run ollama serve in a terminal. Keep it on loopback.',
      'In another terminal, run ollama list. To download a small example, run ollama pull qwen3.5:4b.',
      'In Models, choose Refresh availability. In Chat, pick the exact model below your message. Try a short greeting, then ask it to use current_time.',
      'Use a downloaded local model for private work. A model that chats successfully may still lack reliable tool support.']],
    ['GGUF file · import into Ollama','Models','settings','models',[
      'Keep a trusted, compatible model outside your inbox. In its folder, create a plain file called Modelfile with the line FROM ./model.gguf. Match the real filename.',
      'Run ollama create my-chat -f Modelfile, then ollama run my-chat. Verify the reply.',
      'Refresh availability in Models. Choose my-chat in Chat. This creates an Ollama model. The native Qwen coordinator needs its own runtime.']],
    ['Codex · ChatGPT sign-in','Agents','agents',null,[
      'Set up the native laptop worker first. Install the native Codex CLI and Bubblewrap with --ro-bind-fd support on Linux. Run codex login and sign in with ChatGPT.',
      'Open the agent window. Select Use subscription, then Codex · ChatGPT sign-in. Check again runs the readiness check.',
      'Review the task and recipients. Send to Codex shares your task and draft excerpts. JARVIS checks plan eligibility and stops if it cannot confirm included usage.']],
    ['ChatGPT, Claude or another app · manual','Agents','agents',null,[
      'Open the agent window and choose Use subscription. Pick a copy and paste option. The local worker must be ready.',
      'Review task → Copy request. Paste it into your other app. Return just the role letters in device order within 15 minutes, then choose Run workers.',
      'Review and copy the drafts. Paste the outside response into Final answer, then choose Use this answer. Only transfer text you intend to share.']],
    ['OpenAI API · metered','Agents','agents',null,[
      'API calls can cost money separately from a ChatGPT subscription. Check billing before connecting. This option leads an agent task.',
      'In the agent window select OpenAI API and a supported model. Enter the key only in OpenAI API key, then choose Connect for 1 hour.',
      'Review & send shows the recipients. Send to OpenAI permits up to two calls for planning and review. Use Forget key to end early. Closing the tab keeps the session active.']],
    ['Linux PC · independent worker','Manage PCs','settings','computers',[
      'Choose Add PC → Run an AI model. Select the model installed on the other Linux PC. Download and extract the setup kit there.',
      'Compare the SSH keys, bring back the pairing file and choose Connect and test. Use PC roles to check your connection without leaving your work.',
      'In Agents, choose One remote agent. Send a fictional task first with workspace actions off. Compute enrollment is separate.']],
    ['Native Qwen 4 · laptop lead','Models','settings','models',[
      'Laptop agents and One model use the SC117 profile. You need a compatible local llama.cpp server and the verified model files. Models checks what is installed.',
      'In the Linux release folder, open MODEL_TOOLS.md and follow Native Qwen 4. The optional download takes up to 32.04 GB. Personal chat can use Ollama without this setup.',
      'Once installed, open Models, refresh availability and select the Qwen 4 community profile. Test a short local task first.']],
    ['iPhone · OnDevice','iPhone settings','settings','phone',[
      'Test a chat on the phone. Start Local API Server in OnDevice and keep the app open on the unlocked phone.',
      'In iPhone settings, check the server. Compare the entire TLS pin with Connection → OpenAI on the phone before entering its API key.',
      'Choose the loaded model and run a sample. Authorize for one hour to use the phone as a worker in Agents.']]
  ];
  const modelKind=node('select');
  modelKind.id='model-guide-kind';
  modelKind.setAttribute('aria-label','Choose how to connect a model');
  for(const [label] of routes)modelKind.add(new Option(label));
  const steps=node('ol'),actions=node('div',undefined,'guide-links');
  function explain(){
    const [,label,view,id,items]=routes[modelKind.selectedIndex];
    steps.replaceChildren(...items.map(item=>node('li',item)));
    actions.replaceChildren(link('Open '+label,view,id));
  }
  modelKind.onchange=explain;
  connect.append(node('p','Choose where the model runs. Chat uses a local model by default. Outside assistants can lead selected agent tasks.'),modelKind,steps,actions);
  explain();
  const connections=topic('logo','Set up external AI models',connect);
  openModelGuide=()=>{
    if(!dialog.open)open();
    if(!dialog.open)return;
    connections.open=true;
    modelKind.focus({preventScroll:true});
    topics.scrollTop=connections.offsetTop-topics.firstElementChild.offsetTop;
  };
  const openConnections=workspaceAction('Set up external AI models',openModelGuide);
  openConnections.id='model-setup-guide';
  modelNotice.before(openConnections);
  const inbox=node('code');
  const imports=node('p','Drop exports or documents into ');
  imports.append(inbox,'. Check Imports for progress or choose Scan inbox now. Open What changed? in import history to compare two chat exports. The organizer lets you preview file moves and undo them later.');
  topic('inbox','Import, organize and search files',imports,
    link('Check imports','library','imports'),link('Organize inbox','library','organizer'),link('Search library','library','search'));
  topic('lock','Review tool requests',
    'Ask for an action in Chat. When an approval appears, check the tool, file path and arguments. Select Allow this action only if they match your request. Otherwise select Deny. Activity shows the outcome.',
    link('Available tools','settings','tools'),link('View tool audit','activity','audit'));
  topic('memory','Save memories and train a model',
    'Open More tools → Memory → Accounts to confirm your sender names. Review suggested facts before keeping them across chats. The Review queue offers optional local Qwen checks on new messages. Try Check my writing style under Learning → Writing samples before training. Importing files alone does not train a model.',
    link('Check accounts','memory','accounts'),link('Review facts','memory','review'),link('Open Learning','learning'));
  const agentsLink=workspaceAction('Choose a device',()=>{dialog.close();$('open-agents').click();});
  topic('agents','Use agents for coding or a second opinion',
    'Choose Laptop leads for local coordination. Choose Use subscription for Codex with ChatGPT sign-in, or copy a task and drafts to Claude or another app. OpenAI API is billed separately. Review the task and devices before sending. Save team remembers your selection in this browser.',
    agentsLink,link('Manage computers','settings','computers'));
  topic('pages','Build and check files',
    'Type your own request in Agents. Run task asks for an answer. Build AI app creates a reusable text tool with your own model. Try the app, review its file and save it. Reopen from My builds → Open app. For general software, Build here opens a local Qwen preview. Approve each edit or command separately. Open My builds to read a file, check Python syntax or compile standalone Rust. Save task keeps a private copy of your request and an optional answer. Restoring a task never starts it.',
    workspaceAction('My builds',()=>{dialog.close();$('open-agents').click();$('agent-my-builds').click();}),
    workspaceAction('Saved tasks',()=>{dialog.close();$('open-agents').click();$('agent-saved-tasks').click();}));
  topic('projects','Continue a project',
    'Open a project to check its linked files, decisions and next steps. Start a project chat to keep your question scoped to that work.',
    link('Open projects','projects'));
  topic('phone','Run a task on iPhone',
    'First get a reply inside OnDevice. Go back to Studio home → Local API Server → Start. Keep the phone unlocked. In JARVIS, choose Private network or USB and select Check server. Compare the full TLS public-key pin in OnDevice → Connection → OpenAI before entering the phone key. Test a sample. Authorize for one hour to use the phone in Agents. PocketPal over Wi-Fi supports manual tests only.',
    link('Open iPhone settings','settings','phone'));
  topic('search','Read scans and check conversations',
    'In Images / PDFs, preview selected pages and correct recognition errors before publishing text. People & timeline groups named senders across conversations. Confirm your own identity separately in Memory → Accounts. Use Notes to revisit summaries.',
    link('Images / PDFs','library','images'),link('People & timeline','library','people'),link('Instagram people','library','instagram'),link('Notes','library','notes'));
  topic('security','Get help with unexpected activity',
    'Emergency check shows immediate steps and asks local Qwen about counts from this PC. Security → Alerts groups SSH activity by source and saves evidence. Start monitoring to keep local alerts. Network shows router checks. Devices lets you check enrolled PCs and compare router lists. Only you can pause remote AI tasks or switch off managed networking. Website checks reads a saved HTML file offline.',
    link('Open Security','security'));
  topic('settings','Customize JARVIS',
    'In Settings, use Customize JARVIS to choose colors, text size and spacing. Ask Qwen to suggest a look or set it manually. Preview changes, then Apply or Undo in this browser.',
    link('Open settings','settings'));
  topic('compute','Check hardware or test a spare computer',
    'Choose My PCs → Live hardware to see CPU, RAM, graphics and drive activity on this laptop and PCs paired for Compute. Web research chooses where to read public pages. Check a Python project previews files for offline testing. Document checks can run on the laptop or a trusted PC. Stop Compute blocks remote checks, benchmarks and mining. Laptop document checks remain available.',
    link('Open Compute','compute'));
  topic('activity','Check jobs, ratings and saved changes',
    'Inspect queued work in Activity. Open Tool audit to check completed and blocked requests. Rate a finished reply in Chat. A rating does not approve a training example. Check Memory history before correcting a saved fact.',
    link('Background jobs','activity','jobs'),link('Tool audit','activity','audit'),link('Memory history','memory','history'));
  topic('activity','Troubleshoot and back up',
    'If replies stall, stop the turn. Check Runtime for available memory and unload unused models. Check background jobs for indexing progress. Use Recovery to back up JARVIS and keep your original exports separately.',
    link('Check runtime','settings','runtime'),link('View jobs','activity','jobs'),link('Backup options','settings','recovery'));

  function open(){
    if($('shell').hidden||state.busy||state.approval||document.querySelector('dialog:modal'))return;
    if($('sidebar').classList.contains('open'))closeMenu.click();
    sample.hidden=!!$('prompt').value||state.transcriptLoading;
    start.textContent=!sample.hidden?'Put example in chat':$('prompt').value?'Return to draft':'Go to chat';
    inbox.textContent=state.inbox||$('inbox-path').textContent||'the folder shown in Imports';
    first.open=true;
    dialog.showModal();
    topics.scrollTop=0;
    close.focus();
  }
  document.addEventListener('keydown',event=>{
    if(event.key!=='?'||event.ctrlKey||event.metaKey||event.altKey||event.repeat||event.isComposing||event.defaultPrevented)return;
    if(event.target.isContentEditable||event.target.closest('input,select,textarea,[role="textbox"]'))return;
    if(dialog.open)dialog.close();
    else open();
  });
}
installGettingStarted();
