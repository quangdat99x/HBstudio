'use strict';
// Các cách "reset" dongle để nhà mạng cấp IP mới.
//   hilink  : Huawei E3372h/E8372/E5573... (web 192.168.8.1)
//   zte     : ZTE MF79U/MF823/MF833... và nhiều dongle UFI dùng chung firmware (goform)
//   at      : dongle dạng modem/stick có cổng COM, gửi lệnh AT
//   adapter : tắt/bật card mạng (cần quyền admin)
//   custom  : gọi (các) URL do người dùng nhập
const crypto = require('crypto');
const { httpReq, sleep, ps, psq } = require('./util');
const netscan = require('./netscan');

const tag = (xml, name) => {
  const m = new RegExp(`<${name}>([\\s\\S]*?)</${name}>`, 'i').exec(xml || '');
  return m ? m[1].trim() : '';
};
const sha256hex = (s) => crypto.createHash('sha256').update(s).digest('hex');
const md5hex = (s) => crypto.createHash('md5').update(s).digest('hex');
const b64 = (s) => Buffer.from(s).toString('base64');

/* ---------------- Huawei HiLink ---------------- */
class HiLink {
  constructor(ctx) {
    this.ctx = ctx;
    this.base = 'http://' + ctx.gateway;
    this.cookie = '';
    this.token = '';
    this.loggedIn = false;
  }
  req(path, opt = {}) {
    return httpReq(this.base + path, { ...opt, localAddress: this.ctx.localIp, timeout: 7000 });
  }
  async refresh() {
    const r = await this.req('/api/webserver/SesTokInfo', { headers: this.cookie ? { Cookie: this.cookie } : {} });
    const ses = tag(r.body, 'SesInfo');
    const tok = tag(r.body, 'TokInfo');
    if (tok) {
      if (ses && !this.loggedIn) this.cookie = ses;
      this.token = tok;
      return;
    }
    const r2 = await this.req('/api/webserver/token');
    this.token = tag(r2.body, 'token');
  }
  async get(path) {
    if (!this.cookie) await this.refresh();
    const r = await this.req(path, { headers: { Cookie: this.cookie } });
    return r.body;
  }
  async post(path, inner, retry = true) {
    await this.refresh();
    const r = await this.req(path, {
      method: 'POST',
      headers: {
        Cookie: this.cookie,
        __RequestVerificationToken: this.token,
        'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
        'X-Requested-With': 'XMLHttpRequest',
      },
      body: `<?xml version="1.0" encoding="UTF-8"?><request>${inner}</request>`,
    });
    const code = tag(r.body, 'code');
    if (code) {
      if (retry && ['100003', '125002', '125003'].includes(code) && this.ctx.opts.password && !this.loggedIn) {
        await this.login();
        return this.post(path, inner, false);
      }
      const hint = code === '100003' || code === '125002' ? ' (dongle yêu cầu đăng nhập — nhập mật khẩu admin trong cài đặt dongle)' : '';
      throw new Error(`HiLink trả lỗi ${code}${hint}`);
    }
    const sc = r.headers['set-cookie'];
    if (sc && sc[0]) this.cookie = sc[0].split(';')[0];
    return r;
  }
  async login() {
    await this.refresh();
    const user = this.ctx.opts.username || 'admin';
    const pw = b64(sha256hex(user + b64(sha256hex(this.ctx.opts.password)) + this.token));
    const r = await this.req('/api/user/login', {
      method: 'POST',
      headers: { Cookie: this.cookie, __RequestVerificationToken: this.token, 'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8' },
      body: `<?xml version="1.0" encoding="UTF-8"?><request><Username>${user}</Username><Password>${pw}</Password><password_type>4</password_type></request>`,
    });
    if (tag(r.body, 'code')) throw new Error('Đăng nhập HiLink thất bại (sai mật khẩu hoặc firmware không hỗ trợ)');
    const sc = r.headers['set-cookie'];
    if (sc && sc[0]) this.cookie = sc[0].split(';')[0];
    this.loggedIn = true;
  }
  async reset(offSec) {
    const mode = this.ctx.opts.hilinkMode || 'dataswitch';
    if (mode === 'reboot') {
      await this.post('/api/device/control', '<Control>1</Control>');
      return;
    }
    if (mode === 'netmode') {
      const cur = await this.get('/api/net/net-mode');
      const nm = tag(cur, 'NetworkMode') || '00';
      const nb = tag(cur, 'NetworkBand') || '3FFFFFFF';
      const lb = tag(cur, 'LTEBand') || '7FFFFFFFFFFFFFFF';
      const set = (m) => this.post('/api/net/net-mode', `<NetworkMode>${m}</NetworkMode><NetworkBand>${nb}</NetworkBand><LTEBand>${lb}</LTEBand>`);
      await set(nm === '02' ? '03' : '02');
      await sleep(Math.max(offSec, 4) * 1000);
      await set(nm);
      return;
    }
    await this.post('/api/dialup/mobile-dataswitch', '<dataswitch>0</dataswitch>');
    await sleep(offSec * 1000);
    await this.post('/api/dialup/mobile-dataswitch', '<dataswitch>1</dataswitch>');
  }
  async info() {
    const st = await this.get('/api/monitoring/status');
    const types = { 0: '—', 1: '2G', 2: '2G', 3: '2G', 4: '3G', 5: '3G', 6: '3G', 7: '3G', 9: '3G+', 19: '4G', 41: '3G', 45: '3G+', 46: '3G+', 101: '4G', 1011: '4G+', 111: '5G' };
    let carrier = '';
    try {
      carrier = tag(await this.get('/api/net/current-plmn'), 'FullName');
    } catch {}
    return {
      carrier,
      net: types[tag(st, 'CurrentNetworkType')] || '',
      signal: Number(tag(st, 'SignalIcon')) || null, // 0..5
      connected: tag(st, 'ConnectionStatus') === '901',
    };
  }
}

