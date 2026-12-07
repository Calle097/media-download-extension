// Sends URLs to the native helper (host/host.py), which runs yt-dlp, and shows how it goes:
// progress on the toolbar badge and tooltip, a panel (panel.html) while downloads are running,
// and a notification when each one finishes or fails.

importScripts('helper.js');

const MENU = { parent: 'ytdlp', download: 'ytdlp-download', downloadTo: 'ytdlp-download-to' };
// key -> { url, folder, title, percent, speed, eta, downloaded, total, logId, port, done, cancelling }
const active = new Map();
const panels = new Set(); // ports of open panels
let setupState = { problems: [], blocking: false }; // last runSetupCheck(): "!" on the icon while idle

chrome.runtime.onInstalled.addListener(() => {
  const contexts = ['page', 'frame', 'link', 'image', 'selection', 'video', 'audio'];
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: MENU.parent, title: 'Download with yt-dlp', contexts });
    chrome.contextMenus.create({ id: MENU.download, parentId: MENU.parent, title: 'Download', contexts });
    chrome.contextMenus.create({ id: MENU.downloadTo, parentId: MENU.parent, title: 'Download to…', contexts });
  });
  runSetupCheck();
});

chrome.runtime.onStartup.addListener(() => runSetupCheck());

chrome.storage.session.get('setup').then(({ setup }) => {
  setupState = setup ?? setupState;
  render();
});

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'session' && changes.setup) {
    setupState = changes.setup.newValue ?? { problems: [], blocking: false };
    render();
  }
});

// Fires only while nothing is downloading; otherwise the icon opens the panel (see render()).
chrome.action.onClicked.addListener(tab => startDownload(tab.url));

chrome.runtime.onConnect.addListener(port => {
  if (port.name !== 'panel') return;
  panels.add(port);
  port.onDisconnect.addListener(() => {
    panels.delete(port);
    render(); // the icon may go back to one-click download now
  });
  port.onMessage.addListener(msg => {
    if (msg.type === 'cancel') cancel(msg.key);
    if (msg.type === 'start') startDownload(msg.url, { pickFolder: Boolean(msg.pickFolder) });
  });
  port.postMessage({ downloads: snapshot() });
});

chrome.commands.onCommand.addListener((command, tab) => {
  if (command === 'download-to') startDownload(tab?.url, { pickFolder: true });
});

chrome.contextMenus.onClicked.addListener(onMenuClick);

function onMenuClick(info, tab) {
  if (info.menuItemId === MENU.download) startDownload(urlFromMenu(info, tab));
  if (info.menuItemId === MENU.downloadTo) startDownload(urlFromMenu(info, tab), { pickFolder: true });
}

// A notification remembers what clicking it opens: the downloaded file, or the log of a failure.
chrome.notifications.onClicked.addListener(async id => {
  const { [id]: target } = await chrome.storage.session.get(id);
  chrome.notifications.clear(id);
  const request = target?.file ? { type: 'show_file', path: target.file }
    : target?.logId ? { type: 'open_log', id: target.logId } : null;
  if (!request) return;
  try {
    const reply = await callHelper(request);
    if (!reply.ok) console.warn('yt-dlp helper:', reply.error);
  } catch (e) {
    console.warn('yt-dlp helper:', e.message);
  }
});

chrome.notifications.onClosed.addListener(id => chrome.storage.session.remove(id));

// A link wins. A <video>/<audio> source is used only if it is a real http(s) URL;
// blob: and data: sources mean the page streams it. Next comes the embedded frame that was
// right-clicked (an embedded player, say), unless it has no web address of its own
// (about:blank, often an ad); then the page.
function urlFromMenu(info, tab) {
  const web = url => /^https?:/i.test(url ?? '');
  if (info.linkUrl) return info.linkUrl;
  const media = info.mediaType === 'video' || info.mediaType === 'audio';
  if (media && web(info.srcUrl)) return info.srcUrl;
  if (web(info.frameUrl)) return info.frameUrl;
  return info.pageUrl ?? tab?.url;
}

// If the last check found a problem, check again (it may be fixed by now). When no download
// can work (no helper or no yt-dlp), open Options, which says what's missing.
async function setupBlocksDownloads() {
  const { setup } = await chrome.storage.session.get('setup');
  if (!setup?.problems.length) return false;
  const fresh = await runSetupCheck();
  if (fresh.blocking) chrome.runtime.openOptionsPage();
  return fresh.blocking;
}

