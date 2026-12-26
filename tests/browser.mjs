// browser.mjs BROWSER URL PICTURE TEXT X,Y
// Opens a page in a private headless browser, waits for WebRTC video, clicks at
// X,Y, types TEXT and Enter, and prints what arrived as JSON. For e2e-apps.sh.
import {spawn} from 'node:child_process';
import {mkdtempSync, rmSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';

const [browser, url, picture, text, at] = process.argv.slice(2);
const sleep = ms => new Promise(done => setTimeout(done, ms));
const profile = mkdtempSync(join(tmpdir(), 'artemis-browser-'));
const {WAYLAND_DISPLAY, DISPLAY, LD_LIBRARY_PATH, ...env} = process.env;
const child = spawn(browser, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--no-first-run',
  '--window-size=1600,987', '--mute-audio', 'about:blank'], {env, stdio: ['ignore', 'ignore', 'pipe']});
const end = async code => {
  child.kill();
  await Promise.race([new Promise(done => child.on('exit', done)), sleep(3000)]);
  rmSync(profile, {recursive: true, force: true, maxRetries: 5});
  process.exit(code);
};
setTimeout(() => { console.error('The browser took too long.'); end(1); }, 60000);
const address = await new Promise(done => {
  let said = '';
  child.stderr.on('data', data => { said += data; const found = said.match(/ws:\/\/\S+/); if (found) done(found[0]); });
});
const pages = await (await fetch(`http://${new URL(address).host}/json`)).json();
const socket = new WebSocket(pages.find(page => page.type === 'page').webSocketDebuggerUrl);
await new Promise(done => { socket.onopen = done; });
const waiting = new Map();
let last = 0;
socket.onmessage = ({data}) => { const message = JSON.parse(data); waiting.get(message.id)?.(message.result); };
const send = (method, params = {}) => new Promise(done => { waiting.set(++last, done); socket.send(JSON.stringify({id: last, method, params})); });
const evaluate = async expression => (await send('Runtime.evaluate', {expression, awaitPromise: true, returnByValue: true})).result.value;

await send('Page.enable');
await send('Page.addScriptToEvaluateOnNewDocument', {source: `{ const Original = RTCPeerConnection; window.connections = [];
  window.RTCPeerConnection = class extends Original { constructor(...given) { super(...given); connections.push(this); } }; }`});
await send('Page.navigate', {url});
const video = () => evaluate(`(async () => { for (const one of (window.connections || []).toReversed()) for (const [, stat] of await one.getStats())
  if (stat.type === 'inbound-rtp' && stat.kind === 'video' && stat.framesDecoded) return {frames: stat.framesDecoded, width: stat.frameWidth, height: stat.frameHeight};
  return null; })()`);
let first = null;
for (let tries = 0; tries < 60 && !first; tries++) { await sleep(500); first = await video(); }
if (!first) { console.error('No video arrived.'); await end(1); }
await sleep(1500);                      // the stream settles
const begin = await video(), started = Date.now();
await sleep(5000);
const now = await video();
const result = {...now, fps: Math.round((now.frames - begin.frames) * 1000 / (Date.now() - started))};
const [x, y] = at.split(',').map(Number);
for (const type of ['mouseMoved', 'mousePressed', 'mouseReleased'])
  await send('Input.dispatchMouseEvent', {type, x, y, button: type === 'mouseMoved' ? 'none' : 'left', clickCount: 1});
await sleep(500);
for (const char of `${text}\n`) {
  const special = {' ': ['Space', 32], '-': ['Minus', 189], '.': ['Period', 190], '\n': ['Enter', 13]}[char];
  const [code, windowsVirtualKeyCode] = special ?? [`Key${char.toUpperCase()}`, char.toUpperCase().charCodeAt(0)];
  const key = char === '\n' ? 'Enter' : char;
  await send('Input.dispatchKeyEvent', {type: 'keyDown', key, code, windowsVirtualKeyCode, text: char === '\n' ? '\r' : char});
  await send('Input.dispatchKeyEvent', {type: 'keyUp', key, code, windowsVirtualKeyCode});
  await sleep(30);
}
await sleep(1000);
writeFileSync(picture, Buffer.from((await send('Page.captureScreenshot', {format: 'png'})).data, 'base64'));
console.log(JSON.stringify(result));
await end(0);