/* ---------------- ZTE / UFI goform ---------------- */
class Zte {
  constructor(ctx) {
    this.ctx = ctx;
    this.base = 'http://' + ctx.gateway;
    this.cookie = '';
    this.loggedIn = false;
  }
  hdr() {
    const h = { Referer: this.base + '/index.html', 'X-Requested-With': 'XMLHttpRequest' };
    if (this.cookie) h.Cookie = this.cookie;
    return h;
  }
  async getCmd(cmds) {
    const multi = cmds.includes(',') ? '&multi_data=1' : '';
    const r = await httpReq(`${this.base}/goform/goform_get_cmd_process?isTest=false${multi}&cmd=${encodeURIComponent(cmds)}&_=${Date.now()}`, {
      headers: this.hdr(),
      localAddress: this.ctx.localIp,
    });
    return JSON.parse(r.body);
  }
  async ad() {
    try {
      const v = await this.getCmd('wa_inner_version,cr_version,RD');
      if (!v.RD) return '';
      return md5hex(md5hex((v.wa_inner_version || '') + (v.cr_version || '')) + v.RD);
    } catch {
      return '';
    }
  }
  async setCmd(goformId, extra = '') {
    const ad = await this.ad();
    const r = await httpReq(this.base + '/goform/goform_set_cmd_process', {
      method: 'POST',
      headers: { ...this.hdr(), 'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8' },
      body: `isTest=false&goformId=${goformId}${extra}&notCallback=true${ad ? '&AD=' + ad : ''}`,
      localAddress: this.ctx.localIp,
    });
    const sc = r.headers['set-cookie'];
    if (sc && sc[0]) this.cookie = sc[0].split(';')[0];
    let j = {};
    try {
      j = JSON.parse(r.body);
    } catch {}
    return j;
  }
  async login() {
    const j = await this.setCmd('LOGIN', '&password=' + encodeURIComponent(b64(this.ctx.opts.password || 'admin')));
    if (String(j.result) !== '0' && j.result !== 'success') throw new Error('Đăng nhập ZTE thất bại (sai mật khẩu?)');
    this.loggedIn = true;
  }
  async act(goformId) {
    let j = await this.setCmd(goformId);
    if (j.result !== 'success' && !this.loggedIn) {
      await this.login();
      j = await this.setCmd(goformId);
    }
    if (j.result !== 'success') throw new Error(`ZTE từ chối lệnh ${goformId} (${j.result || 'không phản hồi'})`);
  }
  async reset(offSec) {
    if (this.ctx.opts.zteMode === 'reboot') return this.act('REBOOT_DEVICE');
    await this.act('DISCONNECT_NETWORK');
    await sleep(offSec * 1000);
    await this.act('CONNECT_NETWORK');
  }
  async info() {
    const j = await this.getCmd('network_provider,network_type,signalbar,ppp_status');
    return {
      carrier: j.network_provider || '',
      net: /LTE/i.test(j.network_type || '') ? '4G' : j.network_type || '',
      signal: j.signalbar === '' || j.signalbar == null ? null : Number(j.signalbar),
      connected: /connected/i.test(j.ppp_status || '') && !/disconnected/i.test(j.ppp_status || ''),
    };
  }
}

