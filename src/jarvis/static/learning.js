'use strict';

const learningPanel = $('learning-view');
const learningNotice = node('p', '', 'notice');
learningNotice.setAttribute('role', 'status');
const learningOverview = node('div');
const learningJob = node('div');
const candidateResults = node('div');
const reviewedResults = node('div');
const groundedResult = node('div');
const adapterResults = node('div');
let learningPreview = null;
let learningPreviewRequest = 0;
let learningStateRequest = 0;
let learningStatePending = false;
let lastLearningPoll = 0;
let groundedRevision = 0;
let candidateRequest = 0;
let trainingModels = new Map();
let displayedTrainingModels = '';
let candidateCursor = null;
let reviewedCursor = null;
let currentLearningFilters = {};
let learningAction = false;
let candidateMode = 'filtered';

function learningField(form, label, key, type = 'text') {
  const control = node(type === 'textarea' ? 'textarea' : 'input');
  if (type !== 'textarea') control.type = type;
  control.id = 'learning-' + key;
  control.name = key;
  const caption = node('label', label);
  caption.htmlFor = control.id;
  form.append(caption, control);
  return control;
}

function learningButton(label, action) {
  const button = node('button', label, 'quiet');
  button.type = 'button';
  button.onclick = () => learningTask(action);
  return button;
}

async function learningTask(action) {
  if (learningAction) return;
  learningAction = true;
  learningNotice.textContent = '';
  try {
    await action();
  } catch (error) {
    learningNotice.textContent = error.message;
  } finally {
    learningAction = false;
  }
}

function reviewText(example) {
  const card = node('article', undefined, 'card');
  card.append(node('h4', example.kind === 'grounded' ? 'Source-grounded answer' : example.kind === 'recall' ? 'Dated statement' : 'Owner reply'));
  if (example.state) card.append(node('small', example.state === 'stale'
    ? 'Changed since review. Review this reply individually.' : example.state));
  for (const source of example.records || []) {
    const sender = source.platform === 'chatgpt'
      ? (source.author === 'user' ? 'You' : source.author === 'assistant' ? 'GPT' : source.author) : source.author;
    const sourceButton = learningButton([sender || source.platform, source.occurred_at?.slice(0,10) || 'Source'].join(' · '),
      () => openRecord(source.id));
    sourceButton.title = source.title || source.platform;
    card.append(sourceButton);
  }
  if (example.question) card.append(node('p', 'Prompt'), node('pre', example.question));
  if (example.answer) card.append(node('p', 'Target answer'), node('pre', example.answer));
  return card;
}

const prioritySection = node('section', undefined, 'card learning-priority');
const priorityGrid = node('div', undefined, 'priority-grid');
const priorityStatus = node('p', 'Counting active records…', 'muted');
const recallResults = node('div');
const sourceCounts = new Map();
let coverageRequest = 0;
let recallRequest = 0;
const sourceNames = {chatgpt: 'ChatGPT', instagram: 'Instagram'};
prioritySection.append(node('h3', 'Learn from your inbox'),
  node('p', 'Review short, dated quotes. Check for pasted text, private details and anything you no longer want the model to repeat.', 'muted'),
  priorityGrid, priorityStatus, recallResults);
for (const [platform, name] of Object.entries(sourceNames)) {
  const card = node('div', undefined, 'priority-source');
  const count = node('strong', '…');
  const summary = node('small');
  const browse = learningButton('Review ' + name + ' statements', () => readStatements(platform));
  sourceCounts.set(platform, {count, summary});
  card.append(node('h4', name), count, node('span', platform === 'chatgpt'
    ? 'user messages · GPT replies excluded' : 'messages from your confirmed names'), summary, browse);
  priorityGrid.append(card);
}
async function refreshCoverage() {
  const request = ++coverageRequest;
  try {
    const data = await api('learning/coverage');
    if (request !== coverageRequest) return;
    const totals = new Map(data.sources.map(row => [row.platform, row]));
    for (const [key, nodes] of sourceCounts) {
      const row = totals.get(key);
      nodes.count.textContent = (row?.owner_messages || 0).toLocaleString();
      nodes.summary.textContent = (row?.threads || 0).toLocaleString() + ' conversations · '
        + (row?.approved || 0).toLocaleString() + ' approved examples';
    }
    const others = data.sources.filter(row => !sourceCounts.has(row.platform));
    priorityStatus.textContent = data.total_records.toLocaleString() + ' active library records'
      + (others.length ? ' · Other sources include ' + others.map(row => row.platform + ' (' + row.records.toLocaleString() + ')').join(', ') : '')
      + '. Only approved examples enter a dataset.';
  } catch {
    if (request === coverageRequest) priorityStatus.textContent = 'Source counts unavailable. You can still review examples.';
  }
}

async function readStatements(platform, cursor) {
  const request = ++recallRequest;
  const params = new URLSearchParams({platform});
  if (cursor) params.set('cursor', cursor);
  const model = trainingModels.get(learningModel.value);
  if (model?.trial) params.set('model', model.id);
  recallResults.replaceChildren(node('p', 'Checking a page of messages…', 'muted'));
  let page;
  try {
    page = await api('learning/recall?' + params);
  } catch (error) {
    if (request === recallRequest) recallResults.replaceChildren(node('p', error.message, 'conflict'));
    return;
  }
  if (request !== recallRequest) return;
  const caption = node('p', sourceNames[platform] + ' · ' + page.scanned.toLocaleString()
    + ' records checked · ' + page.candidates.length + ' statements to review');
  const actions = node('div', undefined, 'priority-actions');
  const choices = [];
  const feedback = node('p', '', 'muted');
  feedback.setAttribute('role', 'status');
  const close = learningButton('Close statements', () => recallResults.replaceChildren());
  recallResults.replaceChildren(caption);
  for (const example of page.candidates) {
    const card = reviewText(example);
    const check = node('input');
    check.type = 'checkbox';
    const label = node('label', ' Select statement');
    label.prepend(check);
    card.append(label);
    if (example.tokens) {
      card.append(node('small', 'Qwen 4 trial · ' + example.tokens + ' / ' + page.token_limit
        + ' tokens' + (example.tokens > page.token_limit ? ' · Too long for this trial' : '')));
    }
    choices.push({card, check, item: {record_id: example.records[0].id, revision: example.revision}});
    recallResults.append(card);
  }
  const decide = async decision => {
    const selected = choices.filter(c => c.check.checked && c.card.isConnected);
    if (!selected.length) return;
    const items = selected.map(c => c.item);
    try {
      await api('learning/recall-review', {items, decision});
    } catch (error) {
      feedback.textContent = error.message;
      return;
    }
    for (const choice of selected) choice.card.remove();
    sync();
    feedback.textContent = (decision === 'approve' ? 'Approved ' : 'Excluded ') + items.length
      + (items.length === 1 ? ' statement.' : ' statements.');
    void refreshCoverage();
    await Promise.all([refreshReviewedExamples(), updateLearningPreview()]);
  };
  const approve = learningButton('Approve selected', () => decide('approve'));
  const exclude = learningButton('Exclude selected', () => decide('exclude'));
  function sync() {
    const remaining = choices.filter(c => c.card.isConnected);
    const n = remaining.filter(c => c.check.checked).length;
    approve.textContent = 'Approve statements (' + n + ')';
    exclude.textContent = 'Exclude statements (' + n + ')';
    approve.disabled = exclude.disabled = !n;
    approve.hidden = exclude.hidden = !remaining.length;
    caption.textContent = sourceNames[platform] + ' · ' + page.scanned.toLocaleString()
      + ' records checked · ' + remaining.length + ' statements to review';
  }
  for (const {check} of choices) check.onchange = sync;
  actions.append(approve, exclude);
  if (page.next_cursor) actions.append(learningButton('Next statements', async () => {
    await readStatements(platform, page.next_cursor);
    recallResults.scrollIntoView({block: 'start'});
  }));
  actions.append(close);
  recallResults.append(feedback, actions);
  sync();
}

