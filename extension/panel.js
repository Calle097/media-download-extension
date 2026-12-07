// The panel the toolbar icon opens while downloads are running: progress of each, a cancel
// button, and buttons to start another download. background.js sends the list on every change.

const $ = id => document.getElementById(id);
const port = chrome.runtime.connect({ name: 'panel' });
const rows = new Map(); // download key -> <li>

// Chrome stops the background script when nothing has happened for a while; the buttons
// couldn't reach it any more, so close rather than look alive.
port.onDisconnect.addListener(() => window.close());

port.onMessage.addListener(({ downloads }) => {
  const keys = new Set(downloads.map(d => d.key));
  for (const [key, li] of rows) {
    if (!keys.has(key)) {
      li.remove();
      rows.delete(key);
    }
  }
  for (const download of downloads) update(rows.get(download.key) ?? addRow(download.key), download);
  $('empty').hidden = downloads.length > 0;
});

function addRow(key) {
  const li = document.createElement('li');
  const title = document.createElement('div');
  title.className = 'title';
  const cancel = document.createElement('button');
  cancel.className = 'cancel';
  cancel.textContent = '✕';
  cancel.title = 'Cancel';
  cancel.setAttribute('aria-label', 'Cancel download');
  cancel.addEventListener('click', () => port.postMessage({ type: 'cancel', key }));
  const bar = document.createElement('progress');
  bar.max = 100;
  const detail = document.createElement('div');
  detail.className = 'detail';
  li.append(title, cancel, bar, detail);
  $('downloads').append(li);
  rows.set(key, li);
  return li;
}

function update(li, download) {
  const [title, cancel, bar, detail] = li.children;
  title.textContent = title.title = download.title;
  if (download.percent == null) bar.removeAttribute('value'); // indeterminate
  else bar.value = download.percent;
  detail.textContent = describeProgress(download, { withSize: true });
  cancel.disabled = download.cancelling;
}

async function startFromThisTab(pickFolder) {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  port.postMessage({ type: 'start', url: tab?.url, pickFolder, tab: tab && { id: tab.id, incognito: tab.incognito } });
  if (pickFolder) window.close(); // the folder dialog takes over
}

$('download').addEventListener('click', () => startFromThisTab(false));
$('download-to').addEventListener('click', () => startFromThisTab(true));