/* ---------------- HiMI 4G UFI (web 192.168.100.1, API /himiapi/json) ---------------- */
class Himi {
  constructor(ctx) {
    this.ctx = ctx;
    this.url = 'http://' + ctx.gateway + '/himiapi/json';
    this.session = '';
  }
  async raw(body) {
    const r = await httpReq(this.url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json;charset=UTF-8', ...(this.session ? { Authorization: this.session } : {}) },
      body: JSON.stringify(body),
      localAddress: this.ctx.localIp,
      timeout: 10000,
    });
    try {
      return JSON.parse(r.body);
    } catch {
      throw new Error('Dongle trả dữ liệu lạ (HTTP ' + r.status + ')');
    }
  }
  async login() {
    this.session = '';
    const j = await this.raw({ cmdid: 'login', username: this.ctx.opts.username || 'admin', password: this.ctx.opts.password || 'admin' });
    if (j.reply !== 'ok' || !j.session) throw new Error('Đăng nhập dongle thất bại — kiểm tra mật khẩu trang quản trị trong Cài đặt dongle');
    this.session = j.session;
  }
  async call(cmdid, params, retry = true) {
    if (!this.session) await this.login();
    const body = { cmdid, sessionId: this.session };
    if (params !== undefined) body.params = params;
    const j = await this.raw(body);
    if (j.reply === 'SessionOut' && retry) {
      this.session = '';
      return this.call(cmdid, params, false);
    }
    if (j.reply !== 'ok') throw new Error(`Dongle từ chối lệnh ${cmdid} (${j.reply || 'không phản hồi'})`);
    return j.params || {};
  }
  async reset(offSec) {
    if (this.ctx.opts.himiMode === 'reboot') {
      await this.call('rebootcmd', 'reboot');
      this.session = '';
      return;
    }
    // Ép modem rời mạng rồi bám lại bằng cách đổi chế độ mạng, sau đó trả về chế độ cũ.
    const cur = String((await this.call('getnetworkmode')).netmode ?? '0');
    const alt = cur === '2' ? '1' : '2';
    await this.call('setnetworkmode', { netmode: alt });
    try {
      await sleep(Math.max(offSec, 4) * 1000);
    } finally {
      // luôn trả về chế độ cũ, thử 2 lần cho chắc
      await this.call('setnetworkmode', { netmode: cur }).catch(() => sleep(1500).then(() => this.call('setnetworkmode', { netmode: cur })));
    }
  }
  async info() {
    const s = await this.call('getallstatus');
    const sim = String(s.simCardState || '').toLowerCase();
    const simOk = !!sim && !['invalid', 'absent', 'unknown', 'not_ready'].includes(sim);
    const sig = Number(s.signalStrength);
    return {
      carrier: simOk ? String(s.carrier || '') : '',
      net: '4G',
      signal: Number.isFinite(sig) && sig >= 0 ? Math.min(5, sig) : null,
      connected: String(s.internetState || '').toLowerCase() === 'connected',
      problem: !simOk ? 'Dongle không nhận SIM (SIM chưa cắm, cắm sai khe hoặc SIM bị khóa)' : '',
    };
  }
}