const candidateForm = node('form', undefined, 'card');
const filtersPanel = node('details', undefined, 'learning-filters');
const filterGrid = node('div', undefined, 'learning-filter-grid');
function candidateField(label, key) {
  const field = node('div');
  filterGrid.append(field);
  return learningField(field, label, key);
}
const learningPlatform = candidateField('Platform', 'platform');
const learningThread = candidateField('Conversation ID (optional)', 'thread_id');
learningThread.maxLength = 500;
learningThread.placeholder = 'Choose a conversation in Library or paste its ID';
const learningAuthor = candidateField('Confirmed account name', 'author');
learningAuthor.setAttribute('list', 'learning-linked-accounts');
const accountList = node('datalist');
accountList.id = 'learning-linked-accounts';
candidateForm.append(accountList);
const learningImports = node('datalist');
learningImports.id = 'learning-imports';
candidateField('Import', 'import_id').setAttribute('list', learningImports.id);
const learningProjects = node('datalist');
learningProjects.id = 'learning-projects';
candidateField('Project', 'project_id').setAttribute('list', learningProjects.id);
candidateForm.append(learningImports, learningProjects);
const findLearning = node('button', 'Find examples', 'primary');
findLearning.type = 'submit';
function sourceSample(label, platform, mode) {
  return learningButton(label, async () => {
    candidateMode = mode;
    candidateCursor = null;
    candidateForm.reset();
    learningPlatform.value = platform;
    currentLearningFilters = {platform};
    await loadLearningCandidates();
  });
}
filtersPanel.append(node('summary', 'Filter by account, conversation, import or project'), filterGrid, findLearning);
candidateForm.append(node('h3', 'Find writing-style examples'),
  node('p', 'Review your replies to GPT or Instagram contacts. Only your approved replies become targets. The preceding message provides context.', 'muted'),
  sourceSample('Preview ChatGPT replies', 'chatgpt', 'filtered'),
  sourceSample('Preview Instagram replies', 'instagram', 'sample'),
  node('p', 'To cover more conversations, review one pending reply from each thread with no approved examples. Short replies and emoji are included.', 'muted'),
  sourceSample('New ChatGPT conversations', 'chatgpt', 'new'),
  sourceSample('New Instagram conversations', 'instagram', 'new'),
  filtersPanel, candidateResults);
// A changed filter must not leave an earlier set of approvable examples visible.
filterGrid.addEventListener('input', () => {
  ++candidateRequest;
  candidateResults.replaceChildren();
});

async function learnFromInstagramThread(threadId) {
  if (learningAction || !selectWorkspace('learning')) return;
  candidateForm.reset();
  learningPlatform.value = 'instagram';
  learningThread.value = threadId;
  filtersPanel.open = true;
  candidateMode = 'filtered';
  currentLearningFilters = {platform: 'instagram', thread_id: threadId};
  candidateCursor = null;
  await learningTask(loadLearningCandidates);
  if (!learningPanel.hidden && candidateResults.childElementCount) candidateResults.scrollIntoView({block: 'start'});
}
candidateForm.onsubmit = event => {
  event.preventDefault();
  if (learningAction) return;
  candidateMode = 'filtered';
  currentLearningFilters = Object.fromEntries([...new FormData(candidateForm)].filter(([, value]) => value.trim()));
  candidateCursor = null;
  learningTask(loadLearningCandidates);
};

async function loadLearningCandidates() {
  const request = ++candidateRequest;
  const query = new URLSearchParams(currentLearningFilters);
  const filters = {...currentLearningFilters};
  const mode = candidateMode;
  if (mode === 'new' && trainingModels.get(learningModel.value)?.trial) query.set('model', learningModel.value);
  if (candidateCursor) query.set('cursor', candidateCursor);
  candidateResults.replaceChildren(node('p', 'Checking conversation sources…', 'muted'));
  let page;
  try {
    page = await api(mode === 'sample' ? 'learning/instagram-sample' :
      (mode === 'new' ? 'learning/new-conversations?' : 'learning/candidates?') + query);
  } catch (error) {
    if (request !== candidateRequest) return;
    candidateResults.replaceChildren();
    throw error;
  }
  if (request !== candidateRequest) return;
  candidateResults.replaceChildren();
  if (mode !== 'filtered') candidateResults.append(node('p', page.candidates.length + (page.candidates.length === 1 ? ' pending reply from ' : ' pending replies from ') + page.conversations + (page.conversations === 1 ? ' conversation.' : ' conversations.')));
  if (filters.thread_id) candidateResults.append(node('p', 'Reviewing one conversation. Unavailable accounts are kept separate by conversation.', 'muted'));
  const choices = [];
  if (!page.candidates.length) candidateResults.append(node('p', 'No eligible examples on this page.'));
  for (const example of page.candidates) {
    const card = reviewText(example);
    if (Number.isInteger(example.tokens)) {
      const over = example.tokens > page.token_limit;
      card.append(node('p', example.tokens + ' tokens' + (over ? ' · Too long for this trial' : ' · Fits this trial'), over ? 'conflict' : 'muted'));
    }
    const target = example.records.at(-1);
    const selection = {record_id: target.id, revision: example.revision,
      filters: mode === 'filtered' ? filters : {platform: filters.platform, thread_id: target.thread_id}};
    if (example.state === 'pending') {
      const check = node('input');
      check.type = 'checkbox';
      const label = node('label', ' Include this reply');
      label.prepend(check);
      card.append(label);
      choices.push({check, selection});
    }
    const review = async decision => {
      await api('learning/style', {...selection, decision});
      void refreshCoverage();
      await Promise.all([request === candidateRequest && loadLearningCandidates(),
        refreshReviewedExamples(), updateLearningPreview()]);
    };
    card.append(learningButton('Approve', () => review('approve')), learningButton('Exclude', () => review('exclude')));
    candidateResults.append(card);
  }
  if (choices.length) {
    const approve = learningButton('Approve selected replies', async () => {
      const items = choices.filter(c => c.check.checked).map(c => c.selection);
      if (!items.length) return;
      const saved = await api('learning/approve-batch', {items});
      learningNotice.textContent = 'Approved ' + saved.approved + (saved.approved === 1 ? ' reply.' : ' replies.') + ' Review the training dataset to see the split.';
      void refreshCoverage();
      await Promise.all([request === candidateRequest && loadLearningCandidates(),
        refreshReviewedExamples(), updateLearningPreview()]);
    });
    const syncSelection = () => {
      const n = choices.filter(c => c.check.checked).length;
      approve.textContent = 'Approve selected replies (' + n + ')';
      approve.disabled = !n;
    };
    for (const c of choices) c.check.onchange = syncSelection;
    syncSelection();
    const all = node('button', 'Select all displayed pending replies', 'quiet');
    all.type = 'button';
    all.onclick = () => { for (const c of choices) c.check.checked = true; syncSelection(); };
    candidateResults.append(all, approve);
  }
  const excluded = Object.entries(page.exclusions || {}).filter(([, count]) => count);
  if (excluded.length) candidateResults.append(node('p', excluded.map(([reason, count]) => count + ' ' + reason.replaceAll('_', ' ')).join(' · '), 'muted'));
  if (page.next_cursor) candidateResults.append(learningButton('Next candidates', async () => {
    candidateCursor = page.next_cursor;
    await loadLearningCandidates();
  }));
}

