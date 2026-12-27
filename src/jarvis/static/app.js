'use strict';
const $ = id => document.getElementById(id);
function chatPanelVisible(id){
  const panel=$(id);
  return panel.checkVisibility?.() ?? (panel.getClientRects().length>0);
}
const state = {token: sessionStorage.getItem('jarvis-token') || '', conversation: null, project:null, job: null, approval: null, busy: false, transcript: null, transcriptLoading:false};
let conversationRequest=0,conversationListRequest=0,conversationCursor=null,conversationSearch='',olderLoading=false;
const fragment = new URLSearchParams(location.hash.slice(1));
if (fragment.has('token')) state.token = fragment.get('token');
let linkedRecord = recordLinkId(fragment);
if (fragment.has('token') || fragment.has('record')) history.replaceState(null, '', '/');
function recordLinkId(params) {const ids=params.getAll('record');return ids.length===1&&/^[a-f0-9]{64}$/.test(ids[0])?ids[0]:null;}
async function openLinkedRecord() {
  if(!linkedRecord||!state.token||$('shell').hidden)return;
  const id=linkedRecord;linkedRecord=null;
  try {await openRecord(id);} catch (_) {notice('That JARVIS record could not be opened.');}
}
window.addEventListener('hashchange',()=>{
  const params=new URLSearchParams(location.hash.slice(1));if(!params.has('record'))return;
  linkedRecord=recordLinkId(params);history.replaceState(null,'','/');void openLinkedRecord();
});
const welcome = $('messages').firstElementChild.cloneNode(true);
function node(tag, text, className) { const el = document.createElement(tag); if(text !== undefined) el.textContent = text; if(className) el.className = className; return el; }
function authorIdentityLabel(item){return item.author_is_self===true?(item.platform==='chatgpt'&&item.role==='user'?'ChatGPT user role · existing owner convention':'Confirmed as you'):'Identity not confirmed as you';}
function conversationAttribution(item){
  const section=node('section',undefined,'conversation-attribution');const info=item.conversation;
  if(!info&&item.kind!=='message'&&item.line_basis!=='nearby imported message excerpt')return section;
  if(item.author)section.append(node('p','Sender: '+item.author+' · '+(item.role||'unknown role')+' · '+authorIdentityLabel(item),'muted'));
  if(!info)return section;
  const label=node('p',info.platform+' · Conversation: '+info.thread_id,'muted');
  if(info.sample_truncated)label.append(document.createTextNode(' · Sampled up to '+info.sample_limit+' stored rows; earlier senders may be missing.'));
  const senders=node('div');senders.append(node('strong','Observed senders'));
  for(const sender of info.observed_senders||[])senders.append(node('p',sender.author+(sender.roles?.length?' · '+sender.roles.join(', '):'')+(sender.is_self?' · Includes messages recognized as yours':'')));
  if(info.has_more)senders.append(node('p','This sender list is partial.','muted'));
  senders.append(node('small','Observed message names, not proof of complete membership or shared identity.'));
  section.append(label,senders);return section;
}
let noticeOwner='';
function notice(text='',owner='') {
  // A late resource or route event must not erase a newer navigation warning.
  if(!text&&owner&&owner!==noticeOwner)return;
  noticeOwner=text?owner:'';
  $('notice').textContent=text;
  if($('workspace-notice'))$('workspace-notice').textContent=text;
}
const directRouteLabels = new Map([
  ['approved_memory', 'Approved memory'],
  ['reviewed_project', 'Reviewed project state'],
  ['continuation_clarification', 'Topic needed · no model used'],
  ['tool_guide', 'JARVIS tools']
]);
function routeLabel(route) { return directRouteLabels.get(route?.response_mode) || route?.model || 'Unknown model'; }
function followUpLabel(route) {
  if(directRouteLabels.has(route?.response_mode))return '';
  const retrieval=route?.retrieval;
  if(retrieval?.mode==='follow_up_unresolved')return 'No previous topic available';
  if(retrieval?.mode!=='follow_up')return '';
  const topic=typeof retrieval.query==='string'?retrieval.query.replace(/\s+/g,' ').trim():'';
  const label='Continuing: '+topic;
  return label.length>160?label.slice(0,159)+'…':label;
}
function routeText(route) {
  const text=directRouteLabels.has(route?.response_mode)||route?.model ? routeLabel(route)+(route.reason?' · '+route.reason:''):'Automatic model routing';
  const continuation=followUpLabel(route);
  return text+(continuation?' · '+continuation:'');
}
function chatUsesQwen(){
  const model=$('model').value;
  return model?['jarvis-qwen4:latest','jarvis-qwen4-abliterated:latest'].includes(model):state.nativeDefault;
}
// One server preference for every supported local model. Each workspace gets
// a fresh picker, including dialogs that can be rebuilt while a save is pending.
const localReasoning=(()=>{
  const valid=value=>value==='low'||value==='high';
  const help='Low favors quicker replies. High allows more time to reason. Saved for supported local models across chats and builds.';
  let saved='', target='', pending=null, revision=0, feedback='';
  // Notify other owner tabs without broadcasting the token or preference.
  const channel=typeof BroadcastChannel==='function'?new BroadcastChannel('jarvis-reasoning'):null;
  let scheduled=false;
  function reconcile(){
    if(scheduled||document.hidden||!state.token||$('shell').hidden)return;
    scheduled=true;
    setTimeout(async()=>{
      scheduled=false;
      if(document.hidden||!state.token||$('shell').hidden)return;
      if(pending){pending.then(reconcile);return;}
      const stamp=++revision;
      try{read((await api('reasoning',undefined,{refresh:true})).reasoning,stamp);}catch{}
    },50);
  }
  if(channel)channel.onmessage=reconcile;
  window.addEventListener('focus',reconcile);
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)reconcile();});
  function draw(field){
    const select=field.querySelector('select');
    field.hidden=!saved;
    select.value=target||saved;
    select.disabled=!!pending||state.busy;
    field.querySelector('[role=status]').textContent=feedback;
  }
  function render(){document.querySelectorAll('.reasoning-control').forEach(draw);}
  function read(value,stamp){
    if(stamp!==revision||pending||!valid(value))return;
    if(feedback.startsWith('Save unconfirmed')||saved!==value)feedback='';
    saved=value;
    ++revision;
    render();
  }
  async function save(value){
    try{
      const result=await api('reasoning',{reasoning:value});
      if(result?.reasoning!==value)throw new Error('Unexpected preference');
      saved=value;
      feedback='';
      return true;
    }catch{
      // A reply can be lost after a successful write. Recheck before
      // returning to the previous choice or sending a waiting request.
      let current;
      try{current=(await api('status',undefined,{refresh:true,signal:AbortSignal.timeout(5000)})).reasoning;}catch{}
      if(valid(current))saved=current;
      if(current===value){feedback='';return true;}
      feedback=valid(current)?'Couldn’t save. Try again.':'Save unconfirmed. Reload to check.';
      return false;
    }finally{
      pending=null;
      target='';
      ++revision;
      render();
      channel?.postMessage('refresh');
    }
  }
  function picker(id){
    const field=node('div',undefined,'reasoning-control');
    const label=node('label','Reasoning');
    const select=node('select');
    select.id=id;
    select.autocomplete='off';
    label.htmlFor=id;
    label.title=select.title=help;
    const description=node('span',help,'sr-only');
    description.id=id+'-help';
    select.setAttribute('aria-describedby',description.id);
    select.add(new Option('Low','low'));
    select.add(new Option('High','high'));
    const status=node('span');
    status.setAttribute('role','status');
    field.append(label,select,description,status);
    select.onchange=()=>{
      if(pending||!saved||!valid(select.value)||select.value===saved){draw(field);return;}
      ++revision;
      feedback='Saving…';
      target=select.value;
      pending=save(target);
      render();
    };
    draw(field);
    return field;
  }
  return {picker,render,read,get revision(){return revision;},get pending(){return pending;}};
})();
const chatReasoning=localReasoning.picker('chat-reasoning');
$('chat-inbox').before(chatReasoning);
function renderChatBudget(){
  const usesNative=chatUsesQwen();
  const family=$('model').value.split(':',1)[0].toLowerCase();
  chatReasoning.classList.toggle('reasoning-unsupported',!usesNative&&family!=='gpt-oss');
  const budget=usesNative?state.chatQwenBudget:state.chatSharedBudget;
  const button=$('chat-tokens');
  const available=Number.isSafeInteger(budget?.response_tokens)&&Number.isSafeInteger(budget.context_tokens);
  const context=available?budget.context_tokens.toLocaleString():'';
  const reply=available?budget.response_tokens.toLocaleString():'';
  $('chat-reply-cap').textContent=available?reply+' max reply':'';
  button.title=available?'Tokens · '+context+' context · '+reply+' maximum reply. Adjust here.':'Adjust token limits';
  button.setAttribute('aria-label',button.title);
  const teamButton=$('mc-budget'), native=state.chatQwenBudget;
  if(teamButton&&Number.isSafeInteger(native?.response_tokens)&&Number.isSafeInteger(native.context_tokens)){
    teamButton.title='Laptop tokens · '+native.context_tokens.toLocaleString()+' context · '+native.response_tokens.toLocaleString()+' maximum reply';
    teamButton.setAttribute('aria-label',teamButton.title);
  }
}
function syncChatStart(){
  const starter=$('messages').querySelector('.welcome');
  if(!starter)return;
  const setup=state.hasChatModel===false;
  const draft=!!$('prompt').value;
  starter.querySelector('.chat-setup').hidden=!setup;
  starter.querySelector('.chat-start-copy').hidden=setup;
  starter.querySelector('.suggestions').hidden=setup;
  starter.querySelector('h2').textContent=setup?'Set up local chat':'What can I help with?';
  starter.querySelector('.chat-start-copy').textContent=draft
    ? 'Send your draft or clear it to try a prompt.'
    : 'Ask a question below or send one of these prompts.';
  for(const action of starter.querySelectorAll('[data-prompt]')) action.disabled=draft;
}
function refreshPromptLimit(){
  const native=chatUsesQwen();
  const limit=state.promptLimits?.[native?'qwen4':'shared']||8000;
  const field=$('prompt');
  if(field.maxLength!==limit)field.maxLength=limit;
  const hasDraft=!!field.value;
  if(previousDraft)syncChatActions();
  if(state.hasDraft!==hasDraft){state.hasDraft=hasDraft;syncChatStart();}
  field.setCustomValidity(field.value.length>limit?'Shorten this draft or switch to a larger context.':'');
  updateInboxDraft();
  const hint=$('prompt-limit');
  if(hint){
    hint.hidden=field.value.length<Math.min(4000,limit*.75);
    if(!hint.hidden)hint.textContent=field.value.length.toLocaleString()+' / '+limit.toLocaleString()+' characters';
  }
}
// Only a trusted edit to an empty composer can start a new public query.
// Never infer search terms from history, attachments or restored drafts.
let repeatWeb=false, repeatResearch=false, webDraft='', typingWeb=false, pastedLink='';
const autoWebSetting='jarvis-chat-auto-web';
let autoWeb=true;
try{autoWeb=localStorage.getItem(autoWebSetting)!=='off';}catch{}
function autoWebQuery(){
  const text=$('prompt').value;
  if(!autoWeb||repeatWeb||!state.token||state.readOnlyTools||state.busy||state.approval||
      state.project||state.transcriptLoading||$('chat-web').hidden||$('chat-web').disabled||
      !text||(text!==webDraft&&text!==pastedLink)||text.includes(state.token)||
      conflictsWithWeb(text)||typeof window.jarvisAutoWeb!=='function')return '';
  const query=window.jarvisAutoWeb(text);
  if(!query||query.includes(state.token)||conflictsWithWeb(query))return '';
  if((text===pastedLink||/^https:/i.test(query))&&(!safeWebLink(query)||query!==text.trim()))return '';
  return query;
}
function refreshAutoWeb(){
  const button=$('chat-auto-web'),preview=$('chat-web-preview');
  button.hidden=repeatWeb||!!state.project||$('chat-web').hidden||typeof window.jarvisAutoWeb!=='function';
  button.disabled=state.busy||state.transcriptLoading;
  if(button.getAttribute('aria-pressed')!==String(autoWeb)||!button.title){
    button.setAttribute('aria-pressed',String(autoWeb));
    button.textContent=autoWeb?'Auto web on':'Auto web off';
    button.title=autoWeb?'Preview DuckDuckGo searches and page reads. Click to keep messages local.':'Click to preview and search public questions on Send.';
  }
  const query=autoWebQuery();
  if($('chat-web-public').textContent===query&&preview.hidden===!query)return;
  preview.hidden=!query;
  $('chat-web-public').textContent=query;
  if(query){
    const direct=/^https:\/\//i.test(query);
    $('chat-web-action').textContent=direct?'Read directly on Send':'Search DuckDuckGo on Send';
    $('chat-web-privacy').textContent=direct?'The site sees this URL and your IP. No search.':'DuckDuckGo sees these terms and your IP. Sites see requested URLs and your IP.';
    $('prompt').setAttribute('aria-describedby','chat-web-preview');
  }else if(!repeatWeb)$('prompt').removeAttribute('aria-describedby');
}
function setAutoWeb(enabled){
  autoWeb=enabled;
  try{localStorage.setItem(autoWebSetting,enabled?'on':'off');}catch{}
  refreshAutoWeb();
}
$('chat-auto-web').onclick=()=>{setAutoWeb(!autoWeb);$('prompt').focus();};
window.addEventListener('storage',event=>{
  if(event.key===autoWebSetting&&event.newValue==='off'){autoWeb=false;refreshAutoWeb();}
});
function setRepeatWeb(on,research=false){
  repeatWeb=on;
  repeatResearch=on&&research;
  webDraft='';typingWeb=false;pastedLink='';
  $('chat-web-active').hidden=!on;
  $('chat-web-scope').textContent=repeatResearch?'DuckDuckGo · Read pages':'DuckDuckGo · Snippets only';
  $('chat-web-keep').checked=on;
  $('chat-web-research').checked=!on||repeatResearch;
  $('prompt').placeholder=on?'Type a public search…':'Message JARVIS…';
  if(on)$('prompt').setAttribute('aria-describedby','chat-web-active');
  else $('prompt').removeAttribute('aria-describedby');
  refreshAutoWeb();
}
function clearWebSearch(){
  if($('chat-web-dialog').open)$('chat-web-dialog').close();
  setRepeatWeb(false);
}
$('chat-web-off').onclick=$('chat-auto-off').onclick=()=>{
  setAutoWeb(false);clearWebSearch();notice();$('prompt').focus();
};
for(const id of ['lock','chat-inbox','chat-page','chat-builds'])
  $(id).addEventListener('click',clearWebSearch,true);