/* ---------------- AT qua cổng COM ---------------- */
async function atSend(port, cmds) {
  if (!/^COM\d+$/i.test(port || '')) throw new Error('Chưa chọn cổng COM của dongle');
  const lines = cmds
    .map((c) =>
      typeof c === 'number'
        ? `Start-Sleep -Milliseconds ${c}`
        : `$p.Write(${psq(c)} + [char]13); Start-Sleep -Milliseconds 800; $o += $p.ReadExisting()`
    )
    .join('; ');
  const out = await ps(
    `$p = New-Object System.IO.Ports.SerialPort ${psq(port)},115200,'None',8,'One'; $p.ReadTimeout=3000; $p.WriteTimeout=3000; $p.DtrEnable=$true; $p.RtsEnable=$true; $o=''; $p.Open(); try { ${lines} } finally { $p.Close() }; $o`,
    { timeout: 60000 }
  );
  return out;
}

/* ---------------- API chung ---------------- */
function make(ctx) {
  // ctx: { driver, gateway, localIp, adapterName, opts }
  switch (ctx.driver) {
    case 'hilink':
      return new HiLink(ctx);
    case 'zte':
      return new Zte(ctx);
    case 'himi':
      return new Himi(ctx);
    case 'at':
      return {
        async reset(offSec) {
          const off = ctx.opts.atOff || 'AT+CFUN=0';
          const on = ctx.opts.atOn || 'AT+CFUN=1';
          await atSend(ctx.opts.comPort, [off, offSec * 1000, on]);
        },
        async info() {
          return null;
        },
      };
    case 'adapter':
      return {
        async reset(offSec) {
          await netscan.runElevated(
            `Disable-NetAdapter -Name ${psq(ctx.adapterName)} -Confirm:$false; Start-Sleep -Seconds ${Math.max(2, offSec)}; Enable-NetAdapter -Name ${psq(ctx.adapterName)} -Confirm:$false`
          );
        },
        async info() {
          return null;
        },
      };
    case 'custom':
      return {
        async reset() {
          const lines = String(ctx.opts.customUrls || '')
            .split(/\r?\n/)
            .map((s) => s.trim())
            .filter(Boolean);
          if (!lines.length) throw new Error('Chưa nhập URL reset');
          for (const l of lines) {
            const w = /^wait\s+(\d+)/i.exec(l);
            if (w) {
              await sleep(Number(w[1]) * 1000);
              continue;
            }
            const r = await httpReq(l, { localAddress: ctx.localIp, timeout: 15000 });
            if (r.status >= 400) throw new Error(`URL reset trả HTTP ${r.status}`);
          }
        },
        async info() {
          return null;
        },
      };
    default:
      throw new Error('Chưa chọn cách reset cho dongle này');
  }
}

// Tự nhận diện loại dongle qua trang quản trị ở gateway.
async function detect({ gateway, localIp }) {
  if (gateway) {
    try {
      const r = await httpReq(`http://${gateway}/himiapi/json`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json;charset=UTF-8' },
        body: '{"cmdid":"getconfig"}',
        localAddress: localIp,
        timeout: 2500,
      });
      if (/"reply"\s*:/.test(r.body)) return 'himi';
    } catch {}
    try {
      const r = await httpReq(`http://${gateway}/api/webserver/SesTokInfo`, { localAddress: localIp, timeout: 2500 });
      if (/<TokInfo>|<SesInfo>/i.test(r.body)) return 'hilink';
    } catch {}
    try {
      const r = await httpReq(`http://${gateway}/api/webserver/token`, { localAddress: localIp, timeout: 2500 });
      if (/<token>/i.test(r.body)) return 'hilink';
    } catch {}
    try {
      const r = await httpReq(`http://${gateway}/goform/goform_get_cmd_process?isTest=false&cmd=modem_main_state`, {
        headers: { Referer: `http://${gateway}/index.html` },
        localAddress: localIp,
        timeout: 2500,
      });
      if (/modem_main_state/.test(r.body)) return 'zte';
    } catch {}
  }
  const ports = await netscan.comPorts();
  if (ports.some((p) => /modem|AT |PC UI|application|mobile|LTE|huawei|zte|quectel|qualcomm/i.test(p.name))) return 'at';
  return 'adapter';
}

module.exports = { make, detect };
