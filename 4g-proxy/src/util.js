'use strict';
const http = require('http');
const https = require('https');
const { execFile } = require('child_process');

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Chạy một đoạn PowerShell, trả stdout (UTF-8).
function ps(script, { timeout = 25000 } = {}) {
  const full = '[Console]::OutputEncoding=[Text.Encoding]::UTF8;$ProgressPreference="SilentlyContinue";' + script;
  return new Promise((resolve, reject) => {
    execFile(
      'powershell.exe',
      ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-Command', full],
      { timeout, windowsHide: true, maxBuffer: 8 * 1024 * 1024, encoding: 'utf8' },
      (err, stdout, stderr) => {
        if (err) return reject(new Error(String(stderr || err.message).trim().split('\n')[0]));
        resolve(stdout);
      }
    );
  });
}

// Chuỗi an toàn để nhúng vào PowerShell trong dấu nháy đơn.
const psq = (s) => "'" + String(s).replace(/'/g, "''") + "'";

// HTTP client tối giản, có thể ép đi ra bằng một IP nguồn (localAddress).
function httpReq(url, { method = 'GET', headers = {}, body, localAddress, lookup, timeout = 6000 } = {}) {
  return new Promise((resolve, reject) => {
    let u;
    try {
      u = new URL(url);
    } catch (e) {
      return reject(new Error('URL không hợp lệ: ' + url));
    }
    const secure = u.protocol === 'https:';
    const opts = {
      hostname: u.hostname,
      port: u.port || (secure ? 443 : 80),
      path: u.pathname + u.search,
      method,
      headers: { ...headers },
      family: 4,
      agent: false,
      timeout,
      rejectUnauthorized: false,
    };
    if (body != null) opts.headers['Content-Length'] = Buffer.byteLength(body);
    if (localAddress) opts.localAddress = localAddress;
    if (lookup) opts.lookup = lookup;
    const req = (secure ? https : http).request(opts, (res) => {
      const chunks = [];
      res.on('data', (c) => chunks.push(c));
      res.on('end', () =>
        resolve({ status: res.statusCode, headers: res.headers, body: Buffer.concat(chunks).toString('utf8') })
      );
      res.on('error', reject);
    });
    req.on('timeout', () => req.destroy(new Error('Hết thời gian chờ')));
    req.on('error', reject);
    if (body != null) req.write(body);
    req.end();
  });
}

const normMac = (m) => String(m || '').toLowerCase().replace(/[^0-9a-f]/g, '');

module.exports = { sleep, ps, psq, httpReq, normMac };
