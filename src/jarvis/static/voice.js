'use strict';

(() => {
  const dialog = $('voice-dialog');
  const status = $('voice-status');
  const choices = $('voice-choices');
  const states = {
    idle: 'Ready to chat', working: 'Working…', approval: 'Approval needed',
    done: 'Answer ready', cancelled: 'Request cancelled', error: 'Request failed'
  };
  let owner, timer, request, current, pending, saving = false;
  let secret = '', revealUntil = 0, secretTimer, blurred = false;
  const revealTime = 3 * 60 * 1000;
  const active = () => dialog.open && owner && owner === state.token && !$('shell').hidden;
  const setText = (el, text) => {
    if (el.textContent !== text) el.textContent = text;
  };

  const input = $('voice-input');
  const log = $('voice-log');
  const hear = $('voice-hear');
  const keepReady = $('voice-ready');
  const infoButton = $('voice-ready-info');
  const powerHelp = $('voice-ready-help');
  let speech = null, ready = false;
  const busy = () => ['working', 'approval'].includes(current?.state);

  function localVoice() {
    try {
      if (!window.SpeechSynthesisUtterance) return;
      const voices = window.speechSynthesis?.getVoices().filter(v => v.localService === true);
      return voices?.find(v => /^en[-_]/i.test(v.lang)) || voices?.[0];
    } catch { return undefined; }
  }

  function updateSpeech() {
    const text = $('voice-reply').textContent || current?.answer;
    hear.hidden = !(active() && text && localVoice());
    setText(hear, speech ? 'Stop reading' : 'Hear answer');
  }

  function stopReading() {
    if (!speech) return;
    speech = null;
    window.speechSynthesis.cancel();
    updateSpeech();
  }

  hear.onclick = () => {
    if (speech) return stopReading();
    const text = $('voice-reply').textContent || current?.answer;
    const voice = localVoice();
    if (!active() || !text || !voice) return updateSpeech();
    // Never fall back to a browser-selected cloud voice.
    const item = new SpeechSynthesisUtterance(text);
    item.voice = voice;
    item.lang = voice.lang;
    if (item.voice?.localService !== true) return;
    speech = item;
    item.onend = item.onerror = event => {
      if (item !== speech) return;
      speech = null;
      if (event.type === 'error') $('voice-error').textContent = 'Could not play a local voice.';
      updateSpeech();
    };
    window.speechSynthesis.speak(item);
    updateSpeech();
  };
  window.speechSynthesis?.addEventListener('voiceschanged', updateSpeech);

  function transcript(info) {
    const changed = current?.id !== info.id;
    if (changed) {
      stopReading();
      if (info.id) $('voice-reply').textContent = '';
      const history = $('voice-history');
      history.replaceChildren();
      for (const {role, content} of info.history || []) {
        if (!['user', 'assistant'].includes(role) || typeof content !== 'string') continue;
        const user = role === 'user';
        const message = node('div', undefined, 'voice-message' + (user ? ' voice-user' : ''));
        const text = node('p', content);
        text.dir = 'auto';
        message.append(node('h3', user ? 'You' : 'JARVIS'), text);
        history.append(message);
      }
    }
    log.hidden = !info.question && !$('voice-history').childElementCount;
    $('voice-turn').hidden = !info.question;
    setText($('voice-question'), info.question || '');
    $('voice-answer-block').hidden = !info.answer;
    setText($('voice-answer'), info.answer || '');
    if (changed) log.scrollTop = log.scrollHeight;
    else if (info.answer && !current?.answer) {
      const reply = $('voice-answer-block');
      log.scrollTop = reply.getBoundingClientRect().top - log.getBoundingClientRect().top + log.scrollTop;
    }
  }

  function draft() {
    const text = input.value.trim();
    $('voice-codex-note').hidden = !/^ask codex(\s|$)/i.test(text);
    $('voice-send').disabled = !ready || saving || busy() || !text || /^ask codex$/i.test(text);
  }
  input.oninput = draft;
  $('voice-codex').onclick = () => {
    if (!/^ask codex(\s|$)/i.test(input.value.trim())) {
      const text = 'Ask Codex ' + input.value.trimStart();
      if (text.length > input.maxLength) {
        $('voice-error').textContent = 'Shorten your message to make room for “Ask Codex”.';
        return;
      }
      input.value = text;
    }
    draft();
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  };
  $('voice-form').onsubmit = event => {
    event.preventDefault();
    draft();
    if (!$('voice-send').disabled) void change('voice/message', {text: input.value.trim()});
  };
  input.onkeydown = event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      $('voice-form').requestSubmit();
    }
  };
  $('voice-new').onclick = () => change('voice/message', {text:'new chat'}, true);

  // Explicit copies only. On private HTTP the Clipboard API may be unavailable.
  for (const field of ['key', 'url']) {
    const source = $('voice-' + field);
    const hint = $('voice-copy-' + field + '-status');
    $('voice-copy-' + field).onclick = async () => {
      const text = source.textContent;
      if (!active() || !text) return;
      try {
        await navigator.clipboard.writeText(text);
        if (active() && source.textContent === text) hint.textContent = 'Copied.';
      } catch {
        if (!active() || source.textContent !== text) return;
        const range = document.createRange();
        range.selectNodeContents(source);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        hint.textContent = 'Selected. Hold the text and choose Copy, or press Ctrl+C.';
      }
    };
  }

  function concealKey() {
    $('voice-copy-key-status').textContent = '';
    $('voice-key').textContent = '';
    $('voice-secret').hidden = true;
  }

  function forgetKey() {
    clearTimeout(secretTimer);
    secret = '';
    revealUntil = 0;
    concealKey();
  }

  // Shortcuts setup involves switching apps. Keep the key out of background
  // snapshots and check real elapsed time after iOS has suspended timers.
  function revealKey() {
    if (!secret) return;
    if (!active() || Date.now() >= revealUntil) return forgetKey();
    if (document.hidden || blurred) return concealKey();
    setText($('voice-key'), secret);
    $('voice-secret').hidden = false;
  }

  function reset() {
    clearTimeout(timer);
    request?.abort();
    request = owner = current = pending = null;
    saving = blurred = ready = false;
    stopReading();
    hear.hidden = log.hidden = true;
    $('voice-ready-setting').hidden = powerHelp.hidden = true;
    infoButton.setAttribute('aria-expanded', 'false');
    keepReady.checked = false;
    $('voice-history').replaceChildren();
    input.value = '';
    draft();
    controls(true);
    forgetKey();
    choices.replaceChildren();
    $('voice-copy-url').hidden = true;
    $('voice-copy-url-status').textContent = '';
    for (const id of ['url', 'question', 'answer', 'error', 'preview', 'warning', 'reply', 'key-status']) {
      $('voice-' + id).textContent = '';
    }
    for (const id of ['turn', 'approval', 'offline', 'controls', 'cancel', 'confirm']) {
      $('voice-' + id).hidden = true;
    }
    for (const item of dialog.querySelectorAll('details')) item.open = false;
    status.dataset.state = 'offline';
    status.textContent = 'Checking chat…';
  }

  function close() {
    reset();
    dialog.close();
  }

  function controls(disabled) {
    for (const btn of dialog.querySelectorAll('button:not(#voice-close):not(#voice-hide)')) {
      btn.disabled = disabled;
    }
    ready = !disabled;
    // Keep the checkbox focused during the save, including for keyboard users.
    keepReady.setAttribute('aria-disabled', String(disabled));
    $('voice-new').disabled = disabled || busy();
    draft();
  }

  function review(action) {
    // Bind each pair of buttons to the exact action shown. Don't change the
    // target of a focused Allow button if this poll sees a new action.
    if (action && pending?.id === action.id && pending?.digest === action.digest) return;
    pending = null;
    choices.replaceChildren();
    const box = $('voice-approval');
    const preview = $('voice-preview');
    box.hidden = !action;
    preview.textContent = '';
    if (!action) return;
    const { id, digest, name, arguments: args, write_review } = action;
    if (!id || !digest || !name || !args || typeof args !== 'object' ||
        (name === 'ask_codex' && (typeof args.task !== 'string' || !args.task.trim())) ||
        (name === 'write_file' && !write_review)) {
      $('voice-warning').textContent = 'Missing review details. Cancel this request and try again.';
      return;
    }
    // Keep complete arguments even for a shortened write diff. Show invisible
    // direction controls as escapes, and treat all model output as plain text.
    preview.textContent = JSON.stringify({name, arguments: args, write_review}, null, 2)
      .replace(/[\u007f-\u009f\u061c\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]/g,
        ch => '\\u' + ch.charCodeAt(0).toString(16).padStart(4, '0'));
    preview.scrollTop = 0;
    let warning = 'Allow only if the exact request below matches what you asked.';
    if (name === 'ask_codex') {
      warning = 'Send only the task below to Codex through ChatGPT? Check for private information before allowing.';
    }
    if (name === 'write_file') {
      warning += write_review.create ? ' Creates a new file.' : ' Replaces the existing file.';
      if (write_review.truncated) warning += ' Partial diff. The full proposed text is in arguments.';
    }
    if (name === 'read_page') {
      warning += ' The site sees your IP and this address.';
      if (args.url?.startsWith('http:')) warning += ' Unencrypted HTTP.';
    }
    if (action.expires_in) warning += ' Time limit: ' + action.expires_in + ' seconds.';
    $('voice-warning').textContent = warning;
    pending = action;
    for (const allow of [false, true]) {
      const button = node('button', allow ? 'Allow this action' : 'Deny', allow ? 'primary' : 'quiet');
      button.type = 'button';
      button.onclick = () => {
        if (pending === action && active()) void change('approve', {id, digest, allow});
      };
      choices.append(button);
    }
  }

  function display(info) {
    // A poll can have taken its snapshot before a deletion in another tab.
    if (deletedChats.has(info.conversation_id)) return close();
    transcript(info);
    current = info;
    $('voice-ready-setting').hidden = typeof info.keep_ready !== 'boolean';
    keepReady.checked = info.keep_ready === true;
    updateSpeech();
    const available = !!(info.available && info.url);
    setText(status, states[info.state] || 'Checking request…');
    status.dataset.state = info.state;
    setText($('voice-key-status'), !available ? 'Phone gateway needed' :
      info.enabled ? 'Voice enabled' : 'Voice is off');
    $('voice-offline').hidden = available;
    $('voice-controls').hidden = !(available || info.enabled);
    $('voice-enable').hidden = !available || info.enabled;
    $('voice-rotate').hidden = !available || !info.enabled;
    $('voice-disable').hidden = !info.enabled;
    if (!info.enabled || !available) {
      forgetKey();
      $('voice-confirm').hidden = true;
    }
    $('voice-copy-url').hidden = !available;
    if ($('voice-url').textContent !== info.url) $('voice-copy-url-status').textContent = '';
    setText($('voice-url'), info.url || 'Connect this computer to your phone first.');
    $('voice-cancel').hidden = !info.id || !['working','approval'].includes(info.state);
    review(info.state === 'approval' ? info.approval : null);
    controls(false);
  }

  // Keep requests ordered, even across closing and reopening the dialog.
  // Failure leaves the last preview read-only until a fresh GET succeeds.
  async function refresh() {
    if (!active() || document.hidden || saving || request) return;
    clearTimeout(timer);
    const check = request = new AbortController();
    const deadline = setTimeout(() => check.abort(), 8000);
    try {
      const info = await api('voice', undefined, {refresh: true, signal: check.signal});
      if (request === check && active()) display(info);
    } catch {
      if (request !== check || !active()) return;
      controls(true);
      status.dataset.state = 'error';
      status.textContent = 'Can’t check voice. Retrying…';
    } finally {
      clearTimeout(deadline);
      if (request === check) {
        request = null;
        if (active() && !document.hidden) {
          timer = setTimeout(refresh, current?.state === 'working' ? 1300 : 3200);
        }
      }
    }
  }

  async function change(path, data, fresh = false) {
    if (!active() || saving) return;
    saving = true;
    if (path !== 'voice/ready') {
      stopReading();
      $('voice-reply').textContent = '';
    }
    clearTimeout(timer);
    request?.abort();
    const write = request = new AbortController();
    const deadline = setTimeout(() => write.abort(), 10000);
    controls(true);
    $('voice-confirm').hidden = true;
    $('voice-error').textContent = '';
    if (path === 'voice/key') forgetKey();
    try {
      const result = await api(path, data, {signal: write.signal});
      if (request !== write || !active()) return;
      if (path === 'voice/ready' && result.ok !== true) throw new Error('Setting not saved');
      if (path === 'voice/message') {
        if (!fresh && input.value.trim() === data.text) input.value = '';
        $('voice-reply').textContent = result.reply || '';
        $('voice-body').scrollTop = 0;
      }
      if (path === 'voice/key' && result.key) {
        secret = result.key;
        revealUntil = Date.now() + revealTime;
        secretTimer = setTimeout(forgetKey, revealTime);
        revealKey();
        $('voice-guide').open = true;
        if (!$('voice-secret').hidden) $('voice-key').focus();
      }
      if (path === 'approve') review(null);
    } catch {
      if (request === write && active()) {
        if (path === 'voice/ready') keepReady.checked = current?.keep_ready === true;
        $('voice-error').textContent = path === 'voice/message'
          ? 'Message not confirmed. Check the chat before trying again.'
          : path === 'approve'
          ? 'Decision not confirmed. Check whether this request has expired.'
          : 'Change not confirmed. Check the current status before trying again.';
      }
    } finally {
      clearTimeout(deadline);
      if (request === write) {
        request = null;
        saving = false;
        void refresh();
      }
    }
  }

  function openVoice() {
    if (dialog.open || !state.token || $('shell').hidden) return;
    reset();
    owner = state.token;
    dialog.showModal();
    $('voice-guide').open = true;
    $('voice-body').scrollTop = 0;
    void refresh();
  }
  $('chat-voice').onclick = openVoice;

  // shell.js normalizes workspace URLs on startup. Capture only the exact
  // shortcut, then wait for both the workspace scripts and a signed-in owner.
  let launch = location.hash === '#voice';
  let initialized = document.readyState === 'complete';
  function openShortcut() {
    if (!launch || !initialized || !state.token || $('shell').hidden) return;
    launch = false;
    if (state.approval || document.querySelector('dialog:modal')) return;
    history.replaceState(history.state, '', '/#voice');
    openVoice();
  }
  document.addEventListener('DOMContentLoaded', () => {
    initialized = true;
    openShortcut();
  }, {once:true});
  window.addEventListener('jarvis-ready', () => queueMicrotask(openShortcut));
  window.addEventListener('hashchange', event => {
    launch = new URL(event.newURL).hash === '#voice';
    if (launch) openShortcut();
    else if (new URL(event.oldURL).hash === '#voice' && dialog.open) close();
  });
  openShortcut();

  keepReady.onchange = () => {
    if (!active() || !ready || saving || typeof current?.keep_ready !== 'boolean') {
      keepReady.checked = current?.keep_ready === true;
      return;
    }
    void change('voice/ready', {enabled:keepReady.checked});
  };
  infoButton.onclick = () => {
    powerHelp.hidden = !powerHelp.hidden;
    infoButton.setAttribute('aria-expanded', String(!powerHelp.hidden));
  };
  $('voice-enable').onclick = () => change('voice/key', {action:'enable'});
  $('voice-hide').onclick = forgetKey;
  $('voice-rotate').onclick = () => {
    $('voice-confirm').hidden = false;
    $('voice-keep').focus();
  };
  $('voice-keep').onclick = () => {
    $('voice-confirm').hidden = true;
    $('voice-rotate').focus();
  };
  $('voice-replace').onclick = () => change('voice/key', {action:'rotate'});
  $('voice-disable').onclick = () => change('voice/key', {action:'disable'});
  $('voice-cancel').onclick = () => {
    if (current?.id) void change('voice/cancel', {id:current.id});
  };
  $('voice-close').onclick = close;
  dialog.addEventListener('cancel', reset);
  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    reset();
    if (location.hash === '#voice') history.replaceState(history.state, '', '/');
  });
  $('lock').addEventListener('click', close, true);
  window.addEventListener('pagehide', close);
  window.addEventListener('jarvis-chat-deleted', ({detail:id}) => {
    if (!dialog.open) return;
    if (current?.conversation_id === id) return close();
    if (request && !saving) {
      request.abort();
      request = null;
      void refresh();
    }
  });
  window.addEventListener('blur', () => {
    if (!dialog.open) return;
    blurred = true;
    concealKey();
  });
  window.addEventListener('focus', () => {
    blurred = false;
    revealKey();
  });
  document.addEventListener('visibilitychange', () => {
    if (!dialog.open) return;
    if (document.hidden) { stopReading(); return concealKey(); }
    blurred = false;
    revealKey();
    void refresh();
  });
})();