const groundedDetails = node('details', undefined, 'card');
groundedDetails.append(node('summary', 'Add a question from a source'));
const groundedForm = node('form');
for (const [label, name, type] of [
  ['Record ID', 'record_id', 'text'], ['Exact excerpt', 'quote', 'textarea'],
  ['Question', 'question', 'textarea'], ['Reviewed answer', 'answer', 'textarea'],
]) learningField(groundedForm, label, name, type).required = true;
groundedForm.elements.quote.maxLength = 450;
groundedForm.elements.question.maxLength = 300;
groundedForm.elements.answer.maxLength = 800;
const previewGrounded = node('button', 'Preview example', 'quiet');
previewGrounded.type = 'submit';
groundedForm.append(previewGrounded);
groundedDetails.append(groundedForm, groundedResult);
groundedForm.oninput = () => {
  ++groundedRevision;
  groundedResult.replaceChildren();
};
groundedForm.onsubmit = event => {
  event.preventDefault();
  learningTask(async () => {
    const revision = ++groundedRevision;
    const values = Object.fromEntries(new FormData(groundedForm));
    const example = await api('learning/grounded', values);
    if (revision !== groundedRevision) return;
    const card = reviewText(example);
    for (const [decision, label] of [['approve', 'Approve example'], ['exclude', 'Exclude example']]) {
      card.append(learningButton(label, async () => {
        await api('learning/grounded-review', {...values, revision: example.revision, decision});
        if (revision === groundedRevision) groundedResult.replaceChildren(node('p', 'Review saved.'));
        void refreshCoverage();
        await Promise.all([refreshReviewedExamples(), updateLearningPreview()]);
      }));
    }
    groundedResult.replaceChildren(card);
  });
};


const learnFromRecord = learningButton('Create training example', () => {
  if (!selectedRecord) return;
  const id = selectedRecord;
  const excerpt = window.getSelection()?.toString();
  $('record-dialog').close();
  selectWorkspace('learning');
  ++groundedRevision;
  groundedForm.reset();
  groundedResult.replaceChildren();
  groundedForm.elements.record_id.value = id;
  if (excerpt) groundedForm.elements.quote.value = excerpt.slice(0, groundedForm.elements.quote.maxLength);
  groundedDetails.open = true;
  groundedForm.elements.quote.focus();
});
$('record-text').after(learnFromRecord);

const reviewedDetails = node('details', undefined, 'card');
reviewedDetails.append(node('summary', 'Reviewed examples'), reviewedResults);
reviewedDetails.addEventListener('toggle', () => {
  refreshReviewedExamples().catch(error => { learningNotice.textContent = error.message; });
});
let reviewedRequest = 0;
async function refreshReviewedExamples() {
  reviewedCursor = null;
  if (!reviewedDetails.open) {
    ++reviewedRequest;
    reviewedResults.replaceChildren();
    return;
  }
  await loadReviewedExamples();
}
async function loadReviewedExamples() {
  const request = ++reviewedRequest;
  const query = new URLSearchParams();
  if (reviewedCursor) query.set('cursor', reviewedCursor);
  let page;
  try {
    page = await api('learning/reviewed?' + query);
  } catch (error) {
    if (request !== reviewedRequest) return;
    throw error;
  }
  if (request !== reviewedRequest) return;
  reviewedResults.replaceChildren();
  if (!page.examples.length) reviewedResults.append(node('p', 'No reviewed examples on this page.'));
  for (const example of page.examples) {
    const card = reviewText(example);
    card.append(learningButton('Remove review', async () => {
      await api('learning/remove', {id: example.id, revision: example.revision});
      void refreshCoverage();
      await Promise.all([loadReviewedExamples(), updateLearningPreview()]);
    }));
    reviewedResults.append(card);
  }
  if (page.next_cursor) reviewedResults.append(learningButton('Next reviews', async () => {
    reviewedCursor = page.next_cursor;
    await loadReviewedExamples();
  }));
}

const learningModelLabel = node('label', 'Training model');
const learningModel = node('select');
learningModel.id = learningModelLabel.htmlFor = 'learning-model';
learningModel.setAttribute('aria-describedby', 'learning-model-status');
const learningModelStatus = node('p', '', 'muted');
learningModelStatus.id = 'learning-model-status';

