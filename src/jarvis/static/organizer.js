'use strict';

const inboxOrganizer = (() => {
  const panel = node('div', undefined, 'inbox-organizer');
  // Only this fixed layout is HTML. Every filename, archive entry and server value uses textContent.
  panel.innerHTML = `
    <header class="organizer-header"><div><h3>Inbox organizer</h3><code data-field="inbox"></code></div>
      <button type="button" class="quiet" data-act="refresh">Refresh inbox</button></header>
    <p class="muted">New imports skip loose images and images inside archives. Message text and existing records stay available.</p>
    <div class="organizer-progress"><strong data-field="watch"></strong>
      <span data-field="progress" role="status"></span><progress data-field="bar" hidden aria-label="Ingestion progress"></progress></div>
    <p data-field="notice" class="organizer-notice" role="status"></p>
    <section class="organizer-card" aria-label="Bulk inbox sorting">
      <h4>Sort files in bulk</h4>
      <div class="organizer-actions"><button type="button" class="quiet" data-act="batch-preview">Preview inbox sorting</button>
        <label>Saved preview <select data-field="batch-plans"><option value="">No previews yet</option></select></label></div>
      <p data-field="batch-progress" role="status"></p>
      <div data-field="batch-actions" class="organizer-actions"></div>
      <div data-field="batch-items" class="organizer-list"></div>
      <div data-field="batch-pages" class="organizer-actions"></div>
    </section>
    <div class="organizer-columns">
      <section class="organizer-card"><h4>Inbox files</h4>
        <div class="organizer-location"><button class="quiet" data-act="up">Parent folder</button><code data-field="directory">.</code></div>
        <div data-field="files" class="organizer-list"></div><div data-field="browse-pages" class="organizer-actions"></div></section>
      <section class="organizer-preview organizer-card" aria-label="File preview"><h4>File preview</h4>
        <div data-field="preview"><p class="muted">Select a file to inspect its type, fingerprint and proposed destination.</p></div></section>
    </div>
    <section class="organizer-card"><h4>File manifest</h4>
      <form data-form="search" class="organizer-search"><label class="sr-only" for="organizer-query">Search file manifest</label>
        <input id="organizer-query" type="search" maxlength="500" placeholder="Search imported files…"><button class="quiet">Search manifest</button></form>
      <div data-field="manifest" class="organizer-list"></div><div data-field="manifest-pages" class="organizer-actions"></div></section>
    <details class="organizer-card"><summary>Move history &amp; undo</summary><div data-field="history" class="organizer-list"></div></details>
    <details class="organizer-card"><summary>Background processing</summary>
      <form data-form="limits" class="organizer-limits"><label>Check inbox every (seconds)<input name="poll_seconds" type="number" min="1" max="3600" step="1" required></label>
        <label>Files per check<input name="files_per_poll" type="number" min="1" max="100" step="1" required></label>
        <label>Automatic moves<select name="auto_sort_scope">
          <option value="off">Off · ingest only</option>
          <option value="new">New arrivals only</option>
          <option value="all">Entire inbox</option>
        </select></label>
        <p class="muted">New arrivals keeps existing inbox paths in place. Automatic moves use file classification and are reversible.</p>
        <button class="quiet">Save limits</button></form></details>`;
  const field = name => panel.querySelector('[data-field="' + name + '"]');
  const action = name => panel.querySelector('[data-act="' + name + '"]');
  const form = name => panel.querySelector('[data-form="' + name + '"]');
  const notify = message => { field('notice').textContent = message; };
  let directory = '.', fileOffset = 0, query = '', manifestOffset = 0;
  let discoverRequest = 0, manifestRequest = 0, previewRequest = 0, stateRequest = 0;
  let limitsDirty = false, lastHistory = '', lastJob = '', previewed = null;
  let batchId = null, batchOffset = 0, batchRequest = 0, batchActive = false, batchSignature = '';
  const pageSize = 20;
  const call = (name, body) => api('organizer/' + name, body);
  const button = (label, handler) => {
    const el = node('button', label, 'quiet');
    el.type = 'button';
    el.onclick = async () => {
      el.disabled = true;
      try { await handler(); } catch (error) { notify(error.message); } finally { el.disabled = false; }
    };
    return el;
  };

  function pages(target, offset, more, load) {
    target.replaceChildren();
    if (!offset && !more) return;
    const back = button('Previous', () => load(offset - pageSize));
    const next = button('Next', () => load(offset + pageSize));
    back.disabled = offset === 0; next.disabled = !more;
    target.append(back, node('span', 'Page ' + (1 + Math.floor(offset / pageSize)), 'muted'), next);
  }

  function row(title, detail, control) {
    const item = node('div', undefined, 'organizer-row');
    const text = node('div');
    text.append(node('strong', title), node('small', detail, 'muted'));
    item.append(text);
    if (control) item.append(control);
    return item;
  }

  function coverageControl(path) {
    const box = node('div');
    const result = node('div');
    const load = button('Check archive contents', async () => {
      result.replaceChildren(node('p', 'Reading indexed archive records…', 'muted'));
      try {
        const data = await call('coverage?' + new URLSearchParams({path}));
        const label = {
          owner: 'Owner alias or ChatGPT user role',
          'other-or-unverified': 'Other or unverified sender',
          'non-message': 'Non-message record',
        };
        result.replaceChildren(node('p', data.category + ' · ' + data.status +
          (data.warnings ? ' · ' + data.warnings + ' import warnings' : '')));
        const list = node('ul');
        for (const item of data.counts) {
          list.append(node('li', Number(item.count).toLocaleString() + ' · ' +
            [item.platform, item.kind, label[item.sender] || item.sender].join(' · ')));
        }
        if (list.children.length) result.append(list);
        else result.append(node('p', 'No indexed records were found for this archive.', 'muted'));
        for (const reference of data.references) {
          const link = node('a', reference.title);
          link.href = reference.url;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          const line = node('p');
          line.append(link);
          result.append(line);
        }
      } catch (error) {
        result.replaceChildren(node('p', error.message));
      }
    });
    box.append(load, result);
    return box;
  }

  function resetPreview() {
    previewRequest++;
    previewed = null;
    field('preview').replaceChildren(node('p', 'Select a file to inspect its type, fingerprint and proposed destination.', 'muted'));
  }

  async function discover(path = directory, offset = fileOffset) {
    const request = ++discoverRequest;
    const data = await call('discover?' + new URLSearchParams({path, offset, limit: pageSize}));
    if (request !== discoverRequest) return;
    if (directory !== path || offset !== fileOffset) resetPreview();
    directory = data.path; fileOffset = offset;
    field('directory').textContent = directory === '.' ? 'Inbox' : directory;
    action('up').disabled = directory === '.';
    const list = field('files');
    list.replaceChildren();
    for (const item of data.items) {
      const folder = item.type === 'directory';
      const label = item.path.split('/').pop();
      const control = button(folder ? 'Open' : 'Preview', () => folder ? discover(item.path, 0) : preview(item.path));
      control.setAttribute('aria-label', (folder ? 'Open ' : 'Preview ') + label);
      list.append(row(label, folder ? 'Folder' : 'File', control));
    }
    if (!data.items.length) list.append(node('p', 'This folder is empty.', 'muted'));
    pages(field('browse-pages'), offset, data.has_more, next => discover(directory, next));
  }

  async function preview(path) {
    const request = ++previewRequest;
    previewed = null;
    const target = field('preview');
    target.replaceChildren(node('p', 'Inspecting ' + path + '…', 'muted'));
    let data;
    try { data = await call('preview', {path}); }
    catch (error) { if (request === previewRequest) target.replaceChildren(node('p', error.message)); return; }
    if (request !== previewRequest) return;
    previewed = data;
    const facts = node('dl', undefined, 'organizer-facts');
    const fact = (label, value) => facts.append(node('dt', label), node('dd', value));
    fact('File', data.path);
    fact('Classification', data.category);
    fact('Size', Number(data.size).toLocaleString() + ' bytes');
    fact('SHA-256', data.sha256);
    fact('Import status', data.duplicate ? 'Already in the library' : 'New to the library');
    fact('Move to', data.destination || 'No move available');
    target.replaceChildren(facts);
    if (!data.can_move) {
      let reason = 'The proposed destination is unavailable.';
      if (data.path === data.destination) reason = 'Already in its sorted folder.';
      else if (!data.archive_scan_complete && !data.archive_validated) reason = 'Archive inspection reached its limit. The move is unavailable.';
      target.append(node('p', reason, 'muted'));
    }
    if (Number.isInteger(data.archive_members)) {
      const details = node('details');
      details.append(node('summary', data.archive_members.toLocaleString() + ' archive entries'));
      for (const member of data.sample_members || []) details.append(node('code', member));
      target.append(details);
    }
    if (Number.isInteger(data.archive_members) || /\.(zip|tar|tgz|tar\.gz|tar\.bz2|tar\.xz)$/i.test(path)) {
      target.append(coverageControl(path));
    }
    const actions = node('div', undefined, 'organizer-actions');
    const move = button('Move file', () => apply(data, 'move', actions));
    const ingest = button(data.duplicate && !data.in_manifest ? 'Index file location' : 'Ingest file', () => apply(data, 'ingest', actions));
    move.disabled = !data.can_move;
    ingest.disabled = !!data.in_manifest;
    actions.append(move, ingest);
    target.append(actions);
  }

  async function apply(review, operation, actions) {
    const wasDisabled = [...actions.children].map(el => el.disabled);
    for (const el of actions.children) el.disabled = true;
    try {
      const result = await call(operation, {path: review.path, sha256: review.sha256});
      if (previewed === review) resetPreview();
      notify(operation === 'move' ? 'Moved to ' + result.destination : 'Queued for ingestion: ' + review.path);
      await open();
    } catch (error) {
      for (const [i, el] of [...actions.children].entries()) el.disabled = wasDisabled[i];
      throw error;
    }
  }

  async function manifest(search = query, offset = manifestOffset) {
    const request = ++manifestRequest;
    const data = await call('manifest?' + new URLSearchParams({query: search, offset, limit: pageSize}));
    if (request !== manifestRequest) return;
    query = search; manifestOffset = offset;
    const list = field('manifest');
    list.replaceChildren();
    for (const item of data.items) {
      const details = node('details');
      details.append(node('summary', item.path || item.filename),
        node('small', [item.category, item.status, Number(item.size).toLocaleString() + ' bytes'].join(' · ')),
        node('code', item.sha256));
      if (/\.(zip|tar|tgz|tar\.gz|tar\.bz2|tar\.xz)$/i.test(item.path)) {
        details.append(coverageControl(item.path));
      }
      list.append(details);
    }
    if (!data.items.length) list.append(node('p', search ? 'No matching files.' : 'Ingested files appear here.', 'muted'));
    pages(field('manifest-pages'), offset, data.has_more, next => manifest(query, next));
  }

  function history(items) {
    const signature = JSON.stringify(items);
    if (signature === lastHistory) return;
    lastHistory = signature;
    const list = field('history');
    list.replaceChildren();
    for (const move of items) {
      const restore = {moved: 'Undo move', moving: 'Restore original location', undoing: 'Finish undo'}[move.state];
      const undo = restore ? button(restore, async () => {
        await call('undo', {id: move.id});
        resetPreview();
        notify('Restored ' + move.path);
        await open();
      }) : null;
      list.append(row(move.path, move.state + ' · ' + move.destination, undo));
    }
    if (!items.length) list.append(node('p', 'Your moves will appear here.', 'muted'));
  }

  const batchStatus = {
    building: 'Preview in progress', ready: 'Ready for review', applying: 'Applying moves',
    applied: 'Apply finished', undoing: 'Restoring files', undone: 'Undo finished',
    'in-place': 'Already sorted', conflict: 'Destination conflict', 'unclassified': 'Needs inspection',
    'inspection-incomplete': 'Archive inspection incomplete', 'move-blocked': 'Move blocked',
    'undo-blocked': 'Undo blocked', changed: 'Changed', blocked: 'Blocked', oversize: 'File too large',
    moved: 'Moved'
  };

  async function loadBatch(offset = batchOffset) {
    if (!batchId) return;
    const request = ++batchRequest;
    const data = await call('batch?' + new URLSearchParams({id: batchId, offset, limit: pageSize}));
    if (request !== batchRequest) return;
    batchOffset = offset;
    const total = Object.values(data.counts).reduce((sum, count) => sum + count, 0);
    const counts = Object.entries(data.counts).map(([state, count]) => count + ' ' + (state === 'ready' ? 'eligible' : (batchStatus[state] || state).toLowerCase()));
    field('batch-progress').textContent = (batchStatus[data.state] || data.state) + ' · ' +
      total + ' files' + (counts.length ? ' · ' + counts.join(', ') : '') + (data.reason ? ' · ' + data.reason : '');
    const controls = field('batch-actions');
    controls.replaceChildren();
    const run = async operation => {
      await call(operation, {id: data.id});
      batchActive = true;
      await refreshState();
      await loadBatch();
    };
    if (!batchActive) {
      if (data.state === 'building') controls.append(button('Resume preview', () => run('batch-preview')));
      if (data.state === 'ready' && data.selected) controls.append(button('Apply selected moves (' + data.selected + ')', () => run('batch-apply')));
      if (data.state === 'applying') controls.append(button('Resume moves', () => run('batch-apply')));
      if (['applying', 'applied', 'undoing'].includes(data.state)) {
        controls.append(button(data.state === 'undoing' ? 'Retry unfinished undo' : 'Undo batch moves', () => run('batch-undo')));
      }
    }
    const list = field('batch-items');
    list.replaceChildren();
    for (const item of data.items) {
      const details = [item.status === 'ready' ? 'Eligible' : batchStatus[item.status] || item.status];
      if (item.category) details.push(item.category);
      if (item.duplicate_in_plan) details.push('Identical bytes to another previewed file');
      else if (item.duplicate && !item.in_manifest) details.push('Same bytes already in library');
      else if (item.in_manifest) details.push('In manifest');
      if (item.destination) details.push('Destination: ' + item.destination);
      if (item.reason) details.push(item.reason);
      let checkbox = null;
      if (data.state === 'ready' && item.status === 'ready') {
        checkbox = node('input');
        checkbox.type = 'checkbox';
        checkbox.checked = item.selected;
        checkbox.setAttribute('aria-label', 'Include ' + item.path);
        checkbox.onchange = async () => {
          checkbox.disabled = true;
          try {
            await call('batch-select', {id: item.id, selected: checkbox.checked});
            await loadBatch();
            list.querySelectorAll('input').forEach(input => {
              if (input.getAttribute('aria-label') === 'Include ' + item.path) input.focus();
            });
          } catch (error) { checkbox.checked = !checkbox.checked; notify(error.message); }
          finally { checkbox.disabled = false; }
        };
      }
      list.append(row(item.path, details.join(' · '), checkbox));
    }
    if (!total && data.state === 'ready') list.append(node('p', 'No eligible files were found.', 'muted'));
    pages(field('batch-pages'), offset, data.has_more, loadBatch);
  }

  async function refreshBatches(data) {
    const plans = data.sort_plans || [];
    const signature = JSON.stringify(plans);
    const changed = signature !== batchSignature || batchActive !== data.sort_active;
    const completed = batchActive && !data.sort_active;
    batchActive = data.sort_active;
    action('batch-preview').disabled = data.scan_active;
    if (signature !== batchSignature) {
      batchSignature = signature;
      const select = field('batch-plans');
      select.replaceChildren();
      if (!plans.length) select.append(new Option('No previews yet', ''));
      for (const plan of plans) {
        const timestamp = new Date(plan.created_at).toLocaleString();
        select.append(new Option(timestamp + ' · ' + (batchStatus[plan.state] || plan.state), plan.id));
      }
      if (!batchId && plans.length) batchId = plans[0].id;
      select.value = batchId ?? '';
    }
    if (changed || batchActive) await loadBatch();
    if (completed) await Promise.all([discover(), manifest()]);
  }

  async function refreshState() {
    const request = ++stateRequest;
    const data = await call('state');
    if (request !== stateRequest) return;
    field('inbox').textContent = data.inbox;
    field('watch').textContent = data.watching ? (data.paused ? 'Inbox watcher paused' : 'Inbox watcher on') : 'Manual ingestion';
    const job = data.job;
    const p = data.progress || {};
    let status = data.sort_active ? 'Inbox sorting in progress' : data.scan_active ? 'Scan in progress' : 'Idle';
    const bar = field('bar');
    bar.hidden = true;
    if (p.filename) {
      status = p.filename + ' · ' + p.phase;
      const total = p.total_records ?? p.size;
      const done = p.records ?? p.bytes;
      if (total > 0 && Number.isFinite(done)) {
        bar.max = total; bar.value = done; bar.hidden = false;
        status += ' · ' + Math.floor(100 * done / total) + '%';
      }
    } else if (job) status = job.detail;
    if (data.watcher_error) status += ' · ' + data.watcher_error;
    if (field('progress').textContent !== status) field('progress').textContent = status;
    history(data.history);
    if (!limitsDirty) {
      for (const key of ['poll_seconds', 'files_per_poll']) form('limits').elements[key].value = data.limits[key];
      form('limits').elements.auto_sort_scope.value = data.limits.auto_sort ? data.limits.auto_sort_scope : 'off';
    }
    const finished = job?.status === 'complete' ? job.id : '';
    if (finished && lastJob !== finished) await manifest();
    lastJob = finished;
    await refreshBatches(data);
  }
  async function open() {
    await Promise.all([refreshState(), discover(), manifest()]);
  }
  action('refresh').onclick = safely(open);
  action('batch-preview').onclick = safely(async () => {
    action('batch-preview').disabled = true;
    try {
      const result = await call('batch-preview', {});
      batchId = result.id;
      batchOffset = 0;
      batchActive = true;
      await refreshState();
      await loadBatch();
    } catch (error) {
      action('batch-preview').disabled = false;
      throw error;
    }
  });
  field('batch-plans').onchange = safely(event => {
    batchId = Number(event.target.value) || null;
    return loadBatch(0);
  });
  action('up').onclick = safely(() => discover(directory.split('/').slice(0, -1).join('/') || '.', 0));
  form('search').onsubmit = safely(event => { event.preventDefault(); return manifest($('organizer-query').value.trim(), 0); });
  form('limits').oninput = () => { limitsDirty = true; };
  form('limits').onsubmit = safely(async event => {
    event.preventDefault();
    const limits = form('limits').elements;
    const scope = limits.auto_sort_scope.value;
    await call('limits', {poll_seconds: limits.poll_seconds.valueAsNumber, files_per_poll: limits.files_per_poll.valueAsNumber, auto_sort: scope !== 'off', ...(scope === 'off' ? {} : {auto_sort_scope: scope})});
    limitsDirty = false;
    notify('Background limits saved.');
  });
  let polling = false;
  setInterval(async () => {
    if (polling || !panel.isConnected || !panel.getClientRects().length || document.hidden) return;
    polling = true;
    try { await refreshState(); } catch (error) { notify(error.message); } finally { polling = false; }
  }, 4000);
  return {panel, open};
})();
