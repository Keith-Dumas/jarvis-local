'use strict';
// Runtime refreshes never submit a task, grant permission or start a backup.
const runtimePanel=node('section');runtimePanel.id='runtime-panel';
const runtimeNotice=node('p','Refresh to inspect local resources.','notice');runtimeNotice.id='runtime-notice';runtimeNotice.setAttribute('role','status');
const runtimeRefresh=node('button','Refresh runtime','quiet');runtimeRefresh.id='refresh-runtime';runtimeRefresh.type='button';
const runtimeContent=node('div');runtimeContent.id='runtime-content';
runtimePanel.append(node('h2','Runtime'),node('p','Check which resources are available on this computer.','muted'),runtimeNotice,runtimeRefresh,runtimeContent);
let runtimeRequest=0;
function resourceGiB(value){return typeof value==='number'&&Number.isFinite(value)?(value/1024**3).toFixed(1)+' GiB':'Unavailable';}
function runtimeValue(value,suffix=''){return typeof value==='number'&&Number.isFinite(value)?value.toFixed(1)+suffix:'Unavailable';}
// Agent tasks are separate from chat. Sending only happens on explicit form submission.
const refreshAgents = (() => {
  const root = node('section', undefined, 'agent-workspace');
  root.id = 'agent-panel';
  root.setAttribute('aria-labelledby', 'agent-heading');
  const heading = node('h2', 'Agents');
  heading.id = 'agent-heading';
  const shortcut = node('button', 'Agents', 'quiet');
  shortcut.type = 'button';
  shortcut.id = 'open-agents';
  shortcut.title = 'Open the Agents workspace';
  $('rename').before(shortcut);
  shortcut.onclick = () => {
    if (selectWorkspace('agents', {focus:false})) {
      const target = awaiting() ? requests : root;
      target.scrollIntoView({block:'start'});
      (awaiting() ? requests : running() ? stop : prompt).focus({preventScroll:true});
    }
  };

  function label(text, field, name) {
    const title = node('label', text);
    field.id = 'agent-' + name;
    title.htmlFor = field.id;
    return title;
  }
  function action(text, fn, style='quiet') {
    const button = node('button', text, style);
    button.type = 'button';
    button.onclick = fn;
    return button;
  }
  function checkbox() {
    const input = node('input');
    input.type = 'checkbox';
    input.autocomplete = 'off';
    return input;
  }
  function status() {
    const text = node('p', '', 'notice');
    text.setAttribute('role', 'status');
    return text;
  }

  function iconButton(button,icon) {
    button.prepend(uiIcon(icon,16));
    return button;
  }
  const form = node('form');
  form.autocomplete = 'off';
  const prompt = node('textarea');
  prompt.placeholder = 'Ask a question, describe a bug or paste code…';
  prompt.rows = 4;
  prompt.maxLength = 12000;
  prompt.required = true;
  prompt.spellcheck = false;
  const count = node('small', '', 'muted');
  count.id = 'agent-length';
  prompt.setAttribute('aria-describedby', count.id);
  const mode = node('select');
  const descriptions = {
    auto:'Check the devices you allow. JARVIS picks one and shows it before you run. No workspace actions or retries.',
    solo:'Stays on this laptop. Your chats and inbox are separate.',
    delegate:'Only the selected device gets this text. Your inbox stays here.',
    review:'Selected agents receive your task and the laptop’s draft. JARVIS uses their reviews to revise the answer.',
    parallel:'Selected agents and the laptop answer the same task independently. JARVIS combines their replies.'
  };
  for (const [id,text] of [['solo','Laptop only'],['auto','Auto · pick one'],['delegate','One remote agent'],['review','Review a draft'],['parallel','Parallel answers']]) {
    mode.add(new Option(text,id));
  }
  const hint = node('p', descriptions.solo, 'muted');
  hint.id = 'agent-mode-hint';
  mode.setAttribute('aria-describedby', hint.id);
  const tools = checkbox();
  const toolLabel = node('label', undefined, 'agent-control');
  toolLabel.append(tools, 'Allow agents to request workspace actions');
  const toolHint = node('small','Each file action needs your approval here. Results stay on this laptop.','muted');
  toolHint.id = 'agent-tool-hint';
  tools.setAttribute('aria-describedby', toolHint.id);
  const roster = node('div');
  roster.id = 'agent-roster';
  const rosterStatus = node('span', 'Checking devices…', 'muted');
  const title = node('div', undefined, 'agent-title');
  rosterStatus.id='agent-status';
  const setup = node('div',undefined,'agent-actions');
  const phone = action('iPhone setup', () => selectWorkspaceSection('settings','phone'));
  const computers = action('Manage PCs', () => selectWorkspaceSection('settings','computers'));
  computers.id='manage-computers';
  setup.append(iconButton(computers,'computers'),iconButton(phone,'phone'));
  title.classList.add('agent-header');
  title.append(heading, setup);
  const fill = text => {
    if (prompt.value || sending || running()) return;
    prompt.value=text;
    sync();
    prompt.focus();
    prompt.setSelectionRange(text.length,text.length);
  };
  const sample = action('Try an example', () => fill(
    'Suggest three tests for a function that returns the first item in a list. Include the empty list.'
  ),'agent-link');
  const taskHeader=node('div',undefined,'agent-title task-heading');
  taskHeader.append(label('New task',prompt,'prompt'),sample);
  const starters=node('div',undefined,'agent-starters');
  for (const [name,icon,text] of [
    ['Review code','pages','Review the code below for correctness. Point out the highest-impact issue and suggest a small test.\n\n'],
    ['Debug an error','activity','Find the likely cause of this error. Give a minimal fix and a way to check it.\n\n'],
    ['Compare options','agents','Compare these options on quality, time and resource use. Recommend one and explain the tradeoffs.\n\n']
  ]) starters.append(iconButton(action(name,()=>fill(text)),icon));
  const autoBox = node('div');
  autoBox.hidden = true;
  const category = node('select');
  for (const [value,text] of [['coding','Code or debug'],['reasoning','Reasoning'],['review','Check a solution'],['summarize','Summarize'],['text','Short text']]) {
    category.add(new Option(text,value));
  }
  const objective = node('select');
  objective.add(new Option('Prefer quality','quality'));
  objective.add(new Option('Prefer a quick reply','speed'));
  const recommendation = node('p', '', 'muted');
  recommendation.setAttribute('role','status');
  autoBox.append(label('Task type',category,'category'),category,
    label('Goal',objective,'objective'),objective,recommendation,
    node('small','Uses device capabilities, task length, elapsed times and your ratings for this type in this tab. Estimates are approximate.','muted'));
  const fields = node('div', undefined, 'agent-fields');
  const editor = node('div',undefined,'agent-editor');
  const editorFooter=node('div',undefined,'agent-editor-footer');
  const modeLabel=label('How to work',mode,'mode');
  modeLabel.className='sr-only';
  const timeLimit = node('select');
  for (const mins of [1, 2, 5, 15, 30]) {
    timeLimit.add(new Option(mins+' min',String(mins*60),mins===15,mins===15));
  }
  const timeLabel=label('Stop waiting after',timeLimit,'deadline');
  timeLabel.className='sr-only';
  const timeBox=node('div',undefined,'agent-time');
  timeBox.title='Time limit for JARVIS. A remote task can keep running after this limit.';
  timeBox.append(uiIcon('clock',16),timeLabel,timeLimit);
  const toolbar=node('div',undefined,'agent-toolbar');
  toolbar.append(modeLabel,mode,timeBox,count);
  editor.append(taskHeader,prompt,toolbar);
  autoBox.className='agent-automatic';
  const devices = node('div', undefined, 'agent-devices');
  const deviceTitle = node('h4', 'Devices');
  const refreshButton = action('Refresh', () => refresh());
  refreshButton.id='refresh-agents';
  refreshButton.setAttribute('aria-label','Refresh devices');
  const deviceHeader = node('div', undefined, 'agent-title');
  refreshButton.replaceChildren(uiIcon('refresh',16));
  refreshButton.title='Refresh devices';
  deviceHeader.append(deviceTitle,rosterStatus,refreshButton);
  devices.append(deviceHeader, roster);
  const columns = node('div', undefined, 'agent-columns');
  const taskColumn = node('div',undefined,'agent-main');
  const run = node('button', 'Run task', 'primary');
  run.type = 'submit';
  run.disabled = true;
  const recipients = node('span', 'Laptop only', 'muted');
  recipients.id = 'agent-recipients';
  run.setAttribute('aria-describedby', recipients.id);
  const stop = action('Cancel task', () => sendAction('cancel',{id:job.id}));
  stop.hidden = true;
  const controls = node('div', undefined, 'agent-actions');
  run.title='Run task (Ctrl or ⌘ + Enter)';
  run.setAttribute('aria-keyshortcuts','Control+Enter Meta+Enter');
  run.append(uiIcon('up',17));
  stop.className='agent-stop';
  controls.append(recipients,run,stop);
  controls.classList.add('agent-submit');
  const access=node('div',undefined,'agent-access');
  access.append(toolLabel,toolHint);
  editorFooter.append(hint,autoBox,access,controls);
  const reviewHint = node('small','Check code and factual claims before using an agent’s answer.','muted');
  reviewHint.id='agent-review-hint';
  fields.append(editor,editorFooter);
  form.append(fields,starters);
  taskColumn.append(form);

  const warning = status(), error = status(), progress = status();
  const requests = node('div'), reports = node('div'), download = node('div');
  progress.id = 'agent-stage';
  requests.id = 'agent-requests';
  requests.tabIndex = -1;
  reports.id = 'agent-reports';
  const activity=node('div',undefined,'agent-activity');
  const timerReadout=node('span',undefined,'agent-elapsed');
  timerReadout.setAttribute('aria-live','off');
  const activityLine=node('div',undefined,'agent-title');
  activityLine.append(progress,timerReadout);
  const participants=node('ul',undefined,'agent-participants');
  participants.setAttribute('aria-label','Live device progress');
  activity.append(activityLine,participants,requests,reports,reviewHint);
  taskColumn.append(error,activity);
  devices.append(download);
  columns.append(taskColumn,devices);
  root.append(title,warning,columns);
  $('agents-view').append(root);
  runtimeRefresh.after(action('Open agents', () => selectWorkspace('agents')));
  let agents = [], job = null, ready = false, sending = false;
  let version = 0, poll = 0, timer;
  let rosterKey, resultKey, requestKey, canWait=false, lostJob=false;
  const selected = new Set();
  // No task text, responses or measurements are persisted. Re-enrollment
  // or switching the device model starts a fresh comparison.
  const observations = new Map();
  let pendingChoice = null, preview = null, submitted=null, dismissed=null;
  let progressKey;
  const rating = node('div',undefined,'agent-actions');
  rating.id='agent-rating';
  rating.hidden=true;
  reports.after(rating);
  const profileKey = item => JSON.stringify([item.id,item.label,item.model,item.expires_at,item.revision,category.value]);
  function chooseDevice(local, allowed, length) {
    const candidates=[];
    const quick=objective.value==='speed';
    const technical=['coding','reasoning'].includes(category.value);
    for (const item of [local,...allowed]) {
      if (!item || !item.enabled || !item.online || item.busy) continue;
      const here=item.kind==='local';
      if (!here && (!item.capabilities?.includes(category.value) ||
          length > (item.kind==='phone' ? 2400 : 6000))) continue;
      const key=profileKey(item);
      const history=observations.get(key)||[];
      const samples=history.filter(x=>x.ok);
      const seconds=samples.length ? samples.reduce((n,x)=>n+x.elapsed,0)/samples.length : null;
      const good=history.filter(x=>x.rating===1).length;
      const bad=history.filter(x=>!x.ok||x.rating===-1).length;
      const confidence=(good+1)/(good+bad+2);
      // Until measured, prefer local for code and reasoning. Short text can
      // be offloaded only with explicit device selection.
      const prior=here ? (technical ? 0.12 : 0.02) : (technical ? 0 : 0.04);
      const latency=seconds===null ? 0 : Math.min(0.35,seconds/100);
      const score=confidence+prior-(quick ? latency : latency/5)
        + (quick && !here && seconds===null ? 0.15 : 0);
      const reason=history.length ? [seconds===null?'':seconds.toFixed(1)+' s average',good+' helpful',bad+' failed or rated down'].filter(Boolean).join(' · ') :
        here ? (allowed.length ? 'Local preference for this task or context size' : 'No remote device selected') :
        'Matches this task type · no timings yet';
      candidates.push({item,key,score,reason});
    }
    return candidates.sort((a,b)=>b.score-a.score)[0];
  }
  function completeChoice(data) {
    if (!pendingChoice || pendingChoice.id!==data?.id || data.status==='running')return;
    const {key, label}=pendingChoice;
    pendingChoice=null;
    if(data.status==='cancelled')return;
    const elapsed=data.elapsed_s;
    if (!Number.isFinite(elapsed) || elapsed<0)return;
    const sample={ok:data.status==='done' && !!data.answer,elapsed,rating:0};
    const history=observations.get(key)||[];
    observations.set(key,[...history.slice(-7),sample]);
    if(observations.size>80)observations.delete(observations.keys().next().value);
    if (!sample.ok)return;
    rating.hidden=false;
    function rate(score) {
      sample.rating=score;
      rating.replaceChildren(node('small','Rating for '+label+' applied in this tab.'));
      sync();
    }
    rating.replaceChildren(node('small','Did '+label+' solve it?'),action('Helpful',()=>rate(1)),action('Needs work',()=>rate(-1)));
  }
  const running = () => job?.status === 'running';
  const awaiting = () => (job?.requests || []).some(request => request.status === 'pending');
  const eligible = item => item.kind !== 'local' && item.online && item.enabled && !item.busy;
  const agentName = id => agents.find(item => item.id === id)?.label || id;
  const visible = () => state.token && !document.hidden && root.checkVisibility();

  function sync() {
    const busy = sending || running();
    const automatic = mode.value === 'auto';
    const solo = mode.value === 'solo';
    const delegate = mode.value === 'delegate';
    const chosen = agents.filter(item => eligible(item) && selected.has(item.id));
    const local = agents.find(item => item.kind === 'local');
    const length = Array.from(prompt.value).length;
    autoBox.hidden=!automatic;
    reviewHint.hidden=!job?.answer;
    activity.hidden=!job || (job.id===dismissed && !running() && !awaiting());
    const reset=reports.querySelector('.agent-new');
    if (reset) reset.hidden=Boolean(prompt.value && submitted!==prompt.value);
    starters.hidden=Boolean(prompt.value) || busy || awaiting() || !activity.hidden;
    access.hidden=solo || automatic;
    activity.dataset.state=awaiting()?'pending':job?.status||'';
    root.dataset.mode=mode.value;
    category.disabled=objective.disabled=busy;
    preview=automatic ? chooseDevice(local,chosen,length) : null;
    const unavailable = local?.busy || (automatic ? !preview : (!delegate && !local?.online));
    if(automatic)recommendation.textContent=preview ? preview.item.label+' · '+preview.reason : 'No suitable device ready.';
    const toLaptop=solo || (automatic && preview?.item.kind==='local');
    const limit = delegate ? 1 : 4;
    const onPhone = automatic ? preview?.item.kind==='phone' : chosen.some(item => item.kind === 'phone');
    const max = onPhone ? (mode.value === 'review' ? 5000 : 11000) : 12000;
    count.textContent = (onPhone ? 'iPhone task · ' : '') + length.toLocaleString() + ' / ' + max.toLocaleString() + ' characters';
    count.className = length>max ? 'conflict' : 'muted';
    prompt.setAttribute('aria-invalid', String(length>max));
    prompt.disabled = mode.disabled = timeLimit.disabled = busy;
    sample.hidden = Boolean(prompt.value);
    sample.disabled = busy;
    for(const button of roster.querySelectorAll('.agent-picks button')){
      const id = button.dataset.device;
      const active = id === 'local' ? !delegate && (!automatic || toLaptop) :
        automatic ? preview?.item.id===id : chosen.some(item=>item.id===id);
      button.closest('article').classList.toggle('selected-device',active);
      button.setAttribute('aria-pressed',String(active));
      button.disabled = busy || !ready || (id==='local' && (!local?.online || local.busy));
    }
    tools.disabled = busy || solo || automatic;
    toolLabel.hidden = toolHint.hidden = solo || automatic;
    hint.textContent = descriptions[mode.value];
    for (const input of roster.querySelectorAll('input')) {
      input.disabled = busy || solo || !ready || (!input.checked && chosen.length >= limit);
      input.closest('label').hidden = solo;
    }
    for (const button of roster.querySelectorAll('.agent-actions button')) button.disabled = busy || !ready;
    for (const button of requests.querySelectorAll('button')) button.disabled = sending || !ready;
    stop.hidden = !running();
    stop.disabled = sending;
    run.hidden = running();
    run.disabled = !ready || busy || awaiting() || unavailable || length > max ||
      !prompt.value.trim() || (!solo && !automatic && (!chosen.length || chosen.length > limit));
    recipients.textContent = running() ? 'Task in progress' :
      awaiting() ? 'Review outstanding requests before starting another task.' :
      !ready ? 'Waiting for device status' :
      unavailable ? (automatic && !preview ? 'No suitable device ready' : 'Laptop unavailable') :
      length>max ? 'Shorten the task to fit the selected device.' :
      toLaptop ? 'Laptop only' :
      automatic ? 'Only ' + preview.item.label :
      chosen.length ? (delegate ? 'Only ' : 'Laptop + ') + chosen.map(item => item.label).join(', ') :
      'Select an agent under Devices or choose Laptop only.';
  }

  function renderAgents(items) {
    const prior = agents;
    agents = items;
    // Health timestamps change on every probe. Do not destroy focus or
    // collapse an open device when only its timestamp changed.
    const key = JSON.stringify(items.map(({last_success,...item})=>item));
    function updateTimes(){
      roster.querySelectorAll('[data-connected]').forEach(el=>{
        const item=items.find(x=>x.id===el.dataset.connected);
        el.hidden=!item?.last_success;
        if (!el.hidden) el.textContent='Last connected '+new Date(item.last_success).toLocaleTimeString();
      });
    }
    if (key === rosterKey) { updateTimes(); return; }
    rosterKey = key;
    const open=new Set([...roster.querySelectorAll('details[open]')].map(el=>el.dataset.id));
    for (const id of selected) {
      const before = prior.find(item => item.id === id);
      const after = items.find(item => item.id === id);
      if (!before || !after || !eligible(after) || before.model !== after.model ||
          before.label !== after.label || before.revision !== after.revision || before.expires_at !== after.expires_at) {
        selected.delete(id);
        tools.checked=false;
      }
    }
    roster.replaceChildren();
    const available = items.filter(item=>item.online && item.enabled && !item.busy).length;
    rosterStatus.textContent = available + ' of ' + items.length + ' ready';
    for (const item of items) {
      const card = node('article', undefined, 'agent-device');
      const state = item.reason === 'Expired' ? 'Expired' :
        item.kind === 'local' && !item.online ? 'Model needed' :
        item.kind === 'phone' && !item.expires_at ? 'Setup needed' :
        !item.enabled ? 'Disabled' : !item.online ? 'Offline' : item.busy ? 'Busy' : 'Ready';
      const flag = node('small', state, state === 'Ready' ? 'agent-ready' : 'muted');
      const local=item.kind==='local';
      const kind=local?'local':item.kind==='phone'?'phone':'ssh';
      card.dataset.kind=kind;
      const wrapper=node('div',undefined,'agent-picks');
      const pickable=local || eligible(item);
      const pick=pickable ? action('',()=>{
        // Picking a device changes routing only. A group selection is
        // deliberate and must never silently become a single-device task.
        if (!local && ['parallel','review'].includes(mode.value)) {
          const input=card.querySelector('input');
          if (input && !input.disabled) input.click();
          return;
        }
        selected.clear();
        if(!local) selected.add(item.id);
        mode.value=local?'solo':'delegate';
        tools.checked=false;
        for(const input of roster.querySelectorAll('input')) input.checked=selected.has(input.dataset.device);
        sync();
        prompt.focus();
      },'agent-pick') : node('div',undefined,'agent-pick');
      if(pickable) {
        pick.dataset.device=local?'local':item.id;
        pick.setAttribute('aria-label',local?'Laptop only':item.label);
        pick.title=local?'Use the laptop alone':item.label;
      }
      const glyph=node('span',undefined,'agent-glyph');
      glyph.append(uiIcon({local:'computers',phone:'phone',ssh:'agents'}[kind],20));
      const identity=node('span',undefined,'agent-identity');
      identity.append(node('strong',item.label),node('small',item.model || (kind==='phone'?'OnDevice':'Local model'),'muted'));
      pick.append(glyph,identity,flag);
      wrapper.append(pick);
      card.append(wrapper);
      if (local && !item.online) card.append(node('small','Laptop tasks require the native Qwen 4 SC117 model. Chat can still use your other models.','muted'));
      const detail=node('details');
      detail.dataset.id=item.id;
      detail.open=open.has(item.id);
      detail.append(node('summary','Details'));
      if (item.capabilities?.length) detail.append(node('small',item.capabilities.join(' · '),'muted'));
      if (kind==='ssh') detail.append(node('small','SSH worker','muted'));
      const last=node('small',undefined,'muted');
      last.dataset.connected=item.id;
      detail.append(last);
      if (item.retry_seconds) detail.append(node('small','Retry interval '+item.retry_seconds+' s','muted'));
      if (item.expires_at) detail.append(node('small','Expires '+new Date(item.expires_at).toLocaleString(),'muted'));
      if (item.reason && !['Paused','Expired'].includes(item.reason)) card.append(node('small',item.reason,'conflict'));
      const line = node('div',undefined,'agent-actions');
      line.append(detail);
      const enrolled = item.kind !== 'phone' || item.expires_at;
      if (item.kind !== 'local' && enrolled && item.reason !== 'Expired') {
        if (eligible(item)) {
          const input = checkbox();
          input.dataset.device=item.id;
          input.checked = selected.has(item.id);
          input.setAttribute('aria-label','Include ' + item.label);
          input.onchange = () => {
            tools.checked=false;
            if (input.checked) selected.add(item.id); else selected.delete(item.id);
            sync();
          };
          const include = node('label',undefined,'agent-control');
          include.append(input,'Include in task');
          line.append(include);
        }
        const verb = item.enabled ? 'Disable' : 'Enable';
        const toggle = action(verb, () => item.kind==='ssh' && item.revision
          ? sendAction('inventory', {agent:item.id,action:item.enabled?'disable':'enable',revision:item.revision})
          : sendAction('configure', {agent:item.id,enabled:!item.enabled}));
        toggle.setAttribute('aria-label',verb + ' ' + item.label);
        line.append(toggle);
      }
      if(kind==='phone' && !item.expires_at) {
        line.append(action('Connect',()=>selectWorkspaceSection('settings','phone'),'agent-link'));
      }
      card.append(line);
      roster.append(card);
    }
    updateTimes();
    if (!items.some(item => item.kind !== 'local' && (item.kind!=='phone' || item.expires_at))) roster.append(node('p','No remote agents registered. Choose Manage PCs or iPhone setup to add a device.','muted'));
  }

  function renderDownload(data) {
    const expanded=download.querySelector('details')?.open;
    download.replaceChildren();
    const {bytes,total,active} = data.download || {};
    if (data.installed) {
      download.append(node('small','Qwen3-Coder-Next 80B is stored for benchmarking only.', 'muted'));
    } else if (Number.isSafeInteger(bytes) && Number.isSafeInteger(total) && bytes>0 && total>=bytes) {
      const bar=node('progress');
      bar.max=total;
      bar.value=bytes;
      bar.setAttribute('aria-label','Benchmark model download');
      const text=bytes===total?'Verifying':active?'Downloading':'Paused';
      download.append(node('small','Qwen3-Coder-Next 80B · Benchmark archive only', 'muted'),bar,
        node('small',text+' · '+Math.floor(100*bytes/total)+'% · '+resourceGiB(bytes)+' of '+resourceGiB(total),'muted'));
    }
    download.className = 'agent-download';
    if(download.childElementCount){
      const extra=node('details');
      extra.open=Boolean(expanded);
      extra.append(node('summary','Other model downloads'),...download.childNodes);
      download.replaceChildren(extra);
    }
  }

  function renderRequests() {
    const entries = job?.requests || [];
    // Keep focus and scroll positions stable during countdowns. Rebuild whenever
    // the actual request changes so a click can never refer to a recycled row.
    const key = JSON.stringify([job?.id, job?.status, entries.map(({expires_in,...entry}) => entry)]);
    if (key !== requestKey) {
      requestKey = key;
      requests.replaceChildren();
      if (entries.length) requests.append(node('h4','Workspace requests'));
      for (const entry of entries) {
        const card = node('article', undefined, 'agent-request');
        const who = agentName(entry.agent);
        // Preserve exact JSON while making invisible direction changes explicit.
        const args = JSON.stringify(entry.arguments,null,2).replace(
          /[\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]/g,
          c => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0')
        );
        card.append(node('strong',who+' · '+entry.name), node('small',entry.status,'agent-request-status'),
          node('pre',args));
        if (entry.status === 'pending' && job.status === 'done') {
          const id = job.id;
          const decide = approve => sendAction('decision',{id,request_id:entry.id,approve});
          card.append(node('p','Review all the arguments above. Approval runs this action once on your laptop.','muted'),
            action('Deny',()=>decide(false)),action('Approve once',()=>decide(true),'primary'));
        }
        if (entry.result !== undefined && entry.result !== null) {
          card.append(node('small','Result on this laptop','muted'),node('pre',JSON.stringify(entry.result,null,2)));
        }
        requests.append(card);
      }
    }
    requests.querySelectorAll('.agent-request-status').forEach((label,index) => {
      const entry=entries[index];
      label.textContent = entry.status === 'pending' && Number.isFinite(entry.expires_in)
        ? 'Pending · ' + Math.ceil(entry.expires_in) + ' s left' : entry.status;
    });
  }

  function renderJob(data) {
    job = data;
    completeChoice(data);
    if(!job||running())rating.hidden=true;
    const status = {running:'Working',done:'Complete',cancelled:'Cancelled',error:'Task failed'};
    const elapsed = Number.isFinite(job?.elapsed_s) ? job.elapsed_s.toFixed(1)+' s' :
      running() && Number.isFinite(job.remaining_s) ? job.remaining_s+' s left' : '';
    const headline = job ? [awaiting()?'Approval needed':status[job.status] || job.status,job.stage,job.error].filter(Boolean).join(' · ') : '';
    if(progress.textContent!==headline)progress.textContent=headline;
    const phases=running() ? job.participants || [] : [];
    const signature=JSON.stringify(phases);
    if(signature!==progressKey){
      progressKey=signature;
      participants.replaceChildren();
      for(const row of phases){
        const entry=node('li');
        entry.dataset.phase=row.phase;
        entry.append(node('span',row.agent==='synthesis'?'Combining replies':agentName(row.agent)),
          node('small',({working:'Working',queued:'Queued',finished:'Finished',failed:'Failed'})[row.phase]||'Waiting'));
        participants.append(entry);
      }
    }
    timerReadout.textContent=elapsed;
    shortcut.textContent = awaiting() ? 'Review requests' : running() ? 'Agents · Running' : 'Agents';
    $('home-go-agents').title = awaiting() ? 'Review requests' :
      running() ? 'Task in progress' : job?.status==='done' ? 'View latest answer' : 'Choose a PC or phone';
    renderRequests();
    const key = JSON.stringify([job?.id,job?.status,job?.answer,job?.results,awaiting()]);
    if (key === resultKey) return;
    resultKey = key;
    reports.replaceChildren();
    if (job?.answer) {
      const answerHeading=node('div',undefined,'agent-title');
      const answer=job.answer;
      const copy=action('Copy answer',async()=>{
        try { await navigator.clipboard.writeText(answer); copy.textContent='Copied'; }
        catch { copy.textContent='Select text to copy'; }
      },'agent-link');
      const fresh=action('New task',()=>{
        if(running() || awaiting() || sending)return;
        if(prompt.value && submitted!==prompt.value)return;
        dismissed=job.id;
        submitted=null;
        rating.hidden=true;
        prompt.value='';
        mode.value='solo';
        timeLimit.value='900';
        mode.onchange();
        prompt.focus();
      },'quiet');
      fresh.classList.add('agent-new');
      fresh.disabled=awaiting();
      answerHeading.append(node('h4','JARVIS answer'),copy,fresh);
      reports.append(answerHeading,node('pre',answer));
    }
    if (job?.results?.length) {
      const answers=job.results.filter(r=>r.agent!=='synthesis' && !r.error && r.answer).map(r=>r.answer.trim());
      if(job.status==='done' && answers.length>1) {
        const differs=new Set(answers).size>1;
        const note=differs
          ? 'The replies differ. Compare the individual answers below and test any suggested code.'
          : 'The replies match exactly. Check the evidence before relying on them.';
        reports.append(node('p',note,'muted'));
      }
      reports.append(node('h4','Individual replies'));
      for (const row of job.results) {
        const block = node('details');
        const stats = [row.agent==='synthesis' ? 'Laptop synthesis' : agentName(row.agent)];
        if (Number.isFinite(row.elapsed_s)) stats.push(row.elapsed_s.toFixed(1)+' s');
        if (Number.isSafeInteger(row.generated_tokens)) stats.push(row.generated_tokens+' output tokens');
        if (Number.isFinite(row.first_text_s)) stats.push('First text '+row.first_text_s.toFixed(2)+' s');
        if (Number.isFinite(row.tokens_per_second)) stats.push(row.tokens_per_second.toFixed(1)+' tokens/s');
        if (row.error) stats.push('Failed');
        if (Number.isSafeInteger(row.request_bytes) && Number.isSafeInteger(row.response_bytes)) stats.push((row.request_bytes+row.response_bytes).toLocaleString()+' bytes of task data');
        block.append(node('summary',stats.join(' · ')), node('pre',row.error||row.answer||'No reply.'));
        if (row.error) block.open = true;
        reports.append(block);
      }
    }
  }

  function schedule() {
    clearTimeout(timer);
    if ((running() || awaiting()) && visible()) timer=setTimeout(() => refreshJob(job.id),running() && canWait ? 120 : 1800);
  }
  async function refreshJob(id) {
    if (!visible() || sending) return;
    const ticket=++poll;
    try {
      const wait = canWait && running() ? '&wait=1' : '';
      const data = await api('agents/job?id='+encodeURIComponent(id)+wait);
      if (ticket!==poll || id!==data.id) return;
      const finished = running() && data.status!=='running';
      const recovering=lostJob;
      lostJob=false;
      renderJob(data);
      sync();
      if(finished || recovering)void refresh();
    } catch (err) {
      if (ticket!==poll) return;
      lostJob=true;
      warning.textContent = 'Task status unavailable. ' + err.message;
      ready = false;
      sync();
    } finally {
      if (ticket===poll) schedule();
    }
  }
  async function refresh(entering=false) {
    if (!visible() || sending) return;
    if (entering) { ready=false; sync(); }
    const ticket=++version;
    root.setAttribute('aria-busy','true');
    try {
      const data = await api('agents');
      if (ticket!==version) return;
      canWait = data.can_wait===true;
      renderAgents(data.agents);
      renderDownload(data);
      ready = true;
      warning.textContent = '';
      if (!data.job && job) {
        ++poll;
        clearTimeout(timer);
        renderJob(null);
        error.textContent = 'The previous task is no longer available. No tasks were resent.';
      } else if (data.job && (data.job.id!==job?.id || data.job.status!==job?.status || running() || awaiting())) {
        await refreshJob(data.job.id);
      }
    } catch (err) {
      if (ticket!==version) return;
      ready = false;
      warning.textContent = 'Device status unavailable. Earlier observations may be stale. ' + err.message;
    } finally {
      if (ticket===version) { root.removeAttribute('aria-busy'); sync(); }
    }
  }

  async function sendAction(name,body,choice=null) {
    if (sending) return;
    let accepted=false;
    sending=true;
    root.removeAttribute('aria-busy');
    ++version;
    ++poll;
    clearTimeout(timer);
    error.textContent='';
    sync();
    try {
      if (name==='run' && timeLimit.value!=='900') body.deadline_s=Number(timeLimit.value);
      const response = await api('agents/'+name,body);
      accepted=true;
      if (name==='run') {
        tools.checked=false;
        submitted=body.prompt;
        pendingChoice=choice ? {id:response.id,key:choice.key,label:choice.item.label} : null;
        renderJob({id:response.id,status:'running'});
      }
    } catch (err) {
      error.textContent = err.message;
    } finally {
      sending=false;
      sync();
      if (name==='configure'||name==='inventory') await refresh();
      else if (job && (name!=='run' || accepted)) await refreshJob(job.id);
    }
  }
  category.onchange = objective.onchange = prompt.oninput = sync;
  mode.onchange = () => {
    tools.checked=false;
    if (mode.value==='auto' || mode.value==='solo' || (mode.value==='delegate' && selected.size>1)) {
      selected.clear();
      for (const check of roster.querySelectorAll('input')) check.checked=false;
    }
    sync();
  };
  prompt.onkeydown = event => {
    if (event.key==='Enter' && (event.ctrlKey || event.metaKey) && !event.isComposing &&
        !event.repeat && !run.disabled && !running()) {
      event.preventDefault();
      form.requestSubmit(run);
    }
  };
  form.onsubmit = event => {
    event.preventDefault();
    sync();
    if (run.disabled || running()) return;
    if(mode.value==='auto') {
      if(!preview)return;
      const local=preview.item.kind==='local';
      void sendAction('run',{prompt:prompt.value,mode:local?'solo':'delegate',agents:local?[]:[preview.item.id],allow_tools:false},preview);
      return;
    }
    const solo = mode.value==='solo';
    const ids = agents.filter(item=>!solo && selected.has(item.id) && eligible(item)).map(item=>item.id);
    void sendAction('run',{prompt:prompt.value,mode:mode.value,agents:ids,allow_tools:!solo && tools.checked});
  };
  document.addEventListener('visibilitychange',()=>{if (visible()) void refresh(true);});
  // A missed worker can come back without reopening the panel. Refresh
  // only while it is on screen, and never move focus off a device control.
  let healthTimer;
  new IntersectionObserver(entries=>{
    clearInterval(healthTimer);
    if(entries.some(entry=>entry.isIntersecting)) healthTimer=setInterval(()=>{
      if(visible() && !sending && !running() && !awaiting() &&
          !roster.contains(document.activeElement) && !download.contains(document.activeElement) &&
          !root.hasAttribute('aria-busy')) void refresh();
    },15000);
  }).observe(root);
  sync();
  return () => refresh(true);
})();