const trainButton = learningButton('Train adapter', async () => {
  if (!learningPreview || learningPreview.model !== learningModel.value) return;
  await api('learning/train', {digest: learningPreview.digest, model: learningPreview.model});
  await refreshLearningState();
});
trainButton.disabled = true;
const exportQwen4 = learningButton('Save Qwen 4 dataset locally', async () => {
  if (!learningPreview || learningPreview.model !== learningModel.value) return;
  const result = await api('learning/export-qwen4', {digest: learningPreview.digest, model: learningPreview.model});
  learningNotice.textContent = 'Dataset saved to ' + result.directory;
});
exportQwen4.hidden = true;
const trialQwen4 = learningButton('Run local Qwen 4 trial', async () => {
  const preview = learningPreview;
  if (!preview?.canTest || preview.model !== learningModel.value) return;
  if (!window.confirm('Train a separate adapter on the reviewed examples? The GPU and up to 25 GiB of RAM will be in use for several minutes. Your chat model will stay unchanged.')) return;
  await api('learning/qwen-trial', {digest: preview.digest, model: preview.model});
  await refreshLearningState();
});
trialQwen4.hidden = true;
function trialDetails(result) {
  const detail = node('div', undefined, 'card');
  detail.append(node('h4', 'Qwen 4 trial · stored separately'),
    node('p', result.steps + ' steps · ' + result.held_out + ' held out · ' + result.skipped + ' over the token limit'),
    node('p', 'Held-out loss ' + result.before.toFixed(3) + ' → ' + result.after.toFixed(3) + '. Lower is better on these examples.'),
    node('small', result.directory));
  addTrialMetrics(detail, result);
  if (result.after > result.before || result.style_after > result.style_before) {
    detail.append(node('p', 'Activation blocked. This trial predicted held-out replies less accurately. You can still compare answers and review the examples.', 'conflict'));
  }
  return detail;
}
const trainingSetup = node('section', undefined, 'card learning-setup');
const trainingPreview = node('details', undefined, 'learning-preview');
const trainingExamples = node('div', undefined, 'learning-examples');
trainingSetup.append(learningModelLabel, learningModel, learningModelStatus, trainingPreview);
trainingPreview.append(
  node('summary', 'Review training dataset'), learningOverview, trainButton, trialQwen4, exportQwen4,
  trainingExamples
);
trainingPreview.addEventListener('toggle', refreshLearningPreview);
learningModel.onchange = refreshLearningPreview;

function refreshLearningPreview() {
  updateLearningPreview().catch(error => { learningNotice.textContent = error.message; });
}

function setTrainButtonState() {
  const model = trainingModels.get(learningModel.value);
  trainButton.textContent = model ? 'Train ' + model.name : 'Train adapter';
  trainButton.disabled = !model?.available || !learningPreview
    || learningPreview.model !== model.id || learningJob.dataset.running === 'true';
  trainButton.hidden = Boolean(model?.trial);
  trialQwen4.hidden = !model?.trial;
  trialQwen4.disabled = !learningPreview?.canTest || learningPreview.model !== model?.id
    || learningJob.dataset.running === 'true';
  exportQwen4.hidden = !model?.dataset_export;
  exportQwen4.disabled = !learningPreview || learningPreview.model !== model?.id;
}

async function updateLearningPreview() {
  const request = ++learningPreviewRequest;
  const model = trainingModels.get(learningModel.value);
  chooseQwen(model);
  const lastComparisonDraft = $('learning-qwen-comparison')?.value;
  const lastComparisonModel = $('learning-qwen-comparison')?.dataset.model;
  learningPreview = null;
  setTrainButtonState();
  learningOverview.replaceChildren();
  trainingExamples.replaceChildren();
  learningModelStatus.textContent = model
    ? model.available ? model.base + ' · Ready to train' : model.reason || 'Training checkpoint unavailable.'
    : 'Loading local model choices…';
  if (!(trainingPreview.open || (selectedQwen && qwenPlan.open)) || !(model?.available || model?.dataset_export)) return;
  learningOverview.append(node('p', 'Preparing dataset preview…', 'muted'));
  let data;
  try {
    data = await api('learning/preview?' + new URLSearchParams({model: model.id}));
  } catch (error) {
    if (request !== learningPreviewRequest) return;
    learningOverview.replaceChildren(node('p', 'Could not prepare the dataset preview.', 'conflict'));
    if (qwenPlan.open) {
      planData = null;
      planChoices.replaceChildren(node('p', 'Could not read approved examples. Reopen to retry.', 'conflict'));
    }
    throw error;
  }
  if (request !== learningPreviewRequest) return;
  if (data.model !== model.id) throw new Error('The preview returned a different training model.');
  showPlanChoices(data);
  if (!trainingPreview.open) return;
  const fit = data.trial_fit || data;
  if (data.count && (data.available || model.dataset_export)) learningPreview = {digest: data.digest, model: data.model, canTest: Boolean(model.trial && fit.train_count && fit.evaluation_count)};
  setTrainButtonState();
  learningOverview.replaceChildren(node('p', data.count + (data.count === 1 ? ' example ready · ' : ' examples ready · ') + (data.counts?.chat || 0)
    + ' rated replies · ' + (data.counts?.source || 0) + ' imported examples'));
  if (model.dataset_export) learningOverview.append(node('p',
    data.train_count + ' for training · ' + data.evaluation_count + ' held out by source', 'muted'));
  else if (!data.available) learningOverview.append(node('p', 'The selected training checkpoint is unavailable.', 'conflict'));
  if (model.trial) {
    learningOverview.append(node('p', 'Local trials need at least two conversation or source groups. Each prompt and reply must fit together in 64 tokens. Longer examples are skipped.', 'muted'));
    if (data.trial_fit) learningOverview.append(node('p', 'Fits this trial · ' + fit.train_count
      + ' training · ' + fit.evaluation_count + ' held out · ' + fit.skipped + ' too long',
      fit.train_count && fit.evaluation_count ? 'muted' : 'conflict'));
    else if (data.count) learningOverview.append(node('p', 'Exact token counts unavailable. The trainer will check lengths.', 'muted'));
    if (data.latest_trial) {
      const comparison = node('form', undefined, 'card');
      const input = learningField(comparison, 'Try your Qwen 4 adapter', 'qwen-comparison', 'textarea');
      input.maxLength = 400;
      input.required = true;
      input.dataset.model = data.model;
      if (lastComparisonDraft && lastComparisonModel === data.model) input.value = lastComparisonDraft;
      const submit = node('button', 'Compare Qwen 4 answers', 'quiet');
      submit.type = 'submit';
      comparison.append(node('p', 'Compare a short message with and without the adapter. Both runs use the same prompt with tools and library search off. Chat stays unchanged.', 'muted'), submit);
      comparison.onsubmit = event => {
        event.preventDefault();
        learningTask(async () => {
          await api('learning/qwen-compare', {model: data.model, digest: data.latest_trial.digest, question: input.value});
          await refreshLearningState();
          learningJob.scrollIntoView({block: 'nearest'});
        });
      };
      if (data.latest_trial.digest !== data.digest) {
        learningOverview.append(node('p', 'This trial used an earlier selection. Its original examples are still approved.', 'muted'));
      }
      learningOverview.append(trialDetails(data.latest_trial), comparison);
    }
  }
  const groups = new Map();
  const kinds = {chat: 'Rated reply', grounded: 'Source answer', style: 'Your reply', recall: 'Dated statement'};
  for (const [index, pair] of data.pairs.entries()) {
    const example = node('details', undefined, 'card');
    const split = model.dataset_export ? (data.holdout_groups.includes(pair.group) ? 'Held out · ' : 'Training · ') : '';
    if (!groups.has(pair.group)) groups.set(pair.group, groups.size + 1);
    const kind = kinds[pair.id.split(':')[0]] || 'Example';
    example.append(node('summary', (index + 1) + '. ' + split + kind + ' · Group ' + groups.get(pair.group)
      + (data.trial_fit ? ' · ' + fit.lengths[index] + ' tokens' + (fit.lengths[index] > fit.limit ? ' · Skipped in trial' : '') : '')));
    // Don't build hundreds of hidden nodes for a full dataset preview.
    example.addEventListener('toggle', () => {
      if (example.open && example.childElementCount === 1) {
        example.append(node('p', 'Prompt'), node('pre', pair.question),
          node('p', 'Target answer'), node('pre', pair.answer),
          node('small', 'Example ID · ' + pair.id), node('small', 'Group ID · ' + pair.group));
      }
    });
    trainingExamples.append(example);
  }
}

