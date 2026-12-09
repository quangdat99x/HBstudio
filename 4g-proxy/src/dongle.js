'use strict';
// Một dongle = một đường ra Internet. Lớp này lo: DNS đi qua dongle, kiểm tra IP public,
// đổi IP thông minh (giãn cách, thử lại, tránh IP vừa dùng) và tự đổi IP theo lịch.
const dns = require('dns');
const net = require('net');
const store = require('./store');
const netscan = require('./netscan');
const drivers = require('./drivers');
const { httpReq, sleep } = require('./util');

const DNS_TTL = 300000;
const DNS_STALE = 3600000;
const DNS_MAX = 4000;

class Dongle {
  constructor(cfg, hooks) {
    this.cfg = cfg;
    this.hooks = hooks; // { kill(id), active(id) }
    this.state = {
      status: 'starting', // online | offline | rotating | unplugged
      step: '',
      publicIp: null,
      isp: '',
      city: '',
      ipSince: null,
      lastRotateAt: Date.now(),
      lastResult: null,
      info: null,
      error: '',
    };
    this.rotating = null;
    this.dnsCache = new Map();
    this.dnsPending = new Map();
    this._res = null;
    this._resIp = null;
    this._drv = null;
    this._drvKey = '';
    this.lookup = this.lookup.bind(this);
    this._lastIpCheck = 0;
    this._lastInfo = 0;
  }

  get settings() {
    return store.data.settings;
  }
  adapter() {
    return netscan.byMac(this.cfg.mac);
  }
  localIp() {
    return netscan.liveIp(this.cfg.mac);
  }

  /* ---- DNS: phân giải tên miền qua chính dongle để không lộ DNS nhà mạng Wi-Fi ---- */
  // DNS có sẵn trong dongle (192.168.100.1...) rất yếu: trình duyệt hỏi dồn vài chục tên miền một lúc
  // là nó đánh rơi gói, mỗi lần rơi mất ~3 giây chờ hỏi lại. Vì vậy hỏi thẳng DNS công cộng — vẫn đi
  // qua sóng 4G của dongle — bằng hai đường song song, đường nào trả lời trước thì dùng.
  // DNS của dongle chỉ còn là phương án dự phòng cuối.
  resolvers() {
    const la = this.localIp();
    if (!this._res || this._resIp !== la) {
      const a = this.adapter();
      const own = (a ? a.dns : []).filter((s) => net.isIPv4(s));
      this._res = [
        ['8.8.8.8', '1.0.0.1'],
        ['1.1.1.1', '8.8.4.4'],
      ].map((pub) => {
        const r = new dns.Resolver({ timeout: 1200, tries: 3 });
        r.setServers([...new Set([...pub, ...own])]);
        try {
          if (la) r.setLocalAddress(la);
        } catch {}
        return r;
      });
      this._resIp = la;
    }
    return this._res;
  }
  resolve4(hostname, cb) {
    const list = this.resolvers();
    let left = list.length;
    let settled = false;
    let lastErr = null;
    for (const r of list) {
      r.resolve4(hostname, (err, addrs) => {
        if (settled) return;
        if (!err && addrs && addrs.length) {
          settled = true;
          return cb(null, addrs);
        }
        lastErr = err || lastErr;
        if (--left === 0) {
          settled = true;
          const e = lastErr || new Error('ENOTFOUND ' + hostname);
          e.code = e.code || 'ENOTFOUND';
          cb(e);
        }
      });
    }
  }
  lookup(hostname, options, cb) {
    if (typeof options === 'function') {
      cb = options;
      options = {};
    }
    const all = options && options.all;
    const done = (err, addr) => {
      if (err) return cb(err);
      if (all) cb(null, [{ address: addr, family: 4 }]);
      else cb(null, addr, 4);
    };
    if (net.isIPv4(hostname)) return done(null, hostname);
    const c = this.dnsCache.get(hostname);
    if (c && c.exp > Date.now()) return done(null, c.addr);
    // Nhiều kết nối cùng hỏi một tên miền thì chỉ gửi một câu hỏi DNS.
    const waiting = this.dnsPending.get(hostname);
    if (waiting) return waiting.push(done);
    const queue = [done];
    this.dnsPending.set(hostname, queue);
    this.resolve4(hostname, (err, addrs) => {
      this.dnsPending.delete(hostname);
      if (err) {
        // DNS chập chờn: dùng tạm kết quả cũ (chưa quá 1 giờ) thay vì báo lỗi.
        if (c && Date.now() - c.exp < DNS_STALE) return queue.forEach((f) => f(null, c.addr));
        return queue.forEach((f) => f(err));
      }
      if (this.dnsCache.size > DNS_MAX) this.dnsCache.clear();
      this.dnsCache.set(hostname, { addr: addrs[0], exp: Date.now() + DNS_TTL });
      queue.forEach((f) => f(null, addrs[0]));
    });
  }

