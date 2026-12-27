'use strict';
// The fixed vector vocabulary is shared by navigation, Home and the chat starter.
const uiPaths={
  edit:'m4 16 12-12a2.8 2.8 0 0 1 4 4L8 20l-5 1ZM14 6l4 4',
  remove:'M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7',
  download:'M12 3v12M7 10l5 5 5-5M4 15v5h16v-5',
  link:'m9 15 6-6M8 10l-3 3a4.2 4.2 0 0 0 6 6l3-3M16 14l3-3a4.2 4.2 0 0 0-6-6l-3 3',
  web:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0ZM3 12h18M12 3q-8 9 0 18 8-9 0-18Z',
  share:'M9 11l7-4m-7 6 7 4M9 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0M21 5a3 3 0 1 1-6 0 3 3 0 1 1 6 0M21 19a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  emergency:'M12 2 3 6v6c0 5 6 9 9 10 3-1 9-5 9-10V6z M12 7v5 M12 16v.1',
  security:'M12 2 3 6v6c0 5 6 9 9 10 3-1 9-5 9-10V6z M8.5 12l2.5 2.5 5-5',
  compute:'M5 5h14v14H5zM9 9h6v6H9zM9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3',
  agents:'M8 7h8M5 10v5m14-5v5M2 4h6v6H2zM16 4h6v6h-6zM2 15h6v5H2zM16 15h6v5h-6zM8 17h8',
  phone:'M7 2h10a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2ZM11 18h2',
  computers:'M4 4h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2ZM12 17v4M7 21h10',
  logo:'M4 8 12 3l8 5v8l-8 5-8-5v-4l8 5 4-2.5V9.8M8 10.5l4-2.4v5',
  home:'M3 10 12 3l9 7v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1Z',
  chat:'M21 11.5a9 9 0 0 1-12.8 8.2L3 21l1.3-5.3A9 9 0 1 1 21 11.5ZM8 10h8M8 14h5',
  library:'M3 4h4v16H3zM10 4v16m4-15 4-1 4 15-4 1z',
  code:'M8 6 2 12l6 6M16 6l6 6-6 6M14 3l-4 18',
  cube:'M12 2 2.5 7.4v10L12 22l9.5-4.6v-10ZM2.5 7.4 12 13l9.5-5.6M12 13v9',
  projects:'M3 6a2 2 0 0 1 2-2h5l2.5 3H19a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2ZM3 10h18',
  memory:'M12 6a3 3 0 0 0-6-.4A4 4 0 0 0 4 12a4 4 0 0 0 2 6.6A3 3 0 0 0 12 18V6a3 3 0 0 1 6-.4A4 4 0 0 1 20 12a4 4 0 0 1-2 6.6A3 3 0 0 1 12 18M6 6q0 3 2 3m10-3q0 3-2 3m-4 3q-4 0-4 3m4-2q4 0 4 3',
  learning:'M2 9 12 4l10 5-10 5ZM6 11v6q6 5 12 0v-6m4-2v7',
  activity:'M2 12h5l3-9 4 18 3-9h5',
  settings:'M10 3h4l.7 2.3 2 .9 2.3-.9 2 3.5-1.8 1.7v3l1.8 1.7-2 3.5-2.3-.9-2 .9L14 21h-4l-.7-2.3-2-.9-2.3.9-2-3.5 1.8-1.7v-3L3 8.8l2-3.5 2.3.9 2-.9zM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  inbox:'M2 13 6 4h12l4 9v6a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1ZM2 13h6l1.5 3h5l1.5-3h6',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0ZM15 15l6 6',
  sun:'M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5',
  moon:'M21 13a9 9 0 0 1-10-10A9 9 0 1 0 21 13Z',
  more:'M4 12h.55m7.45 0h.55m7.45 0h.55',
  plus:'M12 4v16M4 12h16',right:'M5 12h14m-6-6 6 6-6 6',out:'M5 19 18 6M7 6h11v11',
  next:'M9 6l6 6-6 6',menu:'M3 6h18M3 12h18M3 18h18',close:'M6 6l12 12M6 18 18 6',
  refresh:'M20 10a8 8 0 1 0-1 6M20 4v6h-6',lock:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 14v3',
  pages:'M5 3h10l4 4v14H5ZM14 3v5h5M9 12h6m-6 4h4',
  spark:'m10 3 2.4 6.6L19 12l-6.6 2.4L10 21l-2.4-6.6L1 12l6.6-2.4ZM19 2v5m-2.5-2.5h5',
  clock:'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M12 7v5l3 2',
  check:'m4 12 5 5L20 6',up:'M12 20V4m-7 7 7-7 7 7',
};
function vector(tag,attrs={}){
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
// A single static illustration. Geometry stays local and independent of telemetry.
function homeRibbon(){
  const svg=vector('svg',{class:'home-ribbon',viewBox:'0 0 740 260',
    preserveAspectRatio:'none','aria-hidden':true,focusable:'false'});
  const defs=vector('defs');
  const ink=vector('linearGradient',{id:'ribbon-ink',x1:'0%',x2:'100%',y1:'30%',y2:'65%'});
  for(const [offset,color] of [[0,'var(--accent)'],[.46,'var(--iris)'],[.76,'var(--accent)'],[1,'var(--mint)']])
    ink.append(vector('stop',{offset,'stop-color':color}));
  defs.append(ink);
  const lines=vector('g',{fill:'none',stroke:'url(#ribbon-ink)'});
  // Interpolate two groups of Bezier curves instead of animating a canvas.
  for(let i=0;i<34;i++){
    const t=i/33;
    const d='M0 '+(150+165*t)+' C200 '+(240-180*t)+' 229 '+(25+330*t)+' 411 '+(116+51*t)
      +' S592 '+(0+342*t)+' 765 '+(56-65*t);
    lines.append(vector('path',{d,opacity:.18+.55*t,'stroke-width':i===33?2:.9}));
  }
  for(let i=0;i<15;i++){
    const t=i/14;
    const d='M48 '+(205-83*t)+' C289 '+(16+190*t)+' 405 '+(354-330*t)+' 560 '+(144-39*t)
      +' S670 '+(55+158*t)+' 760 '+(134+72*t);
    lines.append(vector('path',{d,opacity:.16+.34*t,'stroke-width':.8}));
  }
  svg.append(defs,lines);
  for(const [x,y,r] of [[420,48,2],[382,94,1.3],[558,63,2.4],[486,205,2],[680,82,1.3],[636,221,1.6],[722,35,2],[344,193,1.4]]){
    svg.append(vector('circle',{cx:x,cy:y,r:r*4,fill:'var(--accent)',opacity:.09}),
      vector('circle',{cx:x,cy:y,r,fill:'var(--accent)'}));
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
const homeActions=node('div',undefined,'home-actions');
function homeChoice(id,label,description,icon,open){
  const button=hbutton('',open);
  button.id=id;
  button.className='home-choice';
  button.setAttribute('aria-label',label);
  const copy=node('span');
  const detail=node('small',description);
  detail.id=id+'-detail';
  button.setAttribute('aria-describedby',detail.id);
  copy.append(node('strong',label),detail);
  button.append(uiIcon(icon,20),copy,uiIcon('right',16));
  return button;
}
function launchModelChat(){
  if(typeof window.openModelChat==='function')return window.openModelChat();
  throw new Error('Refresh JARVIS to open model chat.');
}
const homeModels=homeChoice('home-model-chat','Model Chat','','computers',launchModelChat);
homeModels.setAttribute('aria-haspopup','dialog');
const modelSummary=homeModels.querySelector('small');
$('chat-fresh').prepend(uiIcon('plus',16));
const homeClose=homeChoice('home-open-chat','Personal chat','Saved · Memory and tools','chat',()=>{
  if(state.conversation||state.project||state.transcriptLoading){freshPersonalChat();return;}
  if(selectWorkspace('chat',{focus:false}))$('prompt').focus();
});
function openHomeSearch(){
  if(selectLibrarySection('search'))$('knowledge-query')?.focus();
}
const homeSearch=homeChoice('home-open-library','Search library','Messages and documents','search',openHomeSearch);
const homeSample=homeChoice('home-sample','Try a sample note','No model required','pages',()=>stageLibrarySample());
homeActions.append(homeClose,homeModels,homeSample,homeSearch);
const homeBanner=node('div',undefined,'home-banner');
homeBanner.append(homeRibbon(),homeDate,greeting,homeActions);
homeHero.append(homeBanner);
const overviewHead=node('div',undefined,'overview-head');
const homeHeading=node('h3','Your workspace');
overviewHead.append(homeHeading,homeNotice,homeRefresh);
function updateGreeting(firstRun){
  const date=new Date();
  const hour=date.getHours();
  const period=hour<12?'morning':hour<18?'afternoon':'evening';
  greeting.textContent=firstRun?'Welcome to JARVIS':'Good '+period+(state.displayName?', '+state.displayName:'');
  greeting.append(node('span','.'));
  homeDate.textContent=firstRun?'Getting started':date.toLocaleDateString(undefined,{weekday:'long',month:'long',day:'numeric'});
  homeHeading.textContent=firstRun?'Explore your workspace':'Your workspace';
  homeSample.hidden=!firstRun;
  homeSearch.hidden=firstRun;
  modelSummary.textContent=firstRun&&!state.hasChatModel?
    'Temporary · Set up a model':
    'Temporary · Compare replies';
}
updateGreeting(false);
// Navigation stays available while dashboard counts are loading or offline.
const homeLaunch=node('div',undefined,'home-launch');
homeLaunch.setAttribute('role','group');
homeLaunch.setAttribute('aria-label','Quick actions');
for(const [icon,label,detail,go] of [
  ['agents','Use agents','Choose a PC or phone',()=>$('open-agents').click()],
  ['computers','Manage PCs','Pair, check or pause',()=>selectWorkspaceSection('settings','computers')],
  ['phone','Connect iPhone','Private Wi-Fi or USB',()=>selectWorkspaceSection('settings','phone')],
  ['inbox','Import files','Check inbox progress',()=>selectLibrarySection('imports')],
  ['learning','Train a model','Review examples first',()=>selectWorkspace('learning')],
  ['activity','Adjust tokens','Context and reply size',()=>selectWorkspaceSection('settings','tokens')],
]){
  const button=hbutton('',go);
  button.id='home-go-'+icon;
  button.setAttribute('aria-label',label);
  button.title=detail;
  button.append(uiIcon(icon,18),node('span',label));
  homeLaunch.append(button);
}
const homeMore=node('details',undefined,'home-more');
homeMore.append(node('summary','More actions and settings'),homeLaunch);
homeContent.append(homeMore);
homeDialog.append(homeHero,overviewHead,homeContent);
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
function homeSetup(hasModel){
  const guides=node('div',undefined,'home-setup');
  for(const [icon,title,text,label,go] of [
    ['library','Find an answer','Try a sample note, Upload to inbox, Scan inbox now if automatic scanning is off, then search Fernlight.',
      'Search library',openHomeSearch],
    ['chat',hasModel?'Start a conversation':'Choose your first model',hasModel
      ?'Open chat and type a question. Leave the model on Auto if you’re unsure.'
      :'Choose a model for this PC. You can use the library while it downloads.',
      hasModel?'Choose a model':'Check models',()=>selectWorkspaceSection('settings','models')],
    ['memory','Personal memory','See what JARVIS remembers about you. Edit or delete a fact at any time.',
      'Inspect memory',()=>selectMemorySection('approved')]
  ]){
    const card=node('article',undefined,'home-guide '+icon);
    const mark=node('span',undefined,'home-mark');
    mark.append(uiIcon(icon,21));
    card.append(mark,node('h4',title),node('p',text),homeLink(label,go));
    guides.append(card);
  }
  return guides;
}
function replaceHomePanels(before,after,guide=null){
  // Keep active shortcuts and the setup guide attached. Moving their nodes
  // during a refresh loses keyboard focus and interrupts pending clicks.
  for(const child of Array.from(homeContent.children)){
    if(child!==homeMore&&child!==guide)child.remove();
  }
  if(guide&&!guide.isConnected)homeMore.before(guide);
  homeContent.prepend(...before);
  homeContent.append(...after);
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
  const firstRun=!data.conversations.length&&!data.projects.length&&!memory.approved&&!memory.pending&&
    !inbox.scanned&&!Object.values(imports).some(Boolean)&&!Object.values(data.ocr).some(Boolean);
  updateGreeting(firstRun);
  if(firstRun){
    const guide=homeContent.querySelector('.home-start')||homeDetails('How to get started');
    guide.classList.add('home-start');
    const hasModel=$('model').options.length>1;
    if(guide.dataset.hasModel!==String(hasModel)){
      guide.dataset.hasModel=String(hasModel);
      guide.querySelector('.home-setup')?.remove();
      guide.append(homeSetup(hasModel));
    }
    replaceHomePanels([alerts],[homeDiagnostics(data)],guide);
    return;
  }
  const metrics=node('div',undefined,'home-metrics');
  const incoming=homeMetric('inbox','Inbox',imports.complete,imports.complete===1?'completed import':'completed imports','Open imports',()=>selectLibrarySection('imports'));
  incoming.append(homeLink('Organize files',()=>selectLibrarySection('organizer'),'Organize inbox files'));
  const facts=homeMetric('memory','Personal memory',memory.approved,memory.approved===1?'approved fact':'approved facts','Review personal facts',()=>selectMemorySection('approved'));
  facts.append(homeLink('Review proposals',()=>selectMemorySection('review')));
  const active=data.projects.filter(p=>p.status==='active');
  const projects=homeMetric('projects','Projects',active.length,active.length===1?'active project':'active projects','Manage projects',()=>selectWorkspace('projects'));
  projects.id='home-projects';
  projects.append(homeLink('Open projects',()=>selectWorkspace('projects')));
  metrics.append(incoming,facts,projects);
  const panels=node('div',undefined,'home-panels');
  const recent=section('Recent conversations');
  const chatTitle=recent.querySelector('h3');
  chatTitle.append(homeLink('View all',showAllConversations,'View all conversations'));
  for(const chat of data.conversations){
    const date=new Date(chat.updated_at);
    const time=Number.isFinite(date.getTime())?date.toLocaleDateString(undefined,{month:'short',day:'numeric'}):'';
    const row=homeRow('chat',chat.title,time,()=>openConversation(chat.id),chat.title);
    row.dataset.chatId=chat.id;
    recent.append(row);
  }
  if(!data.conversations.length){
    const empty=node('div',undefined,'home-empty');
    empty.append(uiIcon('chat',25),node('p','Your conversations will appear here.'),
      homeLink('Start a chat',freshPersonalChat));
    recent.append(empty);
  }
  const review=section('Next steps');
  review.classList.add('home-next');
  const problems=(imports.partial||0)+(imports.error||0)+(imports.interrupted||0);
  const rows=[
    ['memory','Review proposed facts',memory.pending,()=>selectMemorySection('review')],
    ['inbox','Organize waiting files',inbox.counts.waiting,()=>selectLibrarySection('organizer')],
    ['library','Check incomplete imports',problems,()=>selectLibrarySection('imports')],
    ['pages','Review extracted pages',data.ocr.pending,()=>selectLibrarySection('images')],
  ];
  for(const [icon,title,count,fn] of rows){
    if(!count)continue;
    const row=homeRow(icon,title,Number(count).toLocaleString(),fn);
    row.classList.add('pending');
    review.append(row);
  }
  if(memory.conflicts)review.append(homeRow('memory','Resolve names with conflicts',memory.conflicts,()=>selectMemorySection('review')));
  if(!rows.some(row=>row[2])&&!memory.conflicts&&!memory.sources_needing_review&&!inbox.truncated&&!alerts.childElementCount){
    const clean=node('div',undefined,'home-clear');
    clean.append(uiIcon('check',18),node('strong','All caught up'));
    review.append(clean);
  }
  // Surface recent projects alongside outstanding reviews. Keep longer lists folded.
  const visibleProjects=Math.max(1,Math.min(3,6-review.childElementCount));
  const projectRow=project=>homeRow('projects',project.name,
    project.open_items?project.open_items+' open':'Continue',()=>openProjectBrief(project.id),'Continue '+project.name);
  if(active.length)review.append(...active.slice(0,visibleProjects).map(projectRow));
  else review.append(homeRow('projects','Create a project space','',()=>selectWorkspace('projects')));
  panels.append(recent,review);
  const after=[];
  if(active.length>visibleProjects){
    const more=homeDetails('Other active projects ('+(active.length-visibleProjects)+')');
    more.append(...active.slice(visibleProjects).map(projectRow));
    after.push(more);
  }
  replaceHomePanels([alerts,panels,metrics],[...after,homeDiagnostics(data)]);
}
let homeRefreshVersion=0;
window.addEventListener('jarvis-chat-deleted',({detail:id})=>{
  ++homeRefreshVersion;
  homeContent.querySelector('[data-chat-id="'+id+'"]')?.remove();
  if($('shell').dataset.view==='home')
    refreshHome().catch(error=>{homeNotice.textContent=error.message;});
});
async function refreshHome(){
  const request=++homeRefreshVersion;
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
 const actions=node('div',undefined,'dialog-actions');const warning=node('p','','conflict');warning.setAttribute('role','alert');briefDialog.append(warning);
 const start=hbutton('Start a scoped chat',()=>{
   try{startProjectChat(data.project);}catch(error){warning.textContent=error.message;return;}
   briefDialog.close();homeDialog.close();$('prompt').focus();
 });start.disabled=data.project.status!=='active';actions.append(start,hbutton('Manage this project',async()=>{briefDialog.close();homeDialog.close();await window.jarvisProjects.open();await openProject(id);}));briefDialog.append(actions);if(!briefDialog.open)briefDialog.showModal();
}
const evidenceDialog=node('dialog');evidenceDialog.id='answer-evidence-dialog';document.body.append(evidenceDialog);
window.addEventListener('jarvis-chat-deleted',({detail:id})=>{
  if(evidenceDialog.dataset.chatId===String(id)){
    evidenceDialog.close();
    evidenceDialog.replaceChildren();
    delete evidenceDialog.dataset.chatId;
  }
});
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
// Reuse the inventory snapshot and the chat picker. Advice never loads a model.
const advisor=node('section');advisor.id='model-advisor';
advisor.setAttribute('aria-labelledby','advisor-title');
const advisorTop=node('div',undefined,'advisor-row');
const advisorTitle=node('h3','Recommended model');advisorTitle.id='advisor-title';
const advisorGoal=node('select');advisorGoal.id='advisor-goal';
const advisorLabel=node('label','Optimize for ');advisorLabel.htmlFor=advisorGoal.id;
for(const [value,title] of [['balanced','Everyday use'],['fast','Fast replies'],['coding','Coding']]){
 const option=node('option',title);option.value=value;advisorGoal.append(option);
}
advisorLabel.append(advisorGoal);advisorTop.append(advisorTitle,advisorLabel);
const advisorHardware=node('small','','muted');
const advisorResult=node('div');advisorResult.setAttribute('aria-live','polite');
const advisorName=node('strong');advisorName.id='advisor-model';
const advisorQuant=node('div');advisorQuant.id='advisor-quant';
const advisorReason=node('p');advisorReason.id='advisor-reason';
const advisorAction=node('div');advisorAction.id='advisor-action';
advisorResult.append(advisorName,advisorQuant,advisorReason,advisorAction);
const advisorActions=node('div',undefined,'advisor-row');
const advisorUse=node('button','Use in chat','primary');advisorUse.id='advisor-use';advisorUse.type='button';advisorUse.disabled=true;
const advisorRefresh=node('button','Check again','quiet');advisorRefresh.id='advisor-refresh';advisorRefresh.type='button';
const advisorSource=node('a','Model details');advisorSource.target='_blank';advisorSource.rel='noopener noreferrer';
advisorSource.referrerPolicy='no-referrer';advisorSource.hidden=true;
advisorActions.append(advisorUse,advisorRefresh,advisorSource);
const advisorInfo=node('details');
advisorInfo.append(node('summary','What do these numbers mean?'),node('p','MoE uses selected parts of the model for each token. Dense uses the whole network. A quant is how compactly the weights are stored. Q4 uses roughly four bits per weight. Smaller files usually use less memory.'),
 node('p','Context includes your prompt, history and reply. The suggested starting size leaves room for Linux and the model. Check again reads this PC and its installed models. It does not download anything or change your limits.'));
const advisorReview=node('small','','muted');
advisor.append(advisorTop,advisorHardware,advisorResult,advisorActions,advisorReview,advisorInfo);
modelsDialog.insertBefore(advisor,modelAvailability);
let advice=null;
function advisorPick(){return advice?.picks?.[advisorGoal.value];}
function advisorButtons(){
 const pick=advisorPick();
 advisorUse.disabled=state.busy||modelPreferenceSaving||!pick?.installed||!pick.can_use||!modelControlsData?.models?.includes(pick.model);
}
function displayAdvisor(status=''){
 const pick=advisorPick();
 advisorButtons();
 advisorHardware.textContent=advice?.hardware||'';
 advisorName.textContent=pick?.name||status;
 advisorQuant.replaceChildren();advisorAction.replaceChildren();
 advisorReason.textContent=pick?.reason||'';
 advisorSource.hidden=true;advisorSource.removeAttribute('href');
 advisorReview.textContent=advice?'Offline shortlist checked '+advice.reviewed+' · Estimated fit and speed.':'';
 if(!pick?.model)return;
 for(const item of [pick.kind,pick.quant,pick.size_gb+' GB files',pick.context.toLocaleString()+' starting context',pick.installed?'Installed':'Not installed']){
  advisorQuant.append(node('span',item));
 }
 if(pick.action){
  advisorAction.append(node('span','To install with Ollama, run '),node('code',pick.action));
 }else advisorAction.append(node('small',pick.runtime+' · '+pick.model,'muted'));
 if(/^https:\/\/(ollama\.com\/library|huggingface\.co)\//.test(pick.source)){
  advisorSource.href=pick.source;advisorSource.hidden=false;
 }
}
advisorGoal.onchange=()=>displayAdvisor();
advisorRefresh.onclick=()=>modelRefresh.click();
advisorUse.onclick=safely(()=>{
 const pick=advisorPick();advisorButtons();if(advisorUse.disabled)return;
 refreshModelPicker(modelControlsData.models,modelControlsData.policy);
 if(!Array.from($('model').options).some(option=>option.value===pick.model)){
  modelNotice.textContent='This model is no longer in Chat. Check again.';advisorUse.disabled=true;return;
 }
 if(!selectWorkspace('chat',{focus:false}))return;
 $('model').value=pick.model;$('model').dispatchEvent(new Event('change'));
 $('prompt').focus();notice('Selected '+pick.name+' for this chat. Send your message when ready.');
});
const modelPolicyDescriptions={qwen4:'Qwen 4 · use the local Qwen 4 model for chat',qwen4_abliterated:'Qwen 4 · Less restrictive community checkpoint',classic:'Classic · original task routing',adaptive:'Adaptive · profiles for chat and analysis; coder for code',fast:'Fast · prefer the lightest profile',balanced:'Balanced · prefer the mixed GPU/RAM profile',heavy:'Heavy · prefer the large profile when RAM allows'};
function modelControlsBusyChanged(){advisorButtons();modelPolicy.disabled=!modelControlsData||modelPreferenceSaving||state.busy;modelPolicySave.disabled=!modelControlsData||modelPreferenceSaving||state.busy;modelPolicyCancel.disabled=!modelControlsData||modelPreferenceSaving;for(const button of modelCards.querySelectorAll('button'))button.disabled=state.busy||button.dataset.available!=='true';}
modelPolicy.onchange=()=>{modelPreference.dataset.dirty='true';modelPreferenceResult.textContent='Unsaved routing choice. Save it to change Auto for future turns.';};
async function refreshModelControls(refresh=false){
 const request=++modelControlsRequest;advice=null;displayAdvisor('Checking this PC…');modelNotice.textContent='Checking installed profiles and RAM availability…';let data;
 try{data=await api('model-settings',undefined,{refresh});}catch(error){if(request!==modelControlsRequest)return;displayAdvisor('Check this PC again.');modelNotice.textContent='Model availability could not be refreshed. '+error.message;throw error;}if(request!==modelControlsRequest)return;
 // Use this inventory for Chat too. A newly pulled model should be selectable
 // without reloading the app. Preserve an explicit pick on a provider outage.
 const picked=$('model').value;
 if(!state.busy&&Array.isArray(data.models)){
  if(data.ollama_error){
   state.connectionLabel=data.models.length?'Local models available':state.setupOffered?'Ready for setup':'Ollama unavailable';
   $('connection').textContent=state.connectionLabel;
  }else if(data.token_budget&&data.qwen4_budget){
   applyChatStatus({...data,model_policy:data.policy});
  }
 }
 const previous=modelControlsData;modelControlsData=data;advice=data.advisor;displayAdvisor('No model advice available.');modelNotice.textContent='Availability checked '+new Date().toLocaleTimeString()+'. Refresh to check again.';
 if(picked&&!$('model').value)modelNotice.textContent+=' The selected model is no longer listed. Chat is now set to Auto.';
 modelAvailability.replaceChildren(node('p',(typeof data.available_memory_gib==='number'?data.available_memory_gib.toFixed(1)+' GiB RAM available':'RAM availability unknown')+' · '+(data.native_default?data.qwen4_budget.context_tokens:data.context_tokens).toLocaleString()+' token context'));
 if(data.ollama_error&&!state.setupOffered)modelAvailability.append(node('p',data.ollama_error,'conflict'));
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
modelRefresh.onclick=async()=>{try{await refreshModelControls(true);}catch{}};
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
 const sources=new Map(), variants=new Map(), seenSnapshots=new Map();
 for(const source of turn.sources||[]){
  const id=source?.source_id;
  if(typeof id!=='string'||!/^[KMRP][0-9a-f]{16,64}$/.test(id))continue;
  const previous=sources.get(id);
  if(!previous||previous.available_via==='saved_summary'&&source.available_via!=='saved_summary'){
    sources.set(id,source);
    continue;
  }
  // Most ids occur once. Only serialize potentially large excerpts if
  // two direct copies must be compared to distinguish saved variants.
  if(source.available_via==='saved_summary')continue;
  if(!seenSnapshots.has(id))seenSnapshots.set(id,new Set([answerSnapshotKey(previous)]));
  const seen=seenSnapshots.get(id), key=answerSnapshotKey(source);
  if(seen.has(key))continue;
  seen.add(key);
  if(!variants.has(id))variants.set(id,[]);
  variants.get(id).push(source);
 }
 const referenced=new Set(answerSourceLabels(answer)), cited=new Set();
 // Consume unfinished brackets through the line end once, including in
 // partial answers. Retrying each '[' can freeze a long transcript.
 if(referenced.size){
  for(const [,text,end] of answer.matchAll(/\[([^\]\n]*)(\]|\n|$)/g)){
   if(end===']')for(const label of answerSourceLabels(text))cited.add(label);
  }
 }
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
function answerImportCoverage(turn,sources){
 // Count saved source IDs for this answer only. Repeated tool snapshots
 // share an ID, but a later copy may carry an additional coverage warning.
 const ids=new Set(),inbox=turn.route?.task==='inbox';
 let nearby=0,shortened=false,limited=false,partial=false;
 for(const source of turn.sources||[]){
  const id=source?.source_id;
  if(!sources.has(id)||source.available_via==='saved_summary'||typeof source.text!=='string'||!source.text)continue;
  if(source.context_kind==='personal_memory'||source.context_kind==='project_item'||source.project_item_id)continue;
  const neighbor=id.startsWith('R')||source.context_kind==='nearby_message';
  // K also labels ordinary workspace files. Only include known imports.
  if(!id.startsWith('R')&&!id.startsWith('K'))continue;
  if(!neighbor&&!inbox&&!source.record_id&&!String(source.path||'').startsWith('import://'))continue;
  if(!ids.has(id)&&neighbor)nearby++;
  ids.add(id);
  shortened ||= source.excerpt_truncated===true||source.text_truncated===true;
  limited ||= source.search_limited===true||source.ranking_limited===true||source.has_more===true;
  partial ||= source.partial_match===true;
 }
 if(!ids.size)return '';
 const direct=ids.size-nearby;
 const neighbors=nearby+' nearby message'+(nearby===1?'':'s');
 const detail=direct&&nearby?ids.size+' excerpts ('+direct+' direct, '+neighbors+')':
   nearby?neighbors:direct+' direct excerpt'+(direct===1?'':'s');
 let text='The local '+(inbox?'Inbox':'library')+' index supplied '+detail+' for this reply.';
 if(shortened)text+=' Some text was shortened.';
 if(limited)text+=' Search coverage was limited.';
 if(partial)text+=' Some excerpts matched only part of the query.';
 return text;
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
 const label='Explain this answer’s evidence';
 const button=node('button',label,'quiet answer-evidence-button');
 button.title=label;
 button.setAttribute('aria-label',label);
 button.setAttribute('aria-haspopup','dialog');
 button.onclick=()=>{
  const directMemory=turn.route?.response_mode==='approved_memory';const directProject=turn.route?.response_mode==='reviewed_project';const clarification=turn.route?.response_mode==='continuation_clarification';
  const introduction=clarification?'JARVIS asked you to name a topic because no usable completed topic was available. No model, source search or tool was used for this clarification.':directProject?'This answer reads exact reviewed project notes without calling a model. The snapshots retain the saved wording, status and revision. A reviewed note or supporting quote does not prove work was performed.':directMemory?(sources.size?'This answer was read directly from your approved memory without calling a model. The snapshots below show the saved values at the time of this turn.':'JARVIS checked your approved memory without calling a model. No matching approved fact was available for this turn.'):'These are the sources and personal memories made available for this turn. A citation shows what the answer refers to; it does not prove the claim or reveal the model’s reasoning.';
  evidenceDialog.dataset.chatId=state.conversation;
  evidenceDialog.replaceChildren();const close=node('button','Close','quiet');close.onclick=()=>evidenceDialog.close();const title=node('h2','Evidence for this answer');title.id='answer-evidence-title';evidenceDialog.setAttribute('aria-labelledby',title.id);evidenceDialog.append(close,title,node('p',introduction,'muted'),node('small',turn.created_at+' · '+turn.status+' · '+routeLabel(turn.route)));
  const imported=directMemory||directProject||clarification?'':answerImportCoverage(turn,sources);
  if(imported)evidenceDialog.append(node('p',imported,'answer-import-coverage'));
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

// A single owner-only setup flow, reachable from Home, empty Chat and Models.
(()=>{
 const modal=node('dialog');modal.id='setup-local-model';modal.setAttribute('aria-labelledby','setup-model-title');
 const title=node('h2','Set up local chat');title.id='setup-model-title';
 const description=node('p','Checking this computer…');
 const label=node('label','Model for this computer');
 const select=node('select');select.id='setup-model-options';label.htmlFor=select.id;
 const detail=node('p','','muted');
 const meter=node('progress');meter.setAttribute('aria-label','Current file');meter.hidden=true;
 const progress=node('p');progress.setAttribute('role','status');
 const actions=node('div',undefined,'setup-actions');
 const download=node('button','Download','primary');
 const cancel=node('button','Stop download','quiet');
 const hide=node('button','Close','quiet');
 const chat=node('button','Start chatting','primary');
 for(const b of [download,cancel,hide,chat])b.type='button';
 actions.append(chat,download,cancel,hide);
 const box=node('div',undefined,'setup-model-body');
 box.append(title,description,label,select,detail,meter,progress,actions);
 modal.append(box);document.body.append(modal);
 let data,timer,request=0;
 const homeButton=node('button','Set up local chat','primary');homeButton.type='button';homeButton.id='home-model-setup';
 homeButton.hidden=true;homeBanner.append(homeButton);
 const setupButton=node('button','Download a local model','quiet');setupButton.type='button';
 advisorActions.append(setupButton);
 window.updateSetupButton=()=>{homeButton.hidden=state.hasChatModel!==false;};
 function matches(tag){
   return [...$('model').options].filter(o=>o.value.toLowerCase()===tag.toLowerCase());
 }
 function choose(){
   const choice=data?.choices.find(item=>item.tag===select.value);
   if(!choice){download.disabled=true;detail.textContent='';return;}
   const found=matches(choice.tag);
   if(found.length>1){
     download.hidden=chat.hidden=true;
     detail.textContent='There are duplicate names for this model. Check your models or choose another size.';
     return;
   }
   const installed=found.length===1;
   download.textContent='Download '+choice.gb+' GB';
   download.disabled=installed;chat.hidden=!installed;download.hidden=installed;
   detail.textContent=(installed?'Already installed. ':choice.fits?'':'Free up some memory before running this model. ')+
     (installed?'Open Chat to use it.':'Ollama will download these files from its registry. Your chats and library stay here.');
 }
 function draw(info){
   data=info;
   const active=['starting','downloading'].includes(data.phase);
   const possible=data.enabled&&data.choices.length>0;
   description.textContent=!data.enabled?'Setup only supports Ollama on this computer. Your configured server has been left alone.':
     !possible?'No model fits the detected memory and disk space. Free up space and try again.':
     data.ram+' GiB RAM · '+(data.managed?'Using the built-in CPU engine.':data.bundled?
       'Uses local Ollama if available, otherwise the built-in CPU engine.':'Requires Ollama running on this PC.');
   cancel.hidden=!active;hide.textContent=active?'Run in background':'Close';
   label.hidden=select.hidden=active||!possible;
   download.hidden=active||!possible;chat.hidden=true;detail.hidden=active||!possible;
   if(!active&&possible){
     const before=select.value;
     select.replaceChildren(...data.choices.map(c=>{
       const o=node('option',c.name+' · '+c.quant+' · '+c.gb+' GB'+(c.tag===data.recommended?' · Recommended':''));
       o.value=c.tag;return o;
     }));
     const tag=data.tag||before||data.recommended;
     if(data.choices.some(c=>c.tag===tag))select.value=tag;
     choose();
   }
   meter.hidden=!active;
   if(data.total){meter.max=data.total;meter.value=data.downloaded;}
   else meter.removeAttribute('value');
   const pct=data.total?' '+Math.floor(100*data.downloaded/data.total)+'% of current file.':'';
   progress.textContent=(active&&data.tag?data.tag+' · ':'')+data.message+pct;
   homeButton.textContent=setupButton.textContent=active?'View download':data.phase==='ready'?'Use downloaded model':'Set up local chat';
   if(active||(data.phase==='ready'&&state.busy))timer=setTimeout(()=>void update(),1300);
 }
 async function update(body){
   clearTimeout(timer);
   const turn=++request;
   cancel.disabled=download.disabled=true;
   try{
     const info=await api('model-setup',body);
     if(turn!==request)return;
     if(!state.busy&&(info.phase==='ready'||(info.phase==='idle'&&data?.phase==='starting')||(!body&&modal.open&&select.options.length===0&&info.phase==='idle'))){
       const status=await api('status',undefined,{refresh:true});
       if(turn!==request)return;
       if(!state.busy)applyChatStatus(status);
     }
     draw(info);
   }catch(error){
     if(turn!==request)return;
     progress.textContent=error.message+' Reopen setup to check again.';
     meter.hidden=true;download.disabled=false;
   }finally{if(turn===request)cancel.disabled=false;}
 }
 function open(){
   if(modal.open)return;
   select.replaceChildren();progress.textContent='';description.textContent='Checking this computer…';
   label.hidden=select.hidden=download.hidden=chat.hidden=cancel.hidden=detail.hidden=meter.hidden=true;
   hide.textContent='Close';modal.showModal();void update();
 }
 select.onchange=choose;
 download.onclick=()=>{if(select.value&&!download.disabled)void update({tag:select.value});};
 cancel.onclick=()=>void update({action:'cancel'});
 hide.onclick=()=>modal.close();
 chat.onclick=safely(()=>{
   if(state.busy){progress.textContent='Finish the current chat first.';return;}
   const found=matches(select.value);
   const installed=found.length===1&&found[0].value;
   if(!installed){void update();return;}
   modal.close();
   if(!selectWorkspace('chat',{focus:false}))return;
   $('model').value=installed;$('model').dispatchEvent(new Event('change'));$('prompt').focus();
 });
 homeButton.onclick=setupButton.onclick=open;
 window.openLocalSetup=open;
 window.resumeModelSetup=()=>{if(!request)void update();};
 window.updateSetupButton();
})();
