'use strict';

const instagramPeople = (() => {
  const panel = node('div', undefined, 'inbox-organizer');
  panel.innerHTML = `
    <header class="organizer-header"><div><h3>Instagram people</h3>
      <p class="muted">Browse sender labels and conversations in your imported exports. Confirm your own labels under Memory → Accounts.</p></div>
      <button type="button" class="quiet" data-field="save-all">Save all transcripts</button></header>
    <p class="muted">Each sender and thread gets its own file. Group transcripts contain the selected sender’s messages and yours.</p>
    <p data-field="export-status" role="status"></p>
    <p class="conflict" data-field="error" role="status"></p>
    <section class="organizer-card" aria-label="Sender coverage">
      <div class="organizer-header" data-field="coverage-header"><h4>Sender coverage</h4></div>
      <p class="muted">Sender labels come from your export. Instagram usernames remain unverified. Check again after changing your accounts or importing more messages.</p>
      <p class="organizer-notice" data-field="coverage-status" role="status"></p>
      <div class="organizer-list" data-field="coverage-results"></div>
    </section>
    <div class="organizer-columns">
      <section class="organizer-card"><h4>Senders</h4>
        <form class="organizer-search"><label class="sr-only" for="instagram-people-query">Search sender labels</label>
          <input id="instagram-people-query" type="search" maxlength="200" placeholder="Search sender labels…"><button class="quiet">Search</button></form>
        <div class="organizer-list" data-field="authors"></div>
        <div class="organizer-actions" data-field="author-pages"></div>
      </section>
      <section class="organizer-card"><h4>Conversations</h4>
        <div class="organizer-list" data-field="threads"><p class="muted">Select a sender to see their conversations.</p></div>
        <div class="organizer-actions" data-field="thread-pages"></div>
      </section>
    </div>
    <section class="organizer-card" data-field="transcript" hidden>
      <div class="organizer-header"><div><h4 data-field="title" tabindex="-1"></h4>
        <code data-field="thread-id"></code><p class="muted" data-field="scope"></p></div>
        <div class="organizer-actions"><span data-field="review"></span><button class="quiet" type="button" data-field="save">Save this transcript</button></div></div>
      <details><summary>Observed participants</summary><ul data-field="participants"></ul></details>
      <div class="organizer-list" data-field="messages"></div>
      <div class="organizer-actions" data-field="message-pages"></div>
    </section>`;
  const field = name => panel.querySelector('[data-field="' + name + '"]');
  const count = n => n.toLocaleString();
  const request = (action, params = {}) => api('instagram-people/' + action + '?' + new URLSearchParams(params));
  const report = err => { field('error').textContent = err.message; };
  const button = (label, action) => {
    const element = node('button', label, 'quiet');
    element.type = 'button';
    element.addEventListener('click', async () => {
      field('error').textContent = '';
      element.disabled = true;
      try { await action(); } catch (err) { report(err); } finally { element.disabled = false; }
    });
    return element;
  };
  const setNext = (target, next, load) => {
    field(target).replaceChildren();
    if (next !== null) field(target).append(button('Load more', () => load(next)));
  };

  let query = '', author = '', thread = '', authorVersion = 0, threadVersion = 0, messageVersion = 0;
  const reviewable = new Map();
  const reviewButton = id => button('Review replies', () => learnFromInstagramThread(id));

  function updateReviewShortcut() {
    field('review').replaceChildren();
    if (reviewable.get(thread) === author) field('review').append(reviewButton(thread));
  }

  async function openCoverageTranscript(item) {
    ++threadVersion;
    author = item.peer;
    field('thread-pages').replaceChildren();
    field('threads').replaceChildren(node('p', 'Opened from sender coverage. Select a sender to browse other conversations.', 'muted'));
    await selectThread(item.thread_id);
    if (thread === item.thread_id && author === item.peer && field('title').getClientRects().length) {
      field('title').focus({preventScroll: true});
      field('title').scrollIntoView({block: 'center'});
    }
  }

  function coverageGroup(title, total, entries, hint) {
    const group = node('details');
    group.append(node('summary', title + ' (' + count(total) + ')'), node('p', hint, 'muted'));
    if (entries.length < total) {
      group.append(node('p', 'Showing the ' + count(entries.length) + ' largest conversations.', 'muted'));
    }
    for (const entry of entries) {
      reviewable.set(entry.thread_id, entry.peer);
      const card = node('article', undefined, 'card');
      card.append(node('strong', entry.peer), node('code', entry.thread_id),
        node('small', count(entry.messages) + ' messages · ' + count(entry.owner_messages) + ' yours · ' + count(entry.peer_messages) + ' from the other sender'),
        button('Open transcript', () => openCoverageTranscript(entry)), reviewButton(entry.thread_id));
      group.append(card);
    }
    return group;
  }

  async function checkCoverage() {
    const status = field('coverage-status');
    const results = field('coverage-results');
    reviewable.clear();
    updateReviewShortcut();
    results.replaceChildren();
    status.textContent = 'Checking visible messages and your confirmed sender labels…';
    let coverage;
    try { coverage = await request('coverage'); }
    catch (err) { status.textContent = ''; throw err; }
    status.textContent = count(coverage.messages) + ' visible messages · ' + count(coverage.owner_messages) +
      ' matched your labels · ' + count(coverage.threads) + ' conversations';
    if (!coverage.threads) return;
    if (coverage.profile_name_match) {
      results.append(node('p', 'A profile name in an Instagram archive matches one of your confirmed sender labels in the same archive. Messages use display names. This check does not link accounts.', 'organizer-progress'));
    }
    results.append(node('p', count(coverage.owner_only) + ' with only your messages · ' +
      count(coverage.owner_missing) + ' with no confirmed messages from you · ' +
      count(coverage.ambiguous - coverage.unavailable) + ' group or unresolved conversations', 'muted'),
      node('p', 'Review replies opens examples in Learning. You choose which ones to approve.', 'muted'),
      coverageGroup('Direct conversations', coverage.direct, coverage.conversations,
        'One confirmed sender label for you and one other observed label. Check the transcript before approving examples.'),
      coverageGroup('Unavailable accounts', coverage.unavailable, coverage.unavailable_conversations,
        'Instagram User is a shared placeholder. Each thread stays separate because the export does not identify the account or explain why it is unavailable.'));
    updateReviewShortcut();
  }
  field('coverage-header').append(button('Check sender coverage', checkCoverage));

  async function loadAuthors(after = '') {
    const version = ++authorVersion;
    if (!after) {
      field('authors').replaceChildren(node('p', 'Searching imported sender labels…', 'muted'));
      field('author-pages').replaceChildren();
    }
    const result = await request('authors', {query, after});
    if (version !== authorVersion) return;
    if (!after) field('authors').replaceChildren();
    for (const label of result.authors) {
      field('authors').append(button(label, () => selectAuthor(label)));
    }
    if (!field('authors').childElementCount && result.next === null) {
      field('authors').append(node('p', 'No matching sender labels.', 'muted'));
    }
    setNext('author-pages', result.next, loadAuthors);
  }

  function selectAuthor(label) {
    author = label;
    thread = '';
    ++messageVersion;
    field('transcript').hidden = true;
    return loadThreads();
  }
  async function loadThreads(after = '') {
    const version = ++threadVersion;
    if (!after) {
      field('threads').replaceChildren(node('p', 'Finding conversations with ' + author + '…', 'muted'));
      field('thread-pages').replaceChildren();
    }
    const result = await request('threads', {author, after});
    if (version !== threadVersion) return;
    if (!after) field('threads').replaceChildren();
    for (const item of result.threads) {
      const card = node('div', undefined, 'card');
      const select = button(item.title || item.peer, () => selectThread(item.thread));
      card.append(select, node('code', item.thread), node('p', scopeLabel(item) + ' · ' + count(item.messages) + ' messages', 'muted'));
      field('threads').append(card);
    }
    if (!field('threads').childElementCount) field('threads').append(node('p', 'No matching conversations.', 'muted'));
    setNext('thread-pages', result.next, loadThreads);
  }

  function scopeLabel(item) {
    if (item.group) return item.owner_observed ? 'Group excerpt' : 'Group excerpt · your account is unconfirmed';
    if (item.owner_observed) return 'Two observed participants';
    return 'Your account is unconfirmed in this thread';
  }
  function selectThread(id) {
    thread = id;
    field('transcript').hidden = true;
    return loadMessages();
  }
  async function loadMessages(after = '') {
    const version = ++messageVersion;
    const params = {author, thread, ...(after ? {after} : {})};
    const result = await request('messages', params);
    if (version !== messageVersion) return;
    const item = result.summary;
    if (!after) {
      field('title').textContent = item.title || item.peer;
      field('thread-id').textContent = item.thread;
      field('scope').textContent = item.peer + ' · ' + scopeLabel(item) + ' · ' + count(item.messages) + ' messages';
      updateReviewShortcut();
      field('participants').replaceChildren(...item.participants.map(participant =>
        node('li', participant.author + (participant.is_self ? ' (you)' : '') + ' · ' + count(participant.messages))));
      field('messages').replaceChildren();
      field('transcript').hidden = false;
    }
    for (const message of result.messages) {
      const card = node('article', undefined, 'card');
      card.append(node('strong', message.author + (message.is_self ? ' (you)' : '')),
        node('p', message.content), node('small', message.occurred_at || 'Date unknown'),
        button('Open source record', () => openRecord(message.record_id)));
      field('messages').append(card);
    }
    setNext('message-pages', result.next, loadMessages);
  }

  let poll;
  function showJob(job) {
    const detail = count(job.files) + ' files · ' + count(job.messages) + ' transcript entries';
    const status = field('export-status');
    const running = job.status === 'running';
    field('save-all').disabled = field('save').disabled = running;
    if (running) status.textContent = 'Saving on this computer · ' + detail;
    else if (job.status === 'complete') status.textContent = 'Saved ' + detail + ' to ' + job.directory;
    else if (job.status === 'error') status.textContent = job.error + (job.files ? ' · ' + detail + ' saved to ' + job.directory : '');
    else status.textContent = '';
    clearTimeout(poll);
    if (running && !document.hidden && panel.checkVisibility())
      poll = setTimeout(pollExport, 1500);
  }
  function pollExport() {
    clearTimeout(poll);
    if (!document.hidden && panel.checkVisibility() && field('save-all').disabled)
      void refreshJob().catch(report);
  }
  document.addEventListener('visibilitychange', pollExport);
  async function refreshJob() {
    showJob(await request('export'));
  }
  async function save(options) {
    field('error').textContent = '';
    try { showJob(await api('instagram-people/export', options)); } catch (err) { report(err); }
  }
  field('save').addEventListener('click', () => save({author, thread}));
  field('save-all').addEventListener('click', () => {
    if (window.confirm('Save a local snapshot of every Instagram sender and thread?')) save({all: true});
  });
  const search = panel.querySelector('form');
  search.addEventListener('submit', event => {
    event.preventDefault();
    query = search.querySelector('input').value;
    field('error').textContent = '';
    loadAuthors().catch(report);
  });
  async function open() {
    await Promise.all([loadAuthors(), refreshJob()]).catch(report);
  }
  return {panel, open};
})();
