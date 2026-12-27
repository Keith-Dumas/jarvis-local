'use strict';

// The AI registration can have a different name from the Compute registration.
// A reservation blocks contact even when AI was enabled and Compute is paused.
function dedicatedPC(pc) {
  return pc.dedicated === true || pc.state === 'dedicated';
}
function reservationNote(pc) {
  return (pc.saved_enabled ? 'AI access is blocked.' : 'AI access is paused.') +
    ' Pausing Compute keeps this PC reserved. Paired PCs can switch back with Load AI in PC roles.';
}
function aiSwitchLabel(pc, enabled, paused = false) {
  if (paused && enabled) return 'Pause AI';
  return pc.power === 'managed' ? (enabled ? 'Stop AI' : 'Start AI') : (enabled ? 'Pause' : 'Enable');
}
function stopPending(pc) {
  return pc.power === 'managed' && pc.stop_pending === true;
}
function pcProgress(pc, operation, paused = false) {
  if (operation === 'check') return 'Checking ' + pc.label + '…';
  if (operation === 'disable') return (pc.power === 'managed' && !paused ? 'Stopping AI on ' : 'Pausing ') + pc.label + '…';
  return pc.power === 'managed' ? 'Starting and checking AI on ' + pc.label + '. This can take a minute.' :
    'Verifying ' + pc.label + '…';
}
// A start can outlive the dialog that issued it. Re-opening PC roles should
// show that progress instead of presenting a second start or a retry stop.
const pcActions = new Map();
// The inventory is local. A saved "enabled" flag is not an online check.
// Keep only the outcome of an explicit check in this tab, even if the owner
// closed the picker while waiting. Never carry it to a different registration.
const pcChecks = new Map();
window.addEventListener('pagehide', () => pcChecks.clear());
$('lock').addEventListener('click', () => pcChecks.clear(), true);
function lastPCCheck(pc) {
  const result = pcChecks.get(pc.id);
  return pc.revision && result?.revision === pc.revision ? result : null;
}
function showPCCheck(container, pc) {
  const result = lastPCCheck(pc);
  if (!result) return;
  const time = result.at.toLocaleString(undefined, {dateStyle:'short', timeStyle:'short'});
  const line = node('p', (result.ok ? 'Last check passed' : 'Last check failed') + ' · ' + time,
    result.ok ? 'muted' : 'conflict');
  if (!result.ok) line.append(node('br'), node('span', 'Make sure this PC is awake, connected and running its AI worker.'));
  container.append(line);
}
async function runPCChange(id, message, send) {
  if (pcActions.has(id)) throw Error('A change on this PC is still in progress.');
  pcChecks.delete(id);
  const request = send();
  pcActions.set(id, {message, request});
  try { return await request; }
  finally { pcActions.delete(id); }
}
function pcAction(pc, operation, paused = false) {
  const owner = state.token;
  return runPCChange(pc.id, pcProgress(pc, operation, paused), async () => {
    let ok = false;
    try {
      const result = await api('agents/inventory', {agent: pc.id, revision: pc.revision, action: operation});
      ok = true;
      return result;
    } finally {
      if (operation === 'check' && pc.revision && state.token === owner && !$('shell').hidden) {
        pcChecks.set(pc.id, {revision: pc.revision, at: new Date(), ok});
      }
    }
  });
}
const pcServerNote = 'Starting or stopping AI leaves separate server utilities available.';
const pcResumeHint = 'Choose Security → This PC → Resume remote AI, then refresh.';
const pcStopHint = 'The last stop was not confirmed. The model may still be running.';