const compareForm = node('form');
const compareQuestion = learningField(compareForm, 'Comparison question', 'compare-question', 'textarea');
compareQuestion.required = true;
compareQuestion.maxLength = 1000;
const compareLabel = node('label', 'Adapter');
compareLabel.htmlFor = 'learning-adapter';
const compareAdapter = node('select');
compareAdapter.id = compareLabel.htmlFor;
const compareButton = node('button', 'Compare with original model', 'quiet');
compareButton.type = 'submit';
const askAdapter = learningButton('Ask active adapter', async () => {
  await api('learning/ask', {question: compareQuestion.value});
  await refreshLearningState();
});
compareForm.append(compareLabel, compareAdapter, compareButton, askAdapter);
compareForm.onsubmit = event => {
  event.preventDefault();
  learningTask(async () => {
    await api('learning/compare', {question: compareQuestion.value, adapter: compareAdapter.value});
    await refreshLearningState();
  });
};

const idleForm = node('form', undefined, 'card learning-idle');
const idleFields = node('div', undefined, 'learning-idle-fields');
const idleEnableLabel = node('label', ' Train newly approved examples while JARVIS is idle');
const idleEnabled = node('input');
idleEnabled.type = 'checkbox';
idleEnabled.id = 'learning-idle-enabled';
idleEnableLabel.prepend(idleEnabled);
idleForm.append(node('h3', 'Idle training for smaller models'), idleEnableLabel, idleFields);
const idleModelLabel = node('label', 'Idle training model');
const idleModel = node('select');
idleModel.id = idleModelLabel.htmlFor = 'learning-idle-model';
const idleSelection = node('div');
idleSelection.append(idleModelLabel, idleModel);
const idleMinimum = node('div');
idleFields.append(idleSelection, idleMinimum);
const idleThreshold = learningField(idleMinimum, 'Minimum new examples', 'idle-threshold', 'number');
idleThreshold.required = true;
idleThreshold.min = '5';
idleThreshold.max = '64';
const idleSave = node('button', 'Save idle training', 'quiet');
idleSave.type = 'submit';
idleForm.append(idleSave);
let idleEdited = false;
idleForm.oninput = () => { idleEdited = true; };
idleForm.onsubmit = event => {
  event.preventDefault();
  learningTask(async () => {
    if (!idleModel.value || (idleEnabled.checked && !trainingModels.get(idleModel.value)?.available)) {
      throw new Error('Choose an available checkpoint for idle training.');
    }
    await api('learning/idle', {
      enabled: idleEnabled.checked, minimum_new_examples: idleThreshold.valueAsNumber, model: idleModel.value
    });
    idleEdited = false;
    await refreshLearningState();
  });
};

function trainedAnswer(result) {
  return typeof result === 'string' ? result : result?.answer || '';
}

let displayedLearningJob = '';
let displayedAdapters = '';

function renderTrainingModels(models, preferred) {
  const signature = JSON.stringify([models, preferred]);
  if (signature === displayedTrainingModels) return;
  displayedTrainingModels = signature;
  const selected = learningModel.value;
  const savedIdle = idleModel.value;
  trainingModels = new Map(models.map(model => [model.id, model]));
  function option(model) {
    const suffix = model.available ? '' : model.trial ? ' · Local trial' : (model.dataset_export ? ' · Dataset export' : ' · Unavailable');
    const item = node('option', model.name + suffix);
    item.value = model.id;
    return item;
  }
  learningModel.replaceChildren(...models.map(option));
  // Idle preferences accept supported profiles even if their assets are momentarily unavailable.
  idleModel.replaceChildren(...models.filter(model => model.trainable !== false).map(option));
  if (trainingModels.has(selected)) learningModel.value = selected;
  else learningModel.value = preferred || (models.find(model => model.available) || models[0])?.id || '';
  if (Array.from(idleModel.options).some(item => item.value === savedIdle)) idleModel.value = savedIdle;
  refreshLearningPreview();
}

