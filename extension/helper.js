// Shared by background.js, options.js and panel.js: requests to the native helper
// (host/host.py), the setup check, how download progress is written out, and the
// logged-in sites.

const HOST = 'local.ytdlp_bridge';

// Logged-in sites: yt-dlp gets your Chrome cookies for these. Each one is a host permission,
// granted from Options: *://*.youtube.com/* (which covers youtube.com itself too).
const LOGIN_ALIASES = { 'youtu.be': 'youtube.com' };
const TWO_PART_SUFFIX = /\.(?:co|com|net|org|gov|edu|ac|ne|or)\.[a-z]{2}$/; // example.co.uk, example.net.au

// The site a host name belongs to, as Options lists it: www.example.co.uk -> example.co.uk,
// music.youtube.com -> youtube.com. null for an IP address or a name without a dot.
function siteOf(hostname) {
  const host = hostname.toLowerCase().replace(/\.$/, '');
  if (LOGIN_ALIASES[host]) return LOGIN_ALIASES[host];
  if (!host.includes('.') || /^[\d.]+$/.test(host) || host.startsWith('[')) return null;
  const labels = host.split('.');
  return labels.slice(TWO_PART_SUFFIX.test(host) && labels.length > 2 ? -3 : -2).join('.');
}

function loginOrigin(site) {
  return `*://*.${site}/*`;
}

async function loginSites() {
  const { permissions = [], origins = [] } = await chrome.permissions.getAll();
  if (!permissions.includes('cookies')) return [];
  return origins.map(origin => /^\*:\/\/\*\.([^/*]+)\/\*$/.exec(origin)?.[1]).filter(Boolean).sort();
}

// "850 B", "12.3 MB", "450 MB". The thresholds sit where rounding would otherwise print
// "1000 KB" or "100.0 MB".
function formatBytes(bytes) {
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (bytes >= 999.5 && i < units.length - 1) {
    bytes /= 1000;
    i++;
  }
  return `${bytes >= 99.95 || i === 0 ? Math.round(bytes) : bytes.toFixed(1)} ${units[i]}`;
}

// "35 s left", "4 min left", "1 h 5 min left". Rounded first, so never "60 s" or "60 min".
function formatTimeLeft(seconds) {
  const s = Math.round(seconds);
  if (s < 60) return `${s} s left`;
  const minutes = Math.round(s / 60);
  if (minutes < 60) return `${minutes} min left`;
  const hours = `${Math.floor(minutes / 60)} h`;
  return minutes % 60 ? `${hours} ${minutes % 60} min left` : `${hours} left`;
}

// "42% · 12.3 MB of 45.6 MB · 1.2 MB/s · 35 s left" (size only if asked), or a word for the
// moments without numbers. A video+audio download runs from 0 to 100% once per stream.
function describeProgress(job, { withSize = false } = {}) {
  if (job.cancelling) return 'Cancelling…';
  if (job.percent == null) return 'Starting…';
  if (job.percent >= 100) return 'Finishing…';
  return [
    `${Math.floor(job.percent)}%`,
    withSize && job.total != null && job.downloaded != null && `${formatBytes(job.downloaded)} of ${formatBytes(job.total)}`,
    job.speed != null && `${formatBytes(job.speed)}/s`,
    job.eta != null && formatTimeLeft(job.eta),
  ].filter(Boolean).join(' · ');
}

// One request, one reply. Uses a port rather than sendNativeMessage because an open port
// keeps the service worker alive, which matters while the folder dialog waits for you.
function callHelper(request) {
  return new Promise((resolve, reject) => {
    const port = chrome.runtime.connectNative(HOST);
    let answered = false;
    port.onMessage.addListener(reply => {
      answered = true;
      port.disconnect();
      resolve(reply);
    });
    port.onDisconnect.addListener(() => {
      if (!answered) reject(new Error(explainHelperError(chrome.runtime.lastError?.message)));
    });
    port.postMessage(request);
  });
}

function explainHelperError(error = '') {
  if (/not found/i.test(error)) return 'The yt-dlp helper is not installed. Run host\\install.ps1.';
  if (/exited/i.test(error)) {
    return 'The helper could not start or stopped unexpectedly. Check that Python is installed and on PATH; '
      + 'details may be in %LOCALAPPDATA%\\yt-dlp-bridge\\host.log.';
  }
  return error || 'Lost the connection to the yt-dlp helper.';
}

// Asks the helper which tools it can find, and stores the result in storage.session for the
// toolbar badge (background.js) and the Setup list (options.js):
//   rows      one per requirement: { name, state: 'ok' | 'bad' | 'optional', detail }
//   problems  the details of the 'bad' rows
//   blocking  true when no download can work: no helper, or no yt-dlp
async function runSetupCheck() {
  let setup;
  try {
    const t = await callHelper({ type: 'check' });
    if (!t.ok) throw new Error(t.error);
    const rows = [
      { name: 'Helper', state: 'ok', detail: `Running (Python ${t.python})` },
      { name: 'yt-dlp', state: t.ytdlp ? 'ok' : 'bad', detail: t.ytdlp ?? t.ytdlp_problem },
      { name: 'ffmpeg', state: t.ffmpeg ? 'ok' : 'bad',
        detail: t.ffmpeg ?? 'ffmpeg.exe not found on PATH. Needed to merge video and audio.' },
      { name: 'deno', state: t.deno ? 'ok' : 'optional',
        detail: t.deno ?? 'deno.exe not found on PATH (optional). Without it, some YouTube formats are missing.' },
      { name: 'yt-dlp config', state: t.config ? 'ok' : 'optional',
        detail: t.config ?? 'No config file (optional): %APPDATA%\\yt-dlp\\config.txt' },
    ];
    const problems = rows.filter(row => row.state === 'bad').map(row => row.detail);
    setup = { rows, problems, blocking: !t.ytdlp };
  } catch (e) {
    setup = { rows: [{ name: 'Helper', state: 'bad', detail: e.message }], problems: [e.message], blocking: true };
  }
  await chrome.storage.session.set({ setup });
  return setup;
}
