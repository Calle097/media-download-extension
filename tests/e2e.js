// End-to-end test: a real Chrome (headless, throwaway profile) with this repo's extension and the
// registered helper. Run it through run.py, which starts the test server and adds the folder-dialog
// test hook to host.py. Set CHROME_PATH if Chrome isn't in the default place.

const puppeteer = require('puppeteer-core');
const fs = require('fs');
const path = require('path');

const REPO = path.resolve(__dirname, '..');
const WORK = path.join(__dirname, '.work');
const CHROME = process.env.CHROME_PATH || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const SAMPLE = path.join(WORK, 'sample.webm');
const DL = path.join(WORK, 'e2e', 'downloads'); // the "default folder" setting
const PICKED = path.join(WORK, 'e2e', 'picked'); // what the folder dialog "returns"
const PICK_ANSWER = path.join(WORK, 'e2e', 'pick-answer.txt'); // the test hook reads the dialog's answer here
const DATA_DIR = path.join(process.env.LOCALAPPDATA, 'yt-dlp-bridge');
const BASE = 'http://127.0.0.1:8765';
const EXTENSION_ID = 'jfgdgkkabcdeanjhomljlcnhclpifgbm';

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
let failures = 0;
function check(name, ok, detail = '') {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? `   [${detail}]` : ''}`);
  if (!ok) failures++;
}
const finished = dir => (fs.existsSync(dir) ? fs.readdirSync(dir).filter(f => !/\.(part|ytdl)$/.test(f)) : []);
const answerDialog = text => fs.writeFileSync(PICK_ANSWER, text);

async function launch(extraEnv = {}) {
  const profile = fs.mkdtempSync(path.join(WORK, 'profile-'));
  const browser = await puppeteer.launch({
    executablePath: CHROME, pipe: true, enableExtensions: true, headless: true, userDataDir: profile,
    args: ['--no-first-run', '--no-default-browser-check'],
    env: { ...process.env, YTDLP_BRIDGE_TEST_PICK_FILE: PICK_ANSWER, ...extraEnv },
  });
  const extension = await browser.installExtension(path.join(REPO, 'extension'));
  const id = typeof extension === 'string' ? extension : extension.id;
  const target = await browser.waitForTarget(t => t.type() === 'service_worker' && t.url().includes(id));
  return { browser, profile, id, sw: await target.worker() };
}

// Talk to the helper directly over a port; collect every message until "done".
const viaPort = (sw, request, ms = 60000) => sw.evaluate((request, ms) => new Promise(resolve => {
  const msgs = [];
  const port = chrome.runtime.connectNative('local.ytdlp_bridge');
  const timer = setTimeout(() => resolve({ msgs, timeout: true }), ms);
  port.onMessage.addListener(m => {
    msgs.push(m);
    if (m.type === 'done') { clearTimeout(timer); resolve({ msgs }); }
  });
  port.onDisconnect.addListener(() => { clearTimeout(timer); resolve({ msgs, disconnected: chrome.runtime.lastError?.message }); });
  port.postMessage(request);
}), request, ms);

// Run something in the extension, then wait for the notification it leads to, sampling the badge.
async function viaExtension(sw, trigger, arg, ms = 60000) {
  const before = await sw.evaluate(() => chrome.storage.session.get(null));
  await sw.evaluate(trigger, arg);
  const badges = new Set();
  let added = [];
  for (const end = Date.now() + ms; Date.now() < end && !added.length;) {
    badges.add(await sw.evaluate(() => chrome.action.getBadgeText({})));
    const now = await sw.evaluate(() => chrome.storage.session.get(null));
    added = Object.keys(now).filter(k => !(k in before)).map(k => now[k]);
    if (!added.length) await sleep(250);
  }
  await sleep(200);
  badges.add(await sw.evaluate(() => chrome.action.getBadgeText({})));
  return { badges: [...badges], target: added[0], stillActive: await sw.evaluate(() => active.size) };
}

async function waitForSetup(sw, ms = 20000) {
  for (const end = Date.now() + ms; Date.now() < end; await sleep(250)) {
    const { setup } = await sw.evaluate(() => chrome.storage.session.get('setup'));
    if (setup) return setup;
  }
  return null;
}

// Functions run inside the service worker.
const download = url => startDownload(url);
const menuClick = ([menuItemId, linkUrl]) => onMenuClick({ menuItemId, linkUrl, pageUrl: 'http://127.0.0.1:8765/page.html' }, null);
const badgeText = sw => sw.evaluate(() => chrome.action.getBadgeText({}));
const popupPage = sw => sw.evaluate(() => chrome.action.getPopup({}));

(async () => {
  fs.mkdirSync(DL, { recursive: true });
  const sampleSize = fs.statSync(SAMPLE).size;
  let { browser, profile, id, sw } = await launch();
  try {
    check('extension ID is the pinned one', id === EXTENSION_ID, id);
    await sw.evaluate(folder => chrome.storage.local.set({ folder }), DL);

    // Setup check on install: everything found, no "!"
    const setup = await waitForSetup(sw);
    check('setup: found no problems', setup && setup.problems.length === 0, JSON.stringify(setup?.problems));
    const ytdlpRow = setup?.rows?.find(r => r.name === 'yt-dlp');
    check('setup: yt-dlp is the .exe', ytdlpRow?.state === 'ok' && /yt-dlp\.exe$/i.test(ytdlpRow.detail), ytdlpRow?.detail);
    check('setup: no "!" on the icon', await badgeText(sw) === '');

    // A stale "!" doesn't block: startDownload checks again and goes ahead
    await sw.evaluate(() => chrome.storage.session.set({ setup: { rows: [], problems: ['stale'], blocking: true } }));
    await sleep(200);
    check('stale "!": shown on the icon', await badgeText(sw) === '!');
    const stale = await viaExtension(sw, download, `${BASE}/stale.webm`);
    check('stale "!": the download still happens', stale.target?.file && path.basename(stale.target.file).startsWith('stale'), stale.target?.file);
    check('stale "!": cleared', await badgeText(sw) === '');

    // Protocol, non-Latin title, explicit folder
    const r1 = await viaPort(sw, { type: 'download', url: `${BASE}/${encodeURIComponent('テスト ä')}.webm`, folder: DL });
    const types = r1.msgs.map(m => m.type);
    const started = r1.msgs.find(m => m.type === 'started');
    const done = r1.msgs.find(m => m.type === 'done');
    check('port: started → title → progress → done', types[0] === 'started' && types.includes('title') && types.includes('progress') && types.at(-1) === 'done', types.join(','));
    check('port: started reports the folder', started?.folder === DL, started?.folder);
    check('port: the title survives as UTF-8', r1.msgs.find(m => m.type === 'title')?.title === 'テスト ä');
    check('port: the last progress is 100%', r1.msgs.filter(m => m.type === 'progress').at(-1)?.percent === 100);
    check('port: done, file in the folder, right size', done?.ok && path.dirname(done.file) === DL && fs.statSync(done.file).size === sampleSize, done?.file);
    const log = started && fs.readFileSync(started.log, 'utf8');
    check('port: a log is written per download', log && log.includes('[bridge] command:') && /@@[0-9a-f]{16} file "/.test(log));

    // Unusable folders are refused with a clear message
    const relative = await viaPort(sw, { type: 'download', url: `${BASE}/x.webm`, folder: 'relative\\dir' });
    check('port: a relative folder is refused', /Not a full folder path/.test(relative.msgs.at(-1)?.error), relative.msgs.at(-1)?.error);
    const missing = await viaPort(sw, { type: 'download', url: `${BASE}/x.webm`, folder: 'Q:\\nope' });
    check('port: a folder on a missing drive is refused', /Can't save to Q:\\nope/.test(missing.msgs.at(-1)?.error), missing.msgs.at(-1)?.error);

    // Toolbar path: the folder setting is used, the badge shows progress
    const r2 = await viaExtension(sw, download, `${BASE}/slow.webm`);
    check('toolbar: the badge showed a percentage', r2.badges.some(b => /^\d+%$/.test(b)), r2.badges.join(' '));
    check('toolbar: the badge is cleared at the end', r2.badges.at(-1) === '' && r2.stillActive === 0);
    check('toolbar: saved in the default folder', r2.target?.file && path.dirname(r2.target.file) === DL, r2.target?.file);

    // Right-click → Download to…: the dialog's answer decides, and is remembered
    answerDialog(PICKED);
    const r3 = await viaExtension(sw, menuClick, ['ytdlp-download-to', `${BASE}/picked.webm`]);
    check('"Download to…": saved in the picked folder', r3.target?.file && path.dirname(r3.target.file) === PICKED, r3.target?.file);
    const { lastPicked, folder: stillDefault } = await sw.evaluate(() => chrome.storage.local.get(['lastPicked', 'folder']));
    check('"Download to…": the picked folder is remembered', lastPicked === PICKED, lastPicked);
    check('"Download to…": the default folder is unchanged', stillDefault === DL, stillDefault);

    // Cancelling the dialog downloads nothing and shows nothing
    answerDialog('');
    const notesBefore = Object.keys(await sw.evaluate(() => chrome.storage.session.get(null))).length;
    await sw.evaluate(menuClick, ['ytdlp-download-to', `${BASE}/cancelled.webm`]);
    await sleep(3000);
    const notesAfter = Object.keys(await sw.evaluate(() => chrome.storage.session.get(null))).length;
    check('"Download to…": cancelling the dialog does nothing',
      ![...finished(DL), ...finished(PICKED)].some(f => f.startsWith('cancelled')) && notesAfter === notesBefore && await sw.evaluate(() => active.size) === 0);

    // Right-click → Download on a link; which address each kind of right-click uses
    const r4 = await viaExtension(sw, menuClick, ['ytdlp-download', `${BASE}/menu.webm`]);
    check('"Download": the link is saved in the default folder', r4.target?.file && path.basename(r4.target.file).startsWith('menu') && path.dirname(r4.target.file) === DL, r4.target?.file);
    const picks = await sw.evaluate(() => [
      urlFromMenu({ linkUrl: 'http://l/', srcUrl: 'http://s/', mediaType: 'video', pageUrl: 'http://p/' }),
      urlFromMenu({ srcUrl: 'blob:http://p/123', mediaType: 'video', pageUrl: 'http://p/' }),
      urlFromMenu({ srcUrl: 'https://cdn/v.mp4', mediaType: 'video', pageUrl: 'http://p/' }),
      urlFromMenu({ srcUrl: 'https://img/x.png', mediaType: 'image', pageUrl: 'http://p/' }),
      urlFromMenu({ frameUrl: 'https://www.youtube.com/embed/x', pageUrl: 'http://p/' }),
      urlFromMenu({ selectionText: 'hi', pageUrl: 'http://p/' }),
      urlFromMenu({ frameUrl: 'about:blank', pageUrl: 'http://p/' }),
    ]);
    const expected = ['http://l/', 'http://p/', 'https://cdn/v.mp4', 'http://p/', 'https://www.youtube.com/embed/x', 'http://p/', 'http://p/'];
    check('menu: link > media file > embedded frame > page', JSON.stringify(picks) === JSON.stringify(expected), picks.join(' , '));

    // A failure's notification opens a log with the error
    const r5 = await viaExtension(sw, download, `${BASE}/page.html`);
    const failedLog = r5.target?.logId && path.join(DATA_DIR, 'logs', `${r5.target.logId}.log`);
    check('failure: the notification opens a log with the error', failedLog && fs.readFileSync(failedLog, 'utf8').includes('ERROR:'), JSON.stringify(r5.target));

    // Shortcuts exist but have no keys
    const commands = await sw.evaluate(() => chrome.commands.getAll());
    check('shortcuts: both exist, none assigned',
      ['_execute_action', 'download-to'].every(n => commands.some(c => c.name === n)) && commands.every(c => !c.shortcut),
      commands.map(c => `${c.name}=${c.shortcut || '-'}`).join(' '));

    // Options page
    const options = await browser.newPage();
    await options.goto(`chrome-extension://${id}/options.html`);
    await options.waitForFunction(() => document.querySelector('#folder').textContent !== '…');
    check('options: shows the current folder', await options.$eval('#folder', e => e.textContent) === DL);
    await options.waitForFunction(() => !document.querySelector('#checks').textContent.includes('Checking'));
    const rows = await options.$$eval('#checks li', lis => lis.map(li => `${li.className}:${li.querySelector('b')?.textContent}`));
    check('options: Setup lists the helper, yt-dlp and ffmpeg as found', ['Helper', 'yt-dlp', 'ffmpeg'].every(n => rows.includes(`ok:${n}`)), rows.join(' '));
    check('options: shortcuts are listed as not set', (await options.$$eval('dd', ds => ds.map(d => d.textContent))).join() === 'Not set,Not set');
    const shortcutNames = await options.$$eval('dt', ds => ds.map(d => d.textContent));
    check('options: shortcut names match Chrome', shortcutNames.join() === 'Activate the extension (toolbar button),Download to…', shortcutNames.join(' | '));
    const newDefault = path.join(WORK, 'e2e', 'new-default');
    answerDialog(newDefault);
    await options.click('#change');
    await options.waitForFunction(want => document.querySelector('#folder').textContent === want, { timeout: 15000 }, newDefault);
    check('options: Change… saves the picked folder', (await sw.evaluate(() => chrome.storage.local.get('folder'))).folder === newDefault);
    await options.click('#reset');
    await options.waitForFunction(() => document.querySelector('#folder').classList.contains('default'));
    check('options: Use Downloads clears the setting',
      (await sw.evaluate(() => chrome.storage.local.get('folder'))).folder === undefined && await options.$eval('#reset', b => b.disabled));
    await options.close();
    await sw.evaluate(folder => chrome.storage.local.set({ folder }), DL);

    // Several downloads: count on the badge, speed and time left in the tooltip, the panel, cancel
    await sw.evaluate(() => {
      globalThis.shown = [];
      const real = notify;
      notify = (options, target) => { shown.push(options.title); return real(options, target); };
    });
    await sw.evaluate(base => { startDownload(`${base}/slow-a.webm`); startDownload(`${base}/slow-b.webm`); }, BASE);
    let tooltip = '';
    for (let i = 0; i < 40 && (tooltip.match(/B\/s/g) || []).length < 2; i++) {
      await sleep(250);
      tooltip = await sw.evaluate(() => chrome.action.getTitle({}));
    }
    check('several: the badge shows how many are running', await badgeText(sw) === '2');
    check('several: the tooltip has %, speed and time left for each', (tooltip.match(/\d+% · .*\/s · .* left/g) || []).length === 2, tooltip.replace(/\n/g, ' | '));
    check('several: the icon opens the panel', (await popupPage(sw)).endsWith('/panel.html'));
    const panel = await browser.newPage();
    await panel.goto(`chrome-extension://${id}/panel.html`);
    await panel.waitForFunction(() => document.querySelectorAll('#downloads li').length === 2);
    await panel.waitForFunction(() => /\/s/.test(document.querySelector('#downloads li .detail').textContent));
    const detail = await panel.$eval('#downloads li .detail', e => e.textContent);
    check('panel: a row shows %, size, speed and time left', /\d+% · .+ of .+ · .+\/s · .+ left/.test(detail), detail);
    await panel.click('#downloads li .cancel');
    const oneLeft = await panel.waitForFunction(() => document.querySelectorAll('#downloads li').length === 1, { timeout: 10000 }).catch(() => null);
    check('panel: ✕ cancels and removes the row', Boolean(oneLeft));
    const emptied = await panel.waitForFunction(() => !document.querySelector('#downloads li') && !document.querySelector('#empty').hidden, { timeout: 60000 }).catch(() => null);
    check('panel: says "No downloads running" when all are done', Boolean(emptied));
    const pair = fs.readdirSync(DL).filter(f => f.startsWith('slow-a') || f.startsWith('slow-b'));
    check('cancel: the other one finished, nothing partial is left', pair.length === 1 && !pair.some(f => /\.(part|ytdl)$/.test(f)), pair.join(' | '));
    check('cancel: no "failed" notification for the cancelled one', JSON.stringify(await sw.evaluate(() => shown)) === '["Downloaded"]');
    check('icon: stays in panel mode while the panel is open', (await popupPage(sw)).endsWith('/panel.html'));
    await panel.evaluate(base => chrome.runtime.connect({ name: 'panel' }).postMessage({ type: 'start', url: `${base}/from-panel.webm` }), BASE);
    for (let i = 0; i < 40 && !finished(DL).some(f => f.startsWith('from-panel')); i++) await sleep(250);
    check('panel: its "start" message downloads', finished(DL).some(f => f.startsWith('from-panel')));
    for (let i = 0; i < 20 && await sw.evaluate(() => active.size); i++) await sleep(250);
    await panel.close();
    await sleep(500);
    check('icon: back to one-click download once the panel is closed', await popupPage(sw) === '' && await badgeText(sw) === '');

    // The same address and folder twice only runs once
    await sw.evaluate(() => { shown.length = 0; });
    await sw.evaluate(base => { startDownload(`${base}/slow-dup.webm`); startDownload(`${base}/slow-dup.webm`); }, BASE);
    await sleep(1500);
    check('double start: one download runs', await sw.evaluate(() => active.size) === 1);
    check('double start: "Already downloading" is shown', (await sw.evaluate(() => shown)).includes('Already downloading'));
    await sw.evaluate(() => cancel([...active.keys()][0]));
    for (let i = 0; i < 40 && await sw.evaluate(() => active.size); i++) await sleep(250);
    check('double start: cancelled cleanly, nothing left', !fs.readdirSync(DL).some(f => f.startsWith('slow-dup')));

    // Closing Chrome mid-download: yt-dlp keeps going and finishes on its own
    const hostLogBefore = fs.statSync(path.join(DATA_DIR, 'host.log')).size;
    const first = await sw.evaluate(request => new Promise(resolve => {
      globalThis.keepPort = chrome.runtime.connectNative('local.ytdlp_bridge');
      keepPort.onMessage.addListener(m => { if (m.type === 'progress') resolve(m); });
      keepPort.postMessage(request);
    }), { type: 'download', url: `${BASE}/slow-survivor.webm`, folder: DL });
    check('survival: downloading when Chrome closes', first.percent < 100, `${first.percent}%`);
    await browser.close();
    browser = null;
    let survived = false;
    for (let i = 0; i < 60 && !survived; i++) {
      await sleep(500);
      survived = finished(DL).some(f => f.startsWith('slow-survivor'));
    }
    check('survival: the file finished after Chrome closed', survived);
    const hostLogTail = fs.readFileSync(path.join(DATA_DIR, 'host.log'), 'utf8').slice(hostLogBefore);
    check('survival: the helper logged the disconnect', hostLogTail.includes('extension disconnected'));

    // yt-dlp missing from PATH: red "!", and a click opens Options instead of downloading
    fs.rmSync(profile, { recursive: true, force: true });
    const withoutYtdlp = process.env.PATH.split(';').filter(d => d && !fs.existsSync(path.join(d, 'yt-dlp.exe'))).join(';');
    ({ browser, profile, id, sw } = await launch({ PATH: withoutYtdlp }));
    const noYtdlp = await waitForSetup(sw);
    check('missing yt-dlp: reported', noYtdlp?.problems.some(p => /yt-dlp/.test(p)), JSON.stringify(noYtdlp?.problems));
    await sleep(300);
    check('missing yt-dlp: "!" on the icon', await badgeText(sw) === '!');
    const title = await sw.evaluate(() => chrome.action.getTitle({}));
    check('missing yt-dlp: the tooltip says what is missing', /setup problem/i.test(title) && /yt-dlp/.test(title), title.replace(/\n/g, ' | '));
    await sw.evaluate(() => startDownload('http://127.0.0.1:8765/never.webm'));
    const opened = await browser.waitForTarget(t => t.url().includes(`options=${id}`) || t.url().includes(`${id}/options.html`), { timeout: 10000 }).catch(() => null);
    check('missing yt-dlp: a click opens Options instead of downloading', Boolean(opened) && !finished(DL).some(f => f.startsWith('never')), opened?.url());

    // Only ffmpeg missing: "!" shows, but downloads still go ahead
    await browser.close();
    browser = null;
    fs.rmSync(profile, { recursive: true, force: true });
    const withoutFfmpeg = process.env.PATH.split(';').filter(d => d && !fs.existsSync(path.join(d, 'ffmpeg.exe'))).join(';');
    ({ browser, profile, id, sw } = await launch({ PATH: withoutFfmpeg }));
    const noFfmpeg = await waitForSetup(sw);
    check('missing ffmpeg: reported, not blocking', noFfmpeg?.problems.some(p => /ffmpeg/.test(p)) && noFfmpeg.blocking === false, JSON.stringify(noFfmpeg?.problems));
    await sleep(300);
    check('missing ffmpeg: "!" on the icon', await badgeText(sw) === '!');
    await sw.evaluate(folder => chrome.storage.local.set({ folder }), DL);
    const r6 = await viaExtension(sw, download, `${BASE}/noffmpeg.webm`);
    check('missing ffmpeg: a single-file download still works', r6.target?.file && path.basename(r6.target.file).startsWith('noffmpeg'), r6.target?.file);
  } catch (e) {
    console.error('TEST ERROR', e);
    failures++;
  } finally {
    if (browser) await browser.close();
    await sleep(500);
    fs.rmSync(profile, { recursive: true, force: true });
    console.log(failures ? `\n${failures} check(s) failed` : '\nall checks passed');
    process.exit(failures ? 1 : 0);
  }
})();
