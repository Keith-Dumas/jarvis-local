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
// Reuse the original forms and controls so drafts, focus and native file selection survive navigation.
let libraryEntry;
function stageLibrarySample() {
  if (selectLibrarySection('imports')) libraryEntry.stageSample();
}
function setupLibraryEntry() {
  if (libraryEntry) return;
  const action = (label, icon, run) => {
    const button = workspaceAction(label, run);
    button.prepend(uiIcon(icon, 17));
    return button;
  };
  const imports = $('imports');
  const file = $('import-file');
  const upload = $('upload-button');
  const scan = $('scan-inbox');
  const refresh = $('refresh-imports');
  const path = $('inbox-path');
  const form = $('import-upload-form');
  const history = $('import-batches').closest('details');
  const query = $('knowledge-query');
  const searchPage = $('library-section-search');
  const searchIntro = searchPage.querySelector('p');
  const searchTitle = searchPage.querySelector('h3');
  const add = action('Add files', 'plus', () => selectLibrarySection('imports'));
  add.id = 'library-add-files';
  const searchHead = node('div', undefined, 'library-row');
  searchTitle.textContent = 'Search your library';
  searchIntro.textContent = 'Find a phrase, a message or a document. Open an original record to check the source.';
  searchHead.append(searchTitle, add);
  searchIntro.before(searchHead);
  const firstRun = node('section', undefined, 'library-welcome');
  firstRun.hidden = true;
  const firstText = node('div');
  firstText.append(node('h3','Start with one file'),
    node('p','Add a document or a chat export. Once imported, you can search it without loading a model.'));
  const firstActions = node('div',undefined,'library-actions');
  const firstFile = action('Add a file','plus',()=>selectLibrarySection('imports'));
  firstFile.className = 'primary';
  firstActions.append(firstFile, action('Try a sample note','pages',stageLibrarySample));
  firstText.append(firstActions);
  firstRun.append(uiIcon('inbox',30),firstText);
  searchHead.before(firstRun);
  query.type = 'search';
  query.placeholder = 'Search messages, notes and documents…';
  query.parentElement.className = 'library-query';
  query.parentElement.firstChild.textContent = '';
  query.setAttribute('aria-label','Search words');
  query.before(uiIcon('search',20));
  const filters = node('details',undefined,'library-options');
  filters.id = 'library-options';
  filters.append(node('summary','Search filters'));
  const options = node('div',undefined,'library-filters');
  for (const [name, field] of Object.entries(filterFields)) {
    if (name !== 'query') options.append(field.parentElement);
  }
  const platform = filterFields.platform;
  platform.parentElement.firstChild.textContent='Platform';
  platform.placeholder='Instagram, GitHub, ChatGPT…';
  const platforms=node('datalist');
  platforms.id='library-platforms';
  platform.setAttribute('list',platforms.id);
  filters.append(platforms);
  const clear = action('Clear filters','close',()=>{
    for (const [key, field] of Object.entries(filterFields)) if (key !== 'query') field.value='';
    semanticToggle.checked=false;
    searchKnowledge.dispatchEvent(new Event('change',{bubbles:true}));
    query.focus();
  });
  options.append(semanticLabel,clear);
  filters.append(options);
  findKnowledge.type = 'submit';
  searchKnowledge.append(filters,summaryButton);
  const browser = $('record-browser');
  browser.querySelector('summary').textContent = 'Browse imported records';
  browser.querySelector('h3').remove();
  const narrow = node('details',undefined,'library-narrow');
  narrow.id = 'library-narrow';
  narrow.append(node('summary','Find records by category, sender or date'));
  $('record-search-form').before(narrow);
  narrow.append($('record-search-form'),activeRecordFilters);
  const noMatches = node('div',undefined,'library-empty');
  const indexStatus = node('p',undefined,'library-feedback');
  indexStatus.id='library-index-status';
  indexStatus.setAttribute('role','status');
  indexStatus.hidden=true;
  knowledgeResults.before(indexStatus);
  let watchUntil=0, recordCount=0, beforeImport=0;
  function watchImport(){
    beforeImport=recordCount;
    watchUntil=Date.now()+120000;
    indexStatus.textContent='Checking the inbox. New files become searchable after indexing.';
    indexStatus.hidden=false;
  }
  searchKnowledge.addEventListener('submit',()=>{
    if(!watchUntil)indexStatus.hidden=true;
  });
  const retry = action('Edit search','search',()=>{ query.focus(); query.select(); });
  noMatches.append(node('p','Try a shorter phrase or check your search filters.'),retry,
    action('Check imports','inbox',()=>selectLibrarySection('imports')));
  noMatches.hidden = true;
  knowledgeResults.after(noMatches);
  new MutationObserver(()=>{
    noMatches.hidden = !knowledgeResults.childElementCount || !!knowledgeResults.querySelector('article');
  }).observe(knowledgeResults,{childList:true});

  const intro = path.previousElementSibling;
  const title = intro.previousElementSibling;
  title.textContent = 'Add to your inbox';
  intro.textContent = 'JARVIS keeps the original and indexes readable text on this computer. Images are skipped.';
  const columns = node('div',undefined,'library-add');
  const chooser = form.querySelector('label');
  const fileName = node('strong');
  const fileHint = node('span');
  chooser.className='library-drop';
  chooser.replaceChildren(uiIcon('up',22),fileName,fileHint);
  file.setAttribute('aria-label','Add an export or document');
  chooser.append(file);
  const sample = action('Try a sample note','pages',stageLibrarySample);
  const remove = action('Clear selection','close',()=>{ file.value=''; selectionChanged(); file.focus(); });
  const uploadActions = node('div',undefined,'library-actions');
  upload.prepend(uiIcon('inbox',17));
  uploadActions.append(upload,sample,remove);
  const feedback = node('p','','library-feedback');
  feedback.id = 'library-upload-note';
  feedback.setAttribute('role','status');
  const banner = node('p','','library-feedback');
  banner.setAttribute('role','status');
  const folder = node('section',undefined,'library-folder');
  const folderHeading = node('h3','Use the inbox folder');
  folderHeading.prepend(uiIcon('projects',20));
  const copy = action('Copy path','pages',async()=>{
    try {
      await navigator.clipboard.writeText(path.textContent);
      banner.textContent='Folder path copied. Paste it into the location bar of your file manager.';
    } catch {
      const selection=window.getSelection();
      selection.selectAllChildren(path);
      banner.textContent='The folder path is selected. Press Ctrl+C to copy it.';
    }
  });
  copy.disabled=true;
  const folderActions = node('div',undefined,'library-actions');
  folderActions.append(copy,action('Open inbox organizer','projects',()=>selectLibrarySection('organizer')));
  folder.append(folderHeading,node('p','For large archives or several files, place them directly in this folder. Leave ZIP files intact.','muted'),
    path,folderActions,banner);
  const statusBox = node('section',undefined,'library-scan');
  const statusText = node('div');
  const statusTitle=node('h3');
  const scanResult=node('p','','library-feedback');
  scanResult.setAttribute('role','status');
  const scanActions=node('div',undefined,'library-actions');
  scan.prepend(uiIcon('refresh',17));
  refresh.textContent='Refresh';
  scanActions.append(scan,refresh);
  statusText.append(statusTitle,$('import-status'),scanResult);
  statusBox.append(statusText,scanActions);
  const next = node('div',undefined,'library-actions');
  const search = action('Search library','search',()=>{
    if(selectLibrarySection('search'))query.focus();
  });
  const checkSample=action('Search for Fernlight','search',()=>{
    if (!selectLibrarySection('search'))return;
    // A sample must never discard an existing query or change an indexing scope.
    if(!query.value.trim()&&!Object.keys(knowledgeScope().filters).length&&!semanticToggle.checked){
      query.value='Fernlight';
      query.dispatchEvent(new Event('input',{bubbles:true}));
      searchKnowledge.requestSubmit();
    } else {
      notice('Your search was kept. Search for Fernlight to find the sample note.');
    }
    query.focus();
  });
  checkSample.hidden = true;
  const review=action('Review memory suggestions','memory',()=>selectMemorySection('review'));
  next.append(checkSample,search,review);
  history.classList.add('library-history');
  intro.after(columns,statusBox,$('import-summary'),next,history);
  form.append(uploadActions,feedback);
  columns.append(form,folder);

  // Keep the user's expanded reports in place across background checks.
  let batches=[];
  let rendered='';
  function showReports() {
    if (!history.open) return;
    const fingerprint=JSON.stringify(batches);
    if (fingerprint===rendered) return;
    renderImportHistory(batches);
    rendered=fingerprint;
  }
  history.ontoggle=showReports;
  let staged=false;
  let sampleUploaded=false;
  let latestScan=0;
  let busy=false;
  let mode='loading';
  function selectionChanged(isSample=false) {
    staged=isSample;
    const chosen=file.files[0];
    fileName.textContent=chosen?chosen.name:'Choose a file or drop it here';
    fileHint.textContent=chosen?chosen.size.toLocaleString()+' bytes · Select to change':'ChatGPT, Instagram, GitHub, text and PDF';
    chooser.classList.toggle('has-file',!!chosen);
    sample.hidden=!!chosen;
    remove.hidden=!chosen;
    upload.disabled=!chosen||busy;
    feedback.textContent=staged?'Fictional note about a walk on the Fernlight trail. Choose Upload to inbox to keep and index it.':'';
  }
  function stage(files,isSample=false) {
    if (busy || file.files.length) {
      feedback.textContent=busy?'An upload is already in progress.':'Your current file is still selected. Clear it before choosing another.';
      return;
    }
    if (files.length!==1) {
      feedback.textContent='Choose one file at a time, or use the inbox folder for several files.';
      return;
    }
    const transfer = new DataTransfer();
    transfer.items.add(files[0]);
    file.files=transfer.files;
    selectionChanged(isSample);
    upload.focus();
  }
  file.onchange=()=>selectionChanged();
  for (const event of ['dragenter','dragover','dragleave','drop']) {
    chooser.addEventListener(event, e=>{
      e.preventDefault();
      chooser.classList.toggle('dragging',event==='dragenter'||event==='dragover');
      if(event==='drop')stage(e.dataTransfer.files);
    });
  }
  selectionChanged();
  form.onsubmit=async event=>{
    event.preventDefault();
    const chosen=file.files[0];
    if (busy||!chosen)return;
    busy=upload.disabled=remove.disabled=file.disabled=true;
    feedback.textContent='Copying '+chosen.name+' to the local inbox…';
    try {
      const response=await fetch('/api/import-upload?name='+encodeURIComponent(chosen.name),{
        method:'POST',headers:{Authorization:'Bearer '+state.token,'Content-Type':'application/octet-stream'},body:chosen,
      });
      const result=await response.json();
      if(!response.ok)throw new Error(result.error||'Upload failed. Check the file and try again.');
      sampleUploaded=staged;
      if(result.watching && mode!=='paused')watchImport();
      checkSample.hidden=true;
      scanResult.textContent='';
      form.reset();
      selectionChanged();
      feedback.textContent=chosen.name+' was saved to the inbox. '+
        (mode==='auto'?'Check import history for progress.':'Choose Scan inbox now to index it.');
    } catch(error) {
      feedback.textContent=error.message;
    } finally {
      busy=remove.disabled=file.disabled=false;
      upload.disabled=!file.files.length;
    }
  };
  scan.onclick=async()=>{
    scan.disabled=true;
    try {
      await api('import-scan',{});
      watchImport();
      latestScan=Date.now();
      scanResult.textContent='Scan queued. Check import history for results.';
      setTimeout(()=>{
        if (state.token && !$('shell').hidden && imports.checkVisibility())
          refreshImports().catch(error=>{$('import-status').textContent=error.message;});
      },750);
    } catch(error) { scanResult.textContent=error.message; }
    finally { scan.disabled=false; }
  };
  libraryEntry={
    watchingSearch(){
      return !!watchUntil && searchPage.checkVisibility() && !browser.contains(document.activeElement);
    },
    stageSample() {
      const text='Fictional sample note\nThe Fernlight trail starts at the blue footbridge. Meet at 9 AM on Saturday.';
      stage([new File([text],'fernlight-trail.txt',{type:'text/plain'})],true);
    },
    update(data) {
      copy.disabled=!data.inbox;
      batches=data.imports;
      showReports();
      if (latestScan && Date.now()-latestScan>5000) {
        latestScan=0;
        scanResult.textContent='';
      }
      if (sampleUploaded && batches.some(item=>item.filename==='fernlight-trail.txt' &&
          item.status==='complete' && item.report.records>0)) {
        sampleUploaded=false;
        checkSample.hidden=false;
        if (!busy && !file.files.length) feedback.textContent='Sample indexed. Choose Search for Fernlight to see the original note.';
        scanResult.textContent='';
      }
      platforms.replaceChildren(...[...new Set(data.summary.categories.map(item=>item.platform))].map(value=>{
        const option=node('option');
        option.value=value;
        return option;
      }));
      const count=(n,noun)=>n.toLocaleString()+' '+noun+(n===1?'':'s');
      const {imports:total,records,pending_memories:pending}=data.summary;
      const changed=records!==recordCount;
      recordCount=records;
      if(watchUntil && !data.progress?.filename && (records!==beforeImport || Date.now()>=watchUntil)){
        watchUntil=0;
        // A search may include model-powered semantic matching. Never replay it.
        if(records!==beforeImport && (findKnowledge.disabled || knowledgeResults.childElementCount)){
          // A pending response may describe the library before this import.
          if(findKnowledge.disabled || !knowledgeResults.querySelector('article'))invalidateKnowledgeSearch();
          indexStatus.textContent='The library changed. Choose Search again for current results.';
        }else indexStatus.hidden=true;
      }
      $('import-summary').textContent=[count(total,'import'),count(records,'record'),count(pending,'memory suggestion')].join(' · ');
      review.hidden=!pending;
      firstRun.hidden=!!(records||total||watchUntil);
      browser.dataset.empty=String(!records);
      add.hidden=!firstRun.hidden;
      mode=!data.watching?'manual':data.paused?'paused':'auto';
      statusTitle.textContent={manual:'Manual scanning',paused:'Automatic scanning paused',auto:'Automatic scanning on'}[mode];
      statusBox.classList.toggle('auto',mode==='auto');
      if (data.progress?.filename) {
        const p=data.progress;
        const parts=[p.filename,p.phase];
        if(p.bytes)parts.push(Math.round(p.bytes/1048576)+' MiB');
        if(p.records)parts.push(p.records.toLocaleString()+(p.total_records?' of '+p.total_records.toLocaleString():'')+' records');
        $('import-status').textContent=parts.join(' · ');
      } else $('import-status').textContent=data.watcher_error || {
        manual:'Choose Scan inbox now after adding files.',
        paused:'Scan now or resume automatic imports in Activity → Background jobs.',
        auto:'New files are picked up while JARVIS runs.',
      }[mode];
      return changed;
    },
  };
}

