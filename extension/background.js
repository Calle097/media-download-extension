// Sends URLs to the native helper (host/host.py), which runs yt-dlp, and shows how it goes:
// progress on the toolbar badge, a notification when it finishes or fails.
//
// Ways in: the toolbar button downloads to the default folder; the right-click menu has
// "Download" and "Download to…" (asks for a folder for that one download). Both also exist as
// keyboard shortcuts, unassigned until set at chrome://extensions/shortcuts.

importScripts('helper.js');

const MENU = { parent: 'ytdlp', download: 'ytdlp-download', downloadTo: 'ytdlp-download-to' };
const active = new Map(); // key -> { url, title, percent, logId, done }
let setupProblems = []; // from runSetupCheck(); shown as "!" on the icon while nothing is downloading

chrome.runtime.onInstalled.addListener(() => {
  const contexts = ['page', 'link', 'video', 'audio'];
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: MENU.parent, title: 'Download with yt-dlp', contexts });
    chrome.contextMenus.create({ id: MENU.download, parentId: MENU.parent, title: 'Download', contexts });
    chrome.contextMenus.create({ id: MENU.downloadTo, parentId: MENU.parent, title: 'Download to…', contexts });
  });
  runSetupCheck();
});

chrome.runtime.onStartup.addListener(() => runSetupCheck());

chrome.storage.session.get('setup').then(({ setup }) => {
  setupProblems = setup?.problems ?? [];
  render();
});

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === 'session' && changes.setup) {
    setupProblems = changes.setup.newValue?.problems ?? [];
    render();
  }
});

chrome.action.onClicked.addListener(onToolbarClick);

// While setup is broken, the button opens Options (which shows what's missing) instead.
async function onToolbarClick(tab) {
  const { setup } = await chrome.storage.session.get('setup');
  if (setup?.problems?.length) chrome.runtime.openOptionsPage();
  else startDownload(tab.url);
}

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
// blob: and data: sources mean the page streams it, so yt-dlp gets the page instead.
function urlFromMenu(info, tab) {
  if (info.linkUrl) return info.linkUrl;
  if (/^https?:/i.test(info.srcUrl ?? '')) return info.srcUrl;
  return info.pageUrl ?? tab?.url;
}

async function startDownload(url, { pickFolder = false } = {}) {
  if (!/^https?:\/\//i.test(url ?? '')) {
    notify({ title: "Can't download this", message: `Only http(s) pages work, not ${url || 'this tab'}.` });
    return;
  }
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

  const key = crypto.randomUUID();
  const job = { url, title: url, percent: null, logId: null, done: false };
  active.set(key, job);
  render();

  // An open port also keeps this service worker alive until the download ends.
  const port = chrome.runtime.connectNative(HOST);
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
      job.percent = msg.percent;
      break;
    case 'done':
      finish(key, job, msg);
      return;
  }
  render();
}

function finish(key, job, result) {
  job.done = true;
  active.delete(key);
  render();
  if (result.ok) {
    notify(
      { title: 'Downloaded', message: result.file ? baseName(result.file) : job.title,
        contextMessage: 'Click to show in folder' },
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

// Badge: progress of a single download, or the number of downloads running.
// With nothing running, an amber "!" if the setup check found a problem.
function render() {
  const jobs = [...active.values()];
  if (!jobs.length && setupProblems.length) {
    chrome.action.setBadgeBackgroundColor({ color: '#e37400' });
    chrome.action.setBadgeText({ text: '!' });
    chrome.action.setTitle({ title: `yt-dlp setup problem:\n${setupProblems.join('\n')}\nClick for details.` });
    return;
  }
  const pct = job => (job.percent == null ? '…' : `${Math.floor(job.percent)}%`);
  const text = jobs.length === 1 ? pct(jobs[0]) : jobs.length > 1 ? String(jobs.length) : '';
  chrome.action.setBadgeBackgroundColor({ color: '#1a73e8' });
  chrome.action.setBadgeText({ text });
  chrome.action.setTitle({
    title: jobs.length ? jobs.map(job => `${pct(job)}  ${job.title}`).join('\n') : 'Download with yt-dlp',
  });
}

async function notify(options, target) {
  const id = await chrome.notifications.create({ type: 'basic', iconUrl: 'icons/icon128.png', ...options });
  if (target?.file || target?.logId) await chrome.storage.session.set({ [id]: target });
}

function baseName(path) {
  return path.split(/[\\/]/).pop();
}
