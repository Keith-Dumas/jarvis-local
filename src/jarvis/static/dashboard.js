'use strict';
// The fixed vector vocabulary is shared by navigation, Home and the chat starter.
const uiPaths={
  agents:'M8 7h8M5 10v5m14-5v5M2 4h6v6H2zM16 4h6v6h-6zM2 15h6v5H2zM16 15h6v5h-6zM8 17h8',
  phone:'M7 2h10a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2ZM11 18h2',
  voice:'M3 10v4m4-9v14m5-17v20m5-16v12m4-9v6',
  logo:'M4 8 12 3l8 5v8l-8 5-8-5v-4l8 5 4-2.5V9.8M8 10.5l4-2.4v5',
  home:'M3 10 12 3l9 7v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1Z',
  chat:'M21 11.5a9 9 0 0 1-12.8 8.2L3 21l1.3-5.3A9 9 0 1 1 21 11.5ZM8 10h8M8 14h5',
  library:'M3 4h4v16H3zM10 4v16m4-15 4-1 4 15-4 1z',
  projects:'M3 6a2 2 0 0 1 2-2h5l2.5 3H19a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 10h18',
  memory:'M12 6a3 3 0 0 0-6-.4A4 4 0 0 0 4 12a4 4 0 0 0 2 6.6A3 3 0 0 0 12 18V6a3 3 0 0 1 6-.4A4 4 0 0 1 20 12a4 4 0 0 1-2 6.6A3 3 0 0 1 12 18M6 6q0 3 2 3m10-3q0 3-2 3m-4 3q-4 0-4 3m4-2q4 0 4 3',
  learning:'M2 9 12 4l10 5-10 5ZM6 11v6q6 5 12 0v-6m4-2v7',
  activity:'M2 12h5l3-9 4 18 3-9h5',
  settings:'M10 3h4l.7 2.3 2 .9 2.3-.9 2 3.5-1.8 1.7v3l1.8 1.7-2 3.5-2.3-.9-2 .9L14 21h-4l-.7-2.3-2-.9-2.3.9-2-3.5 1.8-1.7v-3L3 8.8l2-3.5 2.3.9 2-.9zM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  inbox:'M2 13 6 4h12l4 9v6a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1ZM2 13h6l1.5 3h5l1.5-3h6',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0ZM15 15l6 6',
  sun:'M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5',
  moon:'M21 13a9 9 0 0 1-10-10A9 9 0 1 0 21 13Z',
  plus:'M12 4v16M4 12h16',right:'M5 12h14m-6-6 6 6-6 6',out:'M5 19 18 6M7 6h11v11',
  next:'M9 6l6 6-6 6',menu:'M3 6h18M3 12h18M3 18h18',close:'M6 6l12 12M6 18 18 6',
  refresh:'M20 10a8 8 0 1 0-1 6M20 4v6h-6',lock:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 14v3',
  pages:'M5 3h10l4 4v14H5ZM14 3v5h5M9 12h6m-6 4h4',
  spark:'m10 3 2.4 6.6L19 12l-6.6 2.4L10 21l-2.4-6.6L1 12l6.6-2.4ZM19 2v5m-2.5-2.5h5',
  clock:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 7v5l3 2',
  check:'m4 12 5 5L20 6',up:'M12 20V4m-7 7 7-7 7 7',
};
function vector(tag,attrs){
  const el=document.createElementNS('http://www.w3.org/2000/svg',tag);
  for(const [key,value] of Object.entries(attrs))el.setAttribute(key,value);
  return el;
}
function uiIcon(name,size=18){
  const svg=vector('svg',{class:'ui-icon',viewBox:'0 0 24 24',width:size,height:size,fill:'none',
    stroke:'currentColor','stroke-width':1.75,'stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':true});
  svg.append(vector('path',{d:uiPaths[name]}));
  return svg;
}
// A static illustration, built once per page. No image downloads or animation loop.
function homeRibbon(){
  const svg=vector('svg',{class:'home-ribbon',viewBox:'0 0 740 242',preserveAspectRatio:'none','aria-hidden':true});
  const defs=vector('defs',{});
  svg.append(defs);
  const palettes=[['#546df8','#579aff','#64e8ff','#5584ff','#9c86ff'],
                  ['#615aff','#9280ff','#6277ff','#78ceff','#68fff5']];
  for(const [band,colors] of palettes.entries()){
    const gradient=vector('linearGradient',{id:'tide-'+band,x1:'0%',x2:'98%'});
    colors.forEach((color,i)=>gradient.append(vector('stop',{offset:i/4,'stop-color':color,'stop-opacity':i?1:0})));
    defs.append(gradient);
    const lines=vector('g',{fill:'none',stroke:'url(#tide-'+band+')','stroke-width':.85});
    svg.append(lines);
    for(let i=0;i<46;i++){
      const t=i/45;
      const d=band===0
        ?'M0 '+(194-36*t)+' C180 '+(172+165*t)+' 245 '+(32+122*t)+' 399 '+(114+50*t)+' S609 '+(280-350*t)+' 760 '+(4+112*t)
        :'M0 '+(144+48*t)+' C200 '+(105+155*t)+' 240 '+(256-135*t)+' 395 '+(142+22*t)+' S530 '+(-60+125*t)+' 760 '+(103+94*t);
      lines.append(vector('path',{d,opacity:.27+.58*Math.pow(t,2)}));
    }
  }
  return svg;
}
function hsafe(fn){
  return async()=>{try{await fn();}catch(error){
    if(typeof workspaceView!=='undefined'&&workspaceView!=='home')notice(error.message);
    else {homeNotice.classList.add('conflict');homeNotice.textContent=error.message;}
  }};
}
function hbutton(label,fn){
  const button=node('button',label,'quiet');
  button.type='button';
  button.onclick=hsafe(fn);
  return button;
}
function section(title){
  const card=node('section',undefined,'overview-card');
  card.append(node('h3',title));
  return card;
}
function iconButton(label,icon,fn){
  const button=hbutton('',fn);
  button.setAttribute('aria-label',label);
  button.title=label;
  button.append(uiIcon(icon,17));
  button.className='icon-button';
  return button;
}
const homeDialog=node('dialog');homeDialog.id='home-dialog';
homeDialog.setAttribute('aria-label','Home');
const homeNotice=node('p','','notice');homeNotice.setAttribute('role','status');
const homeContent=node('div');homeContent.id='home-content';
const homeRefresh=iconButton('Refresh overview','refresh',refreshHome);
const homeHero=node('div',undefined,'home-hero');
const greeting=node('h2');
const homeDate=node('div',undefined,'home-date');
function updateGreeting(){
  const date=new Date();
  const hour=date.getHours();
  const period=hour<12?'morning':hour<18?'afternoon':'evening';
  greeting.textContent='Good '+period+(state.displayName?', '+state.displayName:'');
  greeting.append(node('span','.'));
  homeDate.textContent=date.toLocaleDateString(undefined,{weekday:'long',month:'long',day:'numeric'});
}
const homeActions=node('div',undefined,'home-actions');
const homeClose=hbutton('Open chat',()=>{if(selectWorkspace('chat',{focus:false}))$('prompt').focus();});
homeClose.className='primary';
homeClose.append(uiIcon('right',17));
const homeSearch=hbutton('Search library',()=>{
  if(selectLibrarySection('search'))searchKnowledge.querySelector('input:not([type=hidden])')?.focus();
});
homeSearch.prepend(uiIcon('search',16));
homeActions.append(homeClose,homeSearch);
homeHero.append(homeRibbon(),homeDate,greeting,homeActions);
const overviewHead=node('div',undefined,'overview-head');
overviewHead.append(node('h3','Overview'),homeNotice,homeRefresh);
// Navigation stays available while dashboard counts are loading or offline.
const homeLaunch=node('div',undefined,'home-launch');
homeLaunch.setAttribute('role','group');
homeLaunch.setAttribute('aria-label','Quick actions');
const launchNote=node('p','','launch-note muted');
launchNote.setAttribute('role','status');
let launchingMira=false;
async function launchMira(){
  if(launchingMira||state.busy)return;
  launchingMira=true;
  launchNote.textContent='Opening Mira on this laptop…';
  try {
    await api('mira/open',{});
    launchNote.textContent='Look for Mira in your desktop browser. Choose Call when ready. If no window opens, use the Mira Companion desktop shortcut.';
  } catch(error) {
    launchNote.textContent=error.message;
  } finally { launchingMira=false; }
}
for(const [icon,label,detail,go] of [
  ['agents','Use agents','Choose a PC or phone',()=>$('open-agents').click()],
  ['phone','Connect iPhone','Private network or USB',()=>selectWorkspaceSection('settings','phone')],
  ['voice','Open Mira','Call in a separate window',launchMira],
  ['inbox','Import files','Check inbox progress',()=>selectLibrarySection('imports')],
  ['learning','Train a model','Review examples first',()=>selectWorkspace('learning')],
  ['activity','Adjust tokens','Context and reply size',()=>selectWorkspaceSection('settings','tokens')],
]){
  const button=hbutton('',go);
  button.id='home-go-'+icon;
  button.setAttribute('aria-label',label);
  const copy=node('span');
  copy.append(node('strong',label),node('small',detail));
  button.append(uiIcon(icon,21),copy,uiIcon(icon==='voice'?'out':'next',15));
  homeLaunch.append(button);
}
homeDialog.append(homeHero,homeLaunch,launchNote,overviewHead,homeContent);
document.body.append(homeDialog);