window.addEventListener('pagehide',clearWebSearch);
// Only a whole public URL pasted into an empty field can be previewed.
// Editing it, adding a draft or pasting ordinary text keeps that input local.
$('prompt').addEventListener('beforeinput',event=>{
  typingWeb=event.isTrusted&&event.target.value===webDraft&&
    /^(insertText|insertCompositionText|delete\w+)$/.test(event.inputType);
  if(!event.isTrusted||event.inputType!=='insertFromPaste'||event.target.value)pastedLink='';
});
$('prompt').addEventListener('input',event=>{
  webDraft=typingWeb&&event.isTrusted?event.target.value:'';
  if(!event.isTrusted||event.inputType!=='insertFromPaste'||event.target.value!==pastedLink)pastedLink='';
  typingWeb=false;
  refreshPromptLimit();
});
$('prompt').addEventListener('paste',event=>{
  const text=event.clipboardData?.getData('text/plain');
  const field=event.currentTarget;
  pastedLink=event.isTrusted&&!repeatWeb&&!field.value&&safeWebLink(text)?text:'';
  if(text&&text.length+field.value.length-(field.selectionEnd-field.selectionStart)>field.maxLength){
    event.preventDefault();
    notice('Paste exceeds the '+field.maxLength.toLocaleString()+' character limit. Use a larger context or add the file to your inbox.');
  }
});
$('model').addEventListener('change',()=>{clearWebSearch();refreshPromptLimit();renderChatBudget();});
// Local Qwen weights are independent of the JARVIS service and the library.
const modelPower=$('model-power'),powerStatus=$('model-power-status');
// Chat and the workspace toolbar share one generation for model status reads.
let powerRequest=0,powerTimer,powerChanging=false;
// A pending click owns the Chat, header and PC controls until the response arrives.
function beginPowerChange(){
  if(powerChanging||state.busy||!state.token)return false;
  ++powerRequest;clearTimeout(powerTimer);
  powerChanging=modelPower.disabled=true;
  window.quickPower?.pending();
  return true;
}
async function finishPowerChange(){
  powerChanging=false;
  if(window.quickPower)await window.quickPower.refresh();
  else await refreshModelPower();
  if($('pc-roles')?.open)$('pc-roles').dispatchEvent(new Event('pc-refresh'));
}
function renderPower(info){
  window.quickPower?.publish(info);
  clearTimeout(powerTimer);
  const selected=$('model').value||info.default_model;
  const native=['jarvis-qwen4:latest','jarvis-qwen4-abliterated:latest'].includes(selected);
  const installed=native&&Array.from($('model').options).some(option=>option.value===selected);
  const idle=info.idle,loading=info.loading;
  const loaded=Boolean(idle&&idle.name===selected);
  const canUnload=idle&&(loaded||!installed);
  const target=loading||(canUnload?idle.name:selected);
  const action=loading?'Cancel load':canUnload?'Unload':'Load';
  // The header is the single control for the resident model. Show another
  // action by the picker only when it would switch to different weights.
  const available=!!(installed||loading||idle);
  const switching=!!(idle&&installed&&!loaded&&!loading);
  modelPower.hidden=state.busy||!available||!!(window.quickPower&&!switching);
  const teamBusy=info.agent_running;
  modelPower.disabled=!!(powerChanging||state.busy||info.active||info.agent_uses_laptop||(teamBusy&&!canUnload));
  modelPower.textContent=switching?'Switch':canUnload&&!loaded&&!loading?'Unload Qwen 4':action;
  modelPower.dataset.long=String(modelPower.textContent.length>6);
  modelPower.dataset.model=target||'';
  modelPower.dataset.intent=loading?'cancel':canUnload?'unload':'load';
  modelPower.dataset.resident=idle?.name||'';
  const label=target==='jarvis-qwen4-abliterated:latest'?'Qwen 4 · Less restrictive':'Qwen 4';
  modelPower.title=action+' '+label+(action==='Load'?' for chat and voice':'');
  modelPower.setAttribute('aria-label',(switching?'Switch to':action)+' '+label);
  powerStatus.hidden=state.busy||(!available&&!teamBusy);
  powerStatus.dataset.ready=String(loaded&&!info.error&&!loading&&!info.agent_uses_laptop);
  powerStatus.textContent=teamBusy?(info.agent_uses_laptop?'Agents · Laptop in use':'Agents · Paired PC working'):info.error||(
    loading?'Loading Qwen 4…':info.active?'Model in use':
    loaded&&idle.same_chat_only?idle.context_tokens.toLocaleString()+' active · same chat only · '+idle.idle_seconds_left+' s left':
    loaded?(idle.on_ac?'Ready · plugged in · ':'Ready · ')+idle.context_tokens.toLocaleString()+' active · expands as needed':
    idle?'Switches automatically on send':'Loads on send');
  if(loaded&&powerStatus.dataset.ready==='true'&&!idle.same_chat_only&&!teamBusy){
    const detail=powerStatus.textContent.slice(5);
    powerStatus.replaceChildren(node('span','Ready'),node('span',detail,'model-detail'));
    powerStatus.title='Ready'+detail;
  }else powerStatus.removeAttribute('title');
  if(!state.busy&&(loading||info.active||teamBusy||idle)){
    const delay=loading?600:info.active||teamBusy?2000:Math.min(15000,1000*(idle.idle_seconds_left+1));
    powerTimer=setTimeout(refreshModelPower,delay);
  }
}
async function refreshModelPower(){
  clearTimeout(powerTimer);
  if(!state.token||document.hidden||$('shell').dataset.view!=='chat'||state.busy||powerChanging)return;
  const request=++powerRequest;
  try{
    const info=await api('model-state');
    if(request!==powerRequest||state.busy)return;
    // Navigation can happen between an accepted command and its status
    // read. Keep the shared control accurate even when Chat is hidden.
    if($('shell').dataset.view==='chat')renderPower(info);
    else window.quickPower?.publish(info);
  }catch(_){
    if(request!==powerRequest)return;
    modelPower.hidden=true;
    powerStatus.hidden=false;
    powerStatus.dataset.ready='false';
    powerStatus.textContent='Model controls unavailable';
    window.quickPower?.unavailable();
  }
}
// Only preheat a deliberately selected native model. Navigating, refreshing,
// and opening a remote or media panel must never start a second runner.
let selectionLoadTimer,selectionLoadVersion=0;
function cancelSelectionLoad(){
  clearTimeout(selectionLoadTimer);++selectionLoadVersion;
}
function prepareSelection(){
  cancelSelectionLoad();
  const key=selectionLoadVersion,choice=$('model').value;
  const current=()=>key===selectionLoadVersion&&!!state.token&&!state.busy&&
    !state.project&&!state.approval&&!state.transcriptLoading&&!repeatWeb&&!autoWebQuery()&&
    !document.hidden&&!$('shell').hidden&&$('shell').dataset.view==='chat'&&
    !document.querySelector('dialog[open]:not(#home-dialog)')&&$('model').value===choice&&chatUsesQwen();
  if(!current())return;
  // A newer deliberate choice wins even while the previous load is settling.
  // Never interrupt a running task. Sending still works if the preheat expires.
  const deadline=Date.now()+90000;
  const retry=()=>{if(current()&&Date.now()<deadline)selectionLoadTimer=setTimeout(attempt,750);};
  async function attempt(){
    if(!current())return;
    if(powerChanging){retry();return;}
    let info;
    try{info=await api('model-state');}catch(_){return;}
    const selected=choice||info.default_model;
    if(!current()||info.agent_running||info.active||
        !['jarvis-qwen4:latest','jarvis-qwen4-abliterated:latest'].includes(selected)||
        !Array.from($('model').options).some(o=>o.value===selected))return;
    if(powerChanging||info.loading){retry();return;}
    if(info.idle?.name===selected)return;
    if(!beginPowerChange())return;
    try{await api('model-load',{model:selected});}
    catch(_){/* A concurrent send or guest job wins. Send still loads on demand. */}
    finally{await finishPowerChange();}
  }
  selectionLoadTimer=setTimeout(attempt,450);
}
modelPower.onclick=safely(async()=>{
  cancelSelectionLoad();
  if(!beginPowerChange())return;
  const {intent,model,resident}=modelPower.dataset;
  const owner=state.token;
  try{
    const info=await api('model-state');
    if(!state.token||state.token!==owner)return;
    if(info.active||info.agent_uses_laptop||
        (intent==='cancel'?info.loading!==model:info.loading||(info.idle?.name||'')!==resident))
      throw Error('Model status changed. Check the new action.');
    if(intent==='load')await api('model-load',{model});
    else await api('model-unload',{model,intent});
  }
  finally{await finishPowerChange();}
});
$('model').addEventListener('change',event=>{
  modelPower.disabled=true;window.quickPower?.redraw();void refreshModelPower();
  if(event.isTrusted)prepareSelection();
});
window.addEventListener('pagehide',cancelSelectionLoad);
window.addEventListener('focus',refreshModelPower);
document.addEventListener('visibilitychange',refreshModelPower);

