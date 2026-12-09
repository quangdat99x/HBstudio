'use strict';
// Nói chuyện với GPMLogin qua cổng MCP sẵn có của nó (JSON-RPC trên HTTP).
const store = require('./store');
const { httpReq } = require('./util');

class Gpm {
  constructor() {
    this.session = '';
    this.auth = '';
    this.id = 0;
    this.ready = false;
    this.error = '';
    this.cache = { at: 0, profiles: [], groups: [] };
  }
  get s() {
    return store.data.settings;
  }
  reset() {
    this.session = '';
    this.ready = false;
    this.auth = '';
    this.cache.at = 0;
  }

  async post(payload, auth) {
    const headers = { 'Content-Type': 'application/json', Accept: 'application/json, text/event-stream' };
    if (auth) headers.Authorization = auth;
    if (this.session) headers['Mcp-Session-Id'] = this.session;
    const r = await httpReq(this.s.gpmUrl, { method: 'POST', headers, body: JSON.stringify(payload), timeout: 60000 });
    if (r.headers['mcp-session-id']) this.session = r.headers['mcp-session-id'];
    return r;
  }
  parse(r, id) {
    const ct = r.headers['content-type'] || '';
    if (ct.includes('text/event-stream')) {
      for (const line of r.body.split(/\r?\n/)) {
        if (!line.startsWith('data:')) continue;
        try {
          const j = JSON.parse(line.slice(5).trim());
          if (j.id === id) return j;
        } catch {}
      }
      return null;
    }
    try {
      return JSON.parse(r.body);
    } catch {
      return null;
    }
  }

  async init() {
    const token = (this.s.gpmToken || '').trim();
    if (!token) throw new Error('Chưa nhập token GPMLogin (mở Cài đặt để dán token)');
    const variants = /^bearer /i.test(token) ? [token] : [token, 'Bearer ' + token];
    let last = 0;
    for (const a of variants) {
      this.session = '';
      const id = ++this.id;
      let r;
      try {
        r = await this.post(
          { jsonrpc: '2.0', id, method: 'initialize', params: { protocolVersion: '2025-03-26', capabilities: {}, clientInfo: { name: '4g-proxy-manager', version: '1.0.0' } } },
          a
        );
      } catch (e) {
        throw new Error('Không kết nối được GPMLogin — hãy mở GPMLogin và bật MCP (' + e.message + ')');
      }
      last = r.status;
      if (r.status === 401 || r.status === 403) continue;
      if (r.status >= 400) throw new Error('GPMLogin trả HTTP ' + r.status);
      this.auth = a;
      await this.post({ jsonrpc: '2.0', method: 'notifications/initialized' }, a).catch(() => {});
      this.ready = true;
      this.error = '';
      return;
    }
    throw new Error(last === 401 || last === 403 ? 'Token GPMLogin không đúng' : 'GPMLogin từ chối kết nối');
  }

  async call(name, args, retry = true) {
    try {
      if (!this.ready) await this.init();
      const id = ++this.id;
      const r = await this.post({ jsonrpc: '2.0', id, method: 'tools/call', params: { name, arguments: args || {} } }, this.auth);
      if ([400, 401, 404].includes(r.status) && retry) {
        this.reset();
        return this.call(name, args, false);
      }
      const j = this.parse(r, id);
      if (!j) throw new Error('GPMLogin trả dữ liệu không đọc được (HTTP ' + r.status + ')');
      if (j.error) throw new Error(j.error.message || 'GPMLogin báo lỗi');
      const text = (((j.result || {}).content || [])[0] || {}).text || '';
      let out;
      try {
        out = JSON.parse(text);
      } catch {
        out = { success: !j.result.isError, message: text };
      }
      if (j.result.isError || out.success === false) throw new Error(out.message || text || 'GPMLogin báo lỗi');
      this.error = '';
      return out.data !== undefined ? out.data : out;
    } catch (e) {
      this.error = e.message;
      throw e;
    }
  }

  async pages(tool) {
    const all = [];
    for (let page = 1; page <= 200; page++) {
      const d = await this.call(tool, { page, page_size: 100 });
      const rows = Array.isArray(d) ? d : d.data || [];
      all.push(...rows);
      if (Array.isArray(d) || !d.last_page || page >= d.last_page) break;
    }
    return all;
  }

  async profiles(force) {
    if (!force && Date.now() - this.cache.at < 60000 && this.cache.profiles.length) return this.cache;
    const profiles = await this.pages('list_profiles');
    let groups = [];
    try {
      groups = await this.pages('list_groups');
    } catch {}
    this.cache = { at: Date.now(), profiles, groups };
    return this.cache;
  }
  setProxy(id, raw) {
    const p = this.cache.profiles.find((x) => x.id === id);
    return this.call('update_profile', { id, raw_proxy: raw }).then((r) => {
      if (p) p.raw_proxy = raw;
      return r;
    });
  }
  start(id) {
    return this.call('start_profile', { id });
  }
  stop(id) {
    return this.call('stop_profile', { id });
  }
}

module.exports = { Gpm };
