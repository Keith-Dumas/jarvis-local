'use strict';
// All imported and generated text uses textContent, including citation previews.
const continuity = node('dialog'); continuity.id='continuity-dialog';
const closeContinuity=node('button','Close','quiet');closeContinuity.onclick=()=>continuity.close();
continuity.append(closeContinuity,node('h2','Your shared knowledge'),node('p','Find evidence across exports, review your profile, and keep notes for next time.','muted'));
const continuityNotice=node('p','','notice');continuityNotice.id='continuity-notice';continuityNotice.setAttribute('role','status');continuity.append(continuityNotice);
function csafe(fn){return async event=>{try{continuityNotice.textContent='';await fn(event);}catch(error){continuityNotice.textContent=error.message;}};}
const searchKnowledge=node('form');searchKnowledge.id='continuity-search';
const filterFields={};
for(const [key,label,type] of [['query','Search words','text'],['platform','Platform (e.g. github, instagram, chatgpt)','text'],['author','Exact sender name','text'],['from_date','From date (UTC)','date'],['to_date','Through date (UTC)','date'],['thread_id','Conversation ID','text'],['repository','Exact repository name','text']]){
  const wrap=node('label',label);const input=node('input');input.type=type;input.name=key;input.id='knowledge-'+key;input.maxLength=key==='query'?4000:500;wrap.append(input);searchKnowledge.append(wrap);filterFields[key]=input;
}
const semanticLabel=node('label','Include semantic matches (requires indexing)');const semanticToggle=node('input');semanticToggle.type='checkbox';semanticLabel.prepend(semanticToggle);searchKnowledge.append(semanticLabel);
const findKnowledge=node('button','Search','primary');searchKnowledge.append(findKnowledge);
const summaryButton=node('button','Draft a continuity note','quiet');summaryButton.type='button';searchKnowledge.append(summaryButton);
continuity.append(searchKnowledge);
const activeKnowledgeFilters=node('p','','active-filters');activeKnowledgeFilters.id='knowledge-active-filters';continuity.append(activeKnowledgeFilters);
const knowledgeResults=node('div');knowledgeResults.id='knowledge-results';continuity.append(knowledgeResults);
function knowledgeScope(){
  const filters={};
  for(const [key,input] of Object.entries(filterFields)){
    const value=input.value.trim();
    if(key==='query'||!value)continue;
    // The platform examples are capitalized, but the index uses exact lowercase
    // platform IDs. Never change the case of sender names or other exact filters.
    filters[key]=key==='platform'&&/^(instagram|chatgpt|github)$/i.test(value)?value.toLowerCase():value;
  }
  return {query:filterFields.query.value.trim(),filters};
}
function recordButton(recordId,label='Open original record'){const button=node('button',label,'quiet');button.onclick=csafe(()=>openRecord(recordId));return button;}
function contextCard(item){const card=node('div',undefined,'card');card.append(node('strong',(item.author||'Unknown speaker')+' · '+(item.role||'')+' · '+(item.occurred_at||'Unknown date')),node('pre',item.content));card.append(recordButton(item.id));return card;}
let knowledgeRequest=0,continuityRequest=0,knowledgeKey='';
function invalidateKnowledgeSearch(){
  ++knowledgeRequest;
  findKnowledge.disabled=false;
  knowledgeResults.replaceChildren();
}
function updateKnowledgeFilters(){
  const scope=knowledgeScope();
  const key=JSON.stringify([scope,semanticToggle.checked]);
  if(key!==knowledgeKey){
    knowledgeKey=key;
    invalidateKnowledgeSearch();
  }
  const labels={platform:'Platform',author:'Speaker',from_date:'From',to_date:'Through',thread_id:'Thread',repository:'Repository',project_id:'Project'};
  activeKnowledgeFilters.textContent=Object.entries(scope.filters).map(([key,value])=>(labels[key]||key)+': '+(key==='project_id'?filterFields[key].selectedOptions[0]?.textContent||value:value)).join(' · ')||'Scope: whole library';
  if(typeof updateProcessingScope==='function')updateProcessingScope();
}
searchKnowledge.addEventListener('input',updateKnowledgeFilters);
searchKnowledge.addEventListener('change',updateKnowledgeFilters);
searchKnowledge.onsubmit=async event=>{
  event.preventDefault();
  updateKnowledgeFilters();
  const request=++knowledgeRequest;
  const current=()=>request===knowledgeRequest&&knowledgeKey===JSON.stringify([knowledgeScope(),semanticToggle.checked]);
  findKnowledge.disabled=true;
  continuityNotice.textContent='';
  knowledgeResults.replaceChildren();
  try{
    const results=await api('continuity/search',{...knowledgeScope(),semantic:semanticToggle.checked});
    if(!current())return;
    const limited=results.some(item=>item.search_limited);
    const fallback=results.some(item=>item.match==='project_context');
    const count=results.length+(results.length===1?' excerpt':' excerpts')+' (up to 10).';
    knowledgeResults.append(node('p',count+
      (fallback?' Project context may include excerpts without your search words.':'')+
      (limited?' Partial search. Try a more specific phrase.':''),'muted'));
    for(const item of results){
      const card=node('article',undefined,'card');
      const match=item.partial_match?'Matches some search terms':item.match;
      card.append(node('h3',item.title||item.path),
        node('small',item.source_id+' · '+match+' · '+(item.occurred_at||'Unknown date')),node('pre',item.text));
      if(item.record_id)card.append(recordButton(item.record_id));
      if(item.conversation)card.append(conversationAttribution(item));
      if(item.thread_id){
        const focus=node('button','Focus this conversation','quiet');
        focus.onclick=()=>{
          filterFields.thread_id.value=item.thread_id;
          filterFields.platform.value=item.platform;
          filterFields.query.value='';
          updateKnowledgeFilters();
          findKnowledge.focus();
        };
        card.append(focus);
      }
      if(item.context?.length){
        const details=node('details');
        details.append(node('summary','Nearby messages · chronological export context'));
        for(const row of item.context)details.append(contextCard(row));
        card.append(details);
      }
      knowledgeResults.append(card);
    }
  }catch(error){
    if(current())continuityNotice.textContent=error.message;
  }finally{
    if(request===knowledgeRequest)findKnowledge.disabled=false;
  }
};
summaryButton.onclick=csafe(async()=>{await api('continuity/enqueue',{kind:'summary',scope:knowledgeScope()});continuityNotice.textContent='Summary queued. Review it in Library → Notes when it finishes.';await refreshContinuity();});
const jobSection=node('details');jobSection.open=true;jobSection.append(node('summary','Background processing'));
jobSection.append(node('p','Jobs use local models. Pause them before gaming. Indexing yields between batches; requests already running may take up to 30 seconds to finish.','muted'));
const limits=node('label','Maximum chunks for this indexing job');const jobLimit=node('input');jobLimit.type='number';jobLimit.min='1';jobLimit.max='50000';jobLimit.value='1000';limits.append(jobLimit);jobSection.append(limits);
const embedButton=node('button','Index current search scope','quiet');embedButton.onclick=csafe(async()=>{await api('continuity/enqueue',{kind:'embed',scope:knowledgeScope(),options:{limit:Number(jobLimit.value)}});await refreshContinuity();});
const memoryLimitLabel=node('label','Maximum own messages to inspect for memory suggestions');const memoryLimit=node('input');memoryLimit.id='discovery-limit';memoryLimit.type='number';memoryLimit.min='1';memoryLimit.max='500';memoryLimit.value='50';memoryLimitLabel.append(memoryLimit);jobSection.append(memoryLimitLabel);
const discoveryButton=node('button','Discover memory suggestions in this scope','quiet');discoveryButton.id='discover-memory';discoveryButton.onclick=csafe(async()=>{await api('continuity/enqueue',{kind:'memory',scope:knowledgeScope(),options:{limit:Number(memoryLimit.value)}});continuityNotice.textContent='Discovery queued for your own messages only. Review exact quotes in Memory → Review queue before approving personal memory.';await refreshContinuity();});jobSection.append(discoveryButton,node('p','Discovery reads ChatGPT user messages and senders confirmed as you in Memory → Accounts. It uses a local model, processes at most 500 messages per job, and saves suggestions only. Quotes can still be misinterpreted; review them before approval.','muted'));
const pauseInbox=node('button','Checking automatic imports…','quiet');
pauseInbox.disabled=true;
jobSection.append(embedButton,pauseInbox);
function inboxControlUnavailable(){
  pauseInbox.disabled=true;
  pauseInbox.onclick=null;
  pauseInbox.textContent='Automatic imports unavailable';
}
const healthStatus=node('p');healthStatus.id='health-status';
const verifyButton=node('button','Check database and search index','quiet');verifyButton.id='verify-library';verifyButton.onclick=csafe(async()=>{await api('continuity/enqueue',{kind:'verify',scope:{}});continuityNotice.textContent='Verification queued. Imports and other database writes may wait while it runs (up to two minutes).';await refreshContinuity();});jobSection.append(healthStatus,verifyButton);
const jobFilters=node('div',undefined,'job-filters');
const jobStatusLabel=node('label','Job status');const jobStatusFilter=node('select');jobStatusFilter.id='job-status-filter';
for(const [id,label] of [['all','All statuses'],['active','Queued, running or paused'],['finished','Completed, cancelled or failed']]){const option=node('option',label);option.value=id;jobStatusFilter.append(option);}jobStatusLabel.append(jobStatusFilter);
const jobKindLabel=node('label','Job type');const jobKindFilter=node('select');jobKindFilter.id='job-kind-filter';
for(const [id,label] of [['','All types'],['embed','Semantic indexing'],['memory','Memory discovery'],['summary','Continuity notes'],['ocr','Page extraction'],['verify','Database verification'],['backup','Backup']]){const option=node('option',label);option.value=id;jobKindFilter.append(option);}jobKindLabel.append(jobKindFilter);
const refreshJobs=node('button','Refresh jobs','quiet');refreshJobs.type='button';refreshJobs.onclick=csafe(()=>refreshContinuity(true));jobFilters.append(jobStatusLabel,jobKindLabel,refreshJobs);jobSection.append(jobFilters);
const jobCount=node('p','','muted');jobCount.id='background-job-count';jobCount.setAttribute('role','status');
const jobList=node('div');jobList.id='background-jobs';jobSection.append(jobCount,node('p','Latest 100 jobs, with pending jobs first. Each job keeps the scope it was created with. Chat action approvals stay in their conversation.','muted'),jobList);continuity.append(jobSection);
let observedJobs=[];
function backgroundJobCard(job,afterRefresh){
 const card=node('article',undefined,'card');card.dataset.jobId=job.id;card.dataset.jobKind=job.kind;
 const label={verify:'Database verification',ocr:'Page extraction',embed:'Semantic indexing',memory:'Memory discovery',summary:'Continuity note',backup:'Backup'}[job.kind]||job.kind;
 const scope=job.scope||{},progress=job.progress||{};
 const scopeParts=[scope.title,scope.query?'Search: '+scope.query:'',scope.record_id?'Record: '+scope.record_id:'',...Object.entries(scope.filters||{}).map(([key,value])=>key+': '+value)].filter(Boolean);
 if(scope.inbox_model)scopeParts.push('Automatic check · '+scope.record_ids.length+' new messages · '+scope.inbox_model);
 if(job.kind==='ocr'&&job.options)scopeParts.push('Pages '+job.options.first_page+'–'+job.options.last_page);
 if(job.kind==='backup')scopeParts.push(scope.mode==='library'?'Database and retained originals':'Database only');
 card.append(node('h3',label+' · '+job.status),node('small',scopeParts.join(' · ')||'Scope: whole database'),node('small','Job '+job.id+' · Updated '+(job.updated_at||job.created_at||'Unknown time')));
 if(job.kind==='backup'){
  const total=progress.total_bytes;card.append(node('p',(progress.phase?progress.phase+' · ':'')+(typeof progress.completed_bytes==='number'?resourceGiB(progress.completed_bytes)+' copied':'Waiting to start')+(typeof total==='number'?' of '+resourceGiB(total):'')));
  if(typeof progress.originals_completed==='number')card.append(node('p',progress.originals_completed+' of '+(progress.originals_total??'?')+' original files copied','muted'));
  if(progress.verified===true)card.append(node('p','Verified when created.','muted'));
  if(progress.path)card.append(node('code',progress.path));
 }else card.append(node('p',(progress.completed||0)+' completed'+(job.kind==='memory'?' · '+(progress.proposals_created||0)+' suggestions created · '+(progress.suggestions_rejected||0)+' unsupported suggestions skipped':'')+(progress.limit_reached?' · requested limit reached':'')+(progress.waiting?' · '+progress.waiting:'')));
 if(job.error)card.append(node('p',job.error,'conflict'));
 if(job.status==='paused'&&/^Interrupted/i.test(job.error||''))card.append(node('p','Processing stopped before completion. Review this job, then resume it or cancel it.','conflict'));
 const actions=job.status==='paused'?['resume','cancel']:job.status==='error'?['retry','cancel']:['queued','running'].includes(job.status)?['pause','cancel']:[];
 const result=node('p','','notice');result.setAttribute('role','status');
 for(const action of actions){const button=node('button',action,'quiet');button.type='button';button.onclick=async()=>{for(const control of card.querySelectorAll('button'))control.disabled=true;result.textContent='Requesting '+action+'…';try{await api('continuity/control',{id:job.id,action});await refreshContinuity(true);if(afterRefresh)await afterRefresh();}catch(error){result.textContent=error.message;for(const control of card.querySelectorAll('button'))control.disabled=false;}};card.append(button);}card.append(result);return card;
}
function renderBackgroundJobs(){
 const jobs=observedJobs.filter(job=>(!jobKindFilter.value||job.kind===jobKindFilter.value)&&(jobStatusFilter.value==='all'||(jobStatusFilter.value==='active'?['queued','running','paused'].includes(job.status):!['queued','running','paused'].includes(job.status))));
 jobCount.textContent='Showing '+jobs.length+' of '+observedJobs.length+' returned jobs (maximum 100).';jobList.replaceChildren(...jobs.map(job=>backgroundJobCard(job)));if(!jobs.length)jobList.append(node('p',observedJobs.length?'No returned jobs match these filters.':'No background jobs queued.','muted'));
}
jobStatusFilter.onchange=renderBackgroundJobs;jobKindFilter.onchange=renderBackgroundJobs;
const summarySection=node('details');summarySection.open=true;summarySection.append(node('summary','Continuity notes'),node('p','Drafts use at most 12 excerpts. Review the claims and sources before saving. Saved notes are available to future chats; archiving removes them from recall.','muted'));
const summaryList=node('div');summaryList.id='continuity-summaries';summarySection.append(summaryList);continuity.append(summarySection);
const profileSection=node('details');profileSection.append(node('summary','Reviewed personal profile'),node('p','Age flags are review reminders, not judgments of truth. Account links only identify which imported speaker is you.','muted'));
const profileList=$('memories');profileSection.append(profileList);continuity.append(profileSection);
const identityList=node('div');identityList.id='memory-identities';continuity.append(identityList);
const ownerAliasForm=node('form');ownerAliasForm.id='owner-aliases-form';ownerAliasForm.dataset.dirty='false';
const ownerAliasLabel=node('label','Names and usernames I use');ownerAliasLabel.htmlFor='owner-aliases';
const ownerAliasInput=node('textarea');ownerAliasInput.id='owner-aliases';ownerAliasInput.rows=5;ownerAliasInput.maxLength=6050;
const ownerAliasSave=node('button','Save my names','primary');const ownerAliasCancel=node('button','Cancel name edits','quiet');ownerAliasCancel.type='button';
ownerAliasInput.disabled=true;ownerAliasSave.disabled=true;ownerAliasCancel.disabled=true;
const ownerAliasExclusions=node('p','Loading your saved names before editing…','muted');let ownerAliasSnapshot=null;
ownerAliasForm.append(node('h3','Recognize my messages'),ownerAliasLabel,ownerAliasInput,node('p','One exact name per line. Matching names identify your messages in existing and future imports; personal facts still need review. Keep other people’s names separate.','muted'),ownerAliasSave,ownerAliasCancel,ownerAliasExclusions);identityList.before(ownerAliasForm);
ownerAliasInput.oninput=()=>{ownerAliasForm.dataset.dirty='true';};
function renderOwnerAliases(snapshot){if(!snapshot)return;if(ownerAliasForm.dataset.dirty==='true'||ownerAliasForm.contains(document.activeElement))return;ownerAliasSnapshot=snapshot;ownerAliasInput.value=snapshot.aliases.join('\n');ownerAliasExclusions.textContent=snapshot.excluded_accounts.length?'Excluded accounts: '+snapshot.excluded_accounts.map(item=>item.platform+' · '+item.author).join('; '):'No account exclusions. Mark an imported sender as “This isn’t me” to exclude that account even if its name matches.';ownerAliasInput.disabled=false;ownerAliasSave.disabled=false;ownerAliasCancel.disabled=false;}
ownerAliasCancel.onclick=csafe(async()=>{ownerAliasForm.dataset.dirty='false';ownerAliasCancel.blur();ownerAliasInput.blur();await refreshContinuity(true);});
ownerAliasForm.onsubmit=csafe(async event=>{event.preventDefault();if(!ownerAliasSnapshot)throw new Error('Load your current names before saving.');ownerAliasSave.disabled=true;ownerAliasCancel.disabled=true;ownerAliasInput.disabled=true;try{await api('continuity/owner-aliases',{aliases:ownerAliasInput.value.split('\n').map(name=>name.replace(/^[ \t\r\v\f]+|[ \t\r\v\f]+$/g,'')).filter(Boolean),review_token:ownerAliasSnapshot.review_token});ownerAliasForm.dataset.dirty='false';ownerAliasSave.blur();ownerAliasInput.blur();await refreshContinuity(true);await refreshAuthors();continuityNotice.textContent='Your names are saved. Personal facts still require separate review.';}finally{ownerAliasSave.disabled=false;ownerAliasCancel.disabled=false;ownerAliasInput.disabled=false;}});
const profileHistory=node('div');profileHistory.id='memory-history';continuity.append(profileHistory);
const refreshKnowledge=node('button','Refresh jobs, notes and profile','quiet');refreshKnowledge.onclick=csafe(refreshContinuity);continuity.append(refreshKnowledge);document.body.append(continuity);
const openContinuity=node('button','Knowledge','quiet');openContinuity.id='open-knowledge';openContinuity.onclick=csafe(async()=>{continuity.showModal();await refreshContinuity(true);});document.querySelector('.header-actions').prepend(openContinuity);
async function refreshContinuity(){
  if(!state.token)return;
  // A combined response serves jobs, notes, accounts and history. Only
  // request health for Jobs and paint the subview that requested the data.
  const panel=[jobSection,summarySection,identityList,profileHistory].find(el=>el.checkVisibility());
  if(!panel)return;
  const request=++continuityRequest;
  let data,health;
  try {
    [data,health]=await Promise.all([api('continuity/state'),panel===jobSection?api('health'):null]);
  } catch(error) {
    if(request===continuityRequest&&panel.checkVisibility()){
      if(panel===jobSection){
        inboxControlUnavailable();
        healthStatus.textContent='Could not check background jobs. Refresh to try again.';
        healthStatus.className='conflict';
      }
      throw error;
    }
    return;
  }
  if(request!==continuityRequest||!panel.checkVisibility())return;
  if(panel===jobSection){
    healthStatus.textContent=health.worker_running?'Background worker running.':'Background worker stopped. '+(health.worker_error||'Restart JARVIS to resume processing.');
    if(health.verification?.status==='complete')healthStatus.textContent+=' Database, references and search index passed at '+health.verification.progress.checked_at;
    if(health.worker_error)healthStatus.className='conflict';else healthStatus.className='muted';
    for(const warning of health.warnings||[])healthStatus.textContent+=' '+warning;
    if(typeof data.imports_paused==='boolean'){
      pauseInbox.textContent=data.imports_paused?'Resume automatic inbox imports':'Pause automatic inbox imports';
      pauseInbox.disabled=false;
      pauseInbox.onclick=csafe(async()=>{
        pauseInbox.disabled=true;
        try{
          await api('continuity/imports',{paused:!data.imports_paused});
          await refreshContinuity();
        }catch(error){
          if(request===continuityRequest)inboxControlUnavailable();
          throw error;
        }
      });
    }else inboxControlUnavailable();
    observedJobs=data.jobs;renderBackgroundJobs();
  }else if(panel===summarySection){
    summaryList.replaceChildren();for(const note of data.summaries){const card=node('article',undefined,'card');card.append(node('h3',note.title+' · '+note.status),node('small',note.coverage.excerpts+' excerpts · '+note.model),node('pre',note.body));if(note.evidence_current===false)card.append(node('p','Evidence changed or was withdrawn. Draft a fresh note; this one is excluded from recall.','conflict'));const details=node('details');details.append(node('summary','Review source excerpts'));for(const source of note.sources){const evidence=node('div',undefined,'card');evidence.append(node('strong',source.source_id+' · '+source.title),node('pre',source.text));if(source.record_id)evidence.append(recordButton(source.record_id));details.append(evidence);}card.append(details);
      for(const status of note.status==='saved'?['archived']:['saved']){const button=node('button',status==='saved'?'Save for future chats':'Archive','quiet');button.disabled=status==='saved'&&note.evidence_current===false;button.onclick=csafe(async()=>{await api('continuity/summary',{id:note.id,status});await refreshContinuity();});card.append(button);}summaryList.append(card);
    }if(!data.summaries.length)summaryList.append(node('p','No continuity notes yet.','muted'));
  }else if(panel===identityList){
    renderOwnerAliases(data.profile.owner_aliases);
    identityList.replaceChildren();for(const identity of data.profile.identities){const card=node('div',undefined,'card');card.append(node('p',identity.platform+' · '+identity.author));const unlink=node('button','Unlink this account','quiet');unlink.onclick=csafe(async()=>{await api('continuity/unlink',{platform:identity.platform,author:identity.author});await refreshContinuity(true);await refreshAuthors();});card.append(unlink);identityList.append(card);}
    if(!data.profile.identities.length)identityList.append(node('p','No linked imported accounts yet. Matching an account does not approve its statements.','muted'));
  }else{
    profileHistory.replaceChildren(node('h3','Recent approved-fact changes'),node('p','Up to 50 recent corrections, account unlinks or owner-name changes. Suggestion wording history stays beside each reviewed suggestion.','muted'));for(const entry of data.profile.history){const detail=JSON.parse(entry.detail);profileHistory.append(node('p',entry.created_at+' · '+(entry.action==='owner_aliases'?'Updated names: '+detail.after.join(', '):entry.action==='unlink'?'Unlinked '+detail.platform+' account '+detail.author:detail.key+': '+(detail.before?.value||'(empty)')+' → '+(detail.after||'(deleted)'))));}
    if(!data.profile.history.length)profileHistory.append(node('p','No saved profile corrections yet.','muted'));
  }
}
// The optimistic token covers the saved row. Source withdrawal, conflicts
// and age flags can change independently, so compare those fields too.
const memoryRows=new WeakMap();
function sameFact(card,fact){
  const previous=memoryRows.get(card);
  return previous?.review_token===fact.review_token &&
    previous.older_than_year===fact.older_than_year &&
    previous.conflicts.length===fact.conflicts.length &&
    previous.evidence_current===fact.evidence_current &&
    JSON.stringify(previous.evidence)===JSON.stringify(fact.evidence) &&
    !card.querySelector('.removed-memory,.changed-memory');
}
function renderApprovedMemory(facts){
  // Reconcile each fact independently: a draft must not hide changes to other facts.
  const active=document.activeElement;const selection=active instanceof HTMLTextAreaElement?[active.selectionStart,active.selectionEnd]:null;
  const prior=Array.from(profileList.children);
  const retained=new Map(prior.filter(card=>card.dataset.memoryKey).map(card=>[card.dataset.memoryKey,card]));
  const cards=[];
  for(const fact of facts){
    const previous=retained.get(fact.key);
    if(previous){
      retained.delete(fact.key);
      if(sameFact(previous,fact)){
        cards.push(previous);
        continue;
      }
      if(previous.contains(active)||previous.querySelector('[data-dirty="true"]')){
        if(!previous.querySelector('.changed-memory,.removed-memory'))
          previous.prepend(node('p','This fact or its source changed elsewhere. Your wording is retained. Cancel the correction to load the latest saved fact.','conflict changed-memory'));
        cards.push(previous);
        continue;
      }
    }
    const card=node('div',undefined,'card');card.dataset.memoryKey=fact.key;card.dataset.reviewToken=fact.review_token;card.append(node('h3',fact.key),node('p',fact.value),node('small','Recorded by '+fact.source));
    memoryRows.set(card,fact);
    if(fact.older_than_year)card.append(node('p','Source or review is over a year old. Check whether it still applies.','conflict'));
    if(fact.conflicts.length){card.append(node('p',fact.conflicts.length+' different proposals await review.','conflict'));const review=node('button','Review conflicting suggestions','quiet');review.onclick=()=>selectMemorySection('review');card.append(review);}
    if(fact.evidence_current===false)card.append(node('p','Supporting source was withdrawn. Review and save a correction before this fact is used again.','conflict'));
    if(fact.evidence)card.append(node('blockquote',fact.evidence.quote),node('small',fact.evidence.author+' · '+(fact.evidence.occurred_at||'Unknown date')),recordButton(fact.evidence.record_id));
    const form=node('form');const input=node('textarea');input.value=fact.value;input.maxLength=4000;input.oninput=()=>{input.dataset.dirty='true';};input.setAttribute('aria-label','Correct '+fact.key);
    const save=node('button','Save correction','quiet');const cancel=node('button','Cancel correction','quiet');cancel.type='button';
    cancel.onclick=csafe(async()=>{input.dataset.dirty='false';input.value=fact.value;input.blur();cancel.blur();card.remove();await memories();});
    form.append(input,save,cancel);form.onsubmit=csafe(async e=>{e.preventDefault();save.disabled=true;try{await api('continuity/profile',{key:fact.key,value:input.value,review_token:fact.review_token});input.dataset.dirty='false';input.blur();save.blur();await memories();}finally{save.disabled=false;}});
    const remove=node('button','Delete','quiet');remove.onclick=csafe(async()=>{if(input.dataset.dirty==='true')throw new Error('Save or cancel this correction before deleting the fact.');await api('continuity/profile',{key:fact.key,delete:true,review_token:fact.review_token});remove.blur();card.remove();await memories();});card.append(form,remove);cards.push(card);
  }
  for(const card of retained.values()){
    if(!card.querySelector('[data-dirty="true"]'))continue;
    if(!card.querySelector('.removed-memory'))card.prepend(node('p','This fact was removed elsewhere. Your unsaved wording is retained; copy it or cancel the correction.','conflict removed-memory'));
    for(const button of card.querySelectorAll('button'))if(button.textContent!=='Cancel correction')button.disabled=true;
    cards.push(card);
  }
  // An unchanged poll preserves input selection, focus and expanded controls.
  if(cards.length&&cards.length===prior.length&&cards.every((card,i)=>card===prior[i]))return;
  if(!cards.length&&prior.length===1&&!prior[0].dataset.memoryKey)return;
  profileList.replaceChildren(...cards);
  if(!cards.length)profileList.append(node('p','No durable memories yet. Review suggestions or add a fact above.','muted'));
  if(active?.isConnected&&profileList.contains(active)&&active.checkVisibility()){active.focus({preventScroll:true});if(selection)active.setSelectionRange(...selection);}
}