  /* ---- IP public ---- */
  async fetchPublicIp() {
    const la = this.localIp();
    if (!la) throw new Error('Dongle chưa có địa chỉ mạng');
    const opt = { localAddress: la, lookup: this.lookup, timeout: 6000 };
    try {
      const r = await httpReq('http://ip-api.com/json/?fields=status,query,isp,city,countryCode', opt);
      const j = JSON.parse(r.body);
      if (j.status === 'success') return { ip: j.query, isp: j.isp || '', city: [j.city, j.countryCode].filter(Boolean).join(', ') };
    } catch {}
    for (const u of ['http://api.ipify.org', 'http://checkip.amazonaws.com', 'http://icanhazip.com']) {
      try {
        const ip = (await httpReq(u, opt)).body.trim();
        if (net.isIPv4(ip)) return { ip, isp: '', city: '' };
      } catch {}
    }
    throw new Error('Không ra được Internet qua dongle');
  }
  setIp(r) {
    if (r.ip !== this.state.publicIp) {
      this.state.publicIp = r.ip;
      this.state.ipSince = Date.now();
      const log = (this.cfg.ipLog = this.cfg.ipLog || []);
      log.unshift({ ip: r.ip, at: Date.now() });
      if (log.length > 60) log.length = 60;
      store.save();
    }
    if (r.isp) this.state.isp = r.isp;
    if (r.city) this.state.city = r.city;
  }

  /* ---- Driver ---- */
  driver() {
    const a = this.adapter();
    const ctx = {
      driver: this.cfg.driver,
      gateway: (this.cfg.opts && this.cfg.opts.gateway) || (a && a.gateway) || '',
      localIp: this.localIp() || undefined,
      adapterName: (a && a.name) || this.cfg.adapterName,
      opts: this.cfg.opts || {},
    };
    const key = JSON.stringify(ctx);
    if (!this._drv || this._drvKey !== key) {
      this._drv = drivers.make(ctx);
      this._drvKey = key;
    }
    return this._drv;
  }
  async autoDetect() {
    const a = this.adapter();
    const d = await drivers.detect({ gateway: (this.cfg.opts && this.cfg.opts.gateway) || (a && a.gateway), localIp: this.localIp() || undefined });
    this.cfg.driver = d;
    store.save();
    return d;
  }