// Open only on request. Keep the calling screen, any modal and its drafts in
// place. The picker never holds chat text or chooses a recipient for a draft.
function openComputerRoles(onReturn, only = '', request = null) {
  if (!state.token || $('shell').hidden || state.approval || $('pc-roles')) return;
  cancelSelectionLoad();
  const owner = state.token;
  const triggerId = document.activeElement?.id;
  const dialog = node('dialog'), title = node('h2', 'PC roles');
  dialog.id = 'pc-roles'; title.id = 'pc-roles-title';
  dialog.setAttribute('aria-labelledby', title.id);
  const head = node('div', undefined, 'computer-title');
  const controls = node('div', undefined, 'computer-actions');
  const status = node('p', '', 'muted'), list = node('div');
  status.id = 'pc-role-status'; status.setAttribute('role', 'status');
  list.id = 'pc-role-list';
  function button(text, fn, cls = 'quiet') {
    const b = node('button', text, cls);
    b.type = 'button'; b.onclick = fn;
    return b;
  }
  const done = button('Done', () => dialog.close(), 'primary');
  const reload = button('Refresh', () => {
    changed = true;
    dialog.dispatchEvent(new Event('pc-refresh'));
    void read();
  });
  const add = button('Add PC', () => window.addPC.open());
  add.id = 'pc-role-add'; add.setAttribute('aria-haspopup', 'dialog');
  const hardware = button('Live hardware', () => {
    if (!ready()) return;
    dialog.close();
    window.computeView.openHardware();
  });
  if (!only && !request) controls.append(hardware);
  controls.append(add, reload);
  head.append(title, controls, done);
  dialog.append(head, status, list);
  // Keep live readings beside a chat, including one generating a reply.
  if (!only && !request && (state.busy || document.querySelector('dialog:modal') ||
      ['chat','agents'].includes($('shell').dataset.view))) {
    window.computeView.hardwarePreview(dialog, hardware);
  }
  document.body.append(dialog);
  let busy = false, changed = false, writing = false, leaving = false;
  const signedIn = () => owner === state.token && !$('shell').hidden && !leaving;
  const open = () => signedIn() && dialog.open;
  const ready = () => open() && !busy && !document.hidden && !state.approval;
  async function returnToCaller() {
    if (!signedIn() || !changed || writing) return;
    changed = false;
    await onReturn?.();
    // A roster refresh can replace the initiating button or briefly disable
    // it. Restore focus only if the operator has not moved on.
    if (triggerId && signedIn() && document.activeElement === document.body) {
      $(triggerId)?.focus({preventScroll: true});
    }
  }
  function note(text, error = false) {
    status.textContent = text;
    status.classList.toggle('conflict', error);
  }
  function lock(value) {
    busy = reload.disabled = add.disabled = hardware.disabled = value;
    list.setAttribute('aria-busy', String(value));
    if (value) list.replaceChildren();
  }
  function begin(message) {
    changed = writing = true;
    controls.hidden = false;
    title.textContent = 'PC roles';
    lock(true);
    note(message + ' You can close this window while it finishes.');
    done.focus();
    dialog.scrollTop = 0;
  }
  function finish(message, error = false) {
    writing = false;
    if (!signedIn()) return;
    if (!open()) { returnToCaller(); return; }
    lock(false);
    void read(message, error);
  }
  const inline = {ready, begin, finish};
  async function update(pc, operation, paused = false) {
    if (!ready()) return;
    begin(pcProgress(pc, operation, paused));
    try {
      const result = await pcAction(pc, operation, paused);
      finish(pc.label + ' · ' + result.message);
    } catch (error) {
      // A failed request might still have changed the registration. Read
      // it back and require a new deliberate action. Never retry a POST.
      finish(pc.label + ' · ' + (error.message || 'Could not verify this PC.'), true);
    }
  }
  // Compute enrollment and AI enrollment are independent. A Compute-only
  // registration can be paused without creating, selecting or starting an AI.
  function computeCard(device) {
    const item = node('article');
    item.dataset.compute = device.id;
    const label = device.label || device.id;
    const monitoring = device.monitor_only === true;
    const permission = monitoring ? 'monitoring' : 'Compute';
    const statusOf = d => monitoring ? d.monitor_state : d.state;
    const expired = d => statusOf(d) === 'expired' ||
      (monitoring ? d.monitor_expires : d.expires) * 1000 <= Date.now();
    const resume = statusOf(device) === 'disabled';
    item.append(node('h3', label));
    const access = window.computeView.monitorAccess(device);
    item.append(node('p', monitoring ? 'Monitoring only' : 'Compute registration · ' + device.id, 'muted'));
    if (access) item.append(node('p', access, 'muted'));
    if (expired(device)) {
      item.append(node('p', monitoring ? 'Renew monitoring to see new readings.' :
        'Expired. Renew this Compute registration before using it.', 'conflict'));
    } else if (device.role_error || device.switch_role) {
      item.append(node('p', device.role_error || 'Linked AI registration unavailable. Refresh the PC list.', 'conflict'));
    } else if (device.busy) {
      item.append(node('p', 'Busy. Finish the current job before changing this PC.'));
    } else {
      const action = resume ? 'resume' : 'pause';
      const hint = monitoring ? (resume ? 'Paused. Resume to check hardware again.' :
        'Pause to stop checking this PC.') : (resume ?
        'Paused. Resuming this PC starts no job and keeps the global stop unchanged.' :
        'Enabled for Compute. Pausing blocks new jobs on this PC.');
      item.append(node('p', hint));
      const change = button((resume ? 'Resume ' : 'Pause ') + permission, async () => {
        if (!ready() || !change.isConnected) return;
        begin((resume ? 'Resuming ' : 'Pausing ') + label + '…');
        try {
          // A registration can change while the dialog is open. Reject a
          // changed, busy or newly linked PC before using the pause endpoint.
          const snapshot = await api('compute/role');
          const target = snapshot.devices?.find(d => d.kind === 'pc' && d.id === device.id);
          if (!signedIn()) return;
          if (!target || !!target.monitor_only !== monitoring || target.label !== device.label ||
              target.expires !== device.expires || target.monitor_expires !== device.monitor_expires ||
              target.busy || target.switch_role || target.role_error || expired(target) ||
              (statusOf(target) === 'disabled') !== resume) {
            throw Error('PC changed or busy. Review its current settings before trying again.');
          }
          const response = await api('compute', {action: monitoring ? action + '-monitor' : action, device: device.id});
          const after = response.devices?.find(d => d.kind === 'pc' && d.id === device.id);
          if (!after || !!after.monitor_only !== monitoring || expired(after) ||
              (statusOf(after) === 'disabled') === resume) {
            throw Error('Could not confirm this change. Check the current state.');
          }
          finish(label + ' · ' + permission + (resume ? ' enabled.' : ' paused.'));
        } catch (error) {
          finish(error.message || 'Could not update this worker.', true);
        } finally {
          if (signedIn() && $('shell').dataset.view === 'compute') window.computeView.refresh();
        }
      });
      item.append(change);
    }
    return item;
  }
  function card(pc, device, paused) {
    const item = node('article');
    item.dataset.agent = pc.id;
    const reserved = dedicatedPC(pc);
    const enabled = pc.state === 'enabled';
    const role = device?.switch_role;
    const expired = pc.state === 'expired' || device?.state === 'expired';
    const label = expired ? 'Expired' : role?.mode === 'pending' ? 'Switch pending' :
      reserved ? 'Reserved for Compute' : enabled ? 'AI enabled' : 'AI paused';
    const heading = node('h3', pc.label);
    if (pc.id !== pc.label) heading.append(node('small', pc.id, 'muted'));
    const pending = pcActions.get(pc.id);
    if (pending) {
      item.append(heading, node('p', pending.message));
      const refresh = () => { if (open() && item.isConnected) void read(); };
      pending.request.then(refresh, refresh);
      return item;
    }
    item.append(heading, node('p', label + ' · ' + pc.model, 'muted'));
    const access = device && window.computeView.monitorAccess(device);
    if (access) item.append(node('p', access, 'muted'));
    if (expired) {
      item.append(node('p', 'Renew this registration before using the PC.'));
      return item;
    }
    if (pc.busy) {
      item.append(node('p', 'Busy. Finish this PC’s active task before changing it.'));
      return item;
    }
    if (!reserved) showPCCheck(item, pc);
    if (pc.power === 'managed') item.append(node('p', pcServerNote, 'muted'));
    if (pc.power === 'unavailable') item.append(node('p', 'Check the PC power setup to start or stop this model.', 'conflict'));
    if (role?.mode === 'ai') item.append(node('p', 'Pause blocks new tasks. Unload AI frees the model memory and switches this PC to Compute.', 'muted'));
    if (stopPending(pc)) item.append(node('p', pcStopHint, 'conflict'));
    if (device && (role || device.role_error || device.dedicated)) {
      // A direct power request is a shortcut to review, never to execution.
      // Re-read both registrations and only preselect the requested pairing.
      const match = request && request.id === pc.id && request.revision === pc.revision &&
        request.compute_id === device.id && role?.agent === pc.id && !device.busy && !role.busy;
      const target = match && (request.target === 'ai' || role.mode !== 'compute') ? request.target : '';
      window.computeView.roleControls(item, device, {...inline, paused, target, cancel: target ? () => dialog.close() : null});
      if (target && item.querySelector('.compute-actions[hidden]')) return item;
    } else if (reserved) {
      item.append(node('p', 'This PC is reserved. Check the role setup in COMPUTE.md.', 'muted'));
    }
    if (!reserved && !device?.role_error && !device?.busy && !role?.busy &&
        (!role || role.mode === 'ai') && ['enabled', 'paused'].includes(pc.state)) {
      const actions = node('div', undefined, 'computer-actions');
      if (!paused) actions.append(button(lastPCCheck(pc)?.ok === false ? 'Retry check' : 'Check', () => update(pc, 'check')));
      if (!paused || enabled) {
        actions.append(button(aiSwitchLabel(pc, enabled, paused),
          () => update(pc, enabled ? 'disable' : 'enable', paused), enabled ? 'quiet' : 'primary'));
      }
      if (!enabled && stopPending(pc)) {
        const retry = button('Retry stop', () => update(pc, 'disable'));
        retry.disabled = paused;
        actions.append(retry);
      }
      if (actions.childElementCount) item.append(actions);
    }
    return item;
  }
  async function read(message = '', error = false) {
    if (!open() || busy) return;
    lock(true);
    note(message || 'Reading PC registrations and roles…', error);
    try {
      const [inventory, data] = await Promise.all([
        api('agents/inventory'), api('compute/role').catch(() => null)
      ]);
      if (!open()) return;
      const pcs = inventory.pcs.filter(pc => !only || only === pc.id);
      const devices = Array.isArray(data?.devices) ? data.devices : [];
      const paused = inventory.remote_paused === true || data?.remote_paused === true;
      if (paused) list.append(node('p', 'Remote AI is paused. ' + pcResumeHint, 'conflict'));
      const linked = new Set();
      for (const pc of pcs) {
        // Never infer the Compute identity from the AI label or its ID.
        const device = devices.find(d => !d?.monitor_only && d?.switch_role?.agent === pc.id &&
          (!pc.compute_id || pc.compute_id === d.id)) ||
          devices.find(d => !d?.monitor_only && pc.compute_id && d?.id === pc.compute_id && !d.switch_role);
        if (device) linked.add(device.id);
        list.append(card(pc, device, paused));
      }
      if (!only) {
        for (const device of devices) {
          if (device?.kind === 'pc' && device.id && !linked.has(device.id)) list.append(computeCard(device));
        }
      }
      if (!list.querySelector('article')) list.append(node('p', only ? 'This registration changed. Refresh the PC list.' :
        'No AI PCs registered. Choose Add PC to connect a Linux computer.'));
      if (!data) list.append(node('p', 'Compute status unavailable. Refresh to try again.', 'conflict'));
      for (const issue of inventory.issues || []) list.append(node('p', issue, 'muted'));
      if (request) {
        const reviewing = !!list.querySelector('.compute-actions[hidden]');
        if (reviewing) {
          title.textContent = request.target === 'ai' ? 'Load AI' : 'Unload AI';
          controls.hidden = true;
        }
        note(reviewing ? 'Check the PC and model before confirming.' :
          'This change is unavailable. Review the current PC status.', !reviewing);
      } else note(message || 'Refresh reads saved settings. Choose Check to test a PC without sending a task.', error);
    } catch {
      if (open()) note((message ? message + ' ' : '') + 'Could not read the PC list. Refresh to retry.', true);
    } finally {
      request = null;
      if (open()) lock(false);
    }
  }
  function added(event) { changed = true; only = ''; void read(event.detail?.paired ? 'PC added.' : 'PC list updated.'); }
  function leave() { leaving = true; if (dialog.open) dialog.close(); }
  dialog.onclose = () => {
    window.removeEventListener('jarvis-pc-added', added);
    window.removeEventListener('pagehide', leave);
    $('lock').removeEventListener('click', leave, true);
    dialog.remove();
    returnToCaller();
  };
  window.addEventListener('jarvis-pc-added', added);
  window.addEventListener('pagehide', leave);
  $('lock').addEventListener('click', leave, true);
  dialog.showModal();
  if (!only) window.pcLaptop?.(dialog, list);
  void read();
}

