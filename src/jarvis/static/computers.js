'use strict';

// The AI registration can have a different name from the Compute registration.
// A reservation blocks contact even when AI was enabled and Compute is paused.
function dedicatedPC(pc) {
  return pc.dedicated === true || pc.state === 'dedicated';
}
function reservationNote(pc) {
  return (pc.saved_enabled ? 'AI access is blocked.' : 'AI access is paused.') +
    ' Pausing Compute keeps this PC reserved. Release it in Compute to use it for AI.';
}
function manageReservedPC(pc) {
  if (selectWorkspace('compute') && pc.compute_id) window.computeView?.focusDevice?.(pc.compute_id);
}

// Reading registrations is local. Only Check and Enable contact a paired PC.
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
  title.append(heading, refresh);
  const status = node('p', '', 'notice');
  status.id = 'computer-status';
  status.setAttribute('role', 'status');
  const list = node('div');
  list.id = 'computer-list';
  const setup = node('details');
  setup.id = 'computer-setup';
  const steps = node('ol', undefined, 'computer-steps');
  for (const text of [
    'Open deploy/agents/README.md in your JARVIS project. Follow the worker kit guide to verify the Linux PC and choose a CPU or NVIDIA model.',
    'Install the worker on that PC. On this laptop, finish the guide to save its private key and registration together in agents.d.',
    'Select Refresh list. Check the new PC, then select Enable. In Agents, choose One remote agent and try a sample task.'
  ]) steps.append(node('li', text));
  setup.append(node('summary', 'Pair a Linux PC'), steps);
  const links = node('div', undefined, 'computer-actions');
  links.append(
    button('computers-agents', 'Open Agents', () => selectWorkspace('agents')),
    button('computers-phone', 'Set up iPhone', () => selectWorkspaceSection('settings', 'phone'))
  );
  root.append(
    title,
    node('p', 'Refresh reads saved registrations on this laptop. Check verifies a PC without sending a task. Enabled PCs can receive tasks from Agents and authorized coding clients.', 'muted'),
    status, list, setup, links
  );

  let busy = false;
  function setBusy(value) {
    busy = value;
    refresh.disabled = value;
    list.setAttribute('aria-busy', String(value));
    for (const control of list.querySelectorAll('button')) control.disabled = value;
  }

  function device(pc) {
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
    function action(id, label, operation, style) {
      const control = button(id + '-computer-' + pc.id, label, () => update(pc, operation), style);
      control.setAttribute('aria-label', label + ' ' + name);
      controls.append(control);
    }
    if (reserved) {
      info.append(node('p', reservationNote(pc), 'muted'));
      if (pc.saved_enabled) action('pause', 'Pause AI', 'disable');
      const manage = button('manage-compute-' + pc.id, 'Manage in Compute', () => manageReservedPC(pc));
      manage.setAttribute('aria-label', 'Manage in Compute ' + name);
      controls.append(manage);
    } else {
      action('check', 'Check', 'check');
      if (pc.state === 'enabled') action('pause', 'Pause', 'disable');
      else action('enable', 'Enable', 'enable', 'primary');
    }
    card.append(controls);
    return card;
  }

  async function read(message = '') {
    try {
      const {pcs, issues, limit} = await api('agents/inventory');
      const content = pcs.map(device);
      for (const issue of issues) content.push(node('p', issue, 'notice'));
      list.replaceChildren(...content);
      setup.open = setup.open || !pcs.length;
      status.textContent = message || (pcs.length
        ? pcs.length + ' of ' + limit + ' PC slots registered. Open Agents for live availability.'
        : 'No PCs registered yet. Start with the pairing guide below.');
    } catch {
      list.replaceChildren();
      status.textContent = (message ? message + ' ' : '') + 'Could not read the PC list. Select Refresh list to retry.';
    }
  }

  async function update(pc, action) {
    if (busy) return;
    setBusy(true);
    status.textContent = (action === 'disable' ? 'Pausing ' : 'Verifying ') + pc.label + '…';
    try {
      const result = await api('agents/inventory', {agent: pc.id, revision: pc.revision, action});
      const roles = result.capabilities.length ? ' Supports ' + result.capabilities.join(', ') + '.' : '';
      const message = pc.label + ' · ' + result.message + roles;
      if (action === 'check') status.textContent = message;
      else await read(message);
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