function homeMetric(icon,label,value,units,destination,fn){
  const card=node('article',undefined,'home-metric '+icon);
  const link=iconButton(destination,'out',fn);
  const title=node('h4',label);
  const mark=node('span',undefined,'home-mark');
  mark.append(uiIcon(icon,19));
  title.prepend(mark);
  title.append(link);
  const number=node('div',undefined,'home-value');
  number.append(node('strong',Number(value||0).toLocaleString()),node('span',units));
  card.append(title,number);
  return card;
}
function homeLink(title,fn,name){
  const action=hbutton(title,fn);
  action.className='text-action';
  if(name)action.setAttribute('aria-label',name);
  action.append(uiIcon('right',15));
  return action;
}
function homeRow(icon,title,meta,fn,name){
  const action=hbutton('',fn);
  action.className='home-row';
  if(name)action.setAttribute('aria-label',name);
  const label=node('span',title);
  label.title=title;
  action.append(uiIcon(icon,17),label,node('small',meta),uiIcon('next',14));
  return action;
}
function homeDetails(label){
  const group=node('details',undefined,'home-details');
  group.append(node('summary',label));
  return group;
}
function homeDiagnostics(data){
  const {inbox,health,memory,ocr,imports}=data;
  const details=homeDetails('Inbox files and system details');
  const layout=node('div',undefined,'diagnostics-grid');
  const files=node('div');
  files.append(node('h4','Inbox'),node('code',inbox.path),
    node('p',health.imports_paused?'Automatic imports are paused.':inbox.watching?'Automatic scanning is on.':'Automatic scanning is off.'),
    node('p',(inbox.counts.waiting||0)+' waiting · '+(imports.processing||imports.importing||0)+' importing'));
  for(const file of inbox.files)files.append(node('p',file.name+' · '+file.status,'overview-file'));
  const jobs=node('div');
  jobs.append(node('h4','Processing'),
    node('p',health.worker_running?'Background worker running.':'Background worker stopped.'),
    node('p','Review names with conflicts ('+memory.conflicts+') · Changed sources ('+memory.sources_needing_review+')'),
    node('p',(ocr.withdrawn||0)+' withdrawn pages'));
  for(const job of data.jobs.slice(0,5))jobs.append(node('p',job.kind+' · '+job.status+(job.error?' · '+job.error:'')));
  for(const disk of health.storage||[])jobs.append(node('p',disk.label+' · '+(disk.free_bytes/1024**3).toFixed(1)+' GiB free'));
  jobs.append(homeLink('Manage background jobs',()=>selectActivitySection('jobs')));
  layout.append(files,jobs);
  details.append(layout);
  return details;
}
function renderHome(data){
  const {inbox,imports,memory,health}=data;
  const alerts=node('div',undefined,'home-alerts');
  if(inbox.progress.filename)alerts.append(node('p',inbox.progress.filename+' · '+inbox.progress.phase));
  if(inbox.truncated)alerts.append(node('p','Showing the first '+inbox.scanned+' inbox files. More may be present.','conflict'));
  for(const warning of new Set([inbox.watcher_error,health.worker_error,...(health.warnings||[])])){
    if(warning)alerts.append(node('p',warning,'conflict'));
  }
  if(memory.sources_needing_review)alerts.append(homeLink(memory.sources_needing_review+' facts with changed sources',()=>selectMemorySection('approved')));
  const metrics=node('div',undefined,'home-metrics');
  const incoming=homeMetric('inbox','Inbox',imports.complete,imports.complete===1?'completed import':'completed imports','Open imports',()=>selectLibrarySection('imports'));
  incoming.append(homeLink('Organize files',()=>selectLibrarySection('organizer'),'Organize inbox files'));
  const facts=homeMetric('memory','Personal memory',memory.approved,memory.approved===1?'approved fact':'approved facts','Review personal facts',()=>selectMemorySection('approved'));
  facts.append(homeLink('Review proposals',()=>selectMemorySection('review')));
  const active=data.projects.filter(p=>p.status==='active');
  const projects=homeMetric('projects','Projects',active.length,active.length===1?'active project':'active projects','Manage projects',()=>selectWorkspace('projects'));
  projects.id='home-projects';
  if(active.length){
    const project=active[0];
    const link=homeLink(project.name,()=>openProjectBrief(project.id),'Continue '+project.name);
    link.title=project.name+' · '+project.open_items+' open items';
    projects.append(link);
  }else projects.append(homeLink('Open projects',()=>selectWorkspace('projects')));
  metrics.append(incoming,facts,projects);
  const panels=node('div',undefined,'home-panels');
  const recent=section('Recent conversations');
  const chatTitle=recent.querySelector('h3');
  chatTitle.append(homeLink('View all',()=>selectWorkspace('chat'),'View all conversations'));
  for(const chat of data.conversations){
    const date=new Date(chat.updated_at);
    const time=Number.isFinite(date.getTime())?date.toLocaleDateString(undefined,{month:'short',day:'numeric'}):'';
    recent.append(homeRow('chat',chat.title,time,()=>openConversation(chat.id),chat.title));
  }
  if(!data.conversations.length){
    const empty=node('div',undefined,'home-empty');
    empty.append(uiIcon('chat',25),node('p','Your conversations will appear here.'),
      homeLink('Start a chat',()=>newConversation()));
    recent.append(empty);
  }
  const review=section('Review queue');
  const problems=(imports.partial||0)+(imports.error||0)+(imports.interrupted||0);
  const rows=[
    ['memory','Memory proposals',memory.pending,()=>selectMemorySection('review')],
    ['inbox','Waiting files',inbox.counts.waiting,()=>selectLibrarySection('organizer')],
    ['library','Imports to check',problems,()=>selectLibrarySection('imports')],
    ['pages','Extracted pages',data.ocr.pending,()=>selectLibrarySection('images')],
  ];
  for(const [icon,title,count,fn] of rows){
    const row=homeRow(icon,title,Number(count||0).toLocaleString(),fn);
    if(count)row.classList.add('pending');
    if(icon==='pages')row.setAttribute('aria-label','Review extracted pages · '+(count||0));
    review.append(row);
  }
  if(memory.conflicts)review.append(node('small',memory.conflicts+(memory.conflicts===1?' name with conflicts':' names with conflicts'),'conflict'));
  panels.append(recent,review);
  const content=[alerts,metrics,panels];
  if(active.length>1){
    const more=homeDetails('All active projects ('+active.length+')');
    for(const project of active)more.append(homeRow('projects',project.name,project.open_items+' open items',()=>openProjectBrief(project.id),'Continue '+project.name));
    content.push(more);
  }
  homeContent.replaceChildren(...content,homeDiagnostics(data));
}
let homeRefreshVersion=0;
async function refreshHome(){
  const request=++homeRefreshVersion;
  updateGreeting();
  homeNotice.classList.remove('conflict');
  homeNotice.textContent='Updating…';
  try{
    const data=await api('dashboard');
    if(request!==homeRefreshVersion)return;
    renderHome(data);
    homeNotice.textContent='Updated '+new Date(data.as_of).toLocaleTimeString([],{hour:'numeric',minute:'2-digit'});
  }catch(error){
    if(request!==homeRefreshVersion)return;
    homeNotice.classList.add('conflict');
    throw error;
  }
}
const openHome=hbutton('Home',()=>selectWorkspace('home'));
openHome.id='open-home';
document.querySelector('.header-actions').prepend(openHome);
for(const starter of [welcome,document.querySelector('#messages .welcome')]){
  if(!starter)continue;
  starter.querySelector('.orbit').replaceChildren(uiIcon('logo',39));
  starter.querySelectorAll('.suggestions span').forEach((span,i)=>span.replaceChildren(uiIcon(['projects','spark','memory'][i],21)));
}
const briefDialog=node('dialog');briefDialog.id='brief-dialog';document.body.append(briefDialog);
async function openProjectBrief(id){
 const data=await api('project-brief?id='+encodeURIComponent(id));briefDialog.replaceChildren();const close=hbutton('Close',()=>briefDialog.close());briefDialog.append(close,node('div','PROJECT CONTINUITY','eyebrow'),node('h2',data.project.name),node('p',data.project.description),node('p','Reviewed notes and linked evidence as of '+new Date(data.as_of).toLocaleString()+'. This overview is assembled from saved records.','muted'));
 if(data.needs_review)briefDialog.append(node('p',data.needs_review+' open items have withdrawn evidence and need review.','conflict'));
 for(const [kind,label] of [['decision','Recent decisions'],['next_step','Next steps'],['question','Open questions']]){const card=section(label);const items=data.items.filter(item=>item.kind===kind);for(const item of items){card.append(node('p',item.note));if(item.record_id)card.append(hbutton('View supporting evidence',()=>openRecord(item.record_id)));}if(!items.length)card.append(node('p','No current reviewed items in this overview.','muted'));briefDialog.append(card);}
 if(data.open_items>data.items.length)briefDialog.append(node('p','Showing '+data.items.length+' of '+data.open_items+' current open items. Manage the project to see all.','muted'));
 for(const note of data.notes){const card=section('Saved continuity note');card.append(node('pre',note.body));briefDialog.append(card);}
 const evidence=section('Recent linked evidence');for(const record of data.evidence)evidence.append(hbutton(record.title,()=>openRecord(record.id)));if(!data.evidence.length)evidence.append(node('p','No linked evidence yet.','muted'));briefDialog.append(evidence);
 const actions=node('div',undefined,'dialog-actions');const start=hbutton('Start a scoped chat',()=>{if(state.busy)throw new Error('Finish or stop the current chat first.');newConversation(data.project);$('prompt').value='Show my project decisions and next steps';briefDialog.close();homeDialog.close();$('prompt').focus();});start.disabled=data.project.status!=='active';actions.append(start,hbutton('Manage this project',async()=>{briefDialog.close();homeDialog.close();await window.jarvisProjects.open();await openProject(id);}));briefDialog.append(actions);if(!briefDialog.open)briefDialog.showModal();
}
const evidenceDialog=node('dialog');evidenceDialog.id='answer-evidence-dialog';document.body.append(evidenceDialog);
// One inline model controller owns its form and unsaved policy choice.
const modelsDialog=node('section');modelsDialog.id='models-dialog';document.body.append(modelsDialog);
const modelNotice=node('p','','notice');modelNotice.id='model-controls-notice';modelNotice.setAttribute('role','status');
const modelAvailability=node('div');modelAvailability.id='model-availability';
const modelPreference=node('form');modelPreference.id='model-preference-form';modelPreference.dataset.dirty='false';
const modelPolicyLabel=node('label','Default for Auto');modelPolicyLabel.htmlFor='model-policy';
const modelPolicy=node('select');modelPolicy.id='model-policy';modelPolicy.disabled=true;
const modelPolicySave=node('button','Save default','primary');modelPolicySave.type='submit';modelPolicySave.disabled=true;
const modelPolicyCancel=node('button','Cancel policy edits','quiet');modelPolicyCancel.type='button';modelPolicyCancel.disabled=true;
const modelPreferenceResult=node('p');modelPreferenceResult.id='model-preference-result';modelPreferenceResult.setAttribute('role','status');
modelPreference.append(modelPolicyLabel,modelPolicy,modelPolicySave,modelPolicyCancel,modelPreferenceResult);
const modelCards=node('div',undefined,'overview-grid');modelCards.id='model-profiles';
const modelRefresh=node('button','Refresh availability','quiet');modelRefresh.id='refresh-model-controls';modelRefresh.type='button';
modelsDialog.append(node('h2','Models'),node('p','Choose how Auto selects a model. Your reviewed memory, imported knowledge and project scope are shared across models. Qwen 4 uses the installed native runner for chat.','muted'),modelNotice,modelAvailability,modelPreference,node('p','Qwen 4 reports a missing checkpoint or low RAM. The other Auto policies can use a smaller model when their preferred model is unavailable. RAM thresholds are guidance, not a guarantee of capacity. Installed profiles and running models are different; see Runtime for the current runner response.','muted'),modelCards,modelRefresh);
let modelControlsData=null,modelControlsRequest=0,modelPreferenceSaving=false;
const modelPolicyDescriptions={qwen4:'Qwen 4 · use the local Qwen 4 model for chat',qwen4_abliterated:'Qwen 4 · Less restrictive community checkpoint',classic:'Classic · original task routing',adaptive:'Adaptive · profiles for chat and analysis; coder for code',fast:'Fast · prefer the lightest profile',balanced:'Balanced · prefer the mixed GPU/RAM profile',heavy:'Heavy · prefer the large profile when RAM allows'};
function modelControlsBusyChanged(){modelPolicy.disabled=!modelControlsData||modelPreferenceSaving||state.busy;modelPolicySave.disabled=!modelControlsData||modelPreferenceSaving||state.busy;modelPolicyCancel.disabled=!modelControlsData||modelPreferenceSaving;for(const button of modelCards.querySelectorAll('button'))button.disabled=state.busy||button.dataset.available!=='true';}
modelPolicy.onchange=()=>{modelPreference.dataset.dirty='true';modelPreferenceResult.textContent='Unsaved routing choice. Save it to change Auto for future turns.';};
async function refreshModelControls(){
 const request=++modelControlsRequest;modelNotice.textContent='Checking installed profiles and RAM availability…';let data;
 try{data=await api('model-settings');}catch(error){if(request!==modelControlsRequest)return;modelNotice.textContent='Model availability could not be refreshed. '+error.message;throw error;}if(request!==modelControlsRequest)return;
 const previous=modelControlsData;modelControlsData=data;modelNotice.textContent='Availability checked '+new Date().toLocaleTimeString()+'. Refresh to check again.';
 modelAvailability.replaceChildren(node('p',(typeof data.available_memory_gib==='number'?data.available_memory_gib.toFixed(1)+' GiB RAM available':'RAM availability unknown')+' · '+(data.native_default?data.qwen4_budget.context_tokens:data.context_tokens).toLocaleString()+' token context'));
 if(data.ollama_error)modelAvailability.append(node('p',data.ollama_error,'conflict'));
 if(!data.automatic_routing_enabled)modelAvailability.append(node('p','Automatic routing is disabled in your startup settings. The configured model is used unless you select one manually.','conflict'));
 const editing=modelPreference.dataset.dirty==='true'||modelPreference.contains(document.activeElement);
 if(!editing){modelPolicy.replaceChildren();for(const [id,name] of Object.entries(data.policies)){const option=node('option',modelPolicyDescriptions[id]||name);option.value=id;modelPolicy.append(option);}modelPolicy.value=data.policy;modelPreference.dataset.dirty='false';}
 else if(previous&&previous.policy!==data.policy)modelPreferenceResult.textContent='The saved Auto policy changed elsewhere. Your unsaved choice is retained. Cancel policy edits to load the saved choice.';
 modelCards.replaceChildren();for(const profile of data.profiles){const card=section(data.policies[profile.id]||profile.id);card.append(node('p',profile.description),node('small',profile.model),node('p',(profile.installed?'Installed':'Not installed')+' · needs '+profile.minimum_ram_gib+' GiB available RAM'),node('p',profile.ram_ready?'RAM threshold met':'Below RAM threshold',profile.ram_ready?'muted':'conflict'));if(profile.capacity_feasible===false)card.append(node('p','This profile exceeds the observed physical RAM capacity. Keep it installed for a larger machine, or choose a smaller profile.','conflict'));
  const use=node('button','Use '+(data.policies[profile.id]||profile.id)+' for this chat','quiet');use.type='button';use.dataset.available=String(!!profile.installed&&!!profile.ram_ready);use.onclick=safely(()=>{if(state.busy)throw new Error('Finish or stop the current chat first.');refreshModelPicker(data.models,data.policy);$('model').value=profile.model;$('model').dispatchEvent(new Event('change'));if(typeof selectWorkspace==='function')selectWorkspace('chat',{focus:false});$('prompt').focus();notice('Selected '+(data.policies[profile.id]||profile.id)+'. Send your message when ready.');});card.append(use);modelCards.append(card);
 }modelControlsBusyChanged();
}
modelPreference.onsubmit=async event=>{event.preventDefault();if(!modelControlsData)return;modelPreferenceResult.textContent='';modelPreferenceSaving=true;modelControlsBusyChanged();const policy=modelPolicy.value;
 try{if(state.busy)throw new Error('Finish or stop the current chat before changing models.');++modelControlsRequest;await api('model-settings',{policy});modelPreference.dataset.dirty='false';modelPolicySave.blur();modelPolicy.blur();refreshModelPicker(modelControlsData.models,policy);$('model').value='';$('model').dispatchEvent(new Event('change'));modelPreferenceResult.textContent='Saved. Auto will use '+modelControlsData.policies[policy]+' for your next turn.';await refreshModelControls();}catch(error){modelPreferenceResult.textContent=error.message;}finally{modelPreferenceSaving=false;modelControlsBusyChanged();}
};
modelPolicyCancel.onclick=async()=>{modelPreference.dataset.dirty='false';modelPolicyCancel.blur();modelPolicy.blur();modelPreferenceResult.textContent='';if(modelControlsData)modelPolicy.value=modelControlsData.policy;try{await refreshModelControls();}catch{}};
modelRefresh.onclick=async()=>{try{await refreshModelControls();}catch{}};
const openModels=node('button','Models','quiet');openModels.id='open-models';openModels.onclick=()=>{if(typeof selectWorkspaceSection==='function')selectWorkspaceSection('settings','models');};document.querySelector('.header-actions').append(openModels);
// Keep the token and bracket rules aligned with citations.py, including Unicode
// word boundaries. A longer or malformed identifier can never match by prefix.
function answerSourceLabels(text){
 return typeof text==='string'?text.match(/(?<![\p{L}\p{N}_])[KMRP][0-9a-f]{16,64}(?![\p{L}\p{N}_])/gu)||[]:[];
}
function answerSnapshotKey(source){
 const fields=['title','path','record_id','text','occurred_at','start_line','end_line','platform','author','role','author_is_self','thread_id','context_kind','project_item_id','note','quote','note_basis','item_status','item_kind','project_revision','project_status','memory_updated_at','recorded_by','line_basis','evidence_current'];
 const displayed=Object.fromEntries(fields.map(key=>[key,source[key]??null]));
 displayed.item_revision=source.item_revision??source.project_item_revision??null;displayed.item_updated_at=source.item_updated_at??source.occurred_at??null;
 displayed.message=source.kind==='message';displayed.project_context=source.match==='project_context';displayed.shortened=source.excerpt_truncated===true||source.text_truncated===true;
 const info=source.conversation;
 displayed.conversation=info?{platform:info.platform,thread_id:info.thread_id,sample_truncated:!!info.sample_truncated,sample_limit:info.sample_truncated?info.sample_limit:null,has_more:!!info.has_more,observed_senders:(info.observed_senders||[]).map(sender=>({author:sender.author,roles:sender.roles||[],is_self:!!sender.is_self}))}:null;
 return JSON.stringify(displayed,(_key,value)=>value&&typeof value==='object'&&!Array.isArray(value)?Object.fromEntries(Object.keys(value).sort().map(key=>[key,value[key]])):value);
}
function answerEvidence(turn,answer){
 const sources=new Map();const directSnapshots=new Map();const seenSnapshots=new Map();
 for(const source of turn.sources||[]){
  if(typeof source?.source_id!=='string'||!/^[KMRP][0-9a-f]{16,64}$/.test(source.source_id))continue;
  const previous=sources.get(source.source_id);
  if(!previous||(previous.available_via==='saved_summary'&&source.available_via!=='saved_summary'))sources.set(source.source_id,source);
  if(source.available_via!=='saved_summary'){
   if(!directSnapshots.has(source.source_id)){directSnapshots.set(source.source_id,[]);seenSnapshots.set(source.source_id,new Set());}
   const key=answerSnapshotKey(source);const seen=seenSnapshots.get(source.source_id);
   if(!seen.has(key)){seen.add(key);directSnapshots.get(source.source_id).push(source);}
  }
 }
 const variants=new Map([...directSnapshots].filter(([_id,snapshots])=>snapshots.length>1).map(([id,snapshots])=>[id,snapshots.slice(1)]));
 const cited=new Set(Array.from(answer.matchAll(/\[([^\]\n]+)\]/g)).flatMap(match=>answerSourceLabels(match[1])));
 const referenced=new Set(answerSourceLabels(answer));
 const bare=new Set([...referenced].filter(label=>!cited.has(label)));
 const unknown=[...referenced].filter(label=>!sources.has(label));
 const knownCited=[...sources.keys()].filter(label=>cited.has(label));
 const knownBare=[...sources.keys()].filter(label=>bare.has(label));
 const available=[...sources.keys()].filter(label=>!referenced.has(label));
 const matched=knownCited.length+knownBare.length;
 let summary=matched?matched+' saved source'+(matched===1?'':'s')+' referenced.':sources.size?'No saved source references found in this answer.':'No source snapshots saved for this turn.';
 if(unknown.length)summary+=' '+unknown.length+' unknown source reference'+(unknown.length===1?'':'s')+'.';
 if(bare.size)summary+=' '+bare.size+' source ID'+(bare.size===1?'':'s')+' referenced without brackets.';
 return {sources,variants,cited,bare,unknown,knownCited,knownBare,available,summary};
}
function answerSourceKind(source){
 if(source.available_via==='saved_summary')return 'Saved continuity note';
 if(source.context_kind==='personal_memory'||source.source_id.startsWith('M'))return 'Approved memory';
 if(source.context_kind==='project_item'||source.project_item_id||source.source_id.startsWith('P'))return 'Project note';
 return 'Imported evidence';
}
function sourceSnapshotDetail(card,label,value){
 if(value!==undefined&&value!==null&&value!=='')card.append(node('p',label+': '+value,'evidence-snapshot-detail'));
}
function answerSourceCard(source,reference,variants=[],isVariant=false){
 const kind=answerSourceKind(source);const card=section(source.title||source.path||source.source_id);
 card.classList.add(isVariant?'answer-source-variant':'answer-source-card');if(isVariant)card.dataset.snapshotSourceId=source.source_id;else card.dataset.sourceId=source.source_id;card.dataset.reference=reference;
 const tags=node('div',undefined,'evidence-tags');tags.append(node('span',kind,'evidence-kind'),node('span',reference==='cited'?'Cited in this answer':reference==='bare'?'Referenced without brackets':'Available in context','evidence-reference'));card.append(tags,node('code',source.source_id,'evidence-identifier'));
 const project=source.context_kind==='project_item'||!!source.project_item_id||source.source_id.startsWith('P');
 const memory=source.context_kind==='personal_memory'||source.source_id.startsWith('M');
 if(source.available_via==='saved_summary'){
  card.append(node('p','Evidence retained through a saved continuity note. The note was machine-generated and explicitly saved; its claims still need checking against the original evidence.','muted'));
  sourceSnapshotDetail(card,'Saved note',source.summary_title);
 }
 if(project){
  card.append(node('p','Reviewed project item snapshot','muted'));
  const sourced=source.note_basis==='sourced_note'||!!source.record_id;
  card.append(node('p',sourced?'Source-backed project note · supporting quote retained separately.':'User project note · no imported supporting quote.','muted'));
  sourceSnapshotDetail(card,'Item revision',source.item_revision??source.project_item_revision);
  sourceSnapshotDetail(card,'Item status',source.item_status);
  if(source.item_revision===undefined&&source.project_item_revision===undefined&&source.item_status===undefined)card.append(node('p','This older snapshot does not include an item revision or status.','muted'));
  sourceSnapshotDetail(card,'Item kind',source.item_kind);
  sourceSnapshotDetail(card,'Project revision',source.project_revision);
  sourceSnapshotDetail(card,'Project status',source.project_status);
  sourceSnapshotDetail(card,'Note saved',source.item_updated_at??source.occurred_at);
  if(typeof source.note==='string'){
   card.append(node('h4','Saved project note'),node('pre',source.note));
   if(source.quote)card.append(node('h4','Supporting quote saved with the note'),node('pre',source.quote));
  }else card.append(node('pre',source.text||''));
 }else{
  if(memory){card.append(node('p','Personal memory snapshot · an explicitly approved value, not independent verification.','muted'));sourceSnapshotDetail(card,'Memory saved',source.memory_updated_at);sourceSnapshotDetail(card,'Recorded by',source.recorded_by);}
  else{
   card.append(node('p',source.match==='project_context'?'Recent project evidence; no direct word match':source.line_basis||'Saved source excerpt','muted'));
   if(Number.isInteger(source.start_line)&&Number.isInteger(source.end_line))sourceSnapshotDetail(card,'Excerpt lines',source.start_line+'–'+source.end_line);
   sourceSnapshotDetail(card,'Source date',source.occurred_at);
  }
  card.append(node('pre',source.text||''));
 }
 if(source.excerpt_truncated===true||source.text_truncated===true)card.append(node('p',source.record_id?'This saved snapshot is shortened. Open the original record to read more.':'This saved snapshot is shortened; it does not contain the full source.','muted'));
 if(source.author||source.conversation)card.append(conversationAttribution(source));
 if(source.evidence_current===true)card.append(node('small','Eligible evidence when this snapshot was saved. Current eligibility has not been checked here.','muted'));
 if(source.evidence_current===false)card.append(node('p','This saved snapshot was marked as needing evidence review.','conflict'));
 if(source.record_id){
  const original=node('button','Open original record','quiet');original.onclick=safely(()=>openRecord(source.record_id));card.append(original,node('p','Opens the current imported record. Its text or eligibility may differ from this historical snapshot.','muted'));
 }
 if(variants.length){
  const details=node('details');details.classList.add('answer-source-variants');details.append(node('summary','Other saved excerpts for this source'),node('p','These distinct excerpts share a source ID and were saved with this turn. They are shown separately; the reference counts count this source once.','muted'));
  for(const variant of variants)details.append(answerSourceCard(variant,reference,[],true));
  card.append(details);
 }
 return card;
}
function attachAnswerEvidence(element,turn,answer){
 if(!element||!turn||element.querySelector('.answer-evidence-button'))return;
 const evidence=answerEvidence(turn,answer);const {sources,variants,cited,bare,unknown,knownCited,knownBare,available,summary}=evidence;
 const status=node('p',summary,'answer-evidence-summary'+(unknown.length?' conflict':''));
 status.title='Source-ID matches only; this does not check whether the claims are true.';
 element.append(status);
 const button=node('button','Explain this answer’s evidence','quiet answer-evidence-button');button.onclick=()=>{
  const directMemory=turn.route?.response_mode==='approved_memory';const directProject=turn.route?.response_mode==='reviewed_project';const clarification=turn.route?.response_mode==='continuation_clarification';
  const introduction=clarification?'JARVIS asked you to name a topic because no usable completed topic was available. No model, source search or tool was used for this clarification.':directProject?'This answer reads exact reviewed project notes without calling a model. The snapshots retain the saved wording, status and revision. A reviewed note or supporting quote does not prove work was performed.':directMemory?(sources.size?'This answer was read directly from your approved memory without calling a model. The snapshots below show the saved values at the time of this turn.':'JARVIS checked your approved memory without calling a model. No matching approved fact was available for this turn.'):'These are the sources and personal memories made available for this turn. A citation shows what the answer refers to; it does not prove the claim or reveal the model’s reasoning.';
  evidenceDialog.replaceChildren();const close=node('button','Close','quiet');close.onclick=()=>evidenceDialog.close();const title=node('h2','Evidence for this answer');title.id='answer-evidence-title';evidenceDialog.setAttribute('aria-labelledby',title.id);evidenceDialog.append(close,title,node('p',introduction,'muted'),node('small',turn.created_at+' · '+turn.status+' · '+routeLabel(turn.route)));
  const retrieval=(directMemory||directProject||clarification)?null:turn.route?.retrieval;
  if(retrieval?.mode==='follow_up'){
    const context=section('Continued topic');context.append(node('p','Searched current evidence again for this topic; earlier sources and conversation history can be historical.','muted'),node('pre',typeof retrieval.query==='string'?retrieval.query:''));
    if(typeof retrieval.origin_turn_id==='string')context.append(node('small','Origin turn: '+retrieval.origin_turn_id));
    evidenceDialog.append(context);
  }else if(retrieval?.mode==='follow_up_unresolved'){
    evidenceDialog.append(node('p','No completed topic available; name what to continue.','conflict'));
  }
  evidenceDialog.append(node('p',summary,'answer-evidence-summary'+(unknown.length?' conflict':'')));
  const counts=node('dl',undefined,'evidence-counts');
  for(const [label,count] of [['Known cited sources',knownCited.length],['Known IDs without brackets',knownBare.length],['Available but not cited',available.length],['Unknown references',unknown.length]]){const metric=node('div');metric.append(node('dt',label),node('dd',String(count)));counts.append(metric);}
  evidenceDialog.append(counts,node('p','These counts check references to saved source IDs. They are not a truth score, and an available source does not mean the answer used it.','muted'));
  if(unknown.length){
   const group=section('Unknown source references');group.classList.add('evidence-group');group.dataset.reference='unknown';
   for(const label of unknown)group.append(node('p',(cited.has(label)?'Unverified citation: ':'Unknown source reference: ')+label+' has no saved source for this turn.','conflict'));
   evidenceDialog.append(group);
  }
  for(const [reference,title,labels] of [['cited','Sources cited in this answer',knownCited],['bare','Source IDs written without brackets',knownBare],['available','Available but not cited',available]]){
   if(!labels.length)continue;const group=section(title);group.classList.add('evidence-group');group.dataset.reference=reference;
   if(reference==='bare')group.append(node('p','The answer names these saved IDs without citation brackets. The answer text is preserved exactly as written.','muted'));
   if(reference==='available')group.append(node('p','These snapshots accompanied this turn, but the answer does not reference their IDs.','muted'));
   for(const label of labels)group.append(answerSourceCard(sources.get(label),reference,variants.get(label)||[]));evidenceDialog.append(group);
  }
  if(!sources.size)evidenceDialog.append(node('p',clarification?'No evidence snapshots were needed for this request to name a topic.':directProject?'No current matching reviewed project item fit this bounded readback. Check the project board and any evidence requiring review.':directMemory?'No matching approved-memory snapshot was saved for this turn.':'No source snapshots were saved for this turn. It may rely on conversation history or model knowledge. Earlier versions did not save personal-memory snapshots.','muted'));
  evidenceDialog.append(node('p',directProject?'This view preserves the reviewed project notes from this turn. Project wording, status and supporting evidence may since have changed.':directMemory?'This view preserves the result from this turn. Your saved memories may since have changed.':'This view preserves historical context, not a fresh source search. Earlier conversation messages and tool results can also affect generated answers. Sources may since have changed or been withdrawn.','muted'));evidenceDialog.showModal();
 };element.append(button);
}
