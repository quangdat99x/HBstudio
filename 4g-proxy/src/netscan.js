'use strict';
// Quét card mạng của Windows và chấm điểm xem cái nào là dongle 4G.
const os = require('os');
const { ps, psq, normMac } = require('./util');

const SCAN = `
$r = @(Get-NetAdapter | Where-Object { $_.Status -eq 'Up' } | ForEach-Object {
  $c = Get-NetIPConfiguration -InterfaceIndex $_.ifIndex -ErrorAction SilentlyContinue
  $m = (Get-NetIPInterface -InterfaceIndex $_.ifIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue).InterfaceMetric
  [pscustomobject]@{
    name = $_.Name; desc = $_.InterfaceDescription; mac = $_.MacAddress; ifIndex = $_.ifIndex
    ipv4 = @($c.IPv4Address.IPAddress)[0]; gateway = @($c.IPv4DefaultGateway.NextHop)[0]
    dns = @(($c.DNSServer | Where-Object { $_.AddressFamily -eq 2 }).ServerAddresses)
    metric = $m; pnp = $_.PnPDeviceID
  }
})
ConvertTo-Json -InputObject $r -Depth 4 -Compress
`;

let adapters = [];
let lastScan = 0;
let pending = null;
let isAdmin = null;

function score(a) {
  const d = a.desc || '';
  const p = String(a.pnp || '').toUpperCase();
  if (/wi-?fi|wireless|802\.11|bluetooth|virtual|vpn|tap-|hyper-v|vmware|loopback|wintun|wireguard|tunnel/i.test(d)) return 0;
  let s = 0;
  if (/rndis|remote ndis|mobile|lte|4g|5g|modem|wwan|cellular|hilink|huawei|zte|quectel|qualcomm|cdc|ncm|ecm/i.test(d)) s += 2;
  if (p.startsWith('USB\\')) s += 1;
  if (/VID_(12D1|19D2|2C7C|05C6|1BBB|2001|0E8D|1E0E|2CB7|1782|3566|2DEE)/.test(p)) s += 2;
  if (/^192\.168\.(8|9|10|32|40|42|43|50|61|62|100|107|225)\.(1|129)$/.test(a.gateway || '')) s += 1;
  return s;
}

async function scan() {
  if (pending) return pending;
  pending = (async () => {
    try {
      const out = (await ps(SCAN)).trim();
      let arr = out ? JSON.parse(out) : [];
      if (!Array.isArray(arr)) arr = [arr];
      adapters = arr.map((a) => {
        const x = {
          name: a.name,
          desc: a.desc,
          mac: normMac(a.mac),
          ifIndex: a.ifIndex,
          ipv4: a.ipv4 || null,
          gateway: a.gateway || null,
          dns: [].concat(a.dns || []).filter(Boolean),
          metric: a.metric,
          pnp: a.pnp || '',
        };
        x.score = score(x);
        return x;
      });
      lastScan = Date.now();
    } finally {
      pending = null;
    }
    return adapters;
  })();
  return pending;
}

// IPv4 hiện tại của card theo MAC — đọc trực tiếp từ OS. Mỗi lần đọc tốn ~3ms và chặn cả tiến trình,
// mà trình duyệt mở cả trăm kết nối một lúc, nên giữ kết quả trong 1 giây.
let ifsCache = null;
let ifsAt = 0;
function liveIp(mac) {
  if (!ifsCache || Date.now() - ifsAt > 1000) {
    ifsCache = os.networkInterfaces();
    ifsAt = Date.now();
  }
  const ifs = ifsCache;
  for (const list of Object.values(ifs)) {
    for (const i of list) {
      if (i.family === 'IPv4' && !i.internal && normMac(i.mac) === mac && !i.address.startsWith('169.254.')) return i.address;
    }
  }
  return null;
}

const byMac = (mac) => adapters.find((a) => a.mac === mac) || null;

async function checkAdmin() {
  if (isAdmin !== null) return isAdmin;
  try {
    const out = await ps(
      '([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)'
    );
    isAdmin = /true/i.test(out);
  } catch {
    isAdmin = false;
  }
  return isAdmin;
}

// Chạy lệnh cần quyền admin. Nếu tool chưa chạy bằng admin thì bật hộp thoại UAC.
async function runElevated(script) {
  if (await checkAdmin()) return ps(script, { timeout: 60000 });
  const enc = Buffer.from(script, 'utf16le').toString('base64');
  return ps(
    `$p = Start-Process powershell -Verb RunAs -WindowStyle Hidden -PassThru -Wait -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-EncodedCommand',${psq(enc)}; if ($p.ExitCode -ne 0) { throw 'Lệnh admin thất bại' }`,
    { timeout: 90000 }
  );
}

// Đẩy metric của dongle lên cao để Windows không dùng 4G làm mạng chính.
function setMetric(ifIndex, metric) {
  return runElevated(`Set-NetIPInterface -InterfaceIndex ${Number(ifIndex)} -InterfaceMetric ${Number(metric)}`);
}

async function comPorts() {
  try {
    const out = (
      await ps(
        `$r=@(Get-CimInstance Win32_PnPEntity | Where-Object { $_.Name -match '\\(COM\\d+\\)' -and $_.Name -notmatch 'Bluetooth' } | ForEach-Object { [pscustomobject]@{ name=$_.Name; port=([regex]::Match($_.Name,'COM\\d+').Value) } }); ConvertTo-Json -InputObject $r -Compress`
      )
    ).trim();
    let arr = out ? JSON.parse(out) : [];
    if (!Array.isArray(arr)) arr = [arr];
    return arr;
  } catch {
    return [];
  }
}

module.exports = {
  scan,
  liveIp,
  byMac,
  checkAdmin,
  runElevated,
  setMetric,
  comPorts,
  get adapters() {
    return adapters;
  },
  get lastScan() {
    return lastScan;
  },
  get isAdmin() {
    return isAdmin;
  },
};
