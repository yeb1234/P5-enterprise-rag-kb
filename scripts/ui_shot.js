#!/usr/bin/env node
/**
 * 本机 Chrome 无头截图 + 版面自检（CDP 直连，无第三方依赖，Node >= 22 自带 WebSocket/fetch）。
 *
 * 为什么不用共享浏览器：并行改页面时多人抢同一个标签会互相踩；这里每个调用自己拉一个
 * Chrome 进程 + 独立 user-data-dir + 独立调试端口，互不干扰。
 *
 * 用法：
 *   node scripts/ui_shot.js --url http://127.0.0.1:12305/ \
 *        --views docs,search,tasks --out-dir runtime/work/ui/shots/g1 --width 1440 --height 900
 *   可选：--dark  --lang en  --theme teal  --full（整页）  --wait 900  --json runtime/work/ui/shots/g1.json
 *
 * 输出：每个视图一张 <out-dir>/<view>-<width>.png，并把版面自检结果打到 stdout（JSON）。
 * 自检字段：docOverflowX（页面级横向溢出）、offenders（越界元素，最多 6 个）、navOverflow（侧栏是否还能滚）。
 */
'use strict';

const fs = require('fs');
const path = require('path');
const os = require('os');
const { spawn } = require('child_process');

const CHROME_CANDIDATES = [
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
];

function parseArgs(argv) {
  const out = { _: [] };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith('--')) {
      const key = a.slice(2);
      const next = argv[i + 1];
      if (next === undefined || next.startsWith('--')) out[key] = true;
      else { out[key] = next; i++; }
    } else out._.push(a);
  }
  return out;
}

const args = parseArgs(process.argv.slice(2));
const URL_BASE = String(args.url || 'http://127.0.0.1:12305/');
const VIEWS = String(args.views || '').split(',').map(s => s.trim()).filter(Boolean);
const OUT_DIR = path.resolve(String(args['out-dir'] || 'docs/reports/ui'));
const WIDTH = parseInt(args.width || '1440', 10);
const HEIGHT = parseInt(args.height || '900', 10);
const MOBILE = String(args.mobile || '') === '1';
const WAIT = parseInt(args.wait || '900', 10);
const DARK = !!args.dark;
const LANG = args.lang ? String(args.lang) : '';
const THEME = args.theme ? String(args.theme) : '';
const FULL = !!args.full;
const JSON_OUT = args.json ? path.resolve(String(args.json)) : '';

const sleep = ms => new Promise(r => setTimeout(r, ms));

function findChrome() {
  for (const p of CHROME_CANDIDATES) if (fs.existsSync(p)) return p;
  throw new Error('找不到 chrome.exe / msedge.exe');
}

async function httpJson(url, tries = 40) {
  for (let i = 0; i < tries; i++) {
    try {
      const res = await fetch(url);
      if (res.ok) return await res.json();
    } catch (_) { /* 还没起来 */ }
    await sleep(150);
  }
  throw new Error('调试端口未就绪: ' + url);
}

class CDP {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.id = 0;
    this.pending = new Map();
    this.events = new Map();
    this.ready = new Promise((resolve, reject) => {
      this.ws.addEventListener('open', () => resolve());
      this.ws.addEventListener('error', () => reject(new Error('ws error')));
    });
    this.ws.addEventListener('message', ev => {
      const msg = JSON.parse(ev.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(JSON.stringify(msg.error)));
        else resolve(msg.result);
      } else if (msg.method) {
        const list = this.events.get(msg.method) || [];
        list.forEach(fn => fn(msg.params));
      }
    });
  }
  send(method, params = {}, timeout = 30000) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error('CDP 超时: ' + method));
      }, timeout);
      this.pending.set(id, {
        resolve: r => { clearTimeout(timer); resolve(r); },
        reject: e => { clearTimeout(timer); reject(e); },
      });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  on(method, fn) {
    const list = this.events.get(method) || [];
    list.push(fn);
    this.events.set(method, list);
  }
  close() { try { this.ws.close(); } catch (_) { } }
}

// 版面自检：页面级横向溢出 + 越界元素 + 侧栏滚动余量
const PROBE = `(() => {
  const de = document.documentElement;
  const vw = de.clientWidth;
  const res = {
    url: location.href,
    viewWidth: vw,
    docScrollWidth: de.scrollWidth,
    docOverflowX: de.scrollWidth > vw + 1,
    navScroll: null,
    tableScroll: [],
    offenders: [],
    emptyStates: document.querySelectorAll('.empty-state, .state-empty, .state-block').length,
    sectionCount: document.querySelectorAll('section[id^="view-"]').length,
    bodyTextLen: (document.body.innerText || '').trim().length,
    visibleView: (document.querySelector('section[id^="view-"]:not(.hidden)') || {}).id || null,
  };
  const nav = document.querySelector('.nav');
  if (nav) res.navScroll = Math.max(0, nav.scrollHeight - nav.clientHeight);
  document.querySelectorAll('.table-wrap').forEach(w => {
    const vis = w.offsetParent !== null;
    if (vis && w.scrollWidth > w.clientWidth + 1) res.tableScroll.push(w.id || w.className);
  });
  const seen = new Set();
  // 容器内横滚不算越界：祖先有 overflow-x:auto|scroll 且确实可滚，说明是设计允许的宽表滚动
  const inScroller = el => {
    let p = el.parentElement;
    while (p && p !== document.body) {
      const cs = getComputedStyle(p);
      if ((cs.overflowX === 'auto' || cs.overflowX === 'scroll') && p.scrollWidth > p.clientWidth + 1) return true;
      p = p.parentElement;
    }
    return false;
  };
  document.querySelectorAll('section[id^="view-"]:not(.hidden) *').forEach(el => {
    if (res.offenders.length >= 6) return;
    if (inScroller(el)) return;
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) return;
    const key = el.tagName + '|' + (el.className || '') + '|' + Math.round(r.left);
    if (r.right > vw + 2 && !seen.has(key)) {
      seen.add(key);
      res.offenders.push({ tag: el.tagName, cls: String(el.className).slice(0, 60), right: Math.round(r.right) });
    }
  });
  return JSON.stringify(res);
})()`;

