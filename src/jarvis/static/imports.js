'use strict';
let recordOffset=0, selectedRecord=null, proposalEditor=null, proposalQueueStatus='pending';
let recordCursor='', recordNextCursor=null, recordCursors=[], recordRequest=0, recordScope='';
let proposalCursor='', proposalNextCursor=null, proposalCursors=[], proposalRequest=0, proposalScope='';
let recordProjectsRequest=0,importsRequest=0;
let recordOpenRequest=0;
const recordConversation=node('p');recordConversation.id='record-conversation';const recordSenders=node('div');recordSenders.id='record-senders';$('record-attribution').after(recordConversation,recordSenders);recordConversation.hidden=true;recordSenders.hidden=true;
const recordFilterFields={};
const recordFilters=node('details',undefined,'record-filters');recordFilters.append(node('summary','Filter record browsing'));
const recordFilterGrid=node('div',undefined,'record-filter-grid');recordFilters.append(recordFilterGrid);
for(const [key,label,type] of [['author','Exact speaker','text'],['from_date','From date (UTC)','date'],['to_date','Through date (UTC)','date'],['thread_id','Thread ID','text'],['repository','Exact repository','text'],['project_id','Project','select']]){
  const wrap=node('label',label);const input=node(type==='select'?'select':'input');input.id='record-'+key;if(type!=='select')input.type=type;input.maxLength=500;if(type==='select'){const option=node('option','Whole library');option.value='';input.append(option);}wrap.append(input);recordFilterGrid.append(wrap);recordFilterFields[key]=input;
}
$('record-search-form').append(recordFilters);
const activeRecordFilters=node('p','','active-filters');activeRecordFilters.id='record-active-filters';$('record-search-form').after(activeRecordFilters);
const proposalSearch=node('input');proposalSearch.type='search';proposalSearch.id='proposal-query';proposalSearch.placeholder='Find a memory name';proposalSearch.maxLength=120;proposalSearch.setAttribute('aria-label','Filter suggestions by memory name');
$('proposal-status').after(proposalSearch);
const proposalCount=node('p','','muted');proposalCount.id='proposal-count';$('import-proposals').before(proposalCount);
const proposalPages=node('div',undefined,'dialog-actions');const proposalPrev=node('button','Previous suggestions','quiet');proposalPrev.id='proposal-prev';const proposalNext=node('button','Next suggestions','quiet');proposalNext.id='proposal-next';proposalPages.append(proposalPrev,proposalNext);$('import-proposals').after(proposalPages);
// Keep account matching and a large record list from burying pending memory reviews.
function foldImportSection(first, last, label, id) {
  const section=node('details');section.id=id;section.append(node('summary',label));first.before(section);
  let current=first;while(current){const next=current.nextElementSibling;section.append(current);if(current===last)break;current=next;}
}
foldImportSection($('record-search-form').previousElementSibling,$('record-next').parentElement,'Browse and search imported records','record-browser');
foldImportSection($('import-authors').previousElementSibling.previousElementSibling,$('import-authors'),'Match your accounts and senders','account-matching');
const authorFilter=node('input');authorFilter.id='author-filter';authorFilter.placeholder='Find your name or account…';authorFilter.setAttribute('aria-label','Filter imported senders');$('import-authors').before(authorFilter);
authorFilter.oninput=()=>{for(const card of $('import-authors').children)card.hidden=!card.textContent.toLowerCase().includes(authorFilter.value.toLowerCase());};
// Comparing exports is a local, explicit review. A suggestion never writes an identity.
const instagramComparison = (() => {
  const section = node('section', undefined, 'card');
  section.id = 'instagram-comparison';
  section.setAttribute('aria-label', 'Instagram sender comparison');
  const compare = node('button', 'Compare Instagram exports', 'quiet');
  const more = node('button', 'Check next conversations', 'quiet');
  more.hidden = true;
  const status = node('p', '', 'muted');
  status.setAttribute('role', 'status');
  const results = node('div');
  section.append(node('h3', 'Find other names you used on Instagram'),
    node('p', 'Start with one confirmed name. Compare profile usernames and repeated messages across exports. Review both sources carefully. A link applies to every Instagram message with that sender label.', 'muted'),
    compare, more, status, results);
  authorFilter.before(section);
  let version = 0;
  function reset() {
    version++;
    compare.disabled = false;
    more.hidden = true;
    results.replaceChildren();
    status.textContent = '';
  }
  function itemCard(item) {
    const card = node('article', undefined, 'card');
    card.append(node('h3', item.candidate), node('p', 'Possible match for ' + item.confirmed));
    const reasons = [];
    if (item.matching_profiles) reasons.push('Same username in ' + item.matching_profiles + ' export profiles');
    if (item.matching_events) reasons.push(item.matching_events + (item.matching_events === 1 ? ' identical message' : ' identical messages') + ' with matching timestamps and conversation IDs');
    card.append(node('p', reasons.join(' · '), 'muted'),
      recordButton(item.confirmed_record, 'Open confirmed example'),
      recordButton(item.candidate_record, 'Open candidate example'));
    const review = node('button', 'Show in sender list', 'quiet');
    review.onclick = () => {
      const row = Array.from($('import-authors').children).find(el => el.dataset.instagram === item.candidate);
      if (!row) {
        status.textContent = 'This label is outside the sender list. Review both examples before considering an owner alias.';
        return;
      }
      authorFilter.value = item.candidate;
      authorFilter.oninput();
      row.scrollIntoView({block:'center'});
      row.tabIndex = -1;
      row.focus({preventScroll:true});
    };
    card.append(review);
    return card;
  }
  async function check(after) {
    reset();
    const request = version;
    compare.disabled = true;
    status.textContent = 'Checking indexed Instagram profiles and message samples…';
    try {
      const data = await api('instagram-people/matches' + (after ? '?' + new URLSearchParams({after}) : ''));
      if (request !== version) return;
      const count = (value, unit) => value + ' ' + unit + (value === 1 ? '' : 's');
      const summary = ['Sampled ' + count(data.threads_checked, 'conversation') + ' and matched ' + count(data.profiles_checked, 'profile') + ' to senders.'];
      if (data.profile_conflicts) summary.push('Withheld ' + count(data.profile_conflicts, 'label') + ' with conflicting profile evidence.');
      if (data.limited) summary.push('Showing the 50 strongest pairs on this page.');
      more.hidden = !data.next;
      more.onclick = () => check(data.next);
      summary.push(data.matches.length ? 'No account links changed.' : 'No additional match found in this sample.');
      status.textContent = summary.join(' ');
      results.replaceChildren(...data.matches.map(itemCard));
    } catch (error) {
      if (request === version) status.textContent = error.message;
    } finally {
      if (request === version) compare.disabled = false;
    }
  }
  compare.onclick = () => check('');
  return {reset};
})();
async function refreshImports() {
  const request=++importsRequest;let data;try{data=await api('imports');}catch(error){if(request!==importsRequest)return;throw error;}if(request!==importsRequest)return;
  $('inbox-path').textContent=data.inbox;
  $('import-summary').textContent=`${data.summary.imports} imports · ${data.summary.records} records · ${data.summary.pending_memories} memories to review`;
  if(data.progress?.filename) {const p=data.progress;$('import-status').textContent=`${p.filename}: ${p.phase}${p.bytes ? ' · '+Math.round(p.bytes/1048576)+' MiB':''}${p.records ? ' · '+p.records.toLocaleString()+' records':''}${p.total_records ? ' of '+p.total_records.toLocaleString():''}`;}
  else if(data.watcher_error) $('import-status').textContent=data.watcher_error;
  else $('import-status').textContent=data.watching?'Inbox checked automatically while JARVIS is running.':'Automatic scanning is off. Use Scan inbox now.';
  const category=$('record-category').value;
  $('record-category').replaceChildren(node('option','All categories'));$('record-category').firstChild.value='';
  for(const item of data.summary.categories) {const option=node('option',`${item.platform} / ${item.kind} (${item.records})`);option.value=item.platform+'/'+item.kind;$('record-category').append(option);}
  $('record-category').value=category;
  $('import-batches').replaceChildren();
  for(const item of data.imports) {
    const card=node('div',undefined,'card');card.append(node('h3',item.filename),node('p',`${item.status} · ${item.report.records ?? 0} records · ${item.report.new_records ?? 0} new`));
    if(item.report.ignored_images)card.append(node('small',item.report.ignored_images.toLocaleString()+' images skipped'));
    if(item.report.ignored_private)card.append(node('small',item.report.ignored_private.toLocaleString()+' skipped for privacy'));
    const details=node('details');details.append(node('summary','View import report'),node('pre',JSON.stringify(item.report,null,2)));card.append(details);
    const download=node('button','Download original','quiet');download.onclick=safely(async()=>{const result=await api('import-download',{id:item.id});const link=node('a');link.href=result.url;link.download=item.filename;link.click();});card.append(download);
    if(['error','partial','interrupted'].includes(item.status)){const retry=node('button','Retry import','quiet');retry.onclick=safely(async()=>{await api('import-retry',{id:item.id});$('import-status').textContent='Retry queued.';});card.append(retry);}
    $('import-batches').append(card);
  }
  if($('record-browser').checkVisibility())await browseRecords();
}
function resetRecordPage(){recordCursor='';recordNextCursor=null;recordCursors=[];recordOffset=0;}
async function loadRecordProjects(){const request=++recordProjectsRequest;const items=await api('projects/list');if(request!==recordProjectsRequest)return;const previous=recordFilterFields.project_id.value;recordFilterFields.project_id.replaceChildren();const all=node('option','Whole library');all.value='';recordFilterFields.project_id.append(all);for(const project of items){const option=node('option',project.name+(project.status==='archived'?' · archived':''));option.value=project.id;recordFilterFields.project_id.append(option);}recordFilterFields.project_id.value=previous;}
function recordParams(){
  const [platform='',kind='']=$('record-category').value.split('/');
  const params={q:$('record-query').value.trim(),platform,kind};for(const [key,input] of Object.entries(recordFilterFields))if(input.value.trim())params[key]=input.value.trim();return params;
}
async function browseRecords(){
  const params=recordParams();
  const scope=JSON.stringify(params);if(scope!==recordScope){resetRecordPage();recordScope=scope;}
  const request=++recordRequest;const query=new URLSearchParams(params);if(recordCursor)query.set('cursor',recordCursor);$('import-records').setAttribute('aria-busy','true');$('record-prev').disabled=true;$('record-next').disabled=true;
  activeRecordFilters.textContent=Object.entries(params).filter(([key,value])=>key!=='q'&&value).map(([key,value])=>key+': '+(key==='project_id'?recordFilterFields.project_id.selectedOptions[0]?.textContent||value:value)).join(' · ')||'Scope: whole library';
  let data;try{data=await api('import-record-page?'+query);}catch(error){if(request!==recordRequest)return;$('import-records').setAttribute('aria-busy','false');$('record-prev').disabled=recordCursors.length===0;$('record-next').disabled=!recordNextCursor;throw error;}if(request!==recordRequest)return;$('import-records').setAttribute('aria-busy','false');$('import-records').replaceChildren();recordNextCursor=data.next_cursor;
  $('record-count').textContent=data.records.length?`${recordOffset+1}–${recordOffset+data.records.length} · ${data.has_more?'More records available':'End of this result set'} · ${data.search_mode==='lexical'?'Indexed word search':'Record browsing'}`:'No current records match these filters.';
  $('record-prev').disabled=recordCursors.length===0;$('record-next').disabled=!data.has_more;
  for(const item of data.records){const card=node('div',undefined,'card');const button=node('button',item.title,'record-link');button.onclick=safely(()=>openRecord(item.id));card.append(button,node('small',`${item.platform} / ${item.kind} · ${item.author} (${item.role})`),node('p',item.preview));$('import-records').append(card);}
}
async function openRecord(id){
  const request=++recordOpenRequest;let item;try{item=await api('import-record/'+id);}catch(error){if(request!==recordOpenRequest)return null;throw error;}if(request!==recordOpenRequest)return null;selectedRecord=id;$('record-title').textContent=item.title;
  $('record-attribution').textContent=`${item.platform} / ${item.kind} · ${item.author} · ${item.role} · ${item.occurred_at || 'Date unknown'}${item.kind==='message'?' · '+authorIdentityLabel(item):''}`;
  recordConversation.replaceChildren();recordSenders.replaceChildren();recordConversation.hidden=!item.conversation;recordSenders.hidden=!item.conversation;
  if(item.conversation){const context=conversationAttribution({...item,author:null});recordConversation.textContent=context.children[0].textContent;recordSenders.append(context.children[1]);}
  $('record-origins').textContent=item.origins.map(o=>`${o.filename}\n${o.member}\n${o.locator}`).join('\n\n');
  $('record-text').textContent=(item.metadata?.withdrawn?'WITHDRAWN EVIDENCE — retained for history; excluded from new retrieval.\n\n':'')+item.content;$('proposal-form').reset();$('proposal-result').textContent='';$('record-dialog').showModal();return item;
}
$('record-dialog').addEventListener('close',()=>{recordOpenRequest++;selectedRecord=null;});
async function refreshAuthors(){
  instagramComparison.reset();
  const items=await api('import-authors');$('import-authors').replaceChildren();
  for(const item of items){const card=node('div',undefined,'card');if(item.platform==='instagram')card.dataset.instagram=item.author;card.append(node('p',`${item.platform}: ${item.author} (${item.records} records)`));if(item.is_self){card.append(node('small','Confirmed as your account'));const exclude=node('button','This isn’t me','quiet');exclude.onclick=safely(async()=>{await api('continuity/unlink',{platform:item.platform,author:item.author});await refreshAuthors();await refreshContinuity(true);});card.append(exclude);}else {const button=node('button','This is me','quiet');button.onclick=safely(async()=>{button.disabled=true;try{await api('import-identity',{platform:item.platform,author:item.author});await refreshAuthors();await refreshProposals();await refreshContinuity(true);}finally{button.disabled=false;}});card.append(button);}$('import-authors').append(card);}authorFilter.oninput();
}
function proposalReviewBusy(){return proposalEditor!==null;}
function setProposalEditing(active){
  for(const button of $('import-proposals').querySelectorAll('[data-review-action],.proposal-edit-button'))button.disabled=active;
  proposalSearch.disabled=active;proposalPrev.disabled=active||!proposalCursors.length;proposalNext.disabled=active||!proposalNextCursor;
}
function proposalHistory(item){
  const history=node('details',undefined,'proposal-history');history.append(node('summary','Wording history'));
  const body=node('div');history.append(body);
  history.ontoggle=async()=>{
    if(!history.open||body.childElementCount)return;
    body.append(node('p','Loading wording history…','muted'));
    try{
      const data=await api('import-proposal-history/'+item.id);body.replaceChildren(node('h4','Original suggestion'),node('p',data.original.key),node('p',data.original.value),node('small',data.original.created_at),node('h4','Original source quote'),node('blockquote',data.original.quote));
      if(data.total_revisions>data.revisions.length)body.append(node('p',`Showing the latest ${data.revisions.length} of ${data.total_revisions} saved revisions.`,'muted'));
      for(const revision of data.revisions)body.append(node('h4','Saved wording'),node('p',revision.key),node('p',revision.value),node('small',revision.created_at));
    }catch(error){body.replaceChildren(node('p',error.message,'conflict'));}
  };
  return history;
}
function editProposal(item,card){
  if(proposalReviewBusy())return;
  const form=node('form',undefined,'proposal-editor');form.dataset.dirty='false';
  const keyLabel=node('label','Memory key');const key=node('input');key.value=item.key;key.required=true;key.maxLength=120;keyLabel.append(key);
  const valueLabel=node('label','Suggested wording');const value=node('textarea');value.value=item.value;value.required=true;value.maxLength=4000;value.rows=4;valueLabel.append(value);
  const result=node('p',undefined,'proposal-edit-result');result.setAttribute('role','status');result.setAttribute('aria-live','polite');
  const save=node('button','Save suggestion','primary');save.type='submit';
  const cancel=node('button','Cancel','quiet');cancel.type='button';
  const compare=node('button','Compare latest suggestion','quiet');compare.type='button';compare.hidden=true;
  const comparison=node('div',undefined,'proposal-comparison');comparison.hidden=true;
  form.append(node('p','Editing keeps this suggestion pending. Review the saved wording before approving it. Its source quote stays unchanged.','muted'),keyLabel,valueLabel,save,cancel,result,compare,comparison);
  proposalEditor={form,item,saving:false};setProposalEditing(true);card.append(form);key.focus();
  form.oninput=()=>{form.dataset.dirty='true';result.textContent='Unsaved wording. Approval is disabled until you save or cancel.';};
  cancel.onclick=safely(async()=>{if(proposalEditor?.saving)return;proposalEditor=null;form.remove();setProposalEditing(false);await refreshProposals(true);});
  compare.onclick=async()=>{
    compare.disabled=true;save.disabled=true;result.textContent='Loading the latest saved suggestion…';
    try{
      const latest=await api('import-proposal/'+item.id);
      if(proposalEditor?.form!==form)return;
      comparison.replaceChildren();comparison.hidden=false;
      if(!latest||latest.status!=='pending'){
        result.textContent='This suggestion is no longer pending. Your wording is still here to copy before you cancel.';save.disabled=true;compare.hidden=true;return;
      }
      comparison.append(node('h4','Latest saved suggestion'),node('p',latest.key),node('p',latest.value));
      if(latest.current_value!==null)comparison.append(node('p','Current approved memory: '+latest.current_value,'muted'));
      const useLatest=node('button','Use latest wording','quiet');useLatest.type='button';
      const keepDraft=node('button','Keep my wording','quiet');keepDraft.type='button';
      const reconcile=replace=>{
        if(replace){key.value=latest.key;value.value=latest.value;form.dataset.dirty='false';}
        proposalEditor.item=latest;comparison.hidden=true;compare.hidden=true;save.disabled=false;
        result.textContent=replace?'Latest wording loaded. Saving keeps it pending.':'Latest suggestion reviewed. Save your wording to keep it pending.';
      };
      useLatest.onclick=()=>reconcile(true);keepDraft.onclick=()=>reconcile(false);comparison.append(useLatest,keepDraft);
      result.textContent='Compare the latest saved wording with your draft, then choose which wording to keep.';
    }catch(error){result.textContent=error.message;save.disabled=false;}
    finally{compare.disabled=false;}
  };
  form.onsubmit=async event=>{
    event.preventDefault();if(proposalEditor?.saving)return;
    proposalEditor.saving=true;save.disabled=true;cancel.disabled=true;compare.disabled=true;key.disabled=true;value.disabled=true;result.textContent='Saving pending suggestion…';
    try{
      const current=proposalEditor.item;
      await api('import-proposal-edit',{id:current.id,key:key.value,value:value.value,review_token:current.review_token});
      proposalEditor=null;form.remove();setProposalEditing(false);await refreshProposals(true);notice('Suggestion saved for review. It has not been approved as memory.');
    }catch(error){
      if(proposalEditor){result.textContent=error.message+' Your wording has been kept here.';compare.hidden=false;proposalEditor.saving=false;save.disabled=false;cancel.disabled=false;compare.disabled=false;key.disabled=false;value.disabled=false;}
      else{notice(error.message);}
    }
  };
}
async function refreshProposals(force=false){
  // An editor remains protected after blur, including periodic and manual refreshes.
  if(proposalReviewBusy()||(!force&&$('import-proposals').querySelector('.proposal-history[open]')))return;
  const status=$('proposal-status').value;const query=proposalSearch.value.trim();const scope=JSON.stringify({status,query});if(scope!==proposalScope){proposalCursor='';proposalNextCursor=null;proposalCursors=[];proposalScope=scope;}
  const request=++proposalRequest;const params=new URLSearchParams({status,q:query});if(proposalCursor)params.set('cursor',proposalCursor);proposalPrev.disabled=true;proposalNext.disabled=true;$('import-proposals').setAttribute('aria-busy','true');let data;try{data=await api('import-proposal-page?'+params);}catch(error){if(request!==proposalRequest)return;$('import-proposals').setAttribute('aria-busy','false');setProposalEditing(proposalReviewBusy());throw error;}const items=data.proposals;
  if(proposalReviewBusy()||request!==proposalRequest)return;
  $('import-proposals').setAttribute('aria-busy','false');proposalNextCursor=data.next_cursor;proposalPrev.disabled=proposalCursors.length===0;proposalNext.disabled=!data.has_more;proposalCount.textContent=items.length+(items.length===1?' suggestion':' suggestions')+' shown · '+(data.has_more?'More available':'End of this queue');
  proposalQueueStatus=status;$('import-proposals').replaceChildren();
  if(!items.length)$('import-proposals').append(node('p','No memories in this review queue.','muted'));
  for(const item of items){const card=node('div',undefined,'card');card.dataset.proposalId=item.id;card.append(node('h3',item.key),node('p',item.value),node('small',`${item.author} (${item.role}) · ${item.occurred_at || 'Date unknown'}`),node('blockquote',item.quote));if(item.current_value!==null)card.append(node('p','Current memory: '+item.current_value,item.conflict?'conflict':'muted'));if(item.alternatives)card.append(node('p','Other proposals exist for this memory. Review them together.','conflict'));const source=node('button','View evidence','quiet');source.onclick=safely(()=>openRecord(item.record_id));card.append(source);
    if(item.method==='model_discovery')card.append(node('p',item.edited?'Edited model suggestion · original wording and quote retained.':'Model suggestion · compare its interpretation with the source quote.','muted'));
    if(item.edited){if(item.method!=='model_discovery')card.append(node('p','Edited suggestion · original wording and quote retained.','muted'));card.append(proposalHistory(item));}
    if(item.status==='pending'){
      const edit=node('button','Edit suggestion','quiet proposal-edit-button');edit.onclick=()=>editProposal(item,card);card.append(edit);
      for(const decision of ['reject','approve']){const button=node('button',decision==='reject'?'Reject':item.conflict?'Replace current memory':'Save memory',decision==='approve'?'primary':'quiet');button.dataset.reviewAction=decision;button.onclick=safely(async()=>{if(proposalReviewBusy())return;await api('import-review',{id:item.id,decision,review_token:item.review_token});await refreshProposals(true);await memories();notice('Memory proposal '+(decision==='approve'?'approved.':'rejected.'));});card.append(button);}
    }
    $('import-proposals').append(card);
  }
}
$('import-upload-form').onsubmit=safely(async event=>{
  event.preventDefault();const file=$('import-file').files[0];if(!file)return;
  $('upload-button').disabled=true;$('import-status').textContent='Uploading '+file.name+'…';
  try {const response=await fetch('/api/import-upload?name='+encodeURIComponent(file.name),{method:'POST',headers:{Authorization:'Bearer '+state.token,'Content-Type':'application/octet-stream'},body:file});const result=await response.json();if(!response.ok)throw new Error(result.error);$('import-upload-form').reset();$('import-status').textContent='Uploaded. Waiting for the inbox scan…';}finally{$('upload-button').disabled=false;}
});
$('scan-inbox').onclick=safely(async()=>{await api('import-scan',{});$('import-status').textContent='Inbox scan queued.';});
$('refresh-imports').onclick=safely(refreshImports);
$('record-search-form').onsubmit=safely(async event=>{event.preventDefault();resetRecordPage();await browseRecords();});
function recordFiltersChanged(){if(JSON.stringify(recordParams())===recordScope)return;recordRequest++;resetRecordPage();$('import-records').setAttribute('aria-busy','false');$('record-count').textContent='Filters changed. Choose Find records to update these results.';$('record-prev').disabled=true;$('record-next').disabled=true;}
$('record-search-form').addEventListener('input',recordFiltersChanged);
$('record-search-form').addEventListener('change',recordFiltersChanged);
$('record-prev').onclick=safely(async()=>{if(!recordCursors.length)return;recordCursor=recordCursors.pop();recordOffset=Math.max(0,recordOffset-50);await browseRecords();});
$('record-next').onclick=safely(async()=>{if(!recordNextCursor)return;recordCursors.push(recordCursor);recordCursor=recordNextCursor;recordOffset+=50;await browseRecords();});
proposalPrev.onclick=safely(async()=>{if(proposalReviewBusy()||!proposalCursors.length)return;proposalCursor=proposalCursors.pop();await refreshProposals(true);});
proposalNext.onclick=safely(async()=>{if(proposalReviewBusy()||!proposalNextCursor)return;proposalCursors.push(proposalCursor);proposalCursor=proposalNextCursor;await refreshProposals(true);});
proposalSearch.oninput=()=>{proposalRequest++;if(proposalReviewBusy()){proposalSearch.value=JSON.parse(proposalScope||'{}').query||'';proposalEditor.form.querySelector('.proposal-edit-result').textContent='Save or cancel your wording before filtering suggestions.';return;}refreshProposals(true).catch(error=>notice(error.message));};
$('record-close').onclick=()=>$('record-dialog').close();
$('proposal-status').onchange=safely(async()=>{if(proposalReviewBusy()){$('proposal-status').value=proposalQueueStatus;proposalEditor.form.querySelector('.proposal-edit-result').textContent='Save or cancel your wording before changing the review queue.';return;}await refreshProposals(true);});
$('proposal-form').onsubmit=async event=>{event.preventDefault();try{await api('import-propose',{key:$('proposal-key').value,value:$('proposal-value').value,record_id:selectedRecord,quote:$('proposal-quote').value});$('proposal-result').textContent='Added to the review queue. Close this record to review it.';await refreshProposals();}catch(error){$('proposal-result').textContent=error.message;}};
setInterval(()=>{if(!state.token||$('shell').hidden||$('record-dialog').open)return;if($('imports').checkVisibility()&&!document.activeElement.closest('#imports form'))refreshImports().catch(error=>{$('import-status').textContent=error.message;});if($('import-proposals').checkVisibility()&&!proposalReviewBusy())refreshProposals().catch(error=>notice(error.message));},8000);
