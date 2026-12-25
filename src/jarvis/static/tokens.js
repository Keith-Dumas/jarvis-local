'use strict';
const tokenSettings=node('section');tokenSettings.id='token-settings';
const tokenNotice=node('p','','notice');tokenNotice.id='token-settings-notice';tokenNotice.setAttribute('role','status');
const tokenResult=node('p');tokenResult.id='token-settings-result';tokenResult.setAttribute('role','status');
const tokenForm=node('form');tokenForm.id='token-budget-form';
const tokenScope=node('select');tokenScope.id='token-scope';
const tokenScopeLabel=node('label','Apply to');tokenScopeLabel.htmlFor=tokenScope.id;
for(const [key,label] of [['qwen4','Qwen 4 · Both local variants'],['shared','Shared default · Other models']]){
 const option=node('option',label);option.value=key;tokenScope.append(option);
}
const tokenRoom=node('p','','muted');tokenRoom.id='token-room';
const contextLabel=node('label','Context window (tokens)');contextLabel.htmlFor='context-token-budget';
const contextInput=node('input');contextInput.id='context-token-budget';contextInput.type='number';contextInput.required=true;contextInput.step='1';
const responseLabel=node('label','Maximum response (tokens)');responseLabel.htmlFor='response-token-budget';
const responseInput=node('input');responseInput.id='response-token-budget';responseInput.type='number';responseInput.required=true;responseInput.step='1';
const tokenSave=node('button','Save allocation','primary');tokenSave.type='submit';tokenSave.disabled=true;
const tokenReload=node('button','Discard edits','quiet');tokenReload.type='button';tokenReload.disabled=true;
contextLabel.append(contextInput);responseLabel.append(responseInput);
tokenScopeLabel.append(tokenScope);
const tokenActions=node('div',undefined,'token-actions');
tokenActions.append(tokenSave,tokenReload);
tokenForm.append(tokenScopeLabel,contextLabel,responseLabel,tokenRoom,tokenActions,tokenResult);
const qwenWindow=node('button','Use Qwen 4 estimate','quiet');
qwenWindow.type='button';qwenWindow.disabled=true;
qwenWindow.onclick=()=>{
 if(tokenScope.value!=='qwen4'){
   if(tokenForm.dataset.dirty==='true'&&!window.confirm('Discard your unsaved shared allocation and switch to Qwen 4?'))return;
   tokenScope.value='qwen4';
   responseInput.value=String(tokenSettingsData.qwen4_budget.response_tokens);
 }
 contextInput.max=String(tokenSettingsData.qwen4_limit);
 contextInput.value=String(tokenSettingsData.qwen4_context_max);
 if(!responseInput.validity.valid||responseInput.valueAsNumber>=tokenSettingsData.qwen4_context_max)responseInput.value='2048';
 setTokenBudgetDirty();contextInput.focus();
};
tokenForm.insertBefore(qwenWindow,contextLabel);
const tokenModes=node('div',undefined,'token-actions');
const maximumQwen=node('button','Maximum context and reply','quiet');
const fasterQwen=node('button','Shorter replies','quiet');
for(const button of [maximumQwen,fasterQwen]){
 button.type='button';
 button.onclick=()=>{
   contextInput.value=String(tokenSettingsData.qwen4_limit);
   responseInput.value=String(button===maximumQwen?tokenSettingsData.token_limits.response_max:8192);
   setTokenBudgetDirty();
 };
 tokenModes.append(button);
}
tokenForm.insertBefore(tokenModes,tokenRoom);
let currentTokenScope='';
function updateTokenRoom(){
 const native=tokenScope.value==='qwen4';
 tokenModes.hidden=!native;
 if(tokenSettingsData)contextInput.max=String(native?tokenSettingsData.qwen4_limit:tokenSettingsData.token_limits.context_max);
 const available=contextInput.valueAsNumber-responseInput.valueAsNumber;
 tokenRoom.textContent=available>0?available.toLocaleString()+' tokens left for instructions, history, evidence and tools.':'Choose a response limit below the context window.';
 if(tokenScope.value==='qwen4'&&contextInput.valueAsNumber>32768){
   const stage=tokenSettingsData?.qwen4_windows?.find(row=>row[0]>=contextInput.valueAsNumber);
   tokenRoom.textContent+=' Qwen starts smaller for short chats. '+(stage?'Using the full window needs '+stage[1]+' GiB available RAM and 5,000 MiB free VRAM. ':'')+'Very long inputs can take minutes or hours. Shorter replies reserve 8,192 tokens and keep the full context available.';
 }
}
function loadTokenScope(){
 currentTokenScope=tokenScope.value;
 const budget=currentTokenScope==='qwen4'?tokenSettingsData.qwen4_budget:tokenSettingsData.token_budget;
 contextInput.value=String(budget.context_tokens);responseInput.value=String(budget.response_tokens);
 tokenForm.dataset.dirty='false';
 updateTokenRoom();
}
tokenScope.onchange=()=>{
 if(tokenForm.dataset.dirty==='true'&&!window.confirm('Discard your unsaved token edits and switch models?')){
   tokenScope.value=currentTokenScope;return;
 }
 tokenResult.textContent='';
 loadTokenScope();
};
const hardwareNotice=node('p','','muted');hardwareNotice.id='token-hardware';
const tokenRecommendations=node('div',undefined,'token-recommendations');
tokenRecommendations.id='token-recommendations';
tokenSettings.append(
 node('h2','Token allocation'),
 node('p','Set a reply limit and a total window. A saved Qwen 4 allocation overrides the shared default for both local variants.','muted'),
 tokenNotice,tokenForm,
 node('h3','Hardware-based starting points'),
 node('p','These presets apply to the selected allocation. Larger windows can slow generation.','muted'),
 hardwareNotice,tokenRecommendations
);
let tokenSettingsData=null,tokenSettingsRequest=0,tokenSettingsSaving=false,tokenLoadFailed=false;
function tokenSettingsBusyChanged(){
 const locked=!tokenSettingsData||tokenSettingsSaving||state.busy;
 maximumQwen.disabled=locked;fasterQwen.disabled=locked;tokenScope.disabled=locked;contextInput.disabled=locked;responseInput.disabled=locked;tokenSave.disabled=locked;qwenWindow.disabled=locked;
 tokenReload.disabled=tokenSettingsSaving||(!tokenSettingsData&&!tokenLoadFailed);
 tokenReload.textContent=tokenSettingsData?'Discard edits':'Retry';
 for(const button of tokenRecommendations.querySelectorAll('button'))button.disabled=state.busy||tokenSettingsSaving;
}
function setTokenBudgetDirty(){
 currentTokenScope=tokenScope.value;updateTokenRoom();tokenForm.dataset.dirty='true';tokenResult.textContent='Unsaved token allocation. Save it to use for future turns.';
}
contextInput.oninput=setTokenBudgetDirty;responseInput.oninput=setTokenBudgetDirty;
async function refreshTokenSettings(force=false){
 if(tokenSettingsSaving&&!force)return;
 const request=++tokenSettingsRequest;tokenNotice.textContent='Checking token settings and hardware…';let data;
 try{data=await api('model-settings');}catch(error){
   if(request!==tokenSettingsRequest)return;
   tokenLoadFailed=true;tokenSettingsBusyChanged();
   tokenNotice.textContent='Token settings could not be loaded. '+error.message;throw error;
 }
 if(request!==tokenSettingsRequest)return;
 tokenLoadFailed=false;
 tokenSettingsData=data;
 capacityModels(data);
 state.promptLimits=data.prompt_limits;
 state.nativeDefault=data.native_default;
 state.chatQwenBudget=data.qwen4_budget;
 state.chatSharedBudget=data.token_budget;
 renderChatBudget();
 refreshPromptLimit();
 tokenNotice.textContent='';
 if(!currentTokenScope)tokenScope.value=data.native_default?'qwen4':'shared';
 const limits=data.token_limits;
 contextInput.min=String(limits.context_min);contextInput.max=String(tokenScope.value==='qwen4'?data.qwen4_limit:limits.context_max);
 responseInput.min=String(limits.response_min);responseInput.max=String(limits.response_max);
 const editing=tokenForm.dataset.dirty==='true'||tokenForm.contains(document.activeElement);
 if(force||!editing){
  loadTokenScope();
 }
 const hardware=data.hardware;const ram=typeof hardware.total_memory_gib==='number'?hardware.total_memory_gib.toFixed(1)+' GiB system RAM':'system RAM unavailable';
 const available=typeof hardware.available_memory_gib==='number'?' ('+hardware.available_memory_gib.toFixed(1)+' GiB currently available)':'';
 const gpu=hardware.gpus.length?hardware.gpus.map(device=>device.name+' · '+device.vram_gib.toFixed(1)+' GiB VRAM').join('; '):'NVIDIA VRAM unavailable';
 hardwareNotice.textContent='Detected: '+ram+available+' · '+gpu+'. The suggestions use physical RAM and detected VRAM as rough guidance.';
 tokenRecommendations.replaceChildren();
 for(const recommendation of data.token_recommendations){
  const card=node('section',undefined,'card');
  const recommended=data.recommended_tokens===recommendation.id;
  card.append(node('h4',recommendation.label+(recommended?' · Shared suggestion':'')));
  card.append(node('p',recommendation.context_tokens.toLocaleString()+' context · '+recommendation.response_tokens.toLocaleString()+' response tokens'));
  const use=node('button','Use this allocation','quiet');use.type='button';use.disabled=state.busy||tokenSettingsSaving;
  use.onclick=()=>{contextInput.value=String(recommendation.context_tokens);responseInput.value=String(recommendation.response_tokens);setTokenBudgetDirty();contextInput.focus();};
  card.append(use);tokenRecommendations.append(card);
 }
 tokenSettingsBusyChanged();
}
tokenForm.onsubmit=async event=>{
 event.preventDefault();if(!tokenSettingsData||tokenSettingsSaving)return;
 ++tokenSettingsRequest;
 tokenNotice.textContent='';tokenResult.textContent='';tokenSettingsSaving=true;tokenSettingsBusyChanged();
 const contextTokens=contextInput.valueAsNumber,responseTokens=responseInput.valueAsNumber;
 let saved=false;
 try{
  if(state.busy)throw new Error('Finish or stop the current turn before changing token allocation.');
  if(!Number.isSafeInteger(contextTokens)||!Number.isSafeInteger(responseTokens))throw new Error('Enter whole-number token limits.');
  if(responseTokens>=contextTokens)throw new Error('Choose a response limit below the context window.');
  await api('model-settings',{context_tokens:contextTokens,response_tokens:responseTokens,scope:tokenScope.value});
  saved=true;tokenForm.dataset.dirty='false';tokenResult.textContent='Saved. The new allocation will be used for future turns.';
  await refreshTokenSettings(true);await refreshModelPower();
 }catch(error){
   tokenResult.textContent=saved?'Saved. Reopen Tokens to refresh the displayed limits.':error.message;
 }finally{tokenSettingsSaving=false;tokenSettingsBusyChanged();}
};
tokenReload.onclick=async()=>{
 if(tokenSettingsSaving)return;
 // Keep an uncommitted edit recoverable if the settings request fails.
 tokenSettingsSaving=true;tokenSettingsBusyChanged();
 try{await refreshTokenSettings(true);tokenResult.textContent='';}
 catch(error){tokenNotice.textContent='Token settings could not be reloaded. '+error.message;}
 finally{tokenSettingsSaving=false;tokenSettingsBusyChanged();}
};