  /* ---- Đổi IP ---- */
  cooldownLeft() {
    return Math.max(0, Math.ceil((this.settings.cooldownSec * 1000 - (Date.now() - this.state.lastRotateAt)) / 1000));
  }
  rotate({ reason = 'thủ công', force = false } = {}) {
    if (this.rotating) return this.rotating;
    const left = this.cooldownLeft();
    if (!force && left > 0 && this.state.lastResult) {
      return Promise.reject(new Error(`Vừa đổi IP xong, chờ thêm ${left}s để tránh nhà mạng khóa SIM`));
    }
    this.rotating = this._rotate(reason).finally(() => {
      this.rotating = null;
    });
    return this.rotating;
  }
  async _rotate(reason) {
    const st = this.state;
    const t0 = Date.now();
    const oldIp = st.publicIp;
    const recent = (this.cfg.ipLog || []).slice(0, this.settings.avoidRecent).map((x) => x.ip);
    const maxTry = Math.max(1, Number(this.settings.maxRetry) || 1);
    st.status = 'rotating';
    st.error = '';
    let result = null;
    try {
      st.step = 'Ngắt các kết nối đang mở';
      this.hooks.kill(this.cfg.id);
      this.dnsCache.clear();
      let got = null;
      let note = '';
      for (let i = 1; i <= maxTry; i++) {
        // Lần sau tắt sóng lâu hơn: tắt càng lâu, khả năng được cấp IP mới càng cao.
        const offSec = [3, 7, 14, 25][Math.min(i - 1, 3)];
        st.step = `Reset dongle (lần ${i}/${maxTry}, tắt sóng ${offSec}s)`;
        await this.driver().reset(offSec);
        st.step = 'Chờ dongle kết nối lại';
        got = await this.waitOnline(75000);
        if (!got) {
          note = 'Dongle không kết nối lại kịp';
          continue;
        }
        if (got.ip !== oldIp && !recent.includes(got.ip)) {
          note = '';
          break;
        }
        note = got.ip === oldIp ? 'Nhà mạng cấp lại đúng IP cũ' : 'Nhà mạng cấp lại IP đã dùng gần đây';
      }
      st.lastRotateAt = Date.now();
      if (!got) throw new Error(note || 'Dongle không lên mạng lại sau khi reset');
      this.setIp(got);
      const changed = got.ip !== oldIp;
      result = { ok: changed, oldIp, newIp: got.ip, note, reason, at: Date.now(), tookSec: Math.round((Date.now() - t0) / 1000) };
      st.status = 'online';
    } catch (e) {
      st.lastRotateAt = Date.now();
      st.error = e.message;
      result = { ok: false, oldIp, newIp: null, note: e.message, reason, at: Date.now(), tookSec: Math.round((Date.now() - t0) / 1000) };
      st.status = this.localIp() ? 'offline' : 'unplugged';
      netscan.scan().catch(() => {});
    }
    st.step = '';
    st.lastResult = result;
    this._lastIpCheck = Date.now();
    return result;
  }
  async waitOnline(maxMs) {
    const end = Date.now() + maxMs;
    await sleep(1500);
    while (Date.now() < end) {
      if (this.localIp()) {
        try {
          return await this.fetchPublicIp();
        } catch {}
      }
      await sleep(2000);
    }
    return null;
  }
  // Kết nối proxy mới sẽ đợi ở đây trong lúc đang đổi IP (thay vì báo lỗi ngay).
  async waitReady() {
    if (this.rotating) {
      await Promise.race([this.rotating.catch(() => {}), sleep(100000)]);
    }
  }

  /* ---- Vòng kiểm tra định kỳ ---- */
  async tick() {
    if (this.rotating) return;
    const st = this.state;
    const la = this.localIp();
    if (!la) {
      st.status = 'unplugged';
      st.publicIp = null;
      return;
    }
    const now = Date.now();
    const need = st.status !== 'online' ? 8000 : 120000;
    if (now - this._lastIpCheck >= need) {
      this._lastIpCheck = now;
      if (!this.adapter()) await netscan.scan().catch(() => {});
      try {
        this.setIp(await this.fetchPublicIp());
        st.status = 'online';
        st.error = '';
      } catch (e) {
        st.status = 'offline';
        st.error = e.message;
      }
    }
    if (now - this._lastInfo >= (st.status === 'online' ? 30000 : 10000) && ['hilink', 'zte', 'himi'].includes(this.cfg.driver)) {
      this._lastInfo = now;
      try {
        st.info = await this.driver().info();
      } catch {
        st.info = null;
      }
    }
    // Tự đổi IP theo lịch
    const au = this.cfg.auto || {};
    if (au.enabled && st.status === 'online' && now - st.lastRotateAt >= Math.max(1, Number(au.minutes) || 10) * 60000) {
      if (au.onlyIdle && this.hooks.active(this.cfg.id) > 0) return;
      this.rotate({ reason: 'tự động', force: true }).catch(() => {});
    }
  }

  view() {
    const a = this.adapter();
    const au = this.cfg.auto || {};
    const nextAuto = au.enabled ? this.state.lastRotateAt + Math.max(1, Number(au.minutes) || 10) * 60000 : null;
    return {
      id: this.cfg.id,
      name: this.cfg.name,
      mac: this.cfg.mac,
      driver: this.cfg.driver,
      opts: { ...(this.cfg.opts || {}), password: undefined, hasPassword: !!(this.cfg.opts && this.cfg.opts.password) },
      auto: { enabled: !!au.enabled, minutes: au.minutes || 10, onlyIdle: au.onlyIdle !== false },
      adapter: a ? { name: a.name, desc: a.desc, gateway: a.gateway, metric: a.metric, ifIndex: a.ifIndex } : null,
      localIp: this.localIp(),
      ...this.state,
      cooldownLeft: this.cooldownLeft(),
      nextAuto,
      ipLog: (this.cfg.ipLog || []).slice(0, 12),
    };
  }
}

module.exports = { Dongle };