async function refreshImports({watching=false}={}) {
  const request=++importsRequest;let data;try{data=await api('imports');}catch(error){if(request!==importsRequest)return;throw error;}if(request!==importsRequest)return;
  $('inbox-path').textContent=data.inbox;
  const changed=libraryEntry.update(data);
  if(watching&&!changed)return;
  const category=$('record-category').value;
  $('record-category').replaceChildren(node('option','All categories'));$('record-category').firstChild.value='';
  for(const item of data.summary.categories) {const option=node('option',`${item.platform} / ${item.kind} (${item.records})`);option.value=item.platform+'/'+item.kind;$('record-category').append(option);}
  $('record-category').value=category;
  if($('record-browser').checkVisibility())await browseRecords();
}
function exportPlatforms(item) {
  if(!['complete','partial'].includes(item.status))return [];
  return ['chatgpt','instagram','meta'].filter(platform=>item.report.categories?.[platform+'/message']);
}
function addExportComparison(card,item,earlier) {
  const sources=exportPlatforms(item);
  if(!sources.length)return;
  const choices=earlier.filter(other=>exportPlatforms(other).some(source=>sources.includes(source)));
  if(!choices.length)return;
  const panel=node('details'), summary=node('summary','What changed?');
  panel.dataset.batchId=item.id+'-changes';
  panel.append(summary);
  panel.ontoggle=()=>{
    if(!panel.open||panel.querySelector('select'))return;
    const label=node('label','Compare with an earlier import');
    const select=node('select');
    select.style.maxWidth='100%';
    for(const other of choices) {
      const option=node('option',new Date(other.created_at).toLocaleString()+' · '+other.filename);
      option.value=other.id;
      select.append(option);
    }
    label.append(select);
    const button=node('button','Compare messages','quiet');
    const result=node('div');
    result.setAttribute('role','status');
    select.onchange=()=>result.replaceChildren();
    button.onclick=async()=>{
      select.disabled=button.disabled=true;
      result.textContent='Comparing indexed messages locally…';
      try {
        const data=await api('import-changes?'+new URLSearchParams({current:item.id,previous:select.value}));
        const m=data.messages, c=data.conversations, n=v=>v.toLocaleString();
        result.replaceChildren(node('p',`${n(m.new)} new · ${n(m.repeated)} repeated · ${n(m.previous_only)} only in the earlier import`),
          node('p',`Conversations · ${n(c.new)} new · ${n(c.changed)} changed · ${n(c.unchanged)} unchanged · ${n(c.previous_only)} earlier only`));
        if(m.possible_edits)result.append(node('p',`${n(m.possible_edits)} possible ChatGPT edit${m.possible_edits===1?'':'s'} among the new versions. These versions share an earlier message ID but have different text.`));
        if(data.edits_limited)result.append(node('small','Edit checks reached the comparison limit.'));
        if(data.partial)result.append(node('p','One or both imports are partial. Only indexed messages count.'));
        result.append(node('p','Counts cover distinct message versions on active branches. A missing message can reflect a different export range or account.','muted'));
        for(const thread of data.threads) {
          const open=node('button',thread.title||'Untitled conversation','record-link');
          open.onclick=safely(()=>openRecord(thread.record_id));
          const line=node('p');
          line.append(open,node('small',` ${thread.platform} · ${thread.state.replace('_',' ')} · ${n(thread.new)} new · ${n(thread.repeated)} repeated · ${n(thread.previous_only)} earlier only`+(thread.possible_edits?` · ${n(thread.possible_edits)} possible edit${thread.possible_edits===1?'':'s'}`:'')));
          result.append(line);
        }
        if(data.omitted)result.append(node('p',`Showing the first ${data.threads.length} conversations by new versions. ${n(data.omitted)} more are included in the totals.`));
      } catch(error) { result.textContent=error.message; }
      finally { select.disabled=button.disabled=false; }
    };
    panel.append(label,button,result);
  };
  card.append(panel);
  return panel;
}
function renderImportHistory(batches) {
  const expanded = new Set(Array.from($('import-batches').querySelectorAll('details[open]'),el=>el.dataset.batchId));
  $('import-batches').replaceChildren();
  if(!batches.length) $('import-batches').append(node('p','Your first report will appear here after a scan.','muted'));
  for (const [index,item] of batches.entries()) {
    const card=node('div',undefined,'card');card.append(node('h3',item.filename),node('p',`${item.status} · ${item.report.records ?? 0} records · ${item.report.new_records ?? 0} new`));
    if(item.report.ignored_images)card.append(node('small',item.report.ignored_images.toLocaleString()+' images skipped'));
    if(item.report.ignored_private)card.append(node('small',item.report.ignored_private.toLocaleString()+' skipped for privacy'));
    if(item.report.reused_members)card.append(node('p',`${item.report.reused_members.toLocaleString()} unchanged file${item.report.reused_members===1?'':'s'} reused · ${item.report.reused_records.toLocaleString()} record${item.report.reused_records===1?'':'s'} verified`));
    const check=item.report.memory_preview;
    if(check&&check.status!=='skipped'){
      const note={queued:'Queued a local check of '+check.candidates+' new messages. See Activity for the current status.',queue_full:'Automatic suggestions skipped because the job queue was full.',model_unavailable:'Automatic suggestions skipped because the chosen Qwen model was unavailable.'};
      if(note[check.status])card.append(node('p',note[check.status],'muted'));
    }
    const compare=addExportComparison(card,item,batches.slice(index+1));
    if(compare)compare.open=expanded.has(compare.dataset.batchId);
    const details=node('details');
    details.dataset.batchId=item.id;
    details.append(node('summary','View import report'));
    details.ontoggle=()=>{
      if (details.open && !details.querySelector('pre'))
        details.append(node('pre',JSON.stringify(item.report,null,2)));
    };
    details.open=expanded.has(item.id);
    card.append(details);
    const download=node('button','Download original','quiet');download.onclick=safely(async()=>{const result=await api('import-download',{id:item.id});const link=node('a');link.href=result.url;link.download=item.filename;link.click();});card.append(download);
    if(['error','partial','interrupted'].includes(item.status)){const retry=node('button','Retry import','quiet');retry.onclick=safely(async()=>{await api('import-retry',{id:item.id});$('import-status').textContent='Retry queued.';});card.append(retry);}
    $('import-batches').append(card);
  }
}
function resetRecordPage(){recordCursor='';recordNextCursor=null;recordCursors=[];recordOffset=0;}
async function loadRecordProjects(projects=api('projects/list')){const request=++recordProjectsRequest;const items=await projects;if(request!==recordProjectsRequest)return;const previous=recordFilterFields.project_id.value;recordFilterFields.project_id.replaceChildren();const all=node('option','Whole library');all.value='';recordFilterFields.project_id.append(all);for(const project of items){const option=node('option',project.name+(project.status==='archived'?' · archived':''));option.value=project.id;recordFilterFields.project_id.append(option);}recordFilterFields.project_id.value=previous;}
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
  if(!data.records.length && $('record-browser').dataset.empty==='true')
    $('record-count').textContent='Your imported records will appear here.';
  $('record-prev').parentElement.hidden=!recordCursors.length&&!data.has_more;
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
      for(const decision of ['reject','approve']){const button=node('button',decision==='reject'?'Reject':item.conflict?'Replace current memory':'Save memory',decision==='approve'?'primary':'quiet');button.dataset.reviewAction=decision;button.onclick=safely(async()=>{if(proposalReviewBusy())return;await api('import-review',{id:item.id,decision,review_token:item.review_token});await refreshProposals(true);if(profileSection.checkVisibility())await memories();notice('Memory proposal '+(decision==='approve'?'approved.':'rejected.'));});card.append(button);}
    }
    $('import-proposals').append(card);
  }
}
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
pollVisible(8000,()=>{
  if($('record-dialog').open)return;
  if(libraryEntry?.watchingSearch())return refreshImports({watching:true});
  if($('imports').checkVisibility()&&!document.activeElement.closest('#imports form'))
    return refreshImports().catch(error=>{$('import-status').textContent=error.message;});
  if($('import-proposals').checkVisibility()&&!proposalReviewBusy())return refreshProposals();
},error=>notice(error.message));
