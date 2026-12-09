'use strict';
// Lưu cấu hình ra data/config.json (ghi an toàn: ghi file tạm rồi đổi tên).
const fs = require('fs');
const path = require('path');

const DIR = path.join(__dirname, '..', 'data');
const FILE = path.join(DIR, 'config.json');

const DEFAULTS = {
  settings: {
    uiPort: 8686,
    portStart: 40000,
    gpmUrl: 'http://127.0.0.1:9495/mcp',
    gpmToken: '',
    cooldownSec: 15, // giãn cách tối thiểu giữa 2 lần đổi IP
    maxRetry: 3, // số lần thử lại nếu IP không đổi / trùng IP cũ
    avoidRecent: 10, // tránh N IP dùng gần nhất
    lanShare: false, // cho máy khác trong LAN dùng proxy
    proxyUser: '',
    proxyPass: '',
  },
  dongles: [],
  slots: [],
};

let data = null;
let timer = null;

function load() {
  let raw = {};
  try {
    raw = JSON.parse(fs.readFileSync(FILE, 'utf8'));
  } catch {}
  data = {
    settings: { ...DEFAULTS.settings, ...(raw.settings || {}) },
    dongles: Array.isArray(raw.dongles) ? raw.dongles : [],
    slots: Array.isArray(raw.slots) ? raw.slots : [],
  };
  return data;
}

function flush() {
  clearTimeout(timer);
  timer = null;
  fs.mkdirSync(DIR, { recursive: true });
  const tmp = FILE + '.tmp';
  fs.writeFileSync(tmp, JSON.stringify(data, null, 2));
  fs.renameSync(tmp, FILE);
}

function save() {
  if (!timer) timer = setTimeout(flush, 250);
}

module.exports = {
  get data() {
    return data || load();
  },
  load,
  save,
  flush,
};
