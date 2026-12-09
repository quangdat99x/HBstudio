'use strict';
// Mỗi profile được cấp một cổng proxy HTTP riêng trên 127.0.0.1 (một "slot").
// Mọi kết nối ra ngoài đều bị ép đi qua IP của dongle; dongle rớt thì trả lỗi, KHÔNG rơi về Wi-Fi.
const http = require('http');
const net = require('net');
const store = require('./store');

const HOP = ['proxy-connection', 'proxy-authorization', 'proxy-authenticate', 'keep-alive', 'te', 'trailer', 'upgrade'];

class Slot {
  constructor(cfg, getDongle) {
    this.cfg = cfg; // { port, dongleId, profileId, profileName, prevProxy }
    this.getDongle = getDongle;
    this.clients = new Set();
    this.upstreams = new Set();
    this.tunnels = 0;
    this.up = 0;
    this.down = 0;
    this.lastActive = 0;
    this.error = '';
    this.server = null;
  }

  start() {
    const s = store.data.settings;
    const srv = http.createServer((req, res) => this.onRequest(req, res));
    srv.on('connect', (req, sock, head) => this.onConnect(req, sock, head));
    srv.on('connection', (sock) => {
      this.clients.add(sock);
      sock.setNoDelay(true);
      sock.on('error', () => {});
      sock.on('close', () => {
        this.clients.delete(sock);
        this.up += sock.bytesRead;
        this.down += sock.bytesWritten;
      });
    });
    srv.on('clientError', (e, sock) => sock.destroy());
    srv.on('error', (e) => {
      this.error = e.code === 'EADDRINUSE' ? `Cổng ${this.cfg.port} đang bị chương trình khác dùng` : e.message;
    });
    srv.keepAliveTimeout = 30000;
    srv.listen(this.cfg.port, s.lanShare ? '0.0.0.0' : '127.0.0.1');
    this.server = srv;
  }

  stop() {
    this.kill();
    if (this.server) this.server.close();
    this.server = null;
  }

  kill() {
    for (const s of this.upstreams) s.destroy();
    for (const s of this.clients) s.destroy();
  }

  authOk(req) {
    const s = store.data.settings;
    if (!s.proxyUser) return true;
    const h = req.headers['proxy-authorization'] || '';
    const want = 'Basic ' + Buffer.from(`${s.proxyUser}:${s.proxyPass}`).toString('base64');
    return h === want;
  }

  async route() {
    const d = this.getDongle(this.cfg.dongleId);
    if (!d) throw new Error('Dongle đã bị xóa');
    await d.waitReady();
    const la = d.localIp();
    if (!la) throw new Error('Dongle chưa cắm hoặc mất mạng');
    return { d, la };
  }