function requestPCPower(pc, target, onReturn) {
  if (!pc?.id || !pc.compute_id || !pc.revision || !['ai','compute'].includes(target)) return;
  openComputerRoles(onReturn, pc.id, {id:pc.id, revision:pc.revision, compute_id:pc.compute_id, target});
}

// Only show power for a verified service grant or a current AI/Compute pair.
// An ordinary Enable / Pause registration never claims to release model RAM.
function pcPowerButton(pc, prefix, onReturn, report) {
  if (!pc?.id || !pc.revision || pc.reason === 'Expired') return null;
  const pair = pc.compute_id && Number.isFinite(pc.switch_expires) && pc.switch_expires*1000 > Date.now();
  if (!pair && pc.power !== 'managed') return null;
  const load = !pc.enabled || pair && !pc.online;
  const label = load ? 'Load AI' : 'Unload AI';
  const button = node('button', label, 'quiet pc-direct-power');
  button.type = 'button';
  button.id = prefix + '-power-' + pc.id;
  button.setAttribute('aria-label', label + ' · ' + pc.label);
  button.title = pair ? (load ? 'Switch this PC to AI' : 'Switch this PC to Compute. No job starts.') : pcServerNote;
  if (pair) button.setAttribute('aria-haspopup', 'dialog');
  button.disabled = !!pc.busy;
  const pending = pcActions.get(pc.id);
  if (pending) {
    button.disabled = true;
    button.textContent = 'Checking…';
    const refresh = () => { if (button.isConnected) void onReturn(); };
    pending.request.then(refresh, refresh);
  }
  button.onclick = async () => {
    if (!button.isConnected || button.disabled || !state.token || state.approval || $('shell').hidden) return;
    if (pair) { requestPCPower(pc, load ? 'ai' : 'compute', onReturn); return; }
    const operation = load ? 'enable' : 'disable', owner = state.token;
    button.disabled = true;
    button.textContent = load ? 'Loading…' : 'Unloading…';
    let failure = '';
    try {
      const request = pcAction(pc, operation);
      report(pcProgress(pc, operation));
      await request;
    }
    catch (e) { failure = e.message || 'Could not confirm model status.'; }
    if (owner !== state.token || $('shell').hidden || !button.isConnected) return;
    await onReturn();
    if (failure && owner === state.token && !$('shell').hidden) report(failure, true);
  };
  return button;
}

