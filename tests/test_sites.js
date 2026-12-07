// Logged-in sites, the extension's side, without Chrome: which site an address belongs to
// (siteOf, helper.js), what you can type in Options (parseSite, options.js), and which granted
// permissions count as logged-in sites (loginSites, helper.js).
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ext = path.join(__dirname, '..', 'extension');
let granted = { permissions: [], origins: [] };
const context = vm.createContext({ chrome: { permissions: { getAll: async () => granted } }, URL, console });
vm.runInContext(fs.readFileSync(path.join(ext, 'helper.js'), 'utf8'), context);
// parseSite on its own: the rest of options.js needs the page
const options = fs.readFileSync(path.join(ext, 'options.js'), 'utf8');
vm.runInContext(/function parseSite[\s\S]*?\r?\n}\r?\n/.exec(options)[0], context);

let failures = 0;
function check(name, ok, detail = '') {
  console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${detail ? `   [${detail}]` : ''}`);
  failures += !ok;
}

const sites = {
  'www.youtube.com': 'youtube.com', 'youtube.com': 'youtube.com', 'music.youtube.com': 'youtube.com',
  'm.youtube.com': 'youtube.com', 'youtu.be': 'youtube.com', 'WWW.YouTube.com.': 'youtube.com',
  'example.com': 'example.com', 'www.example.co.uk': 'example.co.uk', 'example.co.uk': 'example.co.uk',
  'www.example.se': 'example.se', 'www.example.net.au': 'example.net.au', 'player.example.com': 'example.com',
  'www.example.jp': 'example.jp',
  'localhost': null, '127.0.0.1': null, '[::1]': null,
};
for (const [host, want] of Object.entries(sites)) {
  const got = context.siteOf(host);
  check(`siteOf(${host}) = ${want}`, got === want, got);
}

const typed = {
  'youtube.com': 'youtube.com', ' www.youtube.com ': 'youtube.com',
  'https://www.youtube.com/watch?v=abc': 'youtube.com', 'https://youtu.be/abc': 'youtube.com',
  'bücher.example': 'xn--bcher-kva.example', 'youtube': null, '': null, 'http://': null, 'not a site': null,
};
for (const [text, want] of Object.entries(typed)) {
  const got = context.parseSite(text);
  check(`parseSite(${JSON.stringify(text)}) = ${want}`, got === want, got);
}

// Chrome lets Options ask only for what the manifest declares as optional, and each pattern asked
// for must fit inside a single declared one; otherwise: "Only permissions specified in the
// manifest may be requested". A *:// scheme means http and https, so http://*/* can't hold it.
function pattern(text) {
  const m = /^(\*|https?):\/\/([^/]+)(\/.*)$/.exec(text);
  return m && { scheme: m[1], host: m[2], path: m[3] };
}
function fitsIn(asked, declared) {
  const a = pattern(asked), d = pattern(declared);
  return Boolean(a && d) && (d.scheme === '*' || d.scheme === a.scheme)
    && (d.host === '*' || d.host === a.host) && (d.path === '/*' || d.path === a.path);
}
const manifest = JSON.parse(fs.readFileSync(path.join(ext, 'manifest.json'), 'utf8'));
const optionalHosts = manifest.optional_host_permissions ?? [];
check('the rule: *://*.site/* does not fit in http://*/* or https://*/* alone',
  !fitsIn('*://*.example.com/*', 'http://*/*') && !fitsIn('*://*.example.com/*', 'https://*/*'));
check('the manifest declares cookies as optional', (manifest.optional_permissions ?? []).includes('cookies'));
for (const site of ['youtube.com', 'example.co.uk']) {
  const asked = context.loginOrigin(site);
  check(`the manifest lets Options ask for ${asked}`, optionalHosts.some(declared => fitsIn(asked, declared)), optionalHosts.join(' '));
}

(async () => {
  granted = { permissions: [], origins: ['*://*.youtube.com/*'] };
  check('without the cookies permission there are no sites', (await context.loginSites()).length === 0);
  granted = {
    permissions: ['cookies'],
    origins: ['*://*.youtube.com/*', '*://*.example.com/*', 'https://www.example.org/*', '<all_urls>', '*://*/*'],
  };
  const listed = JSON.stringify(await context.loginSites());
  check('only *://*.site/* origins are sites, never "all sites"', listed === '["example.com","youtube.com"]', listed);
  check('the origin Options asks for is *://*.site/*', context.loginOrigin('youtube.com') === '*://*.youtube.com/*');
  console.log(failures ? `\n${failures} check(s) failed` : '\nall checks passed');
  process.exit(failures ? 1 : 0);
})();