async function startDownload(url, { pickFolder = false } = {}) {
  if (!/^https?:\/\//i.test(url ?? '')) {
    notify({ title: "Can't download this", message: `Only http(s) pages work, not ${url || 'this tab'}.` });
    return;
  }
  if (await setupBlocksDownloads()) return;

  // No folder set means the helper uses the Downloads folder.
  let { folder, lastPicked } = await chrome.storage.local.get(['folder', 'lastPicked']);
  if (pickFolder) {
    try {
      const reply = await callHelper({
        type: 'pick_folder',
        initial: lastPicked ?? folder,
        title: `Download to… (${new URL(url).hostname})`,
      });
      if (!reply.ok) throw new Error(reply.error);
      if (!reply.folder) return; // cancelled
      folder = reply.folder;
      await chrome.storage.local.set({ lastPicked: folder });
    } catch (e) {
      notify({ title: 'Download failed', message: e.message });
      return;
    }
  }

  // Two yt-dlp runs writing the same file would trip over each other's partial files.
  // (No await between this check and active.set below, so a double-click can't slip through.)
  if ([...active.values()].some(job => job.url === url && job.folder === folder)) {
    notify({ title: 'Already downloading', message: url });
    return;
  }

  // An open port also keeps this service worker alive until the download ends.
  const port = chrome.runtime.connectNative(HOST);
  const key = crypto.randomUUID();
  const job = { url, folder, title: url, percent: null, logId: null, port, done: false, cancelling: false };
  active.set(key, job);
  render();
  port.onMessage.addListener(msg => onHelperMessage(key, job, msg));
  port.onDisconnect.addListener(() => {
    const error = chrome.runtime.lastError?.message;
    if (!job.done) finish(key, job, { ok: false, error: explainHelperError(error) });
  });
  port.postMessage({ type: 'download', url, folder });
}

function onHelperMessage(key, job, msg) {
  switch (msg.type) {
    case 'started':
      job.logId = msg.id;
      break;
    case 'title':
      job.title = msg.title;
      break;
    case 'progress':
      Object.assign(job, {
        percent: msg.percent, speed: msg.speed, eta: msg.eta, downloaded: msg.downloaded, total: msg.total,
      });
      break;
    case 'done':
      finish(key, job, msg);
      return;
  }
  render();
}

function cancel(key) {
  const job = active.get(key);
  if (!job || job.cancelling) return;
  job.cancelling = true;
  job.port.postMessage({ type: 'cancel' });
  render();
}

// What the panel shows.
function snapshot() {
  return [...active].map(([key, { title, percent, speed, eta, downloaded, total, cancelling }]) =>
    ({ key, title, percent, speed, eta, downloaded, total, cancelling }));
}

function finish(key, job, result) {
  job.done = true;
  active.delete(key);
  render();
  if (result.cancelled) return;
  if (result.ok) {
    notify(
      { title: 'Downloaded', message: result.file ? baseName(result.file) : job.title,
        ...(result.file && { contextMessage: 'Click to show in folder' }) },
      { file: result.file },
    );
  } else {
    notify(
      { title: 'Download failed', message: `${job.title}\n${result.error}`,
        ...(job.logId && { contextMessage: 'Click to open the log' }) },
      { logId: job.logId },
    );
    runSetupCheck(); // a missing tool shows up on the icon
  }
}

// Badge: progress of a single download, or the number of downloads running; the tooltip has
// a line per download. With nothing running, a red "!" if the setup check found a problem.
// While anything runs, or a panel is still open, clicking the icon opens (or closes) the panel
// instead of starting a download.
function render() {
  const jobs = [...active.values()];
  chrome.action.setPopup({ popup: jobs.length || panels.size ? 'panel.html' : '' });
  const downloads = snapshot();
  for (const panel of panels) panel.postMessage({ downloads });
  if (!jobs.length && setupState.problems.length) {
    const next = setupState.blocking ? 'Click for details.' : 'Details: Options → Setup.';
    chrome.action.setBadgeBackgroundColor({ color: '#d93025' });
    chrome.action.setBadgeText({ text: '!' });
    chrome.action.setTitle({ title: `yt-dlp setup problem:\n${setupState.problems.join('\n')}\n${next}` });
    return;
  }
  let badge = '';
  if (jobs.length > 1) badge = String(jobs.length);
  else if (jobs.length === 1) badge = jobs[0].percent == null ? '…' : `${Math.floor(jobs[0].percent)}%`;
  chrome.action.setBadgeBackgroundColor({ color: '#1a73e8' });
  chrome.action.setBadgeText({ text: badge });
  chrome.action.setTitle({
    title: jobs.length
      ? `${jobs.map(job => `${describeProgress(job)}  ${job.title}`).join('\n')}\nClick to see or cancel downloads.`
      : 'Download with yt-dlp',
  });
}

async function notify(options, target) {
  const id = await chrome.notifications.create({ type: 'basic', iconUrl: 'icons/icon128.png', ...options });
  if (target?.file || target?.logId) await chrome.storage.session.set({ [id]: target });
}

function baseName(path) {
  return path.split(/[\\/]/).pop();
}