  async onConnect(req, client, head) {
    client.on('error', () => {});
    if (!this.authOk(req)) {
      return client.end('HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm="4G"\r\n\r\n');
    }
    const m = /^\[?([^\]]+?)\]?:(\d+)$/.exec(req.url || '');
    if (!m || net.isIPv6(m[1])) return client.end('HTTP/1.1 400 Bad Request\r\n\r\n');
    let r;
    try {
      r = await this.route();
    } catch {
      return client.end('HTTP/1.1 503 Service Unavailable\r\n\r\n');
    }
    if (client.destroyed) return;
    const up = net.connect({ host: m[1], port: Number(m[2]), localAddress: r.la, family: 4, lookup: r.d.lookup, autoSelectFamily: false });
    let ok = false;
    this.upstreams.add(up);
    this.tunnels++;
    this.lastActive = Date.now();
    const timer = setTimeout(() => up.destroy(new Error('timeout')), 20000);
    up.setNoDelay(true);
    up.once('connect', () => {
      ok = true;
      clearTimeout(timer);
      client.write('HTTP/1.1 200 Connection Established\r\n\r\n');
      if (head && head.length) up.write(head);
      up.pipe(client);
      client.pipe(up);
    });
    up.on('error', () => {
      if (!ok && !client.destroyed) client.end('HTTP/1.1 502 Bad Gateway\r\n\r\n');
      else client.destroy();
    });
    let closed = false;
    const done = () => {
      if (closed) return;
      closed = true;
      clearTimeout(timer);
      this.upstreams.delete(up);
      this.tunnels--;
      this.lastActive = Date.now();
      up.destroy();
      client.destroy();
    };
    up.on('close', done);
    client.on('close', done);
  }

  async onRequest(req, res) {
    if (!this.authOk(req)) {
      res.writeHead(407, { 'Proxy-Authenticate': 'Basic realm="4G"' });
      return res.end();
    }
    let u;
    try {
      u = new URL(req.url);
      if (u.protocol !== 'http:') throw new Error('x');
    } catch {
      res.writeHead(400, { 'Content-Type': 'text/plain; charset=utf-8' });
      return res.end('Đây là cổng proxy 4G, không phải trang web. Hãy điền địa chỉ này vào phần proxy của profile.');
    }
    let r;
    try {
      r = await this.route();
    } catch (e) {
      res.writeHead(503);
      return res.end();
    }
    const headers = { ...req.headers };
    for (const h of HOP) delete headers[h];
    this.lastActive = Date.now();
    const pr = http.request(
      {
        hostname: u.hostname,
        port: u.port || 80,
        path: u.pathname + u.search,
        method: req.method,
        headers,
        localAddress: r.la,
        family: 4,
        lookup: r.d.lookup,
        agent: false,
        timeout: 30000,
      },
      (pres) => {
        res.writeHead(pres.statusCode, pres.headers);
        pres.pipe(res);
      }
    );
    pr.on('socket', (s) => {
      this.upstreams.add(s);
      s.on('close', () => this.upstreams.delete(s));
    });
    pr.on('timeout', () => pr.destroy());
    pr.on('error', () => {
      if (!res.headersSent) res.writeHead(502);
      res.end();
    });
    res.on('close', () => pr.destroy());
    req.pipe(pr);
  }

  view() {
    let up = this.up;
    let down = this.down;
    for (const s of this.clients) {
      up += s.bytesRead;
      down += s.bytesWritten;
    }
    return {
      port: this.cfg.port,
      dongleId: this.cfg.dongleId,
      profileId: this.cfg.profileId,
      profileName: this.cfg.profileName,
      active: this.tunnels,
      up,
      down,
      lastActive: this.lastActive,
      error: this.error,
      hasBackup: !!this.cfg.prevProxy,
    };
  }
}

class ProxyManager {
  constructor(getDongle) {
    this.getDongle = getDongle;
    this.slots = new Map(); // port -> Slot
  }
  startAll() {
    for (const cfg of store.data.slots) this.open(cfg);
  }
  open(cfg) {
    const s = new Slot(cfg, this.getDongle);
    this.slots.set(cfg.port, s);
    s.start();
    return s;
  }
  restartAll() {
    for (const s of this.slots.values()) s.stop();
    this.slots.clear();
    setTimeout(() => this.startAll(), 300);
  }
  freePort() {
    let p = Number(store.data.settings.portStart) || 40000;
    while (this.slots.has(p)) p++;
    return p;
  }
  byProfile(id) {
    for (const s of this.slots.values()) if (s.cfg.profileId === id) return s;
    return null;
  }
  add(cfg) {
    store.data.slots.push(cfg);
    store.save();
    return this.open(cfg);
  }
  remove(port) {
    const s = this.slots.get(port);
    if (s) s.stop();
    this.slots.delete(port);
    store.data.slots = store.data.slots.filter((x) => x.port !== port);
    store.save();
  }
  ofDongle(id) {
    return [...this.slots.values()].filter((s) => s.cfg.dongleId === id);
  }
  kill(dongleId) {
    for (const s of this.ofDongle(dongleId)) s.kill();
  }
  active(dongleId) {
    return this.ofDongle(dongleId).reduce((n, s) => n + s.tunnels, 0);
  }
  proxyString(port) {
    const s = store.data.settings;
    return s.proxyUser ? `127.0.0.1:${port}:${s.proxyUser}:${s.proxyPass}` : `127.0.0.1:${port}`;
  }
}

module.exports = { ProxyManager };
