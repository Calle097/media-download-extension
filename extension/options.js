// Options: setup status, the default download folder (picked with the helper's folder
// dialog), logged-in sites and shortcuts.

const $ = id => document.getElementById(id);
// Chrome names the toolbar-button shortcut itself; the other one uses its manifest description.
const COMMAND_NAMES = { _execute_action: 'Activate the extension (toolbar button)' };

function renderSetup(setup) {
  $('checks').replaceChildren(...setup.rows.map(({ name, state, detail }) => {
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

// Logged-in sites. Each one is a Chrome permission (loginSites() in helper.js), so Chrome asks
// you before one is added, and removing one takes the permission back.
async function renderSites() {
  const sites = await loginSites();
  if (!sites.length) {
    const none = element('li', 'None yet.');
    none.className = 'muted';
    $('sites').replaceChildren(none);
    return;
  }
  $('sites').replaceChildren(...sites.map(site => {
    const remove = element('button', 'Remove');
    remove.className = 'link';
    remove.addEventListener('click', () => removeSite(site).catch(e => showSiteError(e.message)));
    const li = element('li', '');
    li.append(element('span', site), remove);
    return li;
  }));
}

// Call it straight from a click, before any await: Chrome only asks during one.
// Resolves to false if you say no.
function allowSite(site) {
  return chrome.permissions.request({ permissions: ['cookies'], origins: [loginOrigin(site)] });
}

async function removeSite(site) {
  const others = (await loginSites()).filter(s => s !== site);
  await chrome.permissions.remove({ origins: [loginOrigin(site)], ...(!others.length && { permissions: ['cookies'] }) });
}

// "youtube.com", "www.youtube.com" or a whole address -> "youtube.com"; null if it's none of those.
function parseSite(text) {
  const input = text.trim();
  if (!input) return null;
  try {
    return siteOf(new URL(input.includes('://') ? input : `https://${input}`).hostname);
  } catch {
    return null;
  }
}

function showSiteError(message) {
  $('site-error').textContent = message;
  $('site-error').hidden = !message;
}

$('add-site').addEventListener('submit', async event => {
  event.preventDefault();
  showSiteError('');
  const site = parseSite($('site').value);
  if (!site) {
    showSiteError("Type a site's address, like youtube.com.");
    return;
  }
  try {
    if (await allowSite(site)) $('site').value = '';
  } catch (e) {
    showSiteError(e.message);
  }
});

// Opened from a "Download failed" notification's button: offer that site, then try again.
async function showPendingLogin() {
  if (location.hash !== '#login') return;
  const { pendingLogin } = await chrome.storage.session.get('pendingLogin');
  if (!pendingLogin) return;
  const site = siteOf(new URL(pendingLogin.url).hostname);
  // The title is still the address when yt-dlp failed before it found one.
  const quoted = pendingLogin.title && pendingLogin.title !== pendingLogin.url ? `“${pendingLogin.title}”` : null;
  $('pending-text').textContent = `${quoted ?? 'This video'} needs an account on ${site}.`;
  $('pending-allow').textContent = `Use my Chrome login for ${site} and try again`;
  $('pending').hidden = false;
  $('pending-allow').addEventListener('click', async () => {
    showSiteError('');
    try {
      if (!(await allowSite(site))) return;
      await chrome.runtime.sendMessage({ type: 'retry-with-login' });
    } catch (e) {
      showSiteError(e.message);
      return;
    }
    $('pending-text').textContent = `Downloading ${quoted ?? 'it'} again, with your login for ${site}.`;
    $('pending-allow').hidden = true;
  });
  $('logins').scrollIntoView();
}

chrome.permissions.onAdded.addListener(renderSites);
chrome.permissions.onRemoved.addListener(renderSites);

render();
renderSites();
showPendingLogin();
checkSetup();
