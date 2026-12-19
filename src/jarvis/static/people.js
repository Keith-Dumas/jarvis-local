/* Links are private navigation labels. Never derive ownership from the directory. */
(() => {
  const root = $('people-timeline');
  let people = [], generation = 0, senderRequest = 0, suggestions;
  const sources = {instagram:'Instagram', meta:'Meta', chatgpt:'ChatGPT', github:'GitHub', documents:'Documents'};
  const sourceName = key => Object.hasOwn(sources, key) ? sources[key] : key;
  function button(label, click, kind = 'quiet') {
    const el = node('button', label, kind);
    el.type = 'button';
    el.onclick = safely(click);
    return el;
  }
  function field(parent, label, id, type) {
    const wrapper = node('label', label);
    const element = node(type === 'select' ? 'select' : 'input');
    if (type !== 'select') element.type = type;
    element.id = 'people-' + id;
    wrapper.append(element);
    parent.append(wrapper);
    return element;
  }
  const intro = node('div', undefined, 'pt-intro');
  intro.append(node('h3', 'People & timeline'),
    node('p', 'Choose Link sender to group someone’s Instagram and Meta conversations under one private name.', 'muted'));
  root.append(intro);
  const form = node('form', undefined, 'pt-filters');
  const person = field(form, 'Saved person', 'person', 'select');
  person.add(new Option('All people', ''));
  const source = field(form, 'Source', 'source', 'select');
  source.add(new Option('All sources', ''));
  Object.entries(sources).forEach(([value, label]) => source.add(new Option(label, value)));
  const order = field(form, 'Order', 'order', 'select');
  order.add(new Option('Newest first', 'newest'));
  order.add(new Option('Oldest first', 'oldest'));
  const author = field(form, 'Exact sender', 'author', 'text');
  author.placeholder = 'Exported name';
  author.maxLength = 4096;
  author.autocomplete = 'off';
  const choices = node('datalist');
  choices.id = 'people-senders';
  author.setAttribute('list', choices.id);
  author.parentElement.append(choices);
  const start = field(form, 'From (UTC)', 'from', 'date');
  const end = field(form, 'Through (UTC)', 'to', 'date');
  const apply = node('button', 'Apply', 'primary');
  apply.type = 'submit';
  const reset = button('Reset', () => { form.reset(); return refresh(); });
  const controls = node('div', undefined, 'pt-actions');
  controls.append(apply, reset);
  form.append(controls);
  const identity = node('div');
  const status = node('p', '', 'muted');
  status.setAttribute('role','status');
  const events = node('div', undefined, 'pt-events');
  const pager = node('div', undefined, 'pt-actions');
  root.append(form, identity, status, events, pager);
  const dialog = node('dialog');
  dialog.id = 'people-dialog';
  dialog.setAttribute('aria-labelledby', 'people-dialog-title');
  root.append(dialog);

  function showLinks() {
    const chosen = people.find(p => p.id === person.value);
    identity.replaceChildren();
    if (!chosen) return;
    const group = node('details', undefined, 'pt-group');
    group.append(node('summary', chosen.name + ' · Manage linked senders (' + chosen.links.length + ')'));
    for (const link of chosen.links) {
      const line = node('div', undefined, 'pt-link');
      line.append(node('span', describe(link)), button('Unlink', () => review(link, chosen)));
      group.append(line);
    }
    identity.append(group);
  }
  function describe(item) {
    return item.author + ' · ' + sourceName(item.platform) + ' · ' + item.thread_id;
  }
  function review(item, existing) {
    if (dialog.open) return;
    const title = node('h3', existing ? 'Unlink from ' + existing.name + '?' : 'Link this sender');
    title.id = 'people-dialog-title';
    const details = node('p', describe(item), 'pt-scope');
    const explainer = node('p', existing
      ? 'This removes only this link. Removing the last link also clears the saved name.'
      : 'This covers every message with this exact sender in this conversation, including later imports. Check that the label belongs to one person.', 'muted');
    const confirm = node('form');
    let choose, name;
    if (!existing) {
      choose = field(confirm, 'Save to', 'target', 'select');
      choose.add(new Option('New person', ''));
      for (const p of people) choose.add(new Option(p.name + ' · ' + describe(p.links[0]), p.id));
      name = field(confirm, 'Private display name', 'name', 'text');
      name.maxLength = 80;
      name.required = true;
      name.value = item.author.slice(0,80);
      choose.onchange = () => { name.disabled = name.parentElement.hidden = Boolean(choose.value); };
    }
    const error = node('p', '', 'pt-error');
    error.setAttribute('role','alert');
    const submit = node('button', existing ? 'Remove link' : 'Confirm link', 'primary');
    submit.type = 'submit';
    const actions = node('div', undefined, 'pt-actions');
    const cancel = button('Cancel', () => dialog.close());
    actions.append(cancel, submit);
    confirm.append(node('p','Original records, account ownership and training approvals stay unchanged.', 'muted'), error, actions);
    dialog.replaceChildren(title, details, explainer, confirm);
    dialog.oncancel = e => { if (submit.disabled) e.preventDefault(); };
    dialog.showModal();
    confirm.onsubmit = async e => {
      e.preventDefault();
      if (submit.disabled) return;
      cancel.disabled = submit.disabled = true;
      try {
        if (existing) {
          const result = await api('people/unlink', {person: existing.id, link: item.link, confirmed:true});
          if (result.removed_person) person.value = '';
        } else {
          const target = choose.value ? {person:choose.value} : {name:name.value};
          await api('people/link', {...target, record:item.id, confirmed:true});
        }
        dialog.close();
        await refresh();
      } catch (err) {
        error.textContent = err.message;
      } finally { cancel.disabled = submit.disabled = false; }
    };
  }
  function eventRow(item) {
    const article = node('article');
    const line = node('div', undefined, 'pt-meta');
    const stamp = node('time');
    stamp.dateTime = item.occurred_at;
    const dated = new Date(item.occurred_at);
    const zone = /Z$|[+-]\d\d:\d\d$/.test(item.occurred_at);
    stamp.textContent = zone && Number.isFinite(+dated)
      ? dated.toISOString().slice(0,19).replace('T',' ') + ' UTC'
      : item.occurred_at + ' · zone unknown';
    const personName = people.find(p => p.id === item.person)?.name;
    line.append(node('span',sourceName(item.platform),'pt-source'), stamp);
    const author = node('strong', item.author + (item.author_is_self ? ' · You' : ''));
    author.dir = 'auto';
    const header = node('div', undefined, 'pt-header');
    header.append(author, node('span', item.title, 'muted'));
    const excerpt = node('p', item.excerpt.length > 240 ? item.excerpt.slice(0,240) + '…' : item.excerpt);
    excerpt.dir = 'auto';
    const actions = node('div', undefined, 'pt-actions');
    actions.append(button('Open source', () => openRecord(item.id)));
    if (personName) {
      actions.append(button(personName, () => { person.value=item.person; source.value=''; return refresh(); }, 'pt-person'));
    } else if (item.linkable) {
      actions.append(button('Link sender', () => review(item)));
    }
    article.append(line, header, excerpt, actions);
    return article;
  }
  function syncAuthor() {
    clearTimeout(suggestions);
    senderRequest++;
    author.disabled = author.parentElement.hidden = !source.value || Boolean(person.value);
    if (author.disabled) author.value = '';
    choices.replaceChildren();
  }
  function suggest() {
    clearTimeout(suggestions);
    const id = ++senderRequest;
    suggestions = setTimeout(async () => {
      const query = new URLSearchParams({platform:source.value,prefix:author.value});
      try {
        const response = await api('people/senders?' + query);
        if (id === senderRequest) choices.replaceChildren(...response.authors.map(label => new Option(label,label)));
      } catch { /* Exact sender input is still usable without suggestions. */ }
    },160);
  }
  author.onfocus = author.oninput = suggest;
  // A cursor belongs to the previous filters. Wait for Apply before paging.
  for (const input of [author, start, end]) {
    input.addEventListener('input', () => {
      generation++;
      root.removeAttribute('aria-busy');
      pager.replaceChildren();
      status.textContent = 'Choose Apply to update the timeline.';
    });
  }
  source.onchange = () => { author.value=''; return refresh(); };
  person.onchange = order.onchange = () => refresh();
  form.onsubmit = e => { e.preventDefault(); return refresh(); };

  async function refresh(pages = [''], moved = false) {
    const seq = ++generation;
    syncAuthor();
    const selected = person.value;
    const params = new URLSearchParams({
      person:selected, platform:source.value, author:author.value,
      from_date:start.value, to_date:end.value, order:order.value, after:pages.at(-1)
    });
    status.textContent = 'Loading timeline…';
    identity.replaceChildren();
    events.replaceChildren();
    pager.replaceChildren();
    root.setAttribute('aria-busy','true');
    try {
      const [directory,data] = await Promise.all([
        api('people/directory'), api('people/timeline?' + params)
      ]);
      if (seq !== generation) return;
      people = directory.people;
      const counts = new Map();
      for (const p of people) counts.set(p.name, (counts.get(p.name) || 0) + 1);
      person.replaceChildren(new Option('All people',''), ...people.map(p =>
        new Option(counts.get(p.name) > 1 ? p.name + ' · ' + describe(p.links[0]) : p.name, p.id)));
      person.value = selected;
      showLinks();
      events.replaceChildren(...data.events.map(eventRow));
      status.textContent = data.events.length
        ? 'Page ' + pages.length + ' · ' + data.events.length + ' dated ' + (data.events.length === 1 ? 'entry' : 'entries') + ' · Text only'
        : data.next ? 'No matches in this date range yet. Continue to the next page or narrow the dates.'
          : 'No dated entries match. Try another source or date range. Undated records are available in Imports.';
      if (pages.length > 1) pager.append(button('Previous', () => refresh(pages.slice(0,-1),true)));
      if (data.next) pager.append(button('Next page', () => refresh([...pages,data.next],true),'primary'));
      if (moved) { status.tabIndex = -1; status.focus({preventScroll:true}); status.scrollIntoView({block:'start'}); }
    } catch (error) {
      if (seq === generation) status.textContent = error.message + ' Use Reset to refresh all people.';
    } finally {
      if (seq === generation) root.removeAttribute('aria-busy');
    }
  }
  window.refreshPeopleTimeline = () => refresh();
})();