// Listing registrations stays local. Service and role actions are explicit.
const computerPanel = node('section', undefined, 'overview-card');
const loadComputerList = (() => {
  const root = computerPanel;
  root.id = 'computer-panel';
  root.setAttribute('aria-labelledby', 'computer-heading');

  function button(id, text, action, style = 'quiet') {
    const control = node('button', text, style);
    control.id = id;
    control.type = 'button';
    control.onclick = action;
    return control;
  }

  const title = node('div', undefined, 'computer-title');
  const heading = node('h2', 'Computers');
  heading.id = 'computer-heading';
  const refresh = button('refresh-computers', 'Refresh list', () => refreshComputers());
  const add = button('computer-add', 'Add PC', () => window.addPC.open(), 'primary');
  add.setAttribute('aria-haspopup', 'dialog');
  title.append(heading, refresh, add);
  const status = node('p', '', 'notice');
  status.id = 'computer-status';
  status.setAttribute('role', 'status');
  const list = node('div');
  list.id = 'computer-list';
  const setup = node('details');
  setup.id = 'computer-setup';
  const steps = node('ol', undefined, 'computer-steps');
  for (const text of [
    'Choose Add PC and select the job. For AI, choose the model installed on your other Linux PC.',
    'Download the kit, extract it on that PC and follow the setup steps. Compare the keys before connecting.',
    'Bring back jarvis-pair.json and choose Connect and test. Each kit allows one job. Switching between AI and Compute requires separate setup.'
  ]) steps.append(node('li', text));
  setup.append(node('summary', 'Pair a Linux PC'), steps);
  const links = node('div', undefined, 'computer-actions');
  links.append(
    button('computers-agents', 'Open Agents', () => selectWorkspace('agents')),
    button('computers-phone', 'Set up iPhone', () => selectWorkspaceSection('settings', 'phone'))
  );
  root.append(
    title,
    node('p', 'Refresh reads local registrations. Check verifies a PC without sending a task. Use PC roles to switch supported PCs between AI and Compute.', 'muted'),
    status, list, setup, links
  );

  let busy = false;
  function setBusy(value) {
    busy = value;
    refresh.disabled = value;
    list.setAttribute('aria-busy', String(value));
    for (const control of list.querySelectorAll('button')) control.disabled = value || control.dataset.blocked === 'true';
  }

  function device(pc, paused) {
    const card = node('article', undefined, 'computer-device');
    const reserved = dedicatedPC(pc) && pc.state !== 'expired';
    card.dataset.state = reserved ? 'dedicated' : pc.state;
    const info = node('div', undefined, 'computer-info');
    const stateLabel = reserved ? 'Reserved for Compute' :
      {enabled:'Enabled', paused:'Paused', expired:'Expired'}[pc.state];
    const expiry = new Date(pc.expires_at).toLocaleString(undefined, {dateStyle:'medium', timeStyle:'short'});
    const name = pc.label === pc.id ? pc.label : pc.label + ' · ' + pc.id;
    info.append(
      node('h3', name),
      node('p', stateLabel + ' · ' + pc.model),
      node('p', (pc.state === 'expired' ? 'Expired ' : 'Expires ') + expiry, 'muted')
    );
    card.append(info);
    if (pc.state === 'expired') {
      info.append(node('p', 'Renew this registration with the worker kit to use this PC again.', 'muted'));
      return card;
    }
    const controls = node('div', undefined, 'computer-actions');
    function action(id, label, operation, style, blocked = false) {
      const control = button(id + '-computer-' + pc.id, label, () => update(pc, operation, paused), style);
      control.setAttribute('aria-label', label + ' ' + name);
      if (blocked) { control.dataset.blocked = 'true'; control.disabled = true; }
      controls.append(control);
    }
    if (reserved) {
      info.append(node('p', reservationNote(pc), 'muted'));
      if (pc.saved_enabled) action('pause', 'Pause AI', 'disable');
    } else {
      showPCCheck(info, pc);
      if (pc.power === 'managed') info.append(node('p', pcServerNote, 'muted'));
      if (!paused) action('check', lastPCCheck(pc)?.ok === false ? 'Retry check' : 'Check', 'check');
      if (pc.state === 'enabled') action('pause', aiSwitchLabel(pc, true, paused), 'disable');
      else {
        if (!paused) action('enable', aiSwitchLabel(pc, false), 'enable', 'primary');
        if (stopPending(pc)) {
          info.append(node('p', pcStopHint, 'conflict'));
          action('retry-stop', 'Retry stop', 'disable', 'quiet', paused);
        }
      }
    }
    if (pc.compute_id && Number.isFinite(pc.switch_expires) && pc.switch_expires * 1000 > Date.now() &&
        !pc.busy && pc.revision && !(paused && reserved)) {
      const command = reserved ? 'Load AI' : 'Unload AI';
      const power = button('power-computer-' + pc.id, command,
        () => requestPCPower(pc, reserved ? 'ai' : 'compute', refreshComputers));
      power.setAttribute('aria-label', command + ' · ' + name);
      power.setAttribute('aria-haspopup', 'dialog');
      controls.append(power);
    }
    const manage = button('manage-compute-' + pc.id, 'PC roles',
      () => openComputerRoles(refreshComputers, pc.id));
    manage.setAttribute('aria-label', 'PC roles · ' + name);
    manage.setAttribute('aria-haspopup', 'dialog');
    controls.append(manage);
    card.append(controls);
    return card;
  }

  async function read(message = '') {
    try {
      const {pcs, issues, limit, remote_paused:paused = false} = await api('agents/inventory');
      const content = pcs.map(pc => device(pc, paused));
      if (paused) content.unshift(node('p', 'Remote AI is paused. ' + pcResumeHint, 'notice'));
      for (const issue of issues) content.push(node('p', issue, 'notice'));
      list.replaceChildren(...content);
      setup.open = setup.open || !pcs.length;
      status.textContent = message || (pcs.length
        ? pcs.length + ' of ' + limit + ' PC slots registered. Open Agents for live availability.'
        : 'No PCs registered yet. Choose Add PC or use the manual guide below.');
    } catch {
      list.replaceChildren();
      status.textContent = (message ? message + ' ' : '') + 'Could not read the PC list. Select Refresh list to retry.';
    }
  }

  async function update(pc, action, paused) {
    if (busy) return;
    setBusy(true);
    status.textContent = pcProgress(pc, action, paused);
    try {
      const result = await pcAction(pc, action, paused);
      const roles = result.capabilities?.length ? ' Supports ' + result.capabilities.join(', ') + '.' : '';
      const message = pc.label + ' · ' + result.message + roles;
      await read(message);
    } catch (error) {
      // A stale registration or a lost response can change what actions are safe to offer.
      await read(pc.label + ' · ' + error.message);
    } finally {
      setBusy(false);
      if (document.activeElement === document.body && root.getClientRects().length) {
        (root.querySelector('#check-computer-' + pc.id) || refresh).focus({preventScroll:true});
      }
    }
  }

  return async function load() {
    if (busy) return;
    setBusy(true);
    status.textContent = 'Reading saved PCs…';
    try {
      await read();
    } finally {
      setBusy(false);
    }
  };
})();

async function refreshComputers() {
  await loadComputerList();
}
window.addEventListener('jarvis-pc-added', () => {
  if (!$('pc-roles') && computerPanel.getClientRects().length) void refreshComputers();
});
