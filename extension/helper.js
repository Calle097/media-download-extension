// Shared by background.js and options.js: requests to the native helper (host/host.py).

const HOST = 'local.ytdlp_bridge';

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
