// Sends URLs to the native helper (host/host.py), which runs yt-dlp, and shows how it goes:
// progress on the toolbar badge, a notification when it finishes or fails.

const HOST = 'local.ytdlp_bridge';
const MENU_ID = 'ytdlp-download';
const active = new Map(); // key -> { url, title, percent, logId, done }

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: MENU_ID,
    title: 'Download with yt-dlp',
    contexts: ['page', 'link', 'video', 'audio'],
  });
});

chrome.action.onClicked.addListener(tab => startDownload(tab.url));

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId === MENU_ID) startDownload(urlFromMenu(info, tab));
});

// A notification remembers what clicking it opens: the downloaded file, or the log of a failure.
chrome.notifications.onClicked.addListener(async id => {
  const { [id]: target } = await chrome.storage.session.get(id);
  chrome.notifications.clear(id);
  if (target?.file) askHelper({ type: 'show_file', path: target.file });
  else if (target?.logId) askHelper({ type: 'open_log', id: target.logId });
});

chrome.notifications.onClosed.addListener(id => chrome.storage.session.remove(id));

// A link wins. A <video>/<audio> source is used only if it is a real http(s) URL;
// blob: and data: sources mean the page streams it, so yt-dlp gets the page instead.
function urlFromMenu(info, tab) {
  if (info.linkUrl) return info.linkUrl;
  if (/^https?:/i.test(info.srcUrl ?? '')) return info.srcUrl;
  return info.pageUrl ?? tab?.url;
}

function startDownload(url) {
  if (!/^https?:\/\//i.test(url ?? '')) {
    notify({ title: "Can't download this", message: `Only http(s) pages work, not ${url || 'this tab'}.` });
    return;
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
    if (!job.done) finish(key, job, { ok: false, error: explain(error) });
  });
  port.postMessage({ type: 'download', url });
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
  }
}

function explain(error = '') {
  if (/not found/i.test(error)) return 'The yt-dlp helper is not installed. Run host\\install.ps1.';
  if (/exited/i.test(error)) return 'The helper stopped unexpectedly. See %LOCALAPPDATA%\\yt-dlp-bridge\\host.log.';
  return error || 'Lost the connection to the yt-dlp helper.';
}

// Badge: progress of a single download, or the number of downloads running.
function render() {
  const jobs = [...active.values()];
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

function askHelper(request) {
  chrome.runtime.sendNativeMessage(HOST, request, reply => {
    const problem = chrome.runtime.lastError?.message ?? (reply?.ok ? null : reply?.error);
    if (problem) console.warn('yt-dlp helper:', problem);
  });
}

function baseName(path) {
  return path.split(/[\\/]/).pop();
}
