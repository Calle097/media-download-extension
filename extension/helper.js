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
  if (/exited/i.test(error)) return 'The helper stopped unexpectedly. See %LOCALAPPDATA%\\yt-dlp-bridge\\host.log.';
  return error || 'Lost the connection to the yt-dlp helper.';
}