function refreshModelPicker(models,policy='classic') {
  const previous=$('model').value;
  const qwen='jarvis-qwen4:latest';
  const abliterated='jarvis-qwen4-abliterated:latest';
  const labels={[qwen]:'Qwen 4 · JARVIS tools',[abliterated]:'Qwen 4 · Less restrictive','jarvis-fast:latest':'Fast','jarvis-balanced:latest':'Balanced','jarvis-heavy:latest':'Heavy'};
  const nativeDefault={qwen4:qwen,qwen4_abliterated:abliterated}[policy];
  const defaultLabel=nativeDefault===qwen?'Qwen 4 · Default':nativeDefault===abliterated?'Qwen 4 · Less restrictive · Default':'Auto · '+policy[0].toUpperCase()+policy.slice(1);
  $('model').replaceChildren(node('option',defaultLabel));
  $('model').firstChild.value='';
  const ordered=[...Object.keys(labels).filter(name=>models.includes(name)),...models.filter(name=>name!=='jarvis-coder-next:latest'&&!labels[name]&&!name.includes('embedding'))];
  const alternatives=node('optgroup');alternatives.label='Other installed models';
  for(const name of ordered){const option=node('option',labels[name]?labels[name]+' · '+name:name);option.value=name;(nativeDefault&&name!==nativeDefault?alternatives:$('model')).append(option);}
  if(alternatives.childElementCount)$('model').append(alternatives);
  if(ordered.includes(previous))$('model').value=previous;
  if(previous!==$('model').value)clearWebSearch();
  state.nativeDefault=Boolean(nativeDefault);
  state.hasChatModel=ordered.length>0;
  window.updateSetupButton?.();
  syncChatStart();
  renderChatBudget();
  void refreshModelPower();
  $('connection').textContent=nativeDefault&&models.includes(nativeDefault)?'Qwen 4 · Local':state.connectionLabel;
  refreshPromptLimit();
}
function applyChatStatus(status){
  state.starterModels=status.starter_models||state.starterModels||[];
  if(status.setup_pending)window.resumeModelSetup?.();
  if(status.model_state)window.quickPower?.publish(status.model_state);
  else if(status.models?.some(m=>m.startsWith('jarvis-qwen4')))void window.quickPower?.refresh();
  state.setupOffered=!!status.setup_offered;
  state.connectionLabel=state.setupOffered?'Ready for setup':status.ollama_error?(status.models.length?'Local models available':'Ollama unavailable'):'Connected to Ollama';
  state.promptLimits=status.prompt_limits;
  state.chatQwenBudget=status.qwen4_budget;
  state.chatSharedBudget=status.token_budget;
  refreshModelPicker(status.models,status.model_policy||'classic');
  state.nativeDefault=status.native_default??state.nativeDefault;
  refreshPromptLimit();
  renderChatBudget();
}
async function api(path, body, {refresh=false, signal:callerSignal,canStart}={}) {
  // Bound status reads and control changes without shortening an AI response.
  const stamp=path==='status'?localReasoning.revision:null;
  // Send immediately after a preference change must use the confirmed level.
  if(localReasoning.pending&&[
    'chat','agents/build','agents/run','team-chat/start','shared-chat/ask','prompt-studio/chat',
    'prompt-studio/start','apps/design','apps/run'
  ].includes(path)){
    const owner=state.token;
    const confirmed=await localReasoning.pending;
    // Stop, close or lock can happen before a job exists to cancel. Recheck
    // here so an abandoned draft never leaves the browser after the save.
    if(!owner||owner!==state.token||$('shell').hidden||(canStart&&!canStart()))
      throw new DOMException('Stopped before sending.','AbortError');
    if(!confirmed)throw new Error('Check the reasoning level and try again. Your request was not sent.');
  }
  const wait=['model-state','reasoning'].includes(path)?8000:['model-load','model-unload','pc-setup'].includes(path)?60000:0;
  const signal=callerSignal||(wait&&typeof AbortSignal.timeout==='function'?AbortSignal.timeout(wait):undefined);
  const response = await fetch('/api/' + path, {signal,method:body === undefined ? 'GET':'POST', headers:{'Authorization':'Bearer '+state.token,...(refresh?{'Cache-Control':'no-cache'}:{}), ...(body===undefined?{}:{'Content-Type':'application/json'})}, ...(body===undefined?{}:{body:JSON.stringify(body)})});
  const result = await response.json();
  if(!response.ok) throw new Error(result.error || 'Request failed');
  if(stamp!==null)localReasoning.read(result.reasoning,stamp);
  return result;
}
// Polls never wake a background tab. Restart the interval on return and
// recheck the visible panel immediately, without interrupting user actions.
function pollVisible(period, refresh, onError) {
  let timer, pending=false;
  async function tick() {
    if(pending||document.hidden||!state.token||$('shell').hidden)return;
    pending=true;
    try { await refresh(); }
    catch(error) { onError(error); }
    finally { pending=false; }
  }
  function schedule() {
    clearInterval(timer);
    if(!document.hidden)timer=setInterval(tick,period);
  }
  schedule();
  document.addEventListener('visibilitychange',()=>{schedule();void tick();});
}
function safely(fn) { return async event => { try { await fn(event); } catch(error) { notice(error.message); } }; }
function scrollDown() { const pane=$('messages');pane.scrollTo({top:pane.scrollHeight,behavior:'instant'}); }
// Finish long runs of complete lines in their own formatting context. Appending
// the next token then lays out just the active tail, not the whole answer.
// Inline blocks keep copied text and innerText exact, even across blank lines.
function replySection(body) {
  const span = node('span');
  span.style.display = 'inline-block';
  span.style.width = '100%';
  span.style.verticalAlign = 'top';
  body.append(span);
  return span;
}
function appendReplyText(body, incoming) {
  if (!incoming) return;
  const tail = body.lastChild;
  if (!tail) { body.textContent = incoming; return; }
  const text = tail.nodeType === Node.TEXT_NODE ? tail : tail.firstChild;
  if (text.length >= 1024) {
    const atBreak = text.substringData(text.length - 1, 1) === '\n';
    const split = atBreak ? 0 : incoming.indexOf('\n') + 1;
    if ((atBreak || split > 0) && split < incoming.length) {
      if (split) text.appendData(incoming.slice(0, split));
      if (tail === text) replySection(body).append(text);
      replySection(body).textContent = incoming.slice(split);
      return;
    }
  }
  text.appendData(incoming);
}
// Follow the live reply until the reader scrolls up. Coalesce text and rate
// updates into a single paint. Tool boundaries and teardown flush synchronously,
// including when Chromium suspends animation frames in a background tab.
function streamDisplay(viewport) {
  let follow = true, frame = null, body = null, stats = null;
  const parts = [];
  function onScroll() {
    follow = viewport.scrollHeight - viewport.clientHeight - viewport.scrollTop < 24;
  }
  function scroll() {
    if (follow) viewport.scrollTo({top: viewport.scrollHeight, behavior: 'instant'});
  }
  function flush() {
    if (frame !== null) cancelAnimationFrame(frame);
    frame = null;
    if (!body) return;
    if (parts.length) {
      appendReplyText(body, parts.join(''));
      parts.length = 0;
    }
    if (stats) {
      const live=showGenerationStats(body, stats, stats.final === true);
      if(live)$('chat-live').textContent=live;
    }
    body = null;
    stats = null;
    scroll();
  }
  viewport.addEventListener('scroll', onScroll, {passive: true});
  scroll();
  return {
    update(output, item) {
      body = output;
      if (item.type === 'delta') parts.push(item.text);
      else stats = item;
      if (frame === null) frame = requestAnimationFrame(flush);
    },
    flush, scroll,
    close() {
      viewport.removeEventListener('scroll', onScroll);
      flush();
    }
  };
}
function markIncomplete(el) {
  el.append(node('div','Incomplete turn · saved for your review','partial'));
}
function message(role, content='', partial=false, target=$('messages')) {
  const el=node('article',undefined,'message '+role);
  if(role==='tool') { const details=node('details'); details.append(node('summary','Tool result')); details.append(node('pre',content)); el.append(details); }
  else { el.append(node('div',role==='user'?'YOU':'JARVIS','message-label')); el.append(node('div',content,'message-body')); }
  if(partial) markIncomplete(el);
  target.append(el); return el.querySelector('.message-body') || el;
}
function showGenerationStats(body, stats, final) {
  if (!Number.isSafeInteger(stats?.generated_tokens) || stats.generated_tokens < 1 ||
      !Number.isFinite(stats.tokens_per_second) || stats.tokens_per_second <= 0) return;
  let readout = body.parentElement.querySelector('.generation-stats:not(#inference-phase)');
  if (!readout) {
    readout = node('small', undefined, 'generation-stats');
    readout.setAttribute('aria-live', 'off');
    body.after(readout);
  }
  readout.dataset.final = String(final);
  const rate = stats.tokens_per_second < 0.1 ? '<0.1' : stats.tokens_per_second.toFixed(1);
  const count = stats.generated_tokens.toLocaleString();
  readout.textContent = rate + ' tok/s · ' + count + (stats.generated_tokens === 1 ? ' token' : ' tokens');
  readout.title = 'Output tokens per second during model generation';
  if (final && Number.isSafeInteger(stats.cached_tokens) && stats.cached_tokens >= 0 &&
      Number.isSafeInteger(stats.evaluated_tokens) && stats.evaluated_tokens >= 0) {
    const cached=stats.cached_tokens.toLocaleString();
    const fresh=stats.evaluated_tokens.toLocaleString();
    readout.textContent += ' · ' + cached + ' input tokens reused';
    readout.title += '. For this reply the model processed ' + fresh + ' new input tokens and reused ' + cached + ' from the current chat.';
  }
  return readout.textContent;
}
function clearLiveStats(body) {
  body.parentElement?.querySelector('.generation-stats[data-final="false"]')?.remove();
}
function setBusy(value) {
  if(value){cancelSelectionLoad();clearTimeout(powerTimer);++powerRequest;modelPower.hidden=powerStatus.hidden=true;}
  state.busy=value;window.quickPower?.redraw();
  if(!value)notice('','navigation');
  syncDeleteChat();
  $('chat-tokens').disabled=value;
  $('chat-builds').disabled=value;
  $('chat-inbox').disabled=value;
  $('chat-page').disabled=value;
  localReasoning.render();
  $('chat-live').hidden=!value;
  $('chat-live').textContent=value?'Starting chat':'';

  if(!value)void refreshModelPower();
  $('send').disabled=value||state.transcriptLoading; $('stop').hidden=!value;
  updateInboxDraft();
  for(const id of ['new-chat','rename','model','prompt']) $(id).disabled=value;
  $('composer').setAttribute('aria-busy',String(value));
  if(state.transcript)updateOlderControl();
  if(typeof workspaceBusyChanged==='function')workspaceBusyChanged(value);
  if(typeof modelControlsBusyChanged==='function')modelControlsBusyChanged();
  if(typeof tokenSettingsBusyChanged==='function')tokenSettingsBusyChanged();
}
const conversationSearchForm=node('form',undefined,'conversation-search');
const conversationSearchLabel=node('label','Find a conversation');conversationSearchLabel.htmlFor='conversation-query';
const conversationQuery=node('input');conversationQuery.type='search';conversationQuery.id='conversation-query';conversationQuery.maxLength=200;conversationQuery.placeholder='Find a chat…';
const conversationFind=node('button','Find chats','quiet');conversationFind.type='submit';conversationFind.title='Search chats';
const conversationList=node('div');conversationList.id='conversation-items';
const conversationListStatus=node('p','Newest created chats first.','muted');conversationListStatus.id='conversation-list-status';conversationListStatus.setAttribute('role','status');
const conversationMore=node('button','Older conversations','quiet');conversationMore.id='conversation-more';conversationMore.type='button';conversationMore.hidden=true;
conversationSearchForm.append(conversationSearchLabel,conversationQuery,conversationFind);
$('conversations').replaceChildren(conversationSearchForm,conversationListStatus,conversationList,conversationMore);
function conversationButton(id,title){
  const button=node('button',title,id===state.conversation?'selected':'');
  button.type='button';
  button.dataset.conversation=String(id);
  button.title=title;
  button.onclick=safely(()=>openConversation(id));
  return button;
}
// A restored draft or a Home shortcut can open a chat older than the loaded
// pages. Keep just its row until paging reaches it. Never add it to searches.
function showOlderSelection(){
  const id=state.conversation;
  const pinned=conversationList.querySelector('[data-older-selection]');
  const older=!conversationSearch&&Number.isSafeInteger(id)&&Number.isSafeInteger(conversationCursor)&&
    id<conversationCursor&&state.transcript?.id===id&&!deletedChats.has(id);
  if(pinned){
    if(older&&pinned.dataset.conversation===String(id))return;
    pinned.remove();
  }
  if(older&&!conversationList.querySelector('[data-conversation="'+id+'"]')){
    const row=conversationButton(id,state.transcript.title);
    row.dataset.olderSelection='';
    conversationList.prepend(row);
  }
}
let conversationSearchCommitted='';
async function conversations({append=false,background=false}={}) {
  if(append&&conversationSearch!==conversationSearchCommitted)append=false;
  const request=++conversationListRequest,query=conversationSearch,before=append?conversationCursor:null;
  const session=state.token,chat=conversationRequest;
  const current=()=>request===conversationListRequest&&session===state.token;
  conversationMore.disabled=true;conversationList.setAttribute('aria-busy','true');
  try {
    const data=await api('conversations?limit=40&q='+encodeURIComponent(query)+(before?'&before='+before:''));
    if(!current())return;
    if(!append)conversationList.replaceChildren();
    else conversationList.querySelector('[data-older-selection]')?.remove();
    const existing=new Set([...conversationList.querySelectorAll('[data-conversation]')].map(button=>Number(button.dataset.conversation)));
    for(const item of data.items){
      if(!existing.has(item.id))conversationList.append(conversationButton(item.id,item.title));
    }
    if(!conversationList.children.length)conversationList.append(node('p',query?'No chats match this title or your messages.':'Your conversations will appear here.','muted'));
    conversationSearchCommitted=query;
    conversationCursor=data.next_before;conversationMore.hidden=!data.has_more;
    showOlderSelection();
    conversationListStatus.textContent=(query?'Matching titles and your messages. ':'')+'Newest created chats first.';
  } catch(error){
    if(!current())return;
    if(!background)throw error;
    // A late sidebar error must not replace a save error or interrupt a new chat.
    if(chat===conversationRequest)
      conversationListStatus.textContent='Chat list unavailable. Use Find chats to retry.';
  } finally {
    if(current()){conversationMore.disabled=false;conversationList.setAttribute('aria-busy','false');}
  }
}
// Opening a chat or a blank draft doesn't change history. Preserve pages,
// scroll position and search results. Home can open chat before its first list.
function syncConversationSelection() {
  if(!conversationList.childElementCount){
    if(conversationList.getAttribute('aria-busy')!=='true')
      conversations().catch(error=>notice(error.message));
    return;
  }
  const selected=conversationList.querySelector('.selected');
  showOlderSelection();
  const current=Number.isSafeInteger(state.conversation)
    ? conversationList.querySelector('[data-conversation="'+state.conversation+'"]') : null;
  if(selected!==current){
    selected?.classList.remove('selected');
    current?.classList.add('selected');
  }
  if(current&&current.title!==$('title').textContent)
    current.title=current.textContent=$('title').textContent;
}
conversationSearchForm.onsubmit=safely(async event=>{event.preventDefault();conversationSearch=conversationQuery.value.trim();await conversations();});
function clearConversationFilter(){
  conversationQuery.value='';
  if(!conversationSearch)return;
  conversationSearch='';
  // Also supersede any delayed response for the previous search.
  conversations().catch(error=>notice(error.message));
}
conversationQuery.addEventListener('input',()=>{
  if(!conversationQuery.value)clearConversationFilter();
});
conversationMore.onclick=safely(()=>conversations({append:true}));
function showAllConversations(){
  if(!selectWorkspace('chat',{focus:false,refresh:false}))return;
  conversationQuery.value=conversationSearch='';
  setWorkspaceMenu(true);
  conversationQuery.focus();
  conversations().catch(error=>notice(error.message));
}
// The transcript already owns the source data. Build the source cards only
// when the inspector is open, and always discard the previous turn's cards.
let pendingTurnSources=null;
function showSources(items) {
  $('turn-sources').replaceChildren();
  pendingTurnSources=items.length?items:null;
  if(pendingTurnSources&&chatPanelVisible('evidence'))renderTurnSources();
}
function renderTurnSources() {
  if(!pendingTurnSources)return;
  const items=pendingTurnSources;
  pendingTurnSources=null;
  appendSourceCards($('turn-sources'),items);
}
function appendSourceCards(target,items){
  const seen=new Set();
  for(const source of items) { if(seen.has(source.source_id)) continue; seen.add(source.source_id); const card=node('div',undefined,'card'); card.append(node('h3',source.title || source.path.split('/').pop())); card.append(node('small',source.source_id+' · lines '+source.start_line+'–'+source.end_line)); card.append(node('small',source.line_basis || 'source text')); if(source.author||source.conversation)card.append(conversationAttribution(source));const detail=node('details'); detail.append(node('summary','View source text'), node('pre',source.text)); card.append(detail); if(source.record_id) {const button=node('button','Open imported record','quiet'); button.onclick=safely(()=>openRecord(source.record_id));card.append(button);} target.append(card); }
}
function showTranscriptPage(data) {
  if(state.conversation!==data.id)clearWebSearch();
  state.conversation=data.id;state.transcript=data;state.project=data.project||null;showProjectScope();
  $('title').textContent=data.title;$('messages').replaceChildren();olderLoading=false;
  renderTranscriptMessages(data);updateOlderControl();
  showSources(data.turns.flatMap(t=>t.sources)); const last=data.turns.at(-1); $('route').textContent=routeText(last?.route);
  notice(last && last.status!=='complete' ? last.error || 'This turn was interrupted; you can continue the conversation.' : '');
}
async function openConversation(id) {
  if(deletingChat||deletedChats.has(id))return;
  if(state.busy) { notice('Stop the current turn before switching conversations.'); return; }
  if(typeof selectWorkspace==='function')selectWorkspace('chat',{focus:false,refresh:false});
  const request=++conversationRequest;state.transcriptLoading=true;olderLoading=false;syncDeleteChat();$('send').disabled=true;if(state.transcript)updateOlderControl();
  try {
  const data=await api('conversations/'+id+'?limit=80');if(request!==conversationRequest||deletedChats.has(id))return;
  if(!state.token)return;
  if(state.conversation!==data.id){
    parkDraft();
    const saved=takeThreadDraft(data.id);
    $('prompt').value=saved?.text||'';
  }
  resetSourceSearch();
  showTranscriptPage(data);
  refreshPromptLimit();
  syncConversationSelection();scrollDown();
  } catch(error){if(request===conversationRequest&&!deletedChats.has(id))throw error;} finally {if(request===conversationRequest){state.transcriptLoading=false;syncDeleteChat();updateInboxDraft();if(state.transcript)updateOlderControl();}}
}
function renderTranscriptMessages(data,target=$('messages')) {
  const turns=new Map(data.turns.map(t=>[t.id,t]));
  for (const m of data.messages) {
    if (m.role === 'system' || (!m.content && m.role === 'assistant')) continue;
    const turn = turns.get(m.turn_id);
    const partial = m.metadata?.partial || (m.role === 'assistant' && turn && turn.status !== 'complete');
    const rendered = message(m.role, m.content, partial, target);
    const article = rendered.closest('.message');
    article.dataset.message = String(m.id);
    if (m.role === 'assistant') {
      showGenerationStats(rendered, m.metadata?.generation_stats, true);
      attachReplyDetails(article, rendered, m, turn);
    }
  }
}
// Repeat the provider's URL constraints for historical or restored chats.
const webReservedHosts=new Set('alt arpa corp example home i2p internal intranet invalid lan local localdomain localhost onion private test example.org example.net example.com nip.io sslip.io xip.io localtest.me lvh.me localhost.direct local.gd traefik.me vcap.me'.split(' '));
function safeWebLink(value){
  if(typeof value!=='string'||value.length>2048||
     !/^https:\/\/[a-zA-Z0-9.-]+(?::443)?(?:[/?#][a-zA-Z0-9._~:/?#&=+,%()!-]*)?$/.test(value)||
     /\s/.test(value))return null;
  let url,decoded;
  try { url=new URL(value); decoded=decodeURIComponent(value); } catch { return null; }
  const host=url.hostname,labels=host.split('.');
  if(url.protocol!=='https:'||url.username||url.password||url.port||host.length>253||
     labels.length<2||!/^[a-z]{2,63}$/.test(labels.at(-1))||
     labels.some((label,i)=>label==='localhost'||label.startsWith('xn--')||
       !/^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label)||webReservedHosts.has(labels.slice(i).join('.')))||
     /[\p{C}\p{Zl}\p{Zp}\\<>"\x60]|%(?:0[0-9a-f]|1[0-9a-f]|7f|5c)|[?&#](?:api[_-]?key|(?:access[_-]?)?token|password|secret|signature)=/iu.test(decoded))return null;
  return url;
}
// Only provider-validated, persisted results can become links. Keep answer
// text, snippets and labels inert, including on a transcript reopened later.
function renderWebLinks(article, route) {
  if (!Array.isArray(route.web_sources) || article.querySelector('.web-sources')) return;
  const list=node('section',undefined,'web-sources');
  const query=route.retrieval?.query;
  const links=node('div',undefined,'web-links');
  const stats=route.web_stats;
  list.setAttribute('aria-label','Web sources');
  const heading=node('strong');
  list.append(heading);
  if(typeof query==='string'&&query.length>160){
    const full=node('details');
    full.append(node('summary','View search text'),node('p',query));
    list.append(full);
  }
  if(stats&&['queries','pages','domains','checks'].every(k=>Number.isSafeInteger(stats[k])&&stats[k]>=0)){
    const count=(n,one,many)=>n+' '+(n===1?one:many);
    list.append(node('div',[
      count(stats.queries,'search','searches'),count(stats.pages,'page read','pages read'),
      count(stats.domains,'domain','domains'),count(stats.checks,'possible match','possible matches')
    ].join(' · '),'web-stats'));
    if(stats.checks)list.append(node('div','Similar passages across sites suggest what to compare. They do not verify a claim.','web-check-note'));
  }
  for (const [index,source] of route.web_sources.entries()) {
    if (typeof source?.title!=='string'||!source.title.trim()||Array.from(source.title).length>240) continue;
    const url=safeWebLink(source.url);
    if (!url) continue;
    const link=node('a','['+(index+1)+'] '+source.title);
    link.href=url.href;
    link.target='_blank';
    link.rel='noopener noreferrer';
    link.referrerPolicy='no-referrer';
    link.dataset.read=String(source.read===true);
    link.append(node('small',url.hostname+' · '+(source.read===true?'Page read':'Snippet only')));
    links.append(link);
  }
  if(links.childElementCount){
    heading.textContent='Web sources ('+links.childElementCount+')'+(typeof query==='string'&&query.length<=160?' · '+query:'');
    if(links.childElementCount>3){
      links.tabIndex=0;
      links.setAttribute('role','region');
      links.setAttribute('aria-label',links.childElementCount+' numbered source links');
    }
    list.append(links);
    article.append(list);
  }
}
// Render a small, bounded subset only after the saved reply is complete.
// Literal text nodes keep HTML and URLs inert. Hidden delimiters preserve
// the provider's exact textContent for selection helpers and comparisons.
function formatSavedReply(body,text) {
  if(text.length>65536||(!text.includes('`')&&!text.includes('**')))return;
  const tokens=/`+|\*{2,}/g, fenceEnd=/^```[ \t]*(?:\r?\n|$)/gm;
  const result=document.createDocumentFragment();
  function delimiter(value){
    const span=node('span',value);
    span.hidden=true;
    result.append(span);
  }
  let cursor=0,count=0,match;
  while((match=tokens.exec(text))){
    const start=match.index,marker=match[0];
    if(++count>128||text[start-1]==='\\')return;
    let from=tokens.lastIndex, end, next, element;
    if(marker==='```'){
      if(start&&text[start-1]!=='\n')return;
      from=text.indexOf('\n',from)+1;
      if(!from||!/^[\w.+#-]{0,32}[ \t]*\r?$/.test(text.slice(start+3,from-1)))return;
      fenceEnd.lastIndex=from;
      const closing=fenceEnd.exec(text);
      if(!closing)return;
      end=closing.index;
      next=fenceEnd.lastIndex;
      element=node('pre',undefined,'reply-fence');
      element.append(node('code',text.slice(from,end)));
    }else{
      if(marker!=='**'&&marker!=='`')return;
      end=text.indexOf(marker,from);
      next=end+marker.length;
      if(end<=from||text[end-1]==='\\'||text[next]===marker[0])return;
      const value=text.slice(from,end);
      if(/[\r\n]/.test(value))return;
      if(marker==='**'&&(value.includes('`')||value.trim()!==value))return;
      element=marker==='**'?node('strong',value,'reply-bold'):node('code',value,'reply-code');
    }
    if(start>cursor)result.append(text.slice(cursor,start));
    delimiter(text.slice(start,from));
    result.append(element);
    delimiter(text.slice(end,next));
    cursor=tokens.lastIndex=next;
  }
  // Malformed input returns above without modifying even the first span.
  if(!count)return;
  if(cursor<text.length)result.append(text.slice(cursor));
  body.replaceChildren(result);
}
function attachReplyDetails(article, body, answer, turn) {
  const mode = turn?.route?.response_mode;
  if(turn?.status==='complete'&&!answer.metadata?.partial&&!answer.metadata?.tool_calls?.length&&
     !directRouteLabels.has(mode))formatSavedReply(body,answer.content);
  if (mode==='web_search') {
    if (turn.status==='complete'&&!answer.metadata?.partial&&!answer.metadata?.tool_calls?.length)
      renderWebLinks(article,turn.route);
    attachResponseFeedback(article,answer,turn);
    return;
  }
  const checks=answer.metadata?.build_checks;
  if(turn?.status==='complete'&&Array.isArray(checks)&&!answer.metadata?.partial&&
      !answer.metadata?.tool_calls?.length&&!article.querySelector('.view-saved-builds')){
    const paths=checks.map(check=>check?.path).filter(path=>typeof path==='string'&&path);
    if(paths.length){
      const files=node('button',paths.length===1?'Find saved file':'Find saved files','quiet view-saved-builds');
      files.type='button';
      files.setAttribute('aria-haspopup','dialog');
      files.prepend(uiIcon('pages',16));
      files.onclick=()=>openBuildShelf(paths);
      article.append(files);
    }
  }
  if (mode === 'tool_guide' || !directRouteLabels.has(mode)) renderAppearanceAction(body, answer, turn);
  if (mode === 'tool_guide') {
    if(turn.route.reason==='My builds'){
      const builds=node('button','Open My builds','quiet');
      builds.type='button';
      builds.setAttribute('aria-haspopup','dialog');
      builds.onclick=()=>openBuildShelf();
      article.append(builds);
    }
    article.append(node('p', 'JARVIS tools · No model used', 'answer-evidence-summary'));
  } else if (typeof attachAnswerEvidence === 'function') {
    attachAnswerEvidence(article, turn, answer.content);
  }
  attachResponseFeedback(article, answer, turn);
}
// Only completed, persisted chat replies may offer this local preview.
// The text around the marker is never treated as markup or a command.
function renderAppearanceAction(body, answer, turn) {
  const marker = '[Open appearance]';
  if (turn?.status !== 'complete' || answer.metadata?.partial || answer.metadata?.tool_calls?.length) return;
  if(!answer.content.includes(marker)||!$('customize-open'))return;
  // A marker quoted inside code is a literal example, never a button.
  const formatted=body.querySelector('.reply-bold,.reply-code,.reply-fence');
  if(!formatted&&answer.content.includes('`'))return;
  const plain=formatted&&Array.from(body.childNodes).find(
    n=>n.nodeType===Node.TEXT_NODE&&n.data.includes(marker));
  if(formatted&&!plain)return;
  const source=plain?plain.data:answer.content;
  const at=source.indexOf(marker);
  const action = node('button', 'Open appearance', 'quiet chat-appearance');
  action.type = 'button';
  action.setAttribute('aria-haspopup', 'dialog');
  action.setAttribute('aria-controls', 'customize-dialog');
  action.prepend(uiIcon('spark',16));
  action.onclick = () => $('customize-open').click();
  const parts=[source.slice(0,at),action,source.slice(at+marker.length)];
  if(plain)plain.replaceWith(...parts);
  else body.replaceChildren(...parts);
}
function attachResponseFeedback(article, answer, turn) {
  if (!article || !answer?.content?.trim() || !Number.isSafeInteger(answer.id) ||
      turn?.status !== 'complete' || answer.metadata?.partial || answer.metadata?.tool_calls?.length ||
      article.querySelector('.response-feedback')) return;
  const group = node('div', undefined, 'response-feedback');
  group.setAttribute('role', 'group');
  group.setAttribute('aria-label', 'Rate this reply');
  const result = node('span', '', 'muted');
  result.setAttribute('role', 'status');
  const choices = new Map();
  let rating = answer.metadata?.rating ?? null;
  function display() {
    for (const [value, choice] of choices) choice.setAttribute('aria-pressed', String(rating === value));
  }
  for (const [value, label] of [['good', 'Good reply'], ['bad', 'Needs work']]) {
    const button = node('button', label, 'quiet');
    button.type = 'button';
    choices.set(value, button);
    button.onclick = async () => {
      for (const choice of choices.values()) choice.disabled = true;
      try {
        const saved = await api('learning/feedback', {message_id: answer.id, rating: rating === value ? null : value});
        rating = saved.rating;
        answer.metadata = {...answer.metadata, rating};
        display();
        result.textContent = rating ? 'Rating saved' : 'Rating cleared';
      } catch (error) {
        result.textContent = error.message;
      } finally {
        for (const choice of choices.values()) choice.disabled = false;
      }
    };
    group.append(button);
  }
  display();
  group.append(result);
  article.append(group);
}

function updateOlderControl(){
  syncDeleteChat();
  let control=$('transcript-older-control');if(!control){control=node('div',undefined,'transcript-history');control.id='transcript-older-control';$('messages').prepend(control);}
  control.replaceChildren();control.hidden=!state.transcript?.page?.has_older;
  if(control.hidden)return;
  const button=node('button',olderLoading?'Loading older messages…':'Load older messages','quiet');button.id='transcript-older';button.type='button';button.disabled=olderLoading||state.busy||state.transcriptLoading;button.onclick=safely(loadOlderMessages);
  control.append(button,node('p',state.transcript.page.continues_turn?'This turn continues in the older page. Original evidence accompanies each page.':'Showing a recent page. Export includes the complete conversation.','muted'));
}
async function loadOlderMessages(){
  if(deletingChat||olderLoading||state.busy||state.transcriptLoading||!state.transcript?.page?.has_older)return;
  const id=state.conversation,request=conversationRequest,before=state.transcript.page.next_before;olderLoading=true;updateOlderControl();
  try {
    const data=await api('conversations/'+id+'?limit=80&before='+before);
    if(request!==conversationRequest||id!==state.conversation)return;
    const present=new Set(state.transcript.messages.map(message=>message.id));data.messages=data.messages.filter(message=>!present.has(message.id));
    const viewport=$('messages'),height=viewport.scrollHeight,top=viewport.scrollTop,fragment=document.createDocumentFragment();renderTranscriptMessages(data,fragment);$('transcript-older-control').after(fragment);
    const turns=new Map([...data.turns,...state.transcript.turns].map(turn=>[turn.id,turn]));state.transcript={...state.transcript,messages:[...data.messages,...state.transcript.messages],turns:[...turns.values()],page:data.page};
    olderLoading=false;updateOlderControl();viewport.scrollTo({top:top+viewport.scrollHeight-height,behavior:'instant'});
    const focusTarget=$('transcript-older')||viewport.querySelector('.message');if(focusTarget){if(!focusTarget.matches('button')&&!focusTarget.hasAttribute('tabindex'))focusTarget.tabIndex=-1;focusTarget.focus({preventScroll:true});}
  } catch(error){if(request===conversationRequest&&id===state.conversation)throw error;} finally {if(request===conversationRequest&&id===state.conversation&&olderLoading){olderLoading=false;updateOlderControl();}}
}
function showProjectScope(){
  document.querySelector('.topbar .subtitle').textContent=state.project?'Project: '+state.project.name+' · Project evidence + shared personal memory':'';
  $('chat-inbox').hidden=!!state.project;
  if($('chat-inbox-dialog').open)$('chat-inbox-dialog').close();
  if($('chat-web-dialog').open)$('chat-web-dialog').close();
  if(state.project&&inboxHeader($('prompt').value))detachInbox();
  refreshAutoWeb();
}
function clearTranscript(project){
  resetSourceSearch();
  clearWebSearch();
  state.project=typeof project?.id==='string'?project:null;
  state.conversation=null;
  state.transcript=null;
  olderLoading=false;
  showProjectScope();
  $('title').textContent=state.project?state.project.name:'New conversation';
  $('messages').replaceChildren(welcome.cloneNode(true));
  syncChatStart();
  showSources([]);
  notice();
  $('route').textContent='Enter to send · Shift + Enter for a new line';
  syncDeleteChat();
  updateInboxDraft();
}
// Keep unfinished replies in their original thread, in this tab only.
// Keep the latest unsent first message under null. It has no sidebar row
// to return to after restoring a saved conversation's reply.
const threadDrafts=new Map();
let previousDraft=null;
function parkDraft(){
  const field=$('prompt');
  if(!field.value)return;
  previousDraft={id:state.conversation,project:state.project,text:field.value};
  threadDrafts.set(state.conversation,previousDraft);
  field.value='';
}
function takeThreadDraft(id){
  const saved=threadDrafts.get(id);
  threadDrafts.delete(id);
  if(saved&&saved===previousDraft){
    previousDraft=threadDrafts.get(null)||null;
    syncChatActions();
  }
  return saved;
}
function syncChatActions(){
  const selected=!!(state.conversation||state.project||state.transcriptLoading);
  $('chat-fresh').hidden=!selected;
  $('chat-fresh').disabled=state.busy||deletingChat;
  $('chat-restore').hidden=selected||!previousDraft||!!$('prompt').value||state.busy;
}
function discardPreviousDraft(){
  threadDrafts.delete(null);
  previousDraft=null;
  $('chat-restore').hidden=true;
}
function forgetDrafts(){
  threadDrafts.clear();
  discardPreviousDraft();
  resetSourceSearch();
}
window.addEventListener('pagehide',forgetDrafts);
$('lock').addEventListener('click',forgetDrafts);
$('chat-restore').onclick=safely(async()=>{
  const draft=previousDraft;
  if(!draft||state.busy||deletingChat||state.transcriptLoading||$('prompt').value)return;
  if(draft.id!==null){
    if(deletedChats.has(draft.id))return;
    await openConversation(draft.id);
    if(state.conversation===draft.id&&!state.transcriptLoading&&!state.busy&&!deletingChat)$('prompt').focus();
    return;
  }else if(draft.project)newConversation(draft.project);
  if(previousDraft!==draft||$('prompt').value||!state.token)return;
  discardPreviousDraft();
  clearWebSearch();
  $('prompt').value=draft.text;
  refreshPromptLimit();
  $('prompt').focus();
});
// Only explicit personal-chat actions clear the composer. Internal project
// and tool transitions deliberately carry an existing draft across scopes.
function freshPersonalChat(){
  newConversation(null,{fresh:true});
}
function newConversation(project=null,{fresh=false}={}) {
  if(state.busy||deletingChat||state.approval)return;
  if(typeof selectWorkspace==='function'&&!selectWorkspace('chat',{focus:false,refresh:false}))return;
  ++conversationRequest;
  state.transcriptLoading=false;
  if(fresh){
    parkDraft();
    clearConversationFilter();
  }
  clearTranscript(project);
  refreshPromptLimit();
  $('messages').scrollTo({top:0,behavior:'instant'});
  syncConversationSelection();
  $('prompt').focus();
}
let libraryRequest=0;
async function library() {
  const request=++libraryRequest;
  const items=await api('sources');
  if(request!==libraryRequest)return;
  $('documents').replaceChildren();
  for(const source of items) { const card=node('div',undefined,'card'); card.append(node('h3',source.title || source.path.split('/').pop()),node('small',source.platform || source.path),node('small',source.chunks+' text chunks · '+source.ingested_at)); if(source.record_id){const button=node('button','Open record','quiet');button.onclick=safely(()=>openRecord(source.record_id));card.append(button);}$('documents').append(card); }
  if(items.length===50)$('documents').prepend(node('p','Showing 50 sources. Search above or browse the full library in Imports.','muted'));
  if(!items.length) $('documents').append(node('p','No documents indexed yet. Add files through the Imports tab.','muted'));
}
// Load the actual editor only on demand. Keep review tokens paired with
// the facts on screen, even when an older poll finishes after a save.
let memorySnapshot=new Map(), newMemoryToken=null, memoryRequest=0, memoryLoading=false;
const saveMemory=$('memory-form').querySelector('button');
saveMemory.disabled=true;
async function memories() {
  const request=++memoryRequest;
  memoryLoading=true;
  try {
    const snapshot=await api('memory-snapshot');
    if(request!==memoryRequest)return;
    newMemoryToken=snapshot.new_memory_token;
    memorySnapshot=new Map(snapshot.facts.map(m=>[m.key,m.review_token]));
    renderApprovedMemory(snapshot.facts);
    saveMemory.disabled=false;
  } catch(error) {
    if(request===memoryRequest)throw error;
  } finally {
    if(request===memoryRequest)memoryLoading=false;
  }
}
let auditRequest=0;
async function audit() {
  const request=++auditRequest;
  const items=await api('audit');
  if(request!==auditRequest)return;
  $('audit').replaceChildren();
  for(const item of items) {
    const card=node('div',undefined,'card');
    const documentState=item.tool_name==='document_check'&&item.result_preview;
    const status=['started','cancelled','failed'].includes(documentState)
      ?documentState:(item.success?'completed':'blocked / failed');
    card.append(node('h3',item.tool_name+' · '+status),node('small',item.created_at),
      node('small',item.approved?'Permission passed':'Not approved'));
    const detail=node('details');
    detail.append(node('summary','View record'),node('pre',JSON.stringify(item,null,2)));
    card.append(detail);
    $('audit').append(card);
  }
  if(!items.length)$('audit').append(node('p','No tool activity yet.','muted'));
}
function approval(event) {
  state.approval=event;
  $('approval').hidden=false;
  const codex=event.name==='ask_codex';
  const page=event.name==='read_page';
  $('approval-name').textContent=codex?'Send this question to Codex?':page?'Allow one page read from this laptop?':event.name;
  $('approval-arguments').textContent=JSON.stringify(event.arguments,null,2);
  renderWriteReview(event);
  const warning=codex?'Uses your included Codex quota. Only the question shown goes to OpenAI. ':page?(event.arguments.url.startsWith('http:')?'Unencrypted HTTP. ':'')+
    'The site sees your IP and this address. No cookies or redirects. ':'';
  $('approval-expiry').textContent=warning+'One action · expires in '+event.expires_in+' seconds';
  $('allow').disabled=false;
  $('deny').disabled=false;
}
async function decide(allow) {
  const pending = state.approval;
  if (!pending) return;
  $('allow').disabled = $('deny').disabled = true;
  try {
    await api('approve', {id:pending.id, digest:pending.digest, allow});
    // The stream can already have advanced to the next tool by now.
    if (state.approval === pending) {
      $('approval').hidden = true;
      clearWriteReview();
      state.approval = null;
    }
  } catch (error) {
    if (state.approval === pending) {
      $('allow').disabled = $('deny').disabled = false;
      throw error;
    }
  }
}
function mergeSavedTurn(data, startedTurn, submitted, output) {
  // An overflowing after= page is already the newest bounded tail. Its
  // before= cursor reaches the missing rows without a second fetch.
  if (data.page?.has_older) {
    ++conversationRequest;
    showTranscriptPage(data);
    return;
  }
  const existing = state.transcript?.id === data.id ? state.transcript : null;
  // The after= endpoint returns ascending rows. New single-turn batches
  // can skip reindexing and sorting the entire loaded history. Retain the
  // deduplicating path for overlapping pages and other writers.
  const append = existing && data.messages[0]?.id > (existing.messages.at(-1)?.id ?? 0)
    && startedTurn && data.turns.length === 1 && data.turns[0].id === startedTurn
    && existing.turns.at(-1)?.id !== startedTurn;
  if (append) {
    state.transcript = {...data, messages: existing.messages.concat(data.messages),
      turns: existing.turns.concat(data.turns), page: existing.page || data.page};
  } else {
    const messages = new Map([...(existing?.messages || []), ...data.messages].map(m => [m.id, m]));
    const turns = new Map([...(existing?.turns || []), ...data.turns].map(t => [t.id, t]));
    state.transcript = {...data, messages: [...messages.values()].sort((a,b) => a.id-b.id),
      turns: [...turns.values()], page: existing?.page || data.page};
  }
  $('title').textContent = data.title;
  updateOlderControl();
  const marked = $('messages').querySelector('.message[data-awaiting-saved]');
  if (marked || data.messages.some(m => !startedTurn || m.turn_id !== startedTurn)) {
    // A second tab also wrote to this chat. Replace only our optimistic
    // rows with the entire saved batch, preserving previously loaded pages.
    const first = marked || submitted.closest('.message');
    if (first?.isConnected) {
      while (first.nextElementSibling) first.nextElementSibling.remove();
      first.remove();
    }
    renderTranscriptMessages(data);
    showSources(data.turns.flatMap(t => t.sources));
    return;
  }
  const turn = data.turns.find(t => t.id === startedTurn);
  const answer = turn && data.messages.filter(m => m.turn_id === turn.id && m.role === 'assistant').at(-1);
  const article = output.closest('.message');
  if (!answer?.content || answer.metadata?.tool_calls?.length || !article?.isConnected) return;
  // The connection may have closed after persistence but before the last
  // event. Never attach the saved evidence or rating to a shorter answer.
  if (output.textContent !== answer.content) output.textContent = answer.content;
  if (turn.status === 'complete' && answer.metadata?.generation_stats)
    showGenerationStats(output, answer.metadata.generation_stats, true);
  article.dataset.message = String(answer.id);
  if (answer.metadata?.partial || turn.status !== 'complete') markIncomplete(article);
  attachReplyDetails(article, output, answer, turn);
}
// Chat and the Agents builder share the same authenticated, single-reader stream.
async function* jobEvents(id){
  const response=await fetch('/api/events/'+encodeURIComponent(id),{headers:{Authorization:'Bearer '+state.token}});
  if(!response.ok)throw new Error((await response.json()).error);
  const reader=response.body.getReader(),decoder=new TextDecoder();
  let buffer='';
  try{
    while(true){
      const {value,done}=await reader.read();
      buffer+=decoder.decode(value,{stream:!done});
      let end;
      while((end=buffer.indexOf('\n'))>=0){
        const line=buffer.slice(0,end);
        buffer=buffer.slice(end+1);
        if(line)yield JSON.parse(line);
      }
      if(done){
        if(buffer.trim())yield JSON.parse(buffer);
        return;
      }
    }
  }finally{reader.releaseLock();}
}
async function send(event, webQuery=null, research=false) {
  event.preventDefault(); if(deletingChat||state.busy||state.transcriptLoading)return;
  const prompt=$('prompt').value.trim();if(!prompt)return;
  if(repeatWeb&&webQuery===null){
    if(webDraft!==$('prompt').value||conflictsWithWeb(prompt)||/[\r\n]/.test(prompt)||
        prompt.length>$('chat-web-query').maxLength||prompt.includes(state.token)){
      notice('Nothing sent. Type a new public query on one line, use Web search for a separate query, or turn it off to chat locally.');
      return;
    }
    webQuery=prompt;
    research=repeatResearch;
  }else if(webQuery===null){
    // Only submit the same public text already displayed beside the composer.
    const query=autoWebQuery();
    if(query&&$('chat-web-public').textContent===query&&chatPanelVisible('chat-web-preview')){
      webQuery=query;
      research=true;
    }
  }
  if(/^\/inbox\b/i.test(prompt)){
    if(state.project){notice('Use Inbox in a personal chat.');return;}
    const header=inboxHeader(prompt);
    if(!header||!prompt.slice(header.length).trim()){
      notice('Use Inbox to select imported text, then add your question on the next line.');
      $('prompt').focus();
      return;
    }
  }
  if(prompt.startsWith('/build Read the current workspace file at the following JSON path.')&&
      !/\nRequested change:\s*\S/.test(prompt)){
    notice('Describe the change you want after “Requested change” before sending.');
    const box=$('prompt');
    box.focus();
    box.setSelectionRange(box.value.length,box.value.length);
    return;
  }
  webDraft='';typingWeb=false;pastedLink='';
  setBusy(true);notice();if(!state.conversation)$('messages').replaceChildren();const submitted=message('user',prompt);let output=message('assistant','');$('prompt').value='';
  refreshPromptLimit();
  const display = streamDisplay($('messages'));
  const start=performance.now(),progress=node('small','','generation-stats');
  progress.id='inference-phase';
  let stage='Starting chat', thinking=false;
  function showPhase(){
    progress.textContent=stage+' · '+Math.floor((performance.now()-start)/1000)+' s';
    $('chat-live').textContent=progress.textContent;
    if(!progress.isConnected)output.after(progress);
  }
  showPhase();
  const timer=setInterval(()=>{if(progress.isConnected)showPhase();},1000);
  state.requestingJob=true;
  state.stopRequested=false;
  let completed=false,startedTurn=null,streamFailed=false;
  try {
    const job=await api('chat',{prompt,conversation_id:state.conversation,model:$('model').value||null,
      ...(webQuery?{web_query:webQuery}:{}),...(webQuery&&research?{research:true}:{}),
      ...(state.project?{project_id:state.project.id}:{})},{canStart:()=>state.requestingJob&&!state.stopRequested});
    // A reply to an existing thread cannot consume another chat's first draft.
    if(state.conversation===null)discardPreviousDraft();
    else previousDraft=threadDrafts.get(null)||null;
    state.job=job.id;state.conversation=job.conversation_id;
    state.requestingJob=false;
    if (state.stopRequested) await api('cancel',{id:job.id});
    for await(const item of jobEvents(job.id)){
        if(deletedChats.has(job.conversation_id))return;
        if(item.type==='waiting'&&item.reason==='Loading model'){stage=item.reason;showPhase();continue;}
        if(item.type==='waiting'){state.waiting=item.state==='waiting'?item:null;notice(item.state==='waiting'?'Waiting for model resources · '+item.reason:item.state==='timed_out'?'Model resource wait ended · '+item.reason:item.state==='unavailable'?'Model resource check unavailable · '+item.reason:'','resources');}
        if(item.type==='inference'){
          thinking=item.phase==='thinking';
          stage=thinking?'Thinking':(item.phase==='loading'?'Loading Qwen 4':item.warm?'Reading with Qwen 4 ready':'Reading context')+' · '+item.window.toLocaleString()+' token window';
          showPhase();
        }
        if(item.type==='delta' || item.type==='generation_stats'){
          if(item.type==='delta'||item.final)thinking=false;
          if(progress.isConnected&&!thinking){
            $('chat-live').textContent='Writing reply';
            progress.remove();
          }
          if(item.type==='delta' && state.waiting){state.waiting=null;notice('','resources');}
          display.update(output,item);
          continue;
        }
        if(item.type!=='heartbeat')display.flush();
        if(item.type==='route'){stage=item.response_mode==='ask_codex'?'Asking Codex':item.response_mode==='web_search'?'Searching the web':'Checking local context';showPhase();state.waiting=null;notice('','resources');$('route').textContent=routeText(item);}
        if(item.type==='research'&&item.phase==='reading'&&research){stage='Reading public pages';showPhase();}
        if(item.type==='turn')startedTurn=item.id;
        if(item.type==='sources'){showSources(item.sources);if(webQuery){stage=research?'Comparing sources':'Reading search results';showPhase();}}
        if(item.type==='tool'){$('chat-live').textContent='Using a tool';progress.remove();clearLiveStats(output);if(!output.textContent)output.parentElement.remove();message('tool',item.name+'\n'+JSON.stringify(item.arguments,null,2));output=message('assistant','');display.scroll();}
        if(item.type==='tool_result'){$('chat-live').textContent='Writing reply';message('tool',item.name+'\n'+JSON.stringify(item.result,null,2));output.parentElement.remove();output=message('assistant','');display.scroll();}
        if(item.type==='approval'){$('chat-live').textContent='Waiting for approval';approval(item);}
        if(item.type==='approval_closed' && state.approval?.id===item.id){$('chat-live').textContent='Checking tool response';state.approval=null;$('approval').hidden=true;clearWriteReview();}
        if(item.type==='error'){completed=true;notice(item.error);}
        if(item.type==='done')completed=true;
    }
    if(!completed)throw new Error('Connection ended before the response completed. Check the saved conversation.');
  } catch(error) {
    streamFailed=true;
    notice(error.message);
    if(state.job)api('cancel',{id:state.job}).catch(()=>{});
  }
  finally {
    clearInterval(timer);progress.remove();
    display.flush();
    clearLiveStats(output);
    state.requestingJob=false;
    state.job=null;state.waiting=null;state.approval=null;$('approval').hidden=true;clearWriteReview();
    try {
      if (!startedTurn) {
        $('prompt').value = prompt;
        refreshPromptLimit();
      }
      // The visible chat list updates alongside the persisted turn. Memory
      // editors refresh on entry and never block the next prompt.
      const after=state.transcript?.id===state.conversation?state.transcript.messages.at(-1)?.id:null;
      const delta=Number.isSafeInteger(after)?'&after='+after:'';
      // The list is ordered by creation. Appending to a listed chat can't
      // move it or remove an existing search match. Reuse the saved title.
      const listed=state.transcript?.id===state.conversation &&
        conversationList.getAttribute('aria-busy')==='false' &&
        conversationList.querySelector('.selected')?.dataset.conversation===String(state.conversation);
      // A slow title search can finish after the reader has started their next
      // prompt. Only the canonical saved turn is needed to unlock the composer.
      if(!listed)void conversations({background:true});
      if (state.conversation) {
        const ac = new AbortController();
        const timer = setTimeout(() => ac.abort(), 15000);
        state.stopRefresh = () => ac.abort();
        let saved;
        try {
          saved = await Promise.race([
            api('conversations/' + state.conversation + '?limit=80' + delta, undefined, { signal: ac.signal }),
            new Promise((_, reject) => {
              ac.signal.addEventListener('abort', () => reject(new Error('Request was cancelled')), { once: true });
            })
          ]);
        } catch (fetchErr) {
          if (startedTurn) {
            submitted.closest('.message')?.setAttribute('data-awaiting-saved', '');
          }
          if (ac.signal.aborted) {
            throw new Error('Could not refresh chat. Reopen the chat to refresh.');
          }
          throw fetchErr;
        } finally {
          clearTimeout(timer);
          state.stopRefresh = null;
        }
        if(deletedChats.has(saved.id))return;
        mergeSavedTurn(saved, startedTurn, submitted, output);
        if (streamFailed && startedTurn) {
          const recovered=saved.turns.find(turn=>turn.id===startedTurn);
          if (recovered?.status==='complete') {
            showSources(recovered.sources);
            notice('The connection closed early. Showing the complete reply saved by JARVIS.');
          }
        }
        if(listed)syncConversationSelection();
      }
    } finally {
      if (!startedTurn) submitted.closest('.message')?.remove();
      if (!output.textContent) output.closest('.message')?.remove();
      if(!startedTurn&&!state.conversation){
        $('messages').replaceChildren(welcome.cloneNode(true));
        syncChatStart();
      }
      display.scroll();display.close();setBusy(false);$('prompt').focus();
    }
  }
}
async function boot() {
  if(!state.token){$('login').hidden=false;$('shell').hidden=true;return;}
  try { const status=await api('status');sessionStorage.setItem('jarvis-token',state.token);$('login').hidden=true;$('shell').hidden=false;$('version').textContent='v'+status.version;$('workspace').textContent=status.workspace;
    state.displayName=status.display_name;state.inbox=status.inbox;
    applyChatStatus(status);
    // Home has its own compact summary. Fetch full editors and lists on entry.
    const warnings=[];
    if(status.ollama_error&&!state.setupOffered)warnings.push(status.ollama_error);
    state.readOnlyTools=status.policy==='read-only';
    $('chat-page').hidden=state.readOnlyTools;
    $('chat-web').hidden=state.readOnlyTools;
    refreshAutoWeb();
    if(state.readOnlyTools)warnings.push('Read-only tools are enabled. Writes, commands, and model memory updates are blocked.');
    window.dispatchEvent(new Event('jarvis-ready'));
    window.jarvisProtection?.initial(status.protection);
    if(warnings.length)notice(warnings.join(' '));
    await openLinkedRecord();
  } catch(error) {$('login').hidden=false;$('shell').hidden=true;$('login-error').textContent=error.message;}
}
$('login-form').onsubmit=async e=>{e.preventDefault();state.token=$('access-key').value.trim();await boot();$('access-key').value='';};
$('composer').onsubmit=safely(send);
$('chat-builds').onclick=()=>openBuildShelf();
// A search attaches only a reference. The backend rechecks the match when sent.
function inboxHeader(text){
  return text.match(/^\/inbox (?:all|instagram|chatgpt|github) (?:mine|all) (?:matches|K[0-9a-f]{16}(?:,K[0-9a-f]{16}){0,7}): [^\n]+(?:\n|$)/)?.[0]||'';
}
function conflictsWithWeb(text){
  if(/^\s*(?:jarvis[,\s]+)?(?:please\s+)?(?:ask|use)\s+codex\b/i.test(text))return true;
  return /^\s*(?:\/|(?:please\s+)?(?:use|call)\s+\x60?\w+_\w+\b)/im.test(text);
}
function updateInboxDraft(){
  const text=$('prompt').value,header=inboxHeader(text);
  const missing=!!header&&!text.slice(header.length).trim();
  const selection=header.split(':',1)[0].split(' ')[3];
  const count=selection?.split(',').length||0;
  const summary=selection==='matches'?'Inbox · First page rechecked on send':
    count>1?'Inbox · '+count+' selected excerpts':'Inbox · 1 selected excerpt';
  $('inbox-draft').hidden=!header;
  $('inbox-draft-status').textContent=header?summary+(missing?' · Add a question below.':' · Tools off'):'';
  $('chat-page').disabled=state.busy||!!header;
  $('chat-web').disabled=state.busy||state.transcriptLoading||conflictsWithWeb(text);
  $('send').disabled=state.busy||state.transcriptLoading||missing;
  refreshAutoWeb();
}
function detachInbox(){
  const draft=$('prompt');
  draft.value=draft.value.slice(inboxHeader(draft.value).length);
  draft.dispatchEvent(new Event('input',{bubbles:true}));
}
$('inbox-detach').onclick=()=>{detachInbox();$('prompt').focus();};
(()=>{
  const dialog=$('chat-inbox-dialog'),form=$('chat-inbox-form'),field=$('chat-inbox-query');
  const platform=$('chat-inbox-platform'),owner=$('chat-inbox-owner'),submit=$('chat-inbox-search');
  const status=$('chat-inbox-status'),results=$('chat-inbox-results'),all=$('chat-inbox-all');
  const labels={instagram:'Instagram',github:'GitHub',chatgpt:'ChatGPT'};
  const clean=value=>typeof value==='string'?value.replace(/[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/g,''):'';
  const reset=node('button','Clear','quiet');
  reset.type='button';
  reset.id='chat-inbox-clear';
  reset.setAttribute('aria-label','Clear selected excerpts');
  reset.hidden=true;
  all.before(reset);
  const zone=node('select');
  zone.id='chat-inbox-zone';
  zone.setAttribute('aria-label','Message time zone');
  zone.append(new Option('Local time','local'),new Option('UTC','utc'),new Option('As imported','original'));
  platform.after(zone);
  const clock=new Intl.DateTimeFormat(undefined,{
    year:'numeric',month:'short',day:'numeric',hour:'numeric',minute:'2-digit',second:'2-digit',timeZoneName:'longOffset'
  });
  function showTime(time){
    const raw=time.dateTime,date=new Date(raw),fraction=raw.match(/\.\d+/)?.[0]||'';
    // Date stores milliseconds. Preserve finer export precision when comparing nearby events.
    if(zone.value==='utc')time.textContent=date.toISOString().slice(0,19).replace('T',' ')+fraction+' UTC';
    else if(zone.value==='original')time.textContent=raw.replace('T',' ').replace(/Z$/i,' UTC').replace(/([+-]\d\d:?\d\d)$/,' UTC$1');
    else time.textContent=clock.formatToParts(date).map(p=>p.value+(p.type==='second'?fraction:'')).join('');
  }
  zone.onchange=()=>results.querySelectorAll('time').forEach(showTime);
  function timestamp(value){
    const raw=clean(value);
    if(!/^\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?$/i.test(raw))return 'Date unknown';
    // Never assign the viewer's offset to an undated or naive timestamp.
    if(!/(?:Z|[+-]\d\d:?\d\d)$/i.test(raw))return raw.replace('T',' ')+' · time zone unknown';
    if(!Number.isFinite(Date.parse(raw)))return 'Date unknown';
    const time=node('time');
    time.dateTime=raw;
    time.title='As imported · '+raw;
    showTime(time);
    return time;
  }
  const available=()=>state.token&&!state.project&&!state.busy&&!state.transcriptLoading&&!state.approval;
  let revision=0;
  function clear(){
    ++revision;
    results.replaceChildren();
    results.scrollTop=0;
    status.textContent='';
    all.hidden=true;
    reset.hidden=true;
    all.onclick=reset.onclick=null;
    submit.disabled=false;
  }
  $('chat-inbox').onclick=()=>{
    if(!available()||dialog.open)return;
    clear();
    form.reset();
    dialog.showModal();
    field.focus();
  };
  $('chat-inbox-close').onclick=()=>dialog.close();
  dialog.onclose=()=>{if(!dialog.open){clear();form.reset();}};
  form.oninput=event=>{if(event.target!==zone)clear();};
  platform.onchange=owner.onchange=clear;
  field.onpaste=event=>{
    // A single-line input otherwise joins two pasted lines into one word.
    if(/[\r\n]/.test(event.clipboardData?.getData('text/plain').trim()||'')){
      event.preventDefault();
      clear();
      status.textContent='Paste one search phrase on a single line.';
    }
  };
  form.onsubmit=async event=>{
    event.preventDefault();
    if(!available()||!dialog.open||submit.disabled)return;
    clear();
    const query=field.value.trim();
    if(!query||[...query].length>180||/[\u0000-\u001f\u007f-\u009f\u2028\u2029]/.test(query)||query!==clean(query)){
      status.textContent='Enter 1–180 characters on a single line.';
      return;
    }
    if(query.includes(state.token)){status.textContent='Remove JARVIS credentials from your search.';return;}
    const scope={query,platform:platform.value,owner_only:owner.checked};
    const serial=revision,session=state.token,chat=conversationRequest;
    const current=()=>available()&&dialog.open&&state.token===session&&chat===conversationRequest&&
      revision===serial&&query===field.value.trim()&&platform.value===scope.platform&&owner.checked===scope.owner_only;
    function attach(id){
      if(!current())return;
      const draft=$('prompt'),before=draft.value.slice(inboxHeader(draft.value).length);
      if(/^\/(?:build|inbox)\b/im.test(before.trim())||/^Use read_page on /im.test(before)){
        status.textContent='Send or clear the other command in Chat before attaching an inbox message.';
        return;
      }
      const text='/inbox '+scope.platform+' '+(scope.owner_only?'mine':'all')+' '+id+': '+query+'\n'+before;
      if(text.length>draft.maxLength||(text.length===draft.maxLength&&!before.trim())){
        status.textContent='Shorten the draft or search phrase first.';
        return;
      }
      draft.value=text;
      draft.dispatchEvent(new Event('input',{bubbles:true}));
      dialog.close();
      draft.focus();
      draft.setSelectionRange(text.length,text.length);
      draft.scrollTop=draft.scrollHeight;
    }
    const seen=new Set(),chosen=new Set(),more=node('button','Show 8 more','quiet');
    more.id='chat-inbox-more';
    more.type='button';
    let page=0,limited=false,partial=false,firstPageOnly=false;
    function syncSelection(){
      const count=chosen.size;
      for(const box of results.querySelectorAll('input[type=checkbox]')){
        box.checked=chosen.has(box.value);
        box.disabled=count>=8&&!box.checked;
      }
      for(const ask of results.querySelectorAll('.inbox-actions button')){
        ask.textContent=count?'Ask only this':'Ask about this';
      }
      all.hidden=seen.size<2;
      reset.hidden=!count;
      all.className=count?'primary':'quiet';
      all.textContent=count?'Ask about '+count+' selected':firstPageOnly?'Ask about first '+Math.min(8,seen.size):'Ask about matches';
    }
    // Pin the displayed IDs in their original order. A fresh search at send
    // time could silently substitute different excerpts after an import.
    all.onclick=()=>attach((chosen.size?[...chosen]:[...seen].slice(0,8)).join(','));
    reset.onclick=()=>{chosen.clear();syncSelection();all.focus();};
    function resultCard(hit){
      const card=node('article');
      const source=Object.hasOwn(labels,hit.platform)?labels[hit.platform]:clean(hit.platform)||'Imported record';
      const who=clean(hit.author).replace(/\s+/g,' ').trim(),mine=hit.author_is_self===true;
      const identity=mine?'You':hit.role==='assistant'?'Assistant':who?'Other or unconfirmed sender':'Unknown sender';
      const sender=node('small',identity);
      if(who)sender.append(' · ',node('bdi',who));
      sender.dataset.mine=String(mine);
      const ask=node('button','Ask about this','quiet');
      ask.type='button';
      ask.onclick=()=>attach(hit.source_id);
      const actions=node('div',undefined,'inbox-actions');
      const pick=node('input'),label=node('label');
      pick.type='checkbox';
      pick.value=hit.source_id;
      pick.setAttribute('aria-label','Select excerpt '+seen.size+' · '+identity+(who?' · '+who:''));
      pick.onchange=()=>{
        if(!current())return;
        if(pick.checked&&chosen.size<8)chosen.add(pick.value);
        else chosen.delete(pick.value);
        syncSelection();
      };
      label.append(pick,'Select');
      actions.append(ask,label);
      const summary=node('small',source+' · ');
      summary.append(timestamp(hit.occurred_at));
      if(hit.partial_match)summary.append(' · Matches some search terms');
      const prefix=hit.preview_offset>0&&!hit.text.startsWith('…')?'…':'';
      card.append(summary,node('h3',clean(hit.title)||'Imported text'),sender,node('p',prefix+clean(hit.text)),actions);
      return card;
    }
    async function loadPage(){
      if(!current()||submit.disabled||page>9)return;
      submit.disabled=more.disabled=true;
      status.textContent=page?'Finding more matches…':'Searching imported text…';
      try{
        const hits=await api('continuity/inbox-lookup',page?{...scope,page}:scope);
        if(!current())return;
        if(!Array.isArray(hits)||hits.length>8||hits.some(item=>
          !item||typeof item.source_id!=='string'||!/^K[0-9a-f]{16}$/.test(item.source_id)||
          typeof item.text!=='string'||(scope.platform!=='all'&&item.platform!==scope.platform)||
          (scope.owner_only&&item.author_is_self!==true))){
          clear();
          status.textContent='The results changed. Search again.';
          return;
        }
        if(!page&&!hits.length){
          status.textContent=scope.owner_only?'No matches identified as yours. Try another phrase or include other senders.':'No matches. Try a name or a shorter phrase.';
          return;
        }
        const hasMore=page<9&&hits.some(hit=>hit.has_more===true);
        if(!page)firstPageOnly=hasMore;
        partial ||= hits.some(hit=>hit.partial_match);
        limited ||= hits.some(hit=>hit.ranking_limited??hit.search_limited)||(page===9&&hits.some(hit=>hit.has_more));
        let firstNew;
        more.remove();
        for(const hit of hits){
          // A background import can shift page boundaries between requests.
          if(seen.has(hit.source_id))continue;
          seen.add(hit.source_id);
          const card=resultCard(hit);
          firstNew ||= card;
          results.append(card);
        }
        if(hasMore)results.append(more);
        syncSelection();
        status.textContent='Showing '+seen.size+(seen.size===1?' match':' matches')+(hasMore?' · More below':'')+
          (limited?' · Partial search. Try a narrower topic.':partial?' · Partial search. Some terms matched.':'');
        if(page&&firstNew){
          firstNew.tabIndex=-1;
          firstNew.focus({preventScroll:true});
          firstNew.scrollIntoView({block:'start'});
        }
        page++;
      }catch(error){
        if(current())status.textContent=error.message||'Search unavailable. Try again.';
      }finally{
        if(revision===serial)submit.disabled=more.disabled=false;
      }
    }
    more.onclick=loadPage;
    await loadPage();
  };
})();
(()=>{
  const dialog=$('chat-web-dialog'),field=$('chat-web-query'),feedback=$('chat-web-feedback');
  const available=()=>state.token&&!state.busy&&!state.approval&&!state.transcriptLoading&&
    !state.readOnlyTools&&!$('chat-web').disabled;
  function problem(text){
    feedback.textContent=text;
    field.setAttribute('aria-invalid','true');
    field.focus();
  }
  field.oninput=()=>{feedback.textContent='';field.removeAttribute('aria-invalid');};
  function describeSearch(){
    const pages=$('chat-web-research').checked;
    $('chat-web-research-note').textContent=pages?
      'Sites see the requested URL and your IP. Links alone go directly to the sites. Uncheck for snippets only.':
      'DuckDuckGo receives the entire query, including any links. No pages are opened.';
    field.placeholder=pages?'Search or public HTTPS link':'Search DuckDuckGo';
  }
  $('chat-web-research').onchange=describeSearch;
  field.onpaste=event=>{
    const paste=event.clipboardData?.getData('text/plain')||'';
    const size=field.value.length-(field.selectionEnd-field.selectionStart)+paste.length;
    if(/[\r\n]/.test(paste)||size>field.maxLength){
      event.preventDefault();
      problem('Paste one line of up to 12,000 characters.');
    }
  };
  $('chat-web').onclick=()=>{
    if(!available()||dialog.open)return;
    // Never seed the public query from a draft, model output or history.
    field.value='';
    $('chat-web-keep').checked=repeatWeb;
    $('chat-web-research').checked=!repeatWeb||repeatResearch;
    describeSearch();
    field.oninput();
    dialog.showModal();
    field.focus();
  };
  $('chat-web-cancel').onclick=()=>dialog.close();
  dialog.onclose=()=>{field.value='';};
  $('chat-web-form').onsubmit=safely(async event=>{
    event.preventDefault();
    if(!available()||!dialog.open)return;
    const query=field.value.trim();
    if(!query||query.length>field.maxLength)return problem('Enter a search of up to 12,000 characters.');
    if(query.includes(state.token))return problem('Remove JARVIS credentials from your search.');
    if(conflictsWithWeb(query))return problem('Send local commands separately from web search.');
    if(!$('prompt').value.trim()){
      if(query.length>$('prompt').maxLength)return problem('This search exceeds the model’s message limit. Add a shorter question in Chat, then use this search separately.');
      $('prompt').value=query;
      $('prompt').dispatchEvent(new Event('input',{bubbles:true}));
    }
    if(!available())return problem('Send local commands separately from web search.');
    const research=$('chat-web-research').checked;
    if(repeatWeb&&!$('chat-web-keep').checked)setAutoWeb(false);
    setRepeatWeb($('chat-web-keep').checked,research);
    dialog.close();
    await send(event,query,research);
  });
})();
(()=>{
  const dialog=$('chat-page-dialog'),form=$('chat-page-form'),field=$('chat-page-url');
  const submit=form.querySelector('button[type=submit]'),feedback=$('chat-page-feedback');
  const draft=$('prompt');
  const available=()=>state.token&&!state.busy&&!state.approval&&!state.transcriptLoading&&!state.readOnlyTools;
  let revision=0;
  function problem(message){
    feedback.textContent=message;
    field.setAttribute('aria-invalid','true');
    field.focus();
  }
  field.oninput=()=>{feedback.textContent='';field.removeAttribute('aria-invalid');};
  field.onpaste=e=>{
    // A single-line input silently joins pasted lines into a different URL.
    if(/[\r\n]/.test(e.clipboardData?.getData('text/plain').trim()||'')){
      e.preventDefault();
      problem('Paste one complete page address on one line.');
    }
  };
  $('chat-page').onclick=()=>{
    if(!available()||dialog.open)return;
    ++revision;
    submit.disabled=field.readOnly=false;
    field.value='';
    field.oninput();
    dialog.showModal();
    field.focus();
  };
  $('chat-page-cancel').onclick=()=>dialog.close();
  form.onsubmit=async event=>{
    event.preventDefault();
    if(!available()||!dialog.open||submit.disabled)return;
    const link=field.value.trim(),prior=draft.value;
    if(!/^https?:\/\//.test(link))return problem('Start with https:// or use http:// for a private LAN address.');
    if(link.length>2048)return problem('Shorten the address to 2,048 characters or fewer.');
    if(/^https?:\/\/[^/?#]*@/.test(link)||link.includes(state.token))return problem('Remove sign-in details and keys from the address.');
    if(link.includes('#'))return problem('Remove the # and the section name after it.');
    const text=(prior.trimEnd()||'Summarize this page.')+'\nUse read_page on '+link;
    if(text.length>draft.maxLength)return problem('Shorten your message before adding this link.');
    const attempt=revision,chat=conversationRequest,session=state.token;
    const current=()=>dialog.open&&revision===attempt&&state.token===session;
    submit.disabled=field.readOnly=true;
    feedback.textContent='Checking the address locally…';
    try{
      // This local check has no read grant. Approval still happens in Chat.
      const checked=await api('page-validate',{url:link});
      if(!current())return;
      if(!available()||chat!==conversationRequest||draft.value!==prior||text.length>draft.maxLength)
        return problem('Your chat or draft changed. Close this window and review the message.');
      if(checked?.url!==link||field.value.trim()!==link)
        return problem('The address changed. Review the exact address and try again.');
      draft.value=text;
      draft.dispatchEvent(new Event('input',{bubbles:true}));
      dialog.close();
      draft.focus();
    }catch(e){
      if(current())problem(e.message||'JARVIS could not check the link. Try again.');
    }finally{
      if(revision===attempt)submit.disabled=field.readOnly=false;
    }
  };
})();
$('prompt').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing){e.preventDefault();$('composer').requestSubmit();}};
$('messages').onclick=safely(async event=>{
  const action=event.target.closest('[data-chat-action]');
  if(action?.dataset.chatAction==='install'){window.openLocalSetup();return;}
  if(action?.dataset.chatAction==='advisor'){window.openModelAdvice();return;}
  if(action?.dataset.chatAction==='library'){selectWorkspaceSection('library','search');return;}
  if(action?.dataset.chatAction==='check'){
    action.disabled=true;
    try{
      const status=await api('status');
      if(!action.isConnected||state.busy||state.transcriptLoading)return;
      applyChatStatus(status);
      notice(state.hasChatModel?'Model found. Send a message to get started.':'No local chat model detected yet.');
      if(state.hasChatModel&&chatPanelVisible('chat-view'))$('prompt').focus();
    }finally{action.disabled=false;}
    return;
  }
  const button=event.target.closest('[data-prompt]');
  if(!button||state.busy||state.transcriptLoading||$('prompt').value)return;
  $('prompt').value=button.dataset.prompt;
  refreshPromptLimit();
  $('composer').requestSubmit();
});
$('new-chat').onclick=$('chat-fresh').onclick=freshPersonalChat;
$('menu').onclick=()=>$('sidebar').classList.toggle('open');
$('stop').onclick=safely(async()=>{
  if(state.stopRefresh){state.stopRefresh();return;}
  if(!state.job&&!state.requestingJob)return;
  notice('Stopping the current turn\u2026');
  if(state.requestingJob)state.stopRequested=true;
  else await api('cancel',{id:state.job});
});
$('allow').onclick=safely(()=>decide(true));$('deny').onclick=safely(()=>decide(false));
$('memory-form').onsubmit=safely(async e=>{e.preventDefault();await api('memory',{key:$('memory-key').value,value:$('memory-value').value,review_token:memorySnapshot.get($('memory-key').value.trim())||newMemoryToken});$('memory-form').reset();await memories();notice('Memory saved.');});
$('refresh-audit').onclick=safely(audit);
for(const button of document.querySelectorAll('[data-tab]'))button.onclick=safely(async()=>{for(const other of document.querySelectorAll('[data-tab]')){const selected=other===button;other.classList.toggle('active',selected);other.setAttribute('aria-selected',String(selected));$(other.dataset.tab).hidden=!selected;}if(button.dataset.tab==='activity')await audit();});
// Deletions affect every open view. Only IDs cross tabs, never a chat title,
// prompt, authentication token or transcript. IDs stay unique after deletion.
const deletedChats=new Set();
const deletionChannel=typeof BroadcastChannel==='function'?new BroadcastChannel('jarvis-chat-deleted'):null;
const deleteDialog=$('delete-chat-dialog');
let deleteTarget=null,deletingChat=false;
function canDeleteChat(){
  return !!(state.token&&state.transcript?.id&&state.transcript.id===state.conversation&&
    state.transcript.updated_at&&!state.transcriptLoading&&!olderLoading&&!state.busy&&
    !state.approval&&!state.job&&!deletingChat);
}
function syncDeleteChat(){
  syncChatActions();
  $('delete-chat').hidden=!state.transcript||state.transcript.id!==state.conversation;
  $('delete-chat').disabled=!canDeleteChat();
  if(deleteDialog.open&&!deletingChat&&(!canDeleteChat()||deleteTarget!==state.transcript))
    closeDeleteChat();
}
function closeDeleteChat(){
  deleteDialog.close();
  deleteTarget=null;
  $('delete-chat-name').textContent='';
  $('delete-chat-error').textContent='';
}
function forgetChat(id){
  if(!state.token||!Number.isSafeInteger(id)||id<=0||deletedChats.has(id))return;
  deletedChats.add(id);
  takeThreadDraft(id);
  ++auditRequest;
  $('audit').replaceChildren();
  if($('shell').dataset.view==='activity'&&chatPanelVisible('audit'))void audit().catch(error=>notice(error.message));
  conversationList.querySelector('[data-conversation="'+id+'"]')?.remove();
  // Start a fresh list request before a delayed search can restore this row.
  if(conversationList.hasAttribute('aria-busy'))void conversations({background:true});
  if(deleteTarget?.id===id)closeDeleteChat();
  if(state.conversation===id){
    $('rename-dialog').close();
    $('rename-title').value='';
    // Keep unsent text in its original scope. Don't navigate another tab
    // out of its workspace or cancel an in-flight switch to a different chat.
    clearTranscript($('prompt').value?state.project:null);
    if($('shell').dataset.view==='chat'){
      notice('Chat deleted.');
      if(!state.transcriptLoading&&!document.querySelector('dialog[open]:not(#home-dialog)'))$('prompt').focus();
    }
  }
  window.dispatchEvent(new CustomEvent('jarvis-chat-deleted',{detail:id}));
}
if(deletionChannel)deletionChannel.onmessage=event=>forgetChat(event.data);
$('delete-chat').onclick=()=>{
  if(!canDeleteChat())return;
  deleteTarget=state.transcript;
  $('delete-chat-name').textContent=deleteTarget.title;
  $('delete-chat-error').hidden=$('delete-chat-reload').hidden=true;
  $('delete-chat-confirm').hidden=false;
  deleteDialog.showModal();
};
deleteDialog.oncancel=event=>{
  event.preventDefault();
  if(!deletingChat)closeDeleteChat();
};
$('delete-chat-cancel').onclick=()=>{if(!deletingChat)closeDeleteChat();};
$('delete-chat-reload').onclick=safely(async()=>{
  const id=deleteTarget?.id;
  closeDeleteChat();
  if(id&&id===state.conversation)await openConversation(id);
});
$('delete-chat-confirm').onclick=async()=>{
  if(deletingChat)return;
  if(!deleteDialog.open||!canDeleteChat()||deleteTarget!==state.transcript||
     $('shell').dataset.view!=='chat'||$('delete-chat-confirm').hidden)return closeDeleteChat();
  const {id,updated_at,messages}=deleteTarget;
  deletingChat=true;
  syncDeleteChat();
  const button=$('delete-chat-confirm');
  button.disabled=$('delete-chat-cancel').disabled=true;
  button.textContent='Deleting…';
  try{
    const result=await api('delete-conversation',{id,updated_at,last_message_id:messages.at(-1)?.id??0,confirm:true});
    if(result.ok!==true)throw new Error('Could not confirm deletion. Reload the chat to check.');
    forgetChat(id);
    deletionChannel?.postMessage(id);
  }catch(error){
    if(deleteTarget?.id!==id)return;
    $('delete-chat-error').textContent=error.message;
    $('delete-chat-error').hidden=$('delete-chat-reload').hidden=false;
    button.hidden=true;
    $('delete-chat-reload').focus();
  }finally{
    deletingChat=false;
    button.textContent='Delete chat';
    button.disabled=$('delete-chat-cancel').disabled=false;
    syncDeleteChat();
  }
};
$('rename').onclick=()=>{
  if(!state.conversation||state.transcriptLoading||deletingChat)return;
  $('rename-title').value=$('title').textContent;
  $('rename-dialog').showModal();
};
$('rename-dialog').onclose=()=>{$('rename-title').value='';};
$('rename-cancel').onclick=()=>$('rename-dialog').close();
$('rename-form').onsubmit=safely(async e=>{
  e.preventDefault();
  const id=state.conversation,title=$('rename-title').value.trim(),request=conversationRequest;
  if(!id||deletingChat||state.transcriptLoading)return;
  await api('rename',{id,title});
  if(deletedChats.has(id))return;
  void conversations({background:true});
  // Rename changes the optimistic deletion version. Never adopt a newer
  // transcript version if a second tab also appended an unseen message.
  const saved=await api('conversations/'+id+'?limit=1');
  if(request!==conversationRequest||state.conversation!==id)return;
  $('title').textContent=title;
  if(state.transcript?.id===id){
    state.transcript={...state.transcript,title};
    if(saved.title===title&&saved.messages.at(-1)?.id===state.transcript.messages.at(-1)?.id)
      state.transcript.updated_at=saved.updated_at;
    syncDeleteChat();
  }
  $('rename-dialog').close();
});
$('export').onclick=safely(async()=>{
  const id=state.conversation;
  if(!id||deletingChat||state.transcriptLoading)return;
  const transcript=await api('conversations/'+id);
  if(deletedChats.has(id)||state.conversation!==id)return;
  const url=URL.createObjectURL(new Blob([JSON.stringify(transcript,null,2)],{type:'application/json'}));
  const link=node('a');link.href=url;link.download='jarvis-conversation-'+id+'.json';link.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
});
// Searching the library never changes which evidence belongs to a reply.
const sourceMatches=node('div');
sourceMatches.id='source-matches';
sourceMatches.setAttribute('aria-live','polite');
$('search-form').after(sourceMatches);
let sourceRequest=0;
function resetSourceSearch(clear=true){
  ++sourceRequest;
  if(clear)$('search-query').value='';
  sourceMatches.replaceChildren();
}
$('search-query').addEventListener('input',()=>resetSourceSearch(false));
$('search-form').onsubmit=safely(async e=>{
  e.preventDefault();
  const query=$('search-query').value.trim();
  resetSourceSearch(false);
  if(!query)return;
  const request=sourceRequest,session=state.token;
  const current=()=>request===sourceRequest&&session===state.token;
  sourceMatches.textContent='Searching…';
  try{
    const items=await api('search?q='+encodeURIComponent(query));
    if(!current())return;
    sourceMatches.replaceChildren(node('h3',items.length?'Search results':'No matching indexed text.'));
    if(items.some(item=>item.search_limited))
      sourceMatches.append(node('p','Showing a limited search. Add a name or a specific phrase to narrow it.'));
    appendSourceCards(sourceMatches,items);
  }catch(error){
    if(current())sourceMatches.textContent=error.message;
  }
});
$('lock').onclick=()=>{if(state.job)api('cancel',{id:state.job}).catch(()=>{});sessionStorage.removeItem('jarvis-token');state.token='';location.reload();};
window.addEventListener('pagehide',()=>{if(state.job)fetch('/api/cancel',{method:'POST',keepalive:true,headers:{Authorization:'Bearer '+state.token,'Content-Type':'application/json'},body:JSON.stringify({id:state.job})}).catch(()=>{});});
boot();