// Open the saved limits for this selection. An unfinished edit in Settings
// takes precedence, so the shortcut never discards or saves it.
$('chat-model-icon').append(uiIcon('computers',17));
$('chat-tokens').prepend(uiIcon('settings',16));
$('chat-tokens').onclick=()=>{
 if(state.busy||tokenSettingsSaving)return;
 if(tokenForm.dataset.dirty!=='true'){
  currentTokenScope=tokenScope.value=chatUsesQwen()?'qwen4':'shared';
  tokenResult.textContent='';
  if(tokenSettingsData)loadTokenScope();
 }
 selectWorkspaceSection('settings','tokens');
};

// A read-only check. Selecting an estimate edits the existing form only.
const capacityPanel=node('section',undefined,'capacity-panel');
capacityPanel.id='model-capacity';
const capacityTitle=node('h3','How much context can I use?');
capacityTitle.prepend(uiIcon('computers',20));
const capacityPick=node('select');
capacityPick.id='capacity-model';
capacityPick.disabled=true;
capacityPick.setAttribute('aria-label','Model to check');
const capacityCheck=node('button','Check hardware','primary');
capacityCheck.id='check-capacity';
capacityCheck.type='button';
capacityCheck.disabled=true;
const capacityMessage=node('p','','muted');
capacityMessage.setAttribute('role','status');
const capacityView=node('div');
capacityView.id='capacity-result';
const capacityControls=node('div',undefined,'capacity-controls');
capacityControls.append(capacityPick,capacityCheck);
capacityPanel.append(capacityTitle,node('p','Choose a model installed on this computer. Checking reads local hardware and model details without loading any weights.','muted'),capacityControls,capacityMessage,capacityView);
tokenNotice.before(capacityPanel);
let capacityRequest=0;
function capacityModels(data) {
 const pick=$('model').value;
 const preferred=pick||({qwen4:'jarvis-qwen4:latest',qwen4_abliterated:'jarvis-qwen4-abliterated:latest'}[data.policy]);
 const names=(data.models||[]).filter(x=>typeof x==='string' && !/embedding|:cloud$|-cloud(:latest)?$|jarvis-coder-next/i.test(x));
 capacityPick.replaceChildren();
 for(const name of names){
   const title=Array.from($('model').options).find(item=>item.value===name)?.textContent||name;
   const item=node('option',title);item.value=name;capacityPick.append(item);
 }
 if(names.includes(preferred))capacityPick.value=preferred;
 capacityPick.disabled=!names.length;
 capacityPick.onchange();
}
capacityPick.onchange=()=>{
 ++capacityRequest;
 capacityCheck.disabled=!capacityPick.value;
 capacityView.replaceChildren();
 capacityMessage.textContent=capacityPick.value?'':'No installed chat models found. Open Models to check your setup.';
};
function showCapacity(info) {
 const format=n=>Number.isSafeInteger(n)?n.toLocaleString():'Unknown';
 const size=b=>Number.isFinite(b)?(b/1073741824).toFixed(1)+' GiB':'unknown';
 const h=info.hardware;
 const stats=node('div',undefined,'capacity-stats');
 for(const [label,value] of [
   ['Estimated fresh load',format(info.fresh_context)],
   ['Loaded window',info.loaded_context?format(info.loaded_context):'Not reported'],
   [info.scope==='qwen4'?'Native ceiling':'Model ceiling',format(info.model_limit)],
   ['JARVIS limit',format(info.app_limit)]
 ]){
   const stat=node('div');stat.append(node('small',label),node('strong',value));stats.append(stat);
 }
 const ram=size(h.available_ram_bytes)+' available of '+size(h.total_ram_bytes)+' RAM'+(h.limited?' (service limit)':'');
 const gpu=h.gpus.map(d=>d.name+' · '+size(d.free_bytes)+' free of '+size(d.total_bytes)+' VRAM');
 const facts=node('p',[h.threads?h.threads+' CPU threads':'CPU unknown',ram,...(gpu.length?gpu:['NVIDIA VRAM unavailable'])].join(' · '),'muted');
 capacityView.append(stats,facts);
 if(info.reason)capacityView.append(node('p',info.reason,'conflict'));
 const help=node('details');
 const method=info.scope==='qwen4'
   ? 'JARVIS uses the native runner’s RAM and VRAM thresholds. An idle model can lower the fresh-load estimate.'
   : 'JARVIS budgets for the entire model in system RAM, one prompt, a 16-bit attention cache and extra room for the OS and runner. It does not add GPU memory to RAM.';
 help.append(node('summary','How this estimate works'),
   node('p',size(info.size_bytes)+' model files · '+info.quantization+'. '+method+
    ' A loaded window is an observed allocation. No full-length prompt was tested. Actual capacity varies with other work, model architecture and cache settings.','muted'));
 capacityView.append(help);
 const proposal=info.proposal;
 if(proposal){
   const {context_tokens:context,response_tokens:reply}=proposal;
   const scope=info.scope==='qwen4'?'both native Qwen 4 models':'all models using the shared default';
   const line=node('p',format(context)+' total tokens, including up to '+format(reply)+' for replies. Saving changes '+scope+'.');
   const use=node('button','Preview allocation','quiet');use.type='button';use.id='preview-capacity';
   use.onclick=()=>{
     if(state.busy||tokenSettingsSaving||info.model!==capacityPick.value)return;
     if(tokenForm.dataset.dirty==='true'&&!window.confirm('Replace the unsaved allocation in this form?'))return;
     tokenScope.value=info.scope;
     contextInput.value=String(context);responseInput.value=String(reply);
     setTokenBudgetDirty();
     tokenForm.scrollIntoView({block:'nearest'});contextInput.focus({preventScroll:true});
   };
   capacityView.append(line,use);
 }
}
capacityCheck.onclick=async()=>{
 const id=++capacityRequest;
 const model=capacityPick.value;
 capacityCheck.disabled=true;
 capacityView.replaceChildren();
 capacityMessage.textContent='Checking available memory and model limits…';
 try{
   const info=await api('model-capacity',{model});
   if(id!==capacityRequest||model!==capacityPick.value)return;
   if(info.model!==model)throw new Error('The selected model changed. Check again.');
   showCapacity(info);
   capacityMessage.textContent='Checked locally at '+new Date().toLocaleTimeString()+'. Windows below are in tokens.';
 }catch(error){
   if(id===capacityRequest)capacityMessage.textContent=error.message;
 }finally{
   if(id===capacityRequest)capacityCheck.disabled=false;
 }
};
tokenSettingsBusyChanged();