async function refreshLearningState() {
  const request = ++learningStateRequest;
  learningStatePending = true;
  lastLearningPoll = performance.now();
  let data;
  try {
    data = await api('learning/state');
  } catch (error) {
    if (request !== learningStateRequest) return;
    throw error;
  } finally {
    if (request === learningStateRequest) learningStatePending = false;
  }
  if (request !== learningStateRequest) return;
  renderTrainingModels(data.models, data.preferred_model);
  const running = data.job?.state === 'running';
  learningJob.dataset.running = String(running);
  setTrainButtonState();
  const jobSignature = JSON.stringify(data.job);
  if (jobSignature !== displayedLearningJob) {
    displayedLearningJob = jobSignature;
    learningJob.replaceChildren();
    if (data.job) {
      const title = {compare: 'Comparison', train: 'Training', 'qwen-trial': 'Qwen 4 trial', 'qwen-evaluate': 'Writing and tool checks', ask: 'Adapter reply'}[data.job.action];
      const stage = data.job.progress?.stage?.replaceAll('_', ' ');
      const status = [title, data.job.state, stage].filter(Boolean).join(' · ');
      const text = node('p', status);
      text.setAttribute('role', 'status');
      learningJob.append(text);
      if (data.job.model) {
        learningJob.append(node('p', trainingModels.get(data.job.model)?.name || data.job.model, 'muted'));
      }
      const {done, total} = data.job.progress || {};
      if (running && Number.isFinite(done) && Number.isFinite(total) && total > 0) {
        const progress = node('progress');
        progress.max = total;
        progress.value = done;
        progress.setAttribute('aria-label', stage || title);
        learningJob.append(progress);
      }
      if (data.job.error) learningJob.append(node('p', data.job.error, 'conflict'));
      if (data.job.action === 'qwen-evaluate' && data.job.state === 'complete') {
        addEvaluation(learningJob, data.job.result);
      }
      if (!running && data.job.action.startsWith('qwen-') && data.job.model === selectedQwen) refreshQwenPanels();
      if (running) learningJob.append(learningButton('Stop Learning job', async () => {
        await api('learning/stop', {});
        await refreshLearningState();
      }));
      if (data.job.action === 'qwen-trial' && data.job.state === 'complete') {
        if (trainingPreview.open && learningModel.value === data.job.model) {
          refreshLearningPreview();
        } else {
          learningJob.append(trialDetails(data.job.result));
        }
      }
      if (data.job.action === 'ask' && data.job.state === 'complete') {
        learningJob.append(node('pre', trainedAnswer(data.job.result)));
      }
      if (data.job.action === 'compare' && data.job.state === 'complete') {
        learningJob.append(node('h4', 'Original model'), node('pre', trainedAnswer(data.job.result.base)),
          node('h4', 'Adapter'), node('pre', trainedAnswer(data.job.result.adapter)));
      }
    }
  }
  if (!idleEdited) {
    idleEnabled.checked = data.idle.enabled;
    idleThreshold.value = data.idle.minimum_new_examples;
    idleModel.value = data.idle.model;
  }
  const adapterSignature = JSON.stringify([data.active, data.blocked, data.runs, displayedTrainingModels]);
  compareForm.hidden = !data.active && !data.runs.some(run => run.report);
  compareButton.disabled = running || !data.runs.some(run => run.report);
  askAdapter.disabled = !data.active || running;
  if (adapterSignature === displayedAdapters) return;
  displayedAdapters = adapterSignature;
  const selected = compareAdapter.value;
  compareAdapter.replaceChildren();
  adapterResults.replaceChildren(node('p', data.blocked ? 'The saved adapter is blocked. Choose another version or roll back.'
    : data.active ? 'Active adapter ' + data.active : 'Original model is active.'));
  for (const run of data.runs) {
    if (!run.report) continue;
    const model = trainingModels.get(run.model);
    const base = model?.name || run.report.base || 'Base model unavailable';
    const option = node('option', base + ' · ' + run.id.slice(0, 8) + (run.created_at ? ' · ' + run.created_at : ''));
    option.value = run.id;
    compareAdapter.append(option);
    const card = node('article', undefined, 'card');
    card.append(node('h4', base + ' adapter'), node('small', run.id));
    if (run.report.revision) card.append(node('p', 'Base revision ' + run.report.revision, 'muted'));
    card.append(node('p', (run.report.steps ?? 0) + ' training steps'));
    if (typeof run.report.heldout_loss_after === 'number') {
      card.append(node('p', 'Held-out loss ' + run.report.heldout_loss_before.toFixed(3) + ' → '
        + run.report.heldout_loss_after.toFixed(3) + ' · lower means the model better predicts these example answers.'));
    } else card.append(node('p', 'No held-out comparison. Include examples from more conversations for a quality check.', 'muted'));
    if (run.activation_block) card.append(node('p', 'Activation blocked. ' + run.activation_block, 'conflict'));
    else if (run.id !== data.active) card.append(learningButton('Activate adapter', async () => {
      await api('learning/activate', {id: run.id});
      learningNotice.textContent = 'Adapter activated.';
      await refreshLearningState();
    }));
    adapterResults.append(card);
  }
  if (Array.from(compareAdapter.options).some(option => option.value === selected)) compareAdapter.value = selected;
  if (data.active || data.blocked) adapterResults.append(learningButton('Roll back active adapter', async () => {
    await api('learning/rollback', {});
    await refreshLearningState();
  }));
}

async function openLearning() {
  void refreshCoverage();
  await Promise.all([
    refreshLearningState(),
    api('learning/accounts').then(accounts => {
      accountList.replaceChildren(...Array.from(new Set([
        ...accounts.linked_accounts.map(row => row.author), ...accounts.owner_aliases
      ]), author => node('option', author)));
      for (const [list, items, title] of [
        [learningImports, accounts.imports, 'filename'], [learningProjects, accounts.projects, 'name']
      ]) list.replaceChildren(...items.map(item => {
        const option = node('option', item[title]);
        option.value = item.id;
        return option;
      }));
    }),
  ]);
}

const adapters = node('section', undefined, 'card');
adapters.append(node('h3', 'Smaller model adapters'), adapterResults, compareForm);
compareForm.hidden = true;
const learningHeading = node('div', undefined, 'workspace-heading');
learningHeading.append(node('h2', 'Local training'),
  node('p', 'Choose a model, review examples and compare the results before switching adapters.', 'muted'));
// Jump within the live form. No accordion is opened and no training starts.
const learningJump=node('nav',undefined,'learning-jump');
learningJump.setAttribute('aria-label','Training steps');
for (const [number,title,part] of [
  [1,'Choose model',trainingSetup],[2,'Review inbox',prioritySection],
  [3,'Writing samples',candidateForm],[4,'Reviewed data',reviewedDetails]
]){
  const button=node('button',undefined,'quiet');
  button.type='button';
  button.append(node('span',String(number)),title);
  button.onclick=()=>{
    part.tabIndex=-1;
    part.focus({preventScroll:true});
    part.scrollIntoView({block:'start'});
  };
  learningJump.append(button);
}
learningPanel.append(
  learningHeading, learningJump, learningNotice, learningJob, trainingSetup, prioritySection, candidateForm,
  groundedDetails, reviewedDetails, adapters, idleForm
);
// Keep active job feedback responsive while avoiding background polling for
// a hidden tab or a closed Learning page. Never overlap polling requests.
function pollLearning() {
  if (!state.token || $('shell').hidden || learningPanel.hidden || document.hidden || learningAction || learningStatePending) return;
  if (qwenPlan.open) void readQwenPlan();
  refreshLearningState().catch(error => { learningNotice.textContent = error.message; });
}
document.addEventListener('visibilitychange', pollLearning);
setInterval(() => {
  if (learningJob.dataset.running === 'true' || trainingPreview.open || performance.now() - lastLearningPoll >= 15000) {
    pollLearning();
  }
}, 3000);

// The selected checkpoint and ordered example digest travel with every action.
// Details remain local to this tab. Opening them never starts a model.
const qwenPlan = node('details', undefined, 'learning-preview qwen-plan');
const qwenVersions = node('details', undefined, 'learning-preview qwen-versions');
const planStatus = node('div'), planChoices = node('div'), versionList = node('div');
const planTitle = node('summary', 'Automatic Qwen training');
qwenPlan.append(planTitle,
  node('p', 'Choose a set of approved text examples. JARVIS trains once after five quiet minutes, when the chat model has unloaded and enough memory is free. New approvals require a new plan.', 'muted'),
  planStatus, planChoices);
qwenVersions.append(node('summary', 'Personal chat adapters'),
  node('p', 'An adapter changes personal replies for this checkpoint. Project chats keep their original model. Switching clears the loaded model.', 'muted'),
  node('p', 'JARVIS blocks activation if held-out loss increases overall or on writing style, or if the adapter fails a check the base model passed.', 'muted'),
  versionList);
qwenPlan.hidden = qwenVersions.hidden = true;
trainingSetup.append(qwenPlan, qwenVersions);
let planRequest = 0, versionRequest = 0, selectedQwen = '', planSignature = '', planData = null;

