// Options: setup status, the default download folder (picked with the helper's folder
// dialog) and shortcuts.

const $ = id => document.getElementById(id);
const COMMAND_NAMES = { _execute_action: 'Download this page', 'download-to': 'Download to…' };

// One row per requirement: state is 'ok', 'bad' (required, missing) or 'optional' (missing, not required).
function renderSetup(setup) {
  const t = setup.tools;
  const rows = !t ? [['Helper', 'bad', setup.problems[0]]] : [
    ['Helper', 'ok', `Running (Python ${t.python})`],
    ['yt-dlp', t.ytdlp ? 'ok' : 'bad', t.ytdlp ?? t.ytdlp_problem],
    ['ffmpeg', t.ffmpeg ? 'ok' : 'bad', t.ffmpeg ?? 'Not found on PATH. Needed to merge video and audio.'],
    ['deno', t.deno ? 'ok' : 'optional', t.deno ?? 'Not found. Optional; some YouTube formats need it.'],
    ['yt-dlp config', t.config ? 'ok' : 'optional', t.config ?? 'None (optional): %APPDATA%\\yt-dlp\\config.txt'],
  ];
  $('checks').replaceChildren(...rows.map(([name, state, detail]) => {
    const li = element('li', '');
    li.className = state;
    li.append(element('b', name), element('span', detail));
    return li;
  }));
}

async function checkSetup() {
  $('recheck').disabled = true;
  renderSetup(await runSetupCheck());
  $('recheck').disabled = false;
}

$('recheck').addEventListener('click', checkSetup);

async function render() {
  const { folder } = await chrome.storage.local.get('folder');
  $('folder').textContent = folder ?? 'Your Downloads folder (default)';
  $('folder').classList.toggle('default', !folder);
  $('reset').disabled = !folder;

  const rows = (await chrome.commands.getAll()).flatMap(command => [
    element('dt', COMMAND_NAMES[command.name] ?? command.description),
    element('dd', command.shortcut || 'Not set'),
  ]);
  $('shortcuts').replaceChildren(...rows);
}

function element(tag, text) {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
}

function showError(message) {
  $('error').textContent = message;
  $('error').hidden = !message;
}

$('change').addEventListener('click', async () => {
  showError('');
  $('change').disabled = true;
  try {
    const { folder } = await chrome.storage.local.get('folder');
    const reply = await callHelper({ type: 'pick_folder', initial: folder, title: 'Choose the default download folder' });
    if (!reply.ok) throw new Error(reply.error);
    if (reply.folder) await chrome.storage.local.set({ folder: reply.folder });
  } catch (e) {
    showError(e.message);
  } finally {
    $('change').disabled = false;
    render();
  }
});

$('reset').addEventListener('click', async () => {
  await chrome.storage.local.remove('folder');
  render();
});

$('edit-shortcuts').addEventListener('click', () => chrome.tabs.create({ url: 'chrome://extensions/shortcuts' }));

render();
checkSetup();