pollVisible(8000,()=>{
  if(profileSection.checkVisibility()){
    if(!memoryLoading)return memories();
  }else return refreshContinuity();
},error=>{continuityNotice.textContent=error.message;});

// Inference on new messages is a separate opt-in from import and from training.
const inboxReview=(()=>{
  const panel=node('details',undefined,'card');
  panel.id='inbox-memory';
  const heading=node('summary','Automatic suggestions from new messages');
  const label=node('label','Local model for new imports');
  const menu=node('select');menu.id='inbox-memory-model';label.append(menu);
  const save=node('button','Save choice','quiet');save.type='button';save.id='inbox-memory-save';
  const notice=node('p','','muted');notice.setAttribute('role','status');
  const explanation=node('p','','muted');
  panel.append(heading,explanation,label,save,notice);
  let revision=0,dirty=false,saved='',saving=false;
  function render(info){
    saved=info.model;
    const options=[new Option('Off', '')];
    for(const id of info.installed){
      const name=id.includes('abliterated')?'Qwen 4 · SC117':'Qwen 4 · Original';
      options.push(new Option(name,id));
    }
    if(saved&&!info.installed.includes(saved))options.push(new Option('Selected model unavailable',saved));
    menu.replaceChildren(...options);menu.value=saved;
    heading.textContent='Automatic suggestions from new messages · '+(saved?'On':'Off');
    explanation.textContent='For each complete import, local Qwen can check up to '+info.limit+' new first-person statements from your ChatGPT or Instagram messages. It may load the model when chat is idle. Suggestions wait here for approval. This never starts training.';
    notice.textContent=info.installed.length?'Turning this off or changing models cancels outstanding automatic checks.':'Install a native Qwen 4 model to enable this option. Basic fact suggestions still work.';
    dirty=false;menu.disabled=options.length===1;save.disabled=true;
  }
  async function refresh(){
    if(dirty||saving)return;
    const request=++revision;
    try {const info=await api('continuity/inbox-memory');if(request===revision)render(info);}
    catch(error){if(request===revision)notice.textContent=error.message;}
  }
  menu.disabled=save.disabled=true;
  menu.onchange=()=>{revision++;dirty=menu.value!==saved;save.disabled=!dirty;};
  save.onclick=async()=>{
    if(saving||!dirty)return;
    revision++;saving=true;save.disabled=menu.disabled=true;
    try {
      render(await api('continuity/inbox-memory',{model:menu.value}));
      notice.textContent=saved?'Enabled for future imports. Track checks under Activity → Background jobs.':'Automatic model checks are off.';
    }catch(error){notice.textContent=error.message;save.disabled=menu.disabled=false;}
    finally{saving=false;}
  };
  return {panel,refresh};
})();
