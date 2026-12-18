'use strict';

// Scratchpad requests are separate from explicit, temporary, device-bound authorization.
const phonePanel = (() => {
  const root = node('section');
  root.id = 'phone-panel';
  root.innerHTML = `
    <h2>iPhone</h2>
    <p class="muted">Run a second model on your phone. Keep OnDevice open and the screen unlocked.</p>
    <div class="overview-grid">
      <div class="card">
        <h3>1. Connect your iPhone</h3>
        <details id="phone-instructions">
          <summary>Help with model loading</summary>
          <ol class="phone-steps">
            <li>Choose your downloaded text model. Leave acceleration on its default. If available, try a 2,048 token context and turn off thinking for the first test.</li>
            <li>Load it and ask “What is 2 + 2?” in OnDevice. If it won’t load, close other models or pick a smaller version.</li>
            <li>Return to the Studio home screen in OnDevice. Tap Local API Server, then Start. Check that the model is loaded and keep this screen open.</li>
            <li>Allow Local Network if prompted. For a cable connection, unlock the phone and trust this laptop.</li>
          </ol>
        </details>
        <fieldset id="phone-fields">
          <label>Phone app<select id="phone-provider">
            <option value="ondevice">OnDevice</option><option value="pocketpal">PocketPal AI · Plus</option>
          </select></label>
          <p id="phone-guide" class="muted">OnDevice → Studio home → Local API Server → Start. Under Connection, choose OpenAI to see the local address and pin.</p>
          <div class="phone-row">
            <label>Connection<select id="phone-transport">
              <option value="usb">USB cable</option><option value="wifi" selected>Private network</option>
            </select></label>
            <label>Server port<input id="phone-port" type="number" min="1024" max="65535" value="11434" required></label>
          </div>
          <div id="phone-usb" class="muted">
            <p id="phone-link">Connect one unlocked iPhone and trust this computer if asked.</p>
            <button id="phone-recheck" type="button" class="quiet">Check cable</button>
          </div>
          <div id="phone-wifi" hidden>
            <label>Phone address<input id="phone-address" autocomplete="off" placeholder="Private IP or OnDevice Base URL" maxlength="80" spellcheck="false"></label>
            <p id="phone-network-guide" class="muted"></p>
          </div>
          <div id="phone-https">
            <button type="button" class="quiet" id="phone-probe">Check server</button>
            <p id="phone-probe-status" role="status">This checks HTTPS without sending a key or message.</p>
            <div id="phone-identity" hidden>
              <strong>TLS public-key pin</strong>
              <code id="phone-pin" dir="ltr"></code>
              <label class="phone-confirm"><input id="phone-match" type="checkbox" autocomplete="off"> I compared the entire pin with OnDevice and it matches.</label>
            </div>
          </div>
          <label id="phone-key-label">Phone API key<input id="phone-key" type="password" autocomplete="off" maxlength="512" placeholder="OnDevice → Authentication → Reveal key" spellcheck="false"></label>
        </fieldset>
        <button class="primary" id="phone-connect">Connect</button>
        <button class="quiet" id="phone-disconnect">Clear and disconnect</button>
        <p class="muted">The scratchpad keeps the key in this tab. Clear and disconnect also removes the phone agent. Stop the server on your phone when finished.</p>
      </div>
      <div class="card">
        <h3>2. Test the model</h3>
        <label>Loaded model<select id="phone-model" disabled><option>Connect to check</option></select></label>
        <label>Task<select id="phone-task">
          <option value="ask">Ask a question</option><option value="summary">Summarize</option>
          <option value="rewrite">Rewrite</option><option value="tasks">Make a checklist</option>
        </select></label>
        <label>Text to send<textarea id="phone-text" rows="6" maxlength="12000" autocomplete="off" spellcheck="false" placeholder="Only the text you enter here goes to the phone model."></textarea></label>
        <button class="primary" id="phone-run" disabled>Run on iPhone</button>
        <button class="quiet" id="phone-sample">Try a sample</button>
        <button class="quiet" id="phone-from-chat">Copy unsent chat draft</button>
        <p id="phone-status" role="status">Connect to check the loaded model.</p>
      </div>
    </div>
    <article class="card" id="phone-agent">
      <h3>3. Use with Agents (optional)</h3>
      <p>After a successful test, allow JARVIS to send delegated text to this model for one hour. This includes tasks from authorized coding clients. The phone gets no direct access to desktop tools.</p>
      <p class="muted">Authorization keeps the key in JARVIS memory after this tab closes. Remove the agent here or restart JARVIS to end it early. Use verified HTTPS or a USB connection.</p>
      <button class="primary" id="phone-authorize" disabled>Authorize for one hour</button>
      <button class="quiet" id="phone-agents" hidden>Open agents</button>
      <button class="quiet" id="phone-forget" hidden>Remove phone agent</button>
      <p id="phone-agent-status" role="status">Connect and test your phone first.</p>
    </article>
    <article id="phone-result" class="card" hidden>
      <h3>Phone reply</h3><p id="phone-answer" dir="auto"></p>
      <button class="quiet" id="phone-draft">Use as chat draft</button>
    </article>`;
  const el = name => root.querySelector('#phone-' + name);
  el('agent').before(el('result'));
  const status = text => { el('status').textContent = text; };
  let sequence = 0, busy = false, connected = false;
  let agentSequence = 0, authorizing = false;
  let pin='', checkedEndpoint='', samplePassed=false;
  const secure = () => el('provider').value === 'ondevice';
  function endpoint() {
    const transport=el('transport').value;
    return {transport, port:el('port').valueAsNumber,
      address:transport==='wifi' ? el('address').value.trim() : ''};
  }
  const paired = () => !!pin && el('match').checked && checkedEndpoint===JSON.stringify(endpoint());
  function resetIdentity() {
    pin=checkedEndpoint='';
    samplePassed=false;
    el('pin').textContent='';
    el('match').checked=false;
    el('key').value='';
    el('probe-status').textContent='This checks HTTPS without sending a key or message.';
  }
  async function checkServer(){
    if (busy || connected || !secure())return;
    resetIdentity();
    const input=el('address');
    if(el('transport').value==='wifi'){
      const parsed=/^(?:https:\/\/)?([0-9.]+)(?::([0-9]{1,5}))?(?:\/v1)?\/?$/.exec(input.value.trim());
      if(!parsed){
        el('probe-status').textContent='Enter the private IPv4 address or HTTPS Base URL from OnDevice.';
        sync();
        return;
      }
      input.value=parsed[1];
      if(parsed[2])el('port').value=parsed[2];
    }
    busy=true;
    const id=++sequence;
    const target=endpoint();
    el('probe-status').textContent='Checking the encrypted connection…';
    sync();
    try {
      const data=await api('phone/identity',target);
      if(id!==sequence)return;
      checkedEndpoint=JSON.stringify(target);
      pin=data.tls_pin;
      el('pin').textContent=pin;
      el('probe-status').textContent=data.protocol+' reached. Compare this with Connection → TLS public-key pin on the phone. If different, stop here.';
    } catch(error) {
      if(id===sequence)el('probe-status').textContent=error.message;
    } finally {
      if(id===sequence){busy=false;sync();}
    }
  }
  function configuration() {
    return {...endpoint(), key:el('key').value.trim(), provider:el('provider').value,
      ...(secure() ? {tls_pin:pin} : {})};
  }
  async function agent(action) {
    if (action==='authorize' && (el('authorize').disabled || (secure() && !paired()))) return;
    if (!state.token || (!action && (authorizing || document.hidden || !root.checkVisibility()))) return;
    const id = ++agentSequence;
    const info = el('agent-status');
    authorizing = Boolean(action);
    const body = action === 'authorize'
      ? {...configuration(), action, model: el('model').value}
      : action ? {action} : undefined;
    if (action) info.textContent = action === 'authorize' ? 'Checking connection and model…' : 'Removing phone agent…';
    sync();
    try {
      const data = await api('phone/agent', body);
      if (id !== agentSequence) return;
      const rates = data.usb?.links_mbps || [];
      el('link').textContent = data.usb?.state !== 'observed' ? 'USB status unavailable. Check the cable and trust prompt.' :
        rates.length > 1 ? 'Connect only the iPhone you want to use.' :
        !rates.length ? 'No iPhone detected. Connect an unlocked phone by USB and trust this computer if asked.' :
        'Cable connected' + (rates[0] ? ' · ' + rates[0] + ' Mbps' : '') +
        (connected ? '.' : '. Start Local API Server on the phone, then check the server.');
      el('forget').hidden = !data.expires_at;
      el('agents').hidden = !data.expires_at;
      if (!data.expires_at) info.textContent = data.reason;
      else {
        const until = new Date(data.expires_at).toLocaleTimeString([], {hour:'numeric', minute:'2-digit'});
        const phase = !data.enabled ? 'Paused' : data.online ? 'Online' : 'Offline';
        info.textContent = phase + ' · ' + data.model + ' · ' + data.label + ' · Expires at ' + until + (data.reason ? ' · ' + data.reason : '');
      }
    } catch (error) {
      if (id !== agentSequence) return;
      if (!action) el('link').textContent='Could not check the cable. Try again.';
      info.textContent = action === 'forget'
        ? 'Removal could not be confirmed. Retry or restart JARVIS.' : error.message;
    } finally {
      if (id === agentSequence) { authorizing = false; sync(); }
    }
  }
  function sync() {
    const wifi = el('transport').value === 'wifi';
    el('wifi').hidden = !wifi;
    el('usb').hidden = wifi;
    const verified=!secure() || paired();
    el('fields').disabled = busy || connected || authorizing;
    el('network-guide').textContent=secure()
      ? 'Use the same private network. The laptop can be on Ethernet.'
      : 'Use a trusted network for manual tests only. HTTP sends the key and text without encryption.';
    el('https').hidden=!secure();
    el('identity').hidden=!pin;
    el('key-label').hidden=!verified;
    el('key').disabled=!verified;
    el('key').placeholder=secure() ? 'Authentication → Reveal key' : 'PocketPal server key';
    el('probe').hidden=connected;
    el('probe').disabled=busy||authorizing;
    el('recheck').disabled = authorizing;
    el('connect').hidden = connected;
    el('connect').disabled = busy || authorizing || !verified || !el('key').value.trim();
    el('model').disabled = busy || !connected || authorizing;
    el('authorize').disabled = busy || authorizing || !connected || (wifi && !secure()) || (secure() && !samplePassed);
    el('forget').disabled = authorizing;
    el('text').disabled = el('task').disabled = busy;
    el('sample').disabled = el('from-chat').disabled = busy || Boolean(el('text').value);
    el('run').disabled = busy || authorizing || !connected || !el('text').value.trim();
  }
  function clear() {
    sequence++;
    busy = connected = false;
    resetIdentity();
    for (const field of ['key','address','text']) el(field).value = '';
    el('model').replaceChildren(new Option('Connect to check', ''));
    el('answer').textContent = '';
    el('result').hidden = true;
    status('Disconnected. Any task already sent may finish on the phone.');
    sync();
  }
  async function send(chat) {
    if (busy || authorizing || chat !== connected || (secure() && !paired())) return;
    const id = ++sequence;
    const transport = el('transport').value;
    const config = configuration();
    if (chat) Object.assign(config, {task: el('task').value, text: el('text').value, model: el('model').value});
    busy = true;
    el('answer').textContent = '';
    el('result').hidden = true;
    status(chat ? 'Running on your iPhone…' : 'Checking the phone model…');
    sync();
    try {
      const data = await api(chat ? 'phone/chat' : 'phone/models', config);
      if (id !== sequence) return;
      if (!chat) {
        el('model').replaceChildren(...data.models.map(name => new Option(name, name)));
        connected = true;
        samplePassed=false;
        if (transport === 'usb') el('link').textContent = 'USB connected. The phone model is ready for a test.';
        status('Connected over ' + (transport === 'wifi' ? 'Wi-Fi' : 'USB') + '. Choose Try a sample, then Run on iPhone.');
      } else {
        samplePassed=true;
        el('answer').textContent = data.answer;
        el('result').hidden = false;
        // The round trip includes prompt processing. This is distinct from decoding speed.
        const rate = data.tokens && data.elapsed_ms > 0
          ? ' · ' + (data.tokens * 1000 / data.elapsed_ms).toFixed(1) + ' tok/s including prompt and transfer'
          : '';
        status('Phone reply in ' + (data.elapsed_ms / 1000).toFixed(2) + ' s' +
          (data.tokens ? ' · ' + data.tokens + ' output tokens' + rate : '') +
          (data.truncated ? ' · Output limit reached' : ''));
        el('result').scrollIntoView({block:'nearest'});
      }
    } catch (error) {
      if (id !== sequence) return;
      connected = false;
      resetIdentity();
      el('probe-status').textContent=error.message;
      el('model').replaceChildren(new Option('Connect to check', ''));
      status(error.message);
    } finally {
      if (id === sequence) { busy = false; sync(); }
    }
  }
  el('text').oninput=el('key').oninput=sync;
  el('match').onchange=()=>{el('key').value='';sync();if(paired())el('key').focus();};
  el('probe').onclick=checkServer;
  el('model').onchange=()=>{samplePassed=false; sync();};
  el('transport').onchange=el('address').oninput=el('port').oninput=()=>{resetIdentity();sync();};
  function fillTask(text) {
    if (busy || el('text').value) return;
    if (!text.trim()) return status('Write a draft in Chat first or choose Try a sample.');
    if (text.length > el('text').maxLength) return status('This draft is too long. Paste up to 12,000 characters.');
    el('text').value = text;
    el('task').value = 'ask';
    status('Review the text before choosing Run on iPhone.');
    sync();
    el('text').focus();
  }
  el('sample').onclick = () => fillTask('List the four seasons in order, starting with spring. Give one sentence about each.');
  el('from-chat').onclick = () => fillTask($('prompt').value);
  el('connect').onclick = () => send(false);
  el('run').onclick = () => send(true);
  el('provider').onchange = () => {
    const pocket = el('provider').value === 'pocketpal';
    resetIdentity();
    el('transport').value=pocket?'usb':'wifi';
    el('port').value = pocket ? '8080' : '11434';
    el('key').value = '';
    el('guide').textContent = pocket
      ? 'Set a long random API key in PocketPal Plus before starting the server. Keep web apps and network sharing off for USB.'
      : 'OnDevice → Studio home → Local API Server → Start. Under Connection, choose OpenAI to see the local address and pin.';
    sync();
  };
  el('disconnect').onclick = () => { clear(); void agent('forget'); };
  el('authorize').onclick = () => void agent('authorize');
  el('recheck').onclick = () => {
    el('link').textContent='Checking cable…';
    void agent();
  };
  el('agents').onclick = () => $('open-agents').click();
  el('forget').onclick = () => void agent('forget');
  new IntersectionObserver(entries => { if (entries.some(entry => entry.isIntersecting)) void agent(); }).observe(root);
  pollVisible(15000, () => agent(), error => status(error.message));
  el('draft').onclick = () => {
    const prompt = $('prompt'), reply = el('answer').textContent;
    if (prompt.value) return status('Your chat already has a draft. Clear it in Chat or copy the reply manually.');
    if (reply.length > prompt.maxLength) return status('This reply exceeds the chat limit. Copy a shorter selection.');
    if (!selectWorkspace('chat', {focus:false})) return;
    prompt.value = reply;
    prompt.dispatchEvent(new Event('input'));
    prompt.focus();
  };
  window.addEventListener('pagehide', clear);
  sync();
  return root;
})();