async function main() {
  const chrome = findChrome();
  const port = 9300 + Math.floor(Math.random() * 400);
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'kb-ui-shot-'));
  const child = spawn(chrome, [
    '--headless=new',
    '--disable-gpu',
    '--no-first-run',
    '--no-default-browser-check',
    '--disable-extensions',
    '--disable-background-networking',
    '--disable-sync',
    '--mute-audio',
    '--hide-crash-restore-bubble',
    '--user-data-dir=' + profile,
    '--remote-debugging-port=' + port,
    '--window-size=' + WIDTH + ',' + HEIGHT,
    'about:blank',
  ], { stdio: 'ignore', windowsHide: true });

  const result = { ok: false, shots: [], views: [] };
  try {
    const targets = await httpJson(`http://127.0.0.1:${port}/json/list`);
    const page = targets.find(t => t.type === 'page');
    if (!page) throw new Error('没有可用的 page target');
    const cdp = new CDP(page.webSocketDebuggerUrl);
    await cdp.ready;
    await cdp.send('Page.enable');
    await cdp.send('Runtime.enable');
    await cdp.send('Log.enable');
    const consoleErrors = [];
    cdp.on('Log.entryAdded', p => {
      if (p.entry && p.entry.level === 'error') consoleErrors.push(String(p.entry.text).slice(0, 200));
    });

    await cdp.send('Emulation.setDeviceMetricsOverride', {
      width: WIDTH, height: HEIGHT, deviceScaleFactor: MOBILE ? 2 : 1, mobile: MOBILE,
    });

    // 一次登录（?demo=admin 自动演示管理员），后续同 profile 内保持
    const sep = URL_BASE.includes('?') ? '&' : '?';
    const entry = URL_BASE.includes('demo=') ? URL_BASE : URL_BASE + sep + 'demo=admin';
    const loaded = new Promise(resolve => {
      let done = false;
      cdp.on('Page.loadEventFired', () => { if (!done) { done = true; resolve(); } });
      setTimeout(() => { if (!done) { done = true; resolve(); } }, 20000);
    });
    await cdp.send('Page.navigate', { url: entry });
    await loaded;
    await sleep(WAIT);

    const evalJs = async (expr) => {
      const r = await cdp.send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true });
      if (r.exceptionDetails) throw new Error('JS 异常: ' + JSON.stringify(r.exceptionDetails.text || r.exceptionDetails));
      return r.result.value;
    };

    if (THEME) await evalJs(`window.KBTheme && KBTheme.setTheme(${JSON.stringify(THEME)})`);
    if (DARK) await evalJs(`window.KBTheme && KBTheme.setMode('dark')`);
    if (LANG) await evalJs(`window.setLang && setLang(${JSON.stringify(LANG)})`);

    fs.mkdirSync(OUT_DIR, { recursive: true });
    const views = VIEWS.length ? VIEWS : ['home'];
    for (const v of views) {
      await evalJs(`(() => { if (typeof switchView === 'function') switchView(${JSON.stringify(v)}); return true; })()`);
      await sleep(WAIT + 500);
      const probe = JSON.parse(await evalJs(PROBE));
      const shot = await cdp.send('Page.captureScreenshot', {
        format: 'png', captureBeyondViewport: FULL, fromSurface: true,
      }, 60000);
      const name = `${v}-${WIDTH}${DARK ? '-dark' : ''}${LANG ? '-' + LANG : ''}${FULL ? '-full' : ''}.png`;
      const file = path.join(OUT_DIR, name);
      fs.writeFileSync(file, Buffer.from(shot.data, 'base64'));
      result.shots.push(file);
      result.views.push({ view: v, ...probe, file, consoleErrors: consoleErrors.length, errors: consoleErrors.slice(-3) });
    }
    result.ok = true;
    cdp.close();
  } catch (err) {
    result.error = String(err && err.message || err);
  } finally {
    try { child.kill(); } catch (_) { }
    await sleep(200);
    try { fs.rmSync(profile, { recursive: true, force: true }); } catch (_) { }
  }

  const text = JSON.stringify(result, null, 2);
  if (JSON_OUT) { fs.mkdirSync(path.dirname(JSON_OUT), { recursive: true }); fs.writeFileSync(JSON_OUT, text); }
  console.log(text);
  process.exit(result.ok ? 0 : 1);
}

main();