async function refreshRuntime(){
 const request=++runtimeRequest;runtimeNotice.textContent='Checking local resource observations…';let data;
 try{data=await api('runtime');}catch(error){if(request!==runtimeRequest)return;runtimeNotice.textContent='Runtime could not be refreshed. Earlier observations may be stale. '+error.message;return;}if(request!==runtimeRequest)return;
 runtimeNotice.textContent='Observed '+new Date(data.observed_at).toLocaleString()+'. Values can change before your next request.';
 const cards=node('div',undefined,'overview-grid');
 const memory=section('System RAM');memory.append(node('p','Total: '+runtimeValue(data.memory.total_gib,' GiB')+' · Available: '+runtimeValue(data.memory.available_gib,' GiB')));
 if(data.memory.state!=='observed')memory.append(node('p','RAM observation unavailable.','conflict'));
 if(data.hardware_baseline)memory.append(node('p','Your hardware reference: '+data.hardware_baseline.ram_gb+' GB RAM'+(data.hardware_baseline.ram_type?' ('+data.hardware_baseline.ram_type+')':'')+' · '+data.hardware_baseline.vram_gb+' GB NVIDIA VRAM. Observed GiB values use a different unit.','muted'));
 memory.append(node('p','RAM thresholds guide routing. GPU memory is a separate resource; available RAM does not guarantee that a model will fit.','muted'));cards.append(memory);
 const gpu=section('NVIDIA GPU');if(data.gpu.state==='observed'){for(const device of data.gpu.devices||[])gpu.append(node('strong',device.name),node('p','VRAM total: '+resourceGiB(device.total_vram_bytes)+' · Used: '+resourceGiB(device.used_vram_bytes)));if(!data.gpu.devices?.length)gpu.append(node('p','No NVIDIA devices reported.','muted'));}else gpu.append(node('p','GPU observation unavailable. '+(data.gpu.error||''),'conflict'));cards.append(gpu);
 if(data.iphone_usb){
   const phone=section('iPhone USB link'), rates=data.iphone_usb.links_mbps || [];
   const label=rate=>rate>=1000?(rate/1000)+' Gbps':rate?rate+' Mbps':'Rate unavailable';
   phone.append(node('strong',data.iphone_usb.state!=='observed'?'USB status unavailable':
     rates.length?'Connected · '+rates.map(label).join(' / '):'No iPhone detected'));
   phone.append(node('p',rates.length?'Linux reports the negotiated USB rate. Run a model in Settings → iPhone.':
     'Connect the phone directly and refresh to check the cable and port.', 'muted'));
   if(rates.some(rate=>rate && rate<=480))phone.append(node('p','For USB 3 speeds, check the data cable and try the other USB-C port.', 'muted'));
   phone.append(workspaceAction('Open iPhone',()=>selectWorkspaceSection('settings','phone')));
   cards.append(phone);
 }
 const runner=section('Models reported by the runner');runner.id='runtime-runners';
 if(data.runners.state==='observed'){for(const item of data.runners.items||[]){const card=node('article',undefined,'card');card.append(node('strong',item.name),node('p','Loaded · total allocation: '+resourceGiB(item.size_bytes)+' · GPU allocation: '+resourceGiB(item.size_vram_bytes)));if(typeof item.context_tokens==='number')card.append(node('small','Context: '+item.context_tokens.toLocaleString()+' tokens'));if(item.expires_at)card.append(node('small','Runner expiry: '+item.expires_at));const unload=node('button','Unload model','quiet');
 unload.type='button';unload.disabled=data.service.active_chat;unload.setAttribute('aria-label','Unload '+item.name);
 unload.onclick=async()=>{unload.disabled=true;try{await api('model-unload',{model:item.name});await refreshModelPower();await refreshRuntime();runtimeNotice.textContent='Unloaded '+item.name+'.';}catch(error){runtimeNotice.textContent=error.message;unload.disabled=false;}};
 card.append(unload);runner.append(card);}if(!data.runners.items?.length&&!data.idle_qwen4)runner.append(node('p','The runner reported no loaded models at this check.','muted'));}else runner.append(node('p','Runner status unavailable. '+(data.runners.error||''),'conflict'));
 if(data.idle_qwen4){
   const item=data.idle_qwen4,card=node('article',undefined,'card');
   card.append(node('strong',item.name),node('p','Ready for a follow-up · '+item.context_tokens.toLocaleString()+' tokens · about '+item.idle_seconds_left+' s left at this check'));
   const unload=node('button','Unload model','quiet');unload.type='button';unload.disabled=data.service.active_chat;
   unload.setAttribute('aria-label','Unload '+item.name);
   unload.onclick=async()=>{unload.disabled=true;try{await api('model-unload',{model:item.name});await refreshModelPower();await refreshRuntime();runtimeNotice.textContent='Unloaded '+item.name+'.';}catch(error){runtimeNotice.textContent=error.message;unload.disabled=false;}};
   card.append(unload);runner.prepend(card);
 }
 runner.append(node('p','Qwen 4 stays ready for up to 30 idle minutes. It clears the previous chat before switching. You can unload it here. Large requests, memory pressure or another model can also release it.','muted'));
 runner.append(node('p','A loaded model can be idle. This list does not report loading progress, inference progress, or that all memory has been released.','muted'));cards.append(runner);
 const service=section('Service and storage');service.append(node('p',data.service.active_chat?'A chat request is active.':'No active chat request at this check.'),node('p',data.service.worker_running?'Background worker running.':'Background worker stopped.','muted'));
 if(data.service.waiting)service.append(node('p','Chat waiting: '+(data.service.waiting.reason||'Waiting for model resources'),'conflict'));
 for(const warning of data.health.warnings||[])service.append(node('p',warning,'conflict'));
 for(const disk of data.health.storage||[])service.append(node('p',disk.label+': '+resourceGiB(disk.free_bytes)+' free','muted'));
 if(data.health.worker_error)service.append(node('p',data.health.worker_error,'conflict'));
 service.append(node('p','Model resource waits are bounded to '+data.limits.readiness_wait_seconds+' seconds before a guarded fallback or an explanation. Stop cancels a waiting chat.','muted'));cards.append(service);
 runtimeContent.replaceChildren(cards);
}
runtimeRefresh.onclick=refreshRuntime;
const recoveryPanel=node('section');recoveryPanel.id='recovery-panel';
const recoveryNotice=node('p','','notice');recoveryNotice.id='recovery-notice';recoveryNotice.setAttribute('role','status');
const backupForm=node('form');backupForm.id='backup-form';
const backupLabel=node('label','Backup contents');backupLabel.htmlFor='backup-mode';
const backupMode=node('select');backupMode.id='backup-mode';
for(const [id,label] of [['database','Database only'],['library','Database and retained originals']]){const option=node('option',label);option.value=id;backupMode.append(option);}
const backupPlan=node('div');backupPlan.id='backup-plan';
const backupRefresh=node('button','Refresh backup plan','quiet');backupRefresh.id='refresh-backup-plan';backupRefresh.type='button';
const backupStart=node('button','Start backup','primary');backupStart.id='start-backup';backupStart.type='submit';backupStart.disabled=true;
backupForm.append(backupLabel,backupMode,backupPlan,backupRefresh,backupStart);
const recoveryJobs=node('div');recoveryJobs.id='recovery-jobs';
const recoveryHistory=node('div');recoveryHistory.id='recovery-history';
const recoveryRestore=node('div');recoveryRestore.id='recovery-restore';
recoveryPanel.append(node('h2','Recovery'),node('p','Create a consistent database backup, or include retained original files for a portable library. Backups stay on this computer; choose a separate copy for protection against drive failure.','muted'),recoveryNotice,backupForm,recoveryJobs,recoveryHistory,recoveryRestore);
let recoveryRequest=0,recoveryData=null,backupStarting=false;
function renderBackupPlan(){
 backupPlan.replaceChildren();const mode=recoveryData?.modes.find(item=>item.mode===backupMode.value);
 backupStart.disabled=backupStarting||!mode?.can_start;
 if(!mode){backupPlan.append(node('p','Load a backup plan before starting.','muted'));return;}
 backupPlan.append(node('h3',mode.label),node('p',mode.originals_included?'Includes the database and retained original import files.':'Includes the database only. Original import files, workspace files and model files are not included.','muted'),node('p','Estimated space required: '+resourceGiB(mode.required_bytes)+' · Free: '+resourceGiB(mode.free_bytes)),node('p','Destination: '+recoveryData.backup_root,'muted'));
 if(!mode.can_start)backupPlan.append(node('p',mode.unavailable_reason||'This backup cannot start with the current resources.','conflict'));
 if(mode.originals_included)backupPlan.append(node('p','Workspace files and model files are not included. Copy those separately.','muted'));
 backupPlan.append(node('p','Starting rechecks free space. Completed backups are verified when created; incomplete or cancelled copies are not recovery points.','muted'));
}
backupMode.onchange=()=>{recoveryNotice.textContent='Backup contents changed. Review the estimate before starting.';renderBackupPlan();};
async function refreshRecovery(){
 const request=++recoveryRequest;recoveryNotice.textContent='Checking backup plans and completed backups…';let data,jobs;
 try{[data,jobs]=await Promise.all([api('recovery/state'),api('continuity/state')]);}catch(error){if(request!==recoveryRequest)return;recoveryData=null;renderBackupPlan();recoveryNotice.textContent='Recovery could not be refreshed. Earlier job and recovery-point observations may be stale. '+error.message;return;}if(request!==recoveryRequest)return;
 recoveryData=data;renderBackupPlan();recoveryNotice.textContent='Backup plan checked '+new Date().toLocaleTimeString()+'. No backup starts until you choose Start backup.';
 recoveryJobs.replaceChildren(node('h3','Backup jobs'));
 const backups=(jobs.jobs||[]).filter(job=>job.kind==='backup');for(const job of backups)recoveryJobs.append(backgroundJobCard(job,refreshRecovery));if(!backups.length)recoveryJobs.append(node('p','No backup jobs in the latest 100 jobs.','muted'));
 recoveryHistory.replaceChildren(node('h3','Completed recovery points'),node('p','Up to 20 completed backups from a bounded scan of this backup folder. Verification shown below happened when each backup was created.','muted'));if(data.listing_limited)recoveryHistory.append(node('p','The backup folder scan reached its limit; older recovery points may be missing here.','conflict'));
 for(const backup of data.backups||[]){const card=node('article',undefined,'card');card.append(node('h3',backup.mode==='library'?'Database and retained originals':'Database only'),node('p','Verified when created · '+backup.created_at),node('code',backup.path),node('p',backup.originals_included?backup.originals+' retained originals included.':'Original import files are not included.','muted'));recoveryHistory.append(card);}if(!data.backups?.length)recoveryHistory.append(node('p','No completed recovery points found in this backup folder.','muted'));
 if(data.incomplete_backups?.length){recoveryHistory.append(node('h3','Incomplete or unverified copies'));for(const backup of data.incomplete_backups){const card=node('article',undefined,'card');card.append(node('p','Unverified copy · not a completed recovery point.','conflict'),node('code',backup.path));recoveryHistory.append(card);}}
 recoveryRestore.replaceChildren(node('h3','Restore safely'),node('p','Restore is available through the command line into a new, unused directory. The running library is never replaced from this page.','muted'));if(data.restore?.instructions)recoveryRestore.append(node('pre',data.restore.instructions));
}
backupRefresh.onclick=refreshRecovery;
backupForm.onsubmit=async event=>{event.preventDefault();const mode=recoveryData?.modes.find(item=>item.mode===backupMode.value);if(backupStarting||!mode?.can_start)return;backupStarting=true;backupMode.disabled=true;backupStart.disabled=true;recoveryNotice.textContent='Queueing the selected backup…';try{++recoveryRequest;await api('recovery/backup',{mode:backupMode.value});await refreshRecovery();recoveryNotice.textContent='Backup queued. Review its status below or in Activity; a recovery point appears only after verification succeeds.';await refreshContinuity(true);}catch(error){recoveryNotice.textContent=error.message;}finally{backupStarting=false;backupMode.disabled=false;renderBackupPlan();}};
setInterval(()=>{if(!state.token)return;if(runtimePanel.checkVisibility())refreshRuntime();if(recoveryPanel.checkVisibility()&&!backupStarting)refreshRecovery();},8000);

const toolCatalog = node('section');
async function refreshToolCatalog() {
 const data = await api('tools');
 const list = node('div', undefined, 'overview-grid');
 for (const tool of data.tools) {
  const card = node('details', undefined, 'card');
  card.append(node('summary', tool.name), node('p', tool.description));
  const fields = Object.entries(tool.parameters.properties || {});
  const required = tool.parameters.required || [];
  for (const [name, spec] of fields) {
   card.append(node('div', name + ' · ' + spec.type + (required.includes(name) ? ' · required' : ' · optional'), 'muted'));
  }
  list.append(card);
 }
 toolCatalog.replaceChildren(
  node('h2', 'Tools available in personal chat'),
  node('p', 'Workspace files', 'section-label'), node('code', data.workspace),
  node('p', 'Import inbox', 'section-label'), node('code', data.inbox),
  node('p', 'Active tool policy: ' + data.policy), list
 );
}
