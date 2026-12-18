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
const qwenWindow=node('button','Use tested Qwen 4 window','quiet');
qwenWindow.type='button';qwenWindow.disabled=true;
qwenWindow.onclick=()=>{
 if(tokenScope.value!=='qwen4'&&tokenForm.dataset.dirty==='true'&&!window.confirm('Discard your unsaved shared allocation and switch to Qwen 4?'))return;
 tokenScope.value='qwen4';
 contextInput.max=String(tokenSettingsData.qwen4_limit);
 contextInput.value=String(tokenSettingsData.qwen4_context_max);
 if(!Number.isSafeInteger(responseInput.valueAsNumber)||responseInput.valueAsNumber<128||responseInput.valueAsNumber>=tokenSettingsData.qwen4_context_max)responseInput.value='2048';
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
let tokenSettingsData=null,tokenSettingsRequest=0,tokenSettingsSaving=false;
function tokenSettingsBusyChanged(){
 const locked=!tokenSettingsData||tokenSettingsSaving||state.busy;
 maximumQwen.disabled=locked;fasterQwen.disabled=locked;tokenScope.disabled=locked;contextInput.disabled=locked;responseInput.disabled=locked;tokenSave.disabled=locked;qwenWindow.disabled=locked;
 tokenReload.disabled=!tokenSettingsData||tokenSettingsSaving;
 for(const button of tokenRecommendations.querySelectorAll('button'))button.disabled=state.busy||tokenSettingsSaving;
}
function setTokenBudgetDirty(){
 currentTokenScope=tokenScope.value;updateTokenRoom();tokenForm.dataset.dirty='true';tokenResult.textContent='Unsaved token allocation. Save it to use for future turns.';
}
contextInput.oninput=setTokenBudgetDirty;responseInput.oninput=setTokenBudgetDirty;
async function refreshTokenSettings(force=false){
 const request=++tokenSettingsRequest;tokenNotice.textContent='Checking token settings and hardware…';let data;
 try{data=await api('model-settings');}catch(error){if(request!==tokenSettingsRequest)return;tokenNotice.textContent='Token settings could not be loaded. '+error.message;throw error;}
 if(request!==tokenSettingsRequest)return;
 tokenSettingsData=data;
 state.promptLimits=data.prompt_limits;
 state.nativeDefault=data.native_default;
 refreshPromptLimit();
 tokenNotice.textContent='Qwen 4 supports up to '+data.qwen4_limit.toLocaleString()+' tokens. Current free memory allows a new window of up to '+data.qwen4_context_max.toLocaleString()+' tokens. An idle model can lower this estimate.';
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
 event.preventDefault();if(!tokenSettingsData)return;
 tokenResult.textContent='';tokenSettingsSaving=true;tokenSettingsBusyChanged();
 const contextTokens=contextInput.valueAsNumber,responseTokens=responseInput.valueAsNumber;
 try{
  if(state.busy)throw new Error('Finish or stop the current turn before changing token allocation.');
  if(!Number.isSafeInteger(contextTokens)||!Number.isSafeInteger(responseTokens))throw new Error('Enter whole-number token limits.');
  await api('model-settings',{context_tokens:contextTokens,response_tokens:responseTokens,scope:tokenScope.value});
  tokenForm.dataset.dirty='false';tokenResult.textContent='Saved. The new allocation will be used for future turns.';
  await refreshTokenSettings(true);await refreshModelPower();
 }catch(error){tokenResult.textContent=error.message;}finally{tokenSettingsSaving=false;tokenSettingsBusyChanged();}
};
tokenReload.onclick=async()=>{
 tokenForm.dataset.dirty='false';tokenResult.textContent='';
 try{await refreshTokenSettings(true);}catch(error){tokenNotice.textContent='Token settings could not be reloaded. '+error.message;}
};