function chooseQwen(model) {
  const target = model?.dataset_export ? model.id : '';
  if (selectedQwen === target) return;
  selectedQwen = target;
  ++planRequest;
  ++versionRequest;
  planSignature = '';
  planData = null;
  planTitle.textContent = 'Automatic Qwen training';
  planChoices.replaceChildren();
  planStatus.replaceChildren();
  versionList.replaceChildren();
  qwenPlan.hidden = qwenVersions.hidden = !target;
  if (target) refreshQwenPanels();
}

function refreshQwenPanels() {
  if (qwenPlan.open) void readQwenPlan();
  if (qwenVersions.open) void readQwenVersions();
}

async function readQwenPlan() {
  const id = ++planRequest, model = selectedQwen;
  if (!model || !qwenPlan.open) return;
  try {
    const data = await api('learning/qwen-plan?' + new URLSearchParams({model}));
    if (id === planRequest && qwenPlan.open && selectedQwen === model) showQwenPlan(data);
  } catch (error) {
    if (id !== planRequest) return;
    planSignature = '';
    planStatus.replaceChildren(node('p', error.message, 'conflict'));
  }
}

function showQwenPlan(data) {
  if (selectedQwen !== data.model || !qwenPlan.open) return;
  const signature = JSON.stringify(data);
  if (planSignature === signature) return;
  planSignature = signature;
  const plan = data.plan, drop = data.drop;
  const label = {off: 'Off', waiting: 'Waiting for files', idle: 'Waiting for idle time',
    running: 'Running', complete: 'Completed', stopped: 'Stopped', interrupted: 'Interrupted', error: 'Needs review'};
  planTitle.textContent = 'Automatic Qwen training · ' + label[plan.state];
  const folder = node('details');
  folder.open = planStatus.querySelector('details')?.open || false;
  folder.append(node('summary', 'Model folder · ' + drop.present + ' of ' + drop.files.length + ' parts'),
    node('p', 'Put both parts directly in this folder. Only the filenames and SHA-256 checksums for the selected checkpoint are accepted. A missing checkpoint needs about 32 GB for a managed copy. The original files stay here.'),
    node('code', drop.folder));
  for (const name of drop.files) folder.append(node('code', name));
  if (drop.error) folder.append(node('p', drop.error, 'conflict'));
  planStatus.replaceChildren(folder);
  if (plan.state !== 'off') {
    planStatus.append(node('p', (plan.trigger === 'drop' ? 'Model folder' : 'Installed model') + ' · '
      + plan.training + ' training · ' + plan.held_out + ' held out · Selection ' + plan.digest.slice(0, 10)));
    planStatus.append(learningButton('Disable this plan', async () => {
      if (selectedQwen !== data.model) return;
      const result = await api('learning/qwen-disable', {model: data.model});
      ++planRequest;
      showQwenPlan(result);
      await refreshLearningState();
    }));
  }
  if (plan.reason) planStatus.append(node('p', plan.reason, plan.state === 'error' ? 'conflict' : 'muted'));
  planStatus.append(learningButton('Refresh plan', readQwenPlan));
}

function showPlanChoices(data) {
  if (!qwenPlan.open || selectedQwen !== data.model) return;
  if (!data.count) {
    planData = null;
    planChoices.replaceChildren(node('p', 'Approve examples from two or more conversations or sources below to create a plan.'));
    return;
  }
  // Closing the general preview or receiving a polling result should never
  // expand a user's pinned subset or restore previously unchecked items.
  const saved = data.saved_selection;
  const signature = JSON.stringify([data.digest, data.trial_fit, trainingModels.get(data.model)?.trial, saved]);
  if (signature === planData?.signature) return;
  const selection = node('div', undefined, 'plan-selection');
  const groups = new Map();
  const checks = [];
  // Keep unsaved choices across preview refreshes. Newly approved replies do
  // not silently join an existing selection, even after closing the panel.
  const prior = planData?.checks;
  const selected = prior && new Set(prior.filter(row => row.check.checked).map(row => row.pair.id));
  const kindNames = {style: 'Your reply', recall: 'Dated statement', grounded: 'Source answer', chat: 'Rated chat'};
  data.pairs.forEach((pair, i) => {
    const kind = pair.id.split(':')[0];
    if (!groups.has(pair.group)) groups.set(pair.group, groups.size + 1);
    const tokens = data.trial_fit?.lengths[i];
    const fits = !data.trial_fit || tokens <= data.trial_fit.limit;
    const row = node('div'), label = node('label'), check = node('input'), split = node('small');
    check.type = 'checkbox';
    check.disabled = !fits;
    check.checked = fits && (selected ? selected.has(pair.id) : !saved || saved.indices.includes(i));
    label.append(check, document.createTextNode('#' + (i + 1) + ' · ' + kindNames[kind] + ' · Group '
      + groups.get(pair.group) + (tokens ? ' · ' + tokens + ' tokens' : '')));
    const details = node('details');
    details.append(node('summary', 'Check text'));
    details.ontoggle = () => {
      if (details.open && details.childElementCount === 1) details.append(
        node('p', 'Prompt'), node('pre', pair.question), node('p', 'Target reply'), node('pre', pair.answer));
    };
    row.append(label, split, details);
    selection.append(row);
    checks.push({pair, check, kind, split});
  });
  const tally = node('p');
  const trigger = node('select');
  trigger.setAttribute('aria-label', 'Automatic training trigger');
  if (trainingModels.get(data.model)?.trial) trigger.append(new Option('Use the installed model when idle', 'installed'));
  trigger.append(new Option('Wait for files in JarvisModels', 'drop'));
  if ((planData?.trigger.value || saved?.trigger) === 'drop') trigger.value = 'drop';
  planData = {signature, checks, trigger};
  const confirm = learningButton('Save and enable plan', async () => {
    if (!qwenPlan.open || selectedQwen !== data.model || signature !== planData?.signature) return;
    const ids = checks.filter(row => row.check.checked).map(row => row.pair.id);
    const body = {model: data.model, digest: data.digest, trigger: trigger.value, ids};
    const result = await api('learning/qwen-plan', body);
    if (selectedQwen !== data.model) return;
    ++planRequest;
    showQwenPlan(result);
    planStatus.scrollIntoView({block: 'nearest'});
  });
  confirm.className = 'primary';
  function syncSelection() {
    const chosen = checks.filter(row => row.check.checked);
    const groups = new Set(chosen.map(row => row.pair.group));
    const order = data.group_order.filter(group => groups.has(group));
    const holdout = new Set(order.length < 2 ? [] : order.slice(0, Math.max(1, Math.floor(order.length / 5))));
    let held = 0;
    for (const row of checks) {
      if (row.check.disabled) row.split.textContent = 'Too long';
      else if (!row.check.checked) row.split.textContent = 'Excluded';
      else if (holdout.has(row.pair.group)) {row.split.textContent = 'Held out'; ++held;}
      else row.split.textContent = 'Training';
    }
    confirm.disabled = groups.size < 2;
    tally.textContent = groups.size < 2 ? 'Choose at least two groups.' :
      (chosen.length - held) + ' for training · ' + held + ' held out · ' + groups.size + ' groups';
  }
  function pick(label, kinds) {
    const button = node('button', label, 'quiet');
    button.type = 'button';
    button.onclick = () => {
      for (const row of checks) row.check.checked = !row.check.disabled && kinds.includes(row.kind);
      syncSelection();
    };
    return button;
  }
  selection.onchange = syncSelection;
  planChoices.replaceChildren(node('h4', 'Choose the training examples'),
    node('p', 'Check the text and adjust the selection. Entire source groups stay together for evaluation.', 'muted'),
    pick('Writing style', ['style']), pick('Statements and sources', ['recall', 'grounded']),
    pick('All eligible', Object.keys(kindNames)), selection, tally, trigger);
  if (saved && saved.total > saved.indices.length) planChoices.append(node('p',
    'Some saved examples are outside this preview or no longer approved. Saving replaces the plan with just the checked examples.', 'conflict'));
  if (!data.trial_fit) planChoices.append(node('p', 'JARVIS will check the token count once the model is available. If any selected text is too long, training pauses.', 'muted'));
  planChoices.append(node('p', 'Saving replaces this checkpoint’s plan. A trial can use the GPU and up to 25 GiB of RAM. Activate the result separately in Personal chat adapters.', 'muted'), confirm);
  syncSelection();
}

