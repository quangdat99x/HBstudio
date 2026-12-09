'use strict';
// 4G Proxy Manager — biến dongle 4G thành proxy cho các profile GPMLogin.
// Chạy: node server.js  (hoặc bấm đúp Start.bat)
const http = require('http');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');

const store = require('./src/store');
const netscan = require('./src/netscan');
const { Dongle } = require('./src/dongle');
const { ProxyManager } = require('./src/proxy');
const { Gpm } = require('./src/gpm');
const { sleep } = require('./src/util');

store.load();
const settings = () => store.data.settings;
// Tool Manager bật tool với TOOL_PORT để cổng giao diện khớp với thẻ của nó.
const UI_PORT = Number(process.env.TOOL_PORT) || 0;
const uiPort = () => UI_PORT || settings().uiPort;
// Sửa token đã lỡ lưu ở dạng nguyên đoạn cấu hình.
if (/[\s{}"]/.test(settings().gpmToken || '')) {
  const t = cleanToken(settings().gpmToken);
  settings().gpmToken = t.token;
  if (t.url) settings().gpmUrl = t.url;
  store.save();
}

const dongles = new Map();
const proxies = new ProxyManager((id) => dongles.get(id));
const gpm = new Gpm();
const hooks = { kill: (id) => proxies.kill(id), active: (id) => proxies.active(id) };

for (const cfg of store.data.dongles) dongles.set(cfg.id, new Dongle(cfg, hooks));

/* ---------------- tiện ích ---------------- */
const OURS = /^(https?:\/\/)?127\.0\.0\.1:\d+/i;
function maskProxy(raw) {
  if (!raw) return '';
  const s = String(raw).replace(/^[a-z0-9]+:\/\//i, '');
  const at = s.lastIndexOf('@');
  const hostPart = at >= 0 ? s.slice(at + 1) : s;
  const p = hostPart.split(':');
  return p.slice(0, 2).join(':');
}
// Người dùng hay dán nguyên đoạn cấu hình MCP của GPMLogin — bóc lấy token (và địa chỉ) trong đó.
function cleanToken(raw) {
  const s = String(raw).trim();
  const bearer = /Bearer\s+([\w.~+/=-]+)/i.exec(s);
  if (bearer) {
    const url = /"url"\s*:\s*"(https?:\/\/[^"\s]+)"/i.exec(s);
    return { token: bearer[1], url: url ? url[1] : '' };
  }
  if (/[\s{}"]/.test(s)) return { token: '' };
  return { token: s };
}
function fail(status, message, extra) {
  const e = new Error(message);
  e.status = status;
  e.extra = extra;
  return e;
}
function needDongle(id) {
  const d = dongles.get(id);
  if (!d) throw fail(404, 'Không tìm thấy dongle');
  return d;
}
function pickDongle(dongleId) {
  if (dongleId && dongleId !== 'auto') return needDongle(dongleId);
  let best = null;
  for (const d of dongles.values()) {
    const n = proxies.ofDongle(d.cfg.id).length;
    if (!best || n < best.n) best = { d, n };
  }
  if (!best) throw fail(400, 'Chưa có dongle nào. Hãy thêm dongle trước.');
  return best.d;
}

/* ---------------- xử lý API ---------------- */
const routes = {
  'GET /api/state': async () => ({
    admin: netscan.isAdmin,
    settings: { ...settings(), gpmToken: undefined, proxyPass: undefined, hasToken: !!settings().gpmToken, hasProxyPass: !!settings().proxyPass },
    adapters: netscan.adapters.map((a) => ({ ...a, used: [...dongles.values()].some((d) => d.cfg.mac === a.mac) })),
    dongles: [...dongles.values()].map((d) => ({ ...d.view(), slots: proxies.ofDongle(d.cfg.id).length, active: proxies.active(d.cfg.id) })),
    slots: [...proxies.slots.values()].map((s) => s.view()),
    gpm: { ready: gpm.ready, error: gpm.error },
    now: Date.now(),
  }),

  'GET /api/profiles': async (q) => {
    const c = await gpm.profiles(q.refresh === '1');
    const gname = Object.fromEntries(c.groups.map((g) => [g.id, g.name]));
    return {
      groups: c.groups.map((g) => ({ id: g.id, name: g.name })),
      profiles: c.profiles.map((p) => ({
        id: p.id,
        name: p.name,
        group: gname[p.group_id] || '',
        groupId: p.group_id,
        note: String(p.note || '').replace(/<br\s*\/?>/gi, ' ').trim(),
        proxy: maskProxy(p.raw_proxy),
        ours: OURS.test(p.raw_proxy || ''),
      })),
    };
  },

  'POST /api/scan': async () => ({ adapters: await netscan.scan() }),
  'GET /api/comports': async () => ({ ports: await netscan.comPorts() }),

  'POST /api/dongles': async (q, b) => {
    await netscan.scan();
    const a = netscan.byMac(b.mac);
    if (!a) throw fail(400, 'Không thấy card mạng này nữa — cắm lại dongle rồi bấm Quét lại');
    if ([...dongles.values()].some((d) => d.cfg.mac === a.mac)) throw fail(400, 'Dongle này đã được thêm rồi');
    const cfg = {
      id: crypto.randomBytes(4).toString('hex'),
      name: b.name || `Dongle ${dongles.size + 1}`,
      mac: a.mac,
      adapterName: a.name,
      driver: '',
      opts: {},
      auto: { enabled: false, minutes: 10, onlyIdle: true },
      ipLog: [],
    };
    store.data.dongles.push(cfg);
    const d = new Dongle(cfg, hooks);
    dongles.set(cfg.id, d);
    await d.autoDetect().catch(() => {});
    store.save();
    d.tick().catch(() => {});
    return { id: cfg.id, driver: cfg.driver };
  },

  'POST /api/dongles/:id': async (q, b, id) => {
    const d = needDongle(id);
    if (typeof b.name === 'string' && b.name.trim()) d.cfg.name = b.name.trim().slice(0, 40);
    if (typeof b.driver === 'string') d.cfg.driver = b.driver;
    if (b.opts && typeof b.opts === 'object') {
      const o = { ...(d.cfg.opts || {}) };
      for (const k of ['gateway', 'username', 'hilinkMode', 'zteMode', 'himiMode', 'comPort', 'atOff', 'atOn', 'customUrls']) {
        if (typeof b.opts[k] === 'string') o[k] = b.opts[k].trim();
      }
      if (typeof b.opts.password === 'string' && b.opts.password !== '') o.password = b.opts.password;
      if (b.opts.clearPassword) delete o.password;
      d.cfg.opts = o;
    }
    if (b.auto && typeof b.auto === 'object') {
      d.cfg.auto = {
        enabled: !!b.auto.enabled,
        minutes: Math.min(1440, Math.max(1, Number(b.auto.minutes) || 10)),
        onlyIdle: b.auto.onlyIdle !== false,
      };
      d.state.lastRotateAt = Math.max(d.state.lastRotateAt, Date.now() - 5000);
    }
    store.save();
    return { ok: true };
  },

  'POST /api/dongles/:id/delete': async (q, b, id) => {
    needDongle(id);
    if (proxies.ofDongle(id).length) throw fail(400, 'Hãy gỡ hết profile khỏi dongle này trước khi xóa');
    dongles.delete(id);
    store.data.dongles = store.data.dongles.filter((x) => x.id !== id);
    store.save();
    return { ok: true };
  },

  'POST /api/dongles/:id/detect': async (q, b, id) => ({ driver: await needDongle(id).autoDetect() }),

  'POST /api/dongles/:id/metric': async (q, b, id) => {
    const d = needDongle(id);
    const a = d.adapter();
    if (!a) throw fail(400, 'Dongle chưa cắm');
    await netscan.setMetric(a.ifIndex, 9000);
    await netscan.scan();
    return { ok: true };
  },

  'POST /api/dongles/:id/rotate': async (q, b, id) => {
    const d = needDongle(id);
    if (!d.cfg.driver) throw fail(400, 'Chưa chọn cách reset cho dongle này');
    let err = null;
    d.rotate({ force: !!b.force, reason: 'thủ công' }).catch((e) => (err = e));
    await sleep(60);
    if (err) throw fail(400, err.message);
    return { started: true };
  },

  'POST /api/assign': async (q, b) => {
    const ids = [].concat(b.profileIds || []);
    if (!ids.length) throw fail(400, 'Chưa chọn profile nào');
    const cache = await gpm.profiles(false);
    const results = [];
    for (const pid of ids) {
      const p = cache.profiles.find((x) => x.id === pid);
      if (!p) {
        results.push({ id: pid, ok: false, error: 'Không tìm thấy profile' });
        continue;
      }
      const d = pickDongle(b.dongleId);
      let slot = proxies.byProfile(pid);
      let created = false;
      try {
        if (slot) {
          slot.cfg.dongleId = d.cfg.id;
          slot.cfg.profileName = p.name;
          slot.kill();
        } else {
          slot = proxies.add({
            port: proxies.freePort(),
            dongleId: d.cfg.id,
            profileId: pid,
            profileName: p.name,
            prevProxy: OURS.test(p.raw_proxy || '') ? '' : p.raw_proxy || '',
          });
          created = true;
        }
        await gpm.setProxy(pid, proxies.proxyString(slot.cfg.port));
        store.save();
        results.push({ id: pid, ok: true, port: slot.cfg.port, dongle: d.cfg.name });
      } catch (e) {
        if (created) proxies.remove(slot.cfg.port);
        results.push({ id: pid, ok: false, error: e.message });
      }
    }
    return { results };
  },

  'POST /api/unassign': async (q, b) => {
    const results = [];
    for (const pid of [].concat(b.profileIds || [])) {
      const slot = proxies.byProfile(pid);
      if (!slot) continue;
      try {
        await gpm.setProxy(pid, b.restore === false ? '' : slot.cfg.prevProxy || '');
        proxies.remove(slot.cfg.port);
        results.push({ id: pid, ok: true });
      } catch (e) {
        results.push({ id: pid, ok: false, error: e.message });
      }
    }
    return { results };
  },

  'POST /api/profiles/:id/open': async (q, b, id) => {
    const slot = proxies.byProfile(id);
    if (b.newIp) {
      if (!slot) throw fail(400, 'Profile này chưa gán dongle');
      const d = needDongle(slot.cfg.dongleId);
      const others = proxies.active(d.cfg.id) - slot.tunnels;
      if (others > 0 && !b.force) {
        throw fail(409, 'Đang có profile khác chạy trên cùng dongle. Đổi IP sẽ làm chúng rớt mạng vài giây và cũng đổi sang IP mới.', { needConfirm: true });
      }
      await d.waitReady();
      const left = d.cooldownLeft();
      if (left > 0 && d.state.lastResult) await sleep(left * 1000);
      const r = await d.rotate({ force: true, reason: 'mở profile' });
      if (!r.newIp) throw fail(502, 'Đổi IP thất bại: ' + r.note);
      const res = await gpm.start(id);
      return { ok: true, rotate: r, started: !!res };
    }
    await gpm.start(id);
    return { ok: true };
  },

  'POST /api/profiles/:id/close': async (q, b, id) => {
    await gpm.stop(id);
    return { ok: true };
  },

  'POST /api/settings': async (q, b) => {
    const s = settings();
    const before = JSON.stringify([s.lanShare, s.proxyUser, s.proxyPass]);
    if (typeof b.gpmUrl === 'string' && /^https?:\/\//.test(b.gpmUrl)) s.gpmUrl = b.gpmUrl.trim();
    if (typeof b.gpmToken === 'string' && b.gpmToken.trim()) {
      const t = cleanToken(b.gpmToken);
      if (!t.token) throw fail(400, 'Không tìm thấy token trong nội dung vừa dán');
      s.gpmToken = t.token;
      if (t.url) s.gpmUrl = t.url;
    }
    for (const [k, lo, hi] of [['cooldownSec', 0, 600], ['maxRetry', 1, 4], ['avoidRecent', 0, 50], ['portStart', 1025, 60000]]) {
      if (b[k] !== undefined && Number.isFinite(Number(b[k]))) s[k] = Math.min(hi, Math.max(lo, Math.round(Number(b[k]))));
    }
    if (typeof b.lanShare === 'boolean') s.lanShare = b.lanShare;
    if (typeof b.proxyUser === 'string') s.proxyUser = b.proxyUser.trim().replace(/[:\s]/g, '');
    if (typeof b.proxyPass === 'string' && (b.proxyPass || !s.proxyUser)) s.proxyPass = b.proxyPass.replace(/[:\s]/g, '');
    if (s.lanShare && !s.proxyUser) throw fail(400, 'Bật chia sẻ LAN thì phải đặt tài khoản/mật khẩu proxy');
    store.save();
    gpm.reset();
    let gpmOk = false;
    let gpmError = '';
    try {
      await gpm.profiles(true);
      gpmOk = true;
    } catch (e) {
      gpmError = e.message;
    }
    if (before !== JSON.stringify([s.lanShare, s.proxyUser, s.proxyPass])) {
      proxies.restartAll();
      // chuỗi proxy trong GPM phải khớp tài khoản mới
      if (gpmOk) for (const sl of store.data.slots) await gpm.setProxy(sl.profileId, proxies.proxyString(sl.port)).catch(() => {});
    }
    return { ok: true, gpmOk, gpmError };
  },
};

function match(method, pathname) {
  const key = `${method} ${pathname}`;
  if (routes[key]) return { fn: routes[key] };
  for (const k of Object.keys(routes)) {
    if (!k.includes(':id')) continue;
    const re = new RegExp('^' + k.replace(':id', '([\\w-]+)') + '$');
    const m = re.exec(key);
    if (m) return { fn: routes[k], id: m[1] };
  }
  return null;
}

const INDEX = path.join(__dirname, 'public', 'index.html');
const ICON = path.join(__dirname, 'public', 'icon.ico');

const server = http.createServer(async (req, res) => {
  const port = uiPort();
  const okHosts = [`127.0.0.1:${port}`, `localhost:${port}`];
  // Chặn trang web lạ gọi lén vào tool (DNS rebinding / CSRF).
  if (!okHosts.includes(req.headers.host || '')) {
    res.writeHead(403);
    return res.end('forbidden');
  }
  const origin = req.headers.origin;
  if (origin && !okHosts.some((h) => origin === 'http://' + h)) {
    res.writeHead(403);
    return res.end('forbidden');
  }
  const u = new URL(req.url, 'http://x');
  if (req.method === 'GET' && (u.pathname === '/' || u.pathname === '/index.html')) {
    res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', 'Cache-Control': 'no-store' });
    return fs.createReadStream(INDEX).pipe(res);
  }
  if (req.method === 'GET' && u.pathname === '/favicon.ico') {
    res.writeHead(200, { 'Content-Type': 'image/x-icon', 'Cache-Control': 'max-age=3600' });
    return fs.createReadStream(ICON).on('error', () => res.end()).pipe(res);
  }
  const m = match(req.method, u.pathname);
  if (!m) {
    res.writeHead(404);
    return res.end('not found');
  }
  const send = (status, obj) => {
    res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
    res.end(JSON.stringify(obj));
  };
  try {
    let body = {};
    if (req.method === 'POST') {
      if (!/application\/json/.test(req.headers['content-type'] || '')) throw fail(415, 'Sai kiểu dữ liệu');
      const chunks = [];
      let size = 0;
      for await (const c of req) {
        size += c.length;
        if (size > 1e6) throw fail(413, 'Dữ liệu quá lớn');
        chunks.push(c);
      }
      body = chunks.length ? JSON.parse(Buffer.concat(chunks).toString('utf8')) : {};
    }
    send(200, await m.fn(Object.fromEntries(u.searchParams), body, m.id));
  } catch (e) {
    send(e.status || 500, { error: e.message, ...(e.extra || {}) });
  }
});

/* ---------------- khởi động ---------------- */
async function main() {
  netscan.checkAdmin();
  await netscan.scan().catch(() => {});
  proxies.startAll();
  setInterval(() => {
    for (const d of dongles.values()) d.tick().catch(() => {});
  }, 5000);
  setInterval(() => netscan.scan().catch(() => {}), 20000);
  for (const d of dongles.values()) d.tick().catch(() => {});

  server.on('error', (e) => {
    console.error(e.code === 'EADDRINUSE' ? `Cổng ${uiPort()} đang bận — có thể tool đã chạy sẵn rồi.` : e.message);
    process.exit(1);
  });
  server.listen(uiPort(), '127.0.0.1', () => {
    console.log(`4G Proxy Manager đang chạy: http://127.0.0.1:${uiPort()}`);
    console.log('Giữ cửa sổ này mở trong lúc dùng proxy. Đóng cửa sổ = tắt proxy.');
  });
}

for (const sig of ['SIGINT', 'SIGTERM', 'SIGHUP']) {
  process.on(sig, () => {
    try {
      store.flush();
    } catch {}
    process.exit(0);
  });
}
process.on('uncaughtException', (e) => console.error('Lỗi:', e.message));
process.on('unhandledRejection', (e) => console.error('Lỗi:', e && e.message));

main();
