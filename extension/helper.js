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

// Asks the helper which tools it can find. The result goes to storage.session, where the
// background script (toolbar badge) and the options page pick it up.
async function runSetupCheck() {
  let setup;
  try {
    const tools = await callHelper({ type: 'check' });
    const problems = [];
    if (!tools.ytdlp) problems.push(tools.ytdlp_problem || 'yt-dlp.exe was not found on PATH.');
    if (!tools.ffmpeg) problems.push('ffmpeg.exe was not found on PATH. It is needed to merge video and audio.');
    setup = { problems, tools };
  } catch (e) {
    setup = { problems: [e.message], tools: null };
  }
  await chrome.storage.session.set({ setup });
  return setup;
}