function addTrialMetrics(container, row) {
  if (row.style_held_out) {
    const summary = row.style_improved + ' of ' + row.style_held_out + ' held-out style replies had lower loss.';
    if (row.style_conversations?.length) {
      const breakdown = node('details');
      breakdown.append(node('summary', summary));
      for (const group of row.style_conversations) breakdown.append(node('p', 'Conversation ' + group.number +
        ' · ' + group.count + ' replies · ' + group.before.toFixed(3) + ' → ' + group.after.toFixed(3)));
      container.append(breakdown);
    } else container.append(node('p', summary));
  }
  const memory = [];
  if (row.peak_scope_memory_mib) memory.push((row.peak_scope_memory_mib / 1024).toFixed(2) + ' GiB peak job memory');
  if (row.peak_torch_reserved_mib) memory.push((row.peak_torch_reserved_mib / 1024).toFixed(2) + ' GiB reserved by PyTorch on the GPU');
  if (memory.length) container.append(node('p', memory.join(' · '), 'muted'));
}

function addEvaluation(container, report) {
  const results = node('details');
  results.append(node('summary', 'Checks passed · Base ' + report.passed.base + '/' + report.total +
    ' · Adapter ' + report.passed.adapter + '/' + report.total));
  for (const [key, passed] of Object.entries(report.synthetic_checks.base)) {
    results.append(node('p', key.replaceAll('_', ' ') + ' · Base ' + (passed ? 'pass' : 'fail') +
      ' · Adapter ' + (report.synthetic_checks.adapter[key] ? 'pass' : 'fail')));
  }
  container.append(results);
  if (report.regressions.length) container.append(node('p', 'Regressions · ' + report.regressions.join(', ').replaceAll('_', ' '), 'conflict'));
}

async function readQwenVersions() {
  const model = selectedQwen, request = ++versionRequest;
  if (!model || !qwenVersions.open) return;
  try {
    const result = await api('learning/qwen-adapters?' + new URLSearchParams({model}));
    if (request === versionRequest && model === selectedQwen && qwenVersions.open) showQwenVersions(result);
  } catch (error) {
    if (request === versionRequest) versionList.replaceChildren(node('p', error.message, 'conflict'));
  }
}

function showQwenVersions(data) {
  if (data.model !== selectedQwen) return;
  versionList.replaceChildren(node('p', data.blocked
    ? 'The previous selection is no longer valid. Personal chat uses the base model.'
    : data.active ? 'Active in personal chat · ' + data.active.slice(0, 10) : 'Personal chat uses the base model.'));
  async function switchVersion(action, extra = {}) {
    if (data.model !== selectedQwen) return;
    const result = await api('learning/qwen-' + action, {model: data.model, ...extra});
    if (data.model !== selectedQwen) return;
    ++versionRequest;
    showQwenVersions(result);
    await refreshModelPower();
  }
  if (data.active || data.blocked) versionList.append(learningButton('Use base Qwen', () => switchVersion('activate', {adapter_id: null})));
  if (data.active || data.previous) versionList.append(learningButton('Roll back Qwen', () => switchVersion('rollback')));
  if (!data.candidates.length) versionList.append(node('p', 'No verified adapters yet. Run a trial from your reviewed dataset.', 'muted'));
  for (const row of data.candidates) {
    const card = node('article', undefined, 'card');
    card.append(node('h4', (row.id === data.active ? 'Active · ' : 'Adapter · ') + row.id.slice(0, 10)),
      node('p', row.steps + ' steps · ' + row.held_out + ' held out · Loss ' + row.before.toFixed(3) + ' → ' + row.after.toFixed(3)),
      node('p', 'Lower loss means better prediction of the held-out replies. A small sample may miss regressions.', 'muted'));
    addTrialMetrics(card, row);
    if (row.evaluation) addEvaluation(card, row.evaluation);
    else card.append(node('p', 'No checks recorded. Test this adapter before using it.', 'muted'));
    card.append(learningButton('Test writing and tools', async () => {
      if (data.model !== selectedQwen) return;
      await api('learning/qwen-evaluate', {model: data.model, adapter_id: row.id});
      await refreshLearningState();
      learningJob.scrollIntoView({block: 'nearest'});
    }));
    if (row.activation_block) card.append(node('p', 'Activation blocked. ' + row.activation_block, 'conflict'));
    else if (data.active !== row.id) card.append(learningButton('Use in personal chat', async () => {
      const warning = !row.evaluation ? 'This adapter has no recorded checks. ' : '';
      if (window.confirm(warning + 'Use adapter ' + row.id.slice(0, 10) + ' in personal Qwen replies? You can switch back to the base model.')) {
        await switchVersion('activate', {adapter_id: row.id});
      }
    }));
    versionList.append(card);
  }
  versionList.append(learningButton('Refresh chat adapters', readQwenVersions));
}

qwenPlan.ontoggle = () => {
  if (qwenPlan.open) {
    void readQwenPlan();
    refreshLearningPreview();
  } else {
    ++planRequest;
    planData = null;
    planChoices.replaceChildren();
  }
};
qwenVersions.ontoggle = () => {
  if (qwenVersions.open) void readQwenVersions();
  else {
    ++versionRequest;
    versionList.replaceChildren();
  }
};
