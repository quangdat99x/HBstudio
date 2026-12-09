// Shared helpers for Hổ Báo Studio pages
async function api(url, body, method) {
  const r = await fetch(url, { method: method || 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
  let data; try { data = await r.json(); } catch (e) { data = { error: 'HTTP ' + r.status }; }
  if (!r.ok && !data.error) data.error = 'HTTP ' + r.status;
  return data;
}
function esc(s) { return String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }
let _toastTimer;
function toast(msg) { const t = document.getElementById('toast'); t.textContent = msg; t.classList.add('show'); clearTimeout(_toastTimer); _toastTimer = setTimeout(() => t.classList.remove('show'), 3500); }
function copyText(t) {
  const done = () => toast('Đã copy');
  const fallback = () => { const ta = document.createElement('textarea'); ta.value = t; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select(); try { document.execCommand('copy'); done(); } catch (e) { toast('Không copy được'); } ta.remove(); };
  if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(t).then(done).catch(fallback); else fallback();
}
function copyEl(id) { const el = document.getElementById(id); if (el) copyText(el.innerText); }
async function openFolder(path) { const r = await api('/api/open-folder', { path }); if (r.error) toast(r.error); }
// ---------------------------------------------------------------- bôi đen để dịch (Google Dịch)
(function selectToTranslate() {
  const AUTO_KEY = 'studio.autoTranslate';
  let pill = null, pop = null, selText = '', selRect = null;
  const getAuto = () => { try { return localStorage.getItem(AUTO_KEY) === '1'; } catch (e) { return false; } };
  const setAuto = v => { try { localStorage.setItem(AUTO_KEY, v ? '1' : '0'); } catch (e) {} };
  const mk = (tag, cls, html) => { const e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; };
  const button = (label, fn, cls) => { const b = mk('button', cls || 'btn btn-tiny', label); b.type = 'button';
    b.addEventListener('mousedown', e => e.preventDefault()); b.addEventListener('click', fn); return b; };

  function ensure() {
    if (pill) return;
    pill = button('🌐 Dịch', () => translateSelection(), 'tr-pill');
    pop = mk('div', 'tr-pop');
    document.body.append(pill, pop);
  }
  function place(node) {
    if (!selRect) return;
    const vw = document.documentElement.clientWidth;
    node.style.left = Math.max(window.scrollX + 8, Math.min(window.scrollX + selRect.left, window.scrollX + vw - node.offsetWidth - 12)) + 'px';
    node.style.top = (window.scrollY + selRect.bottom + 8) + 'px';
  }
  function hide(all) { if (pill) pill.style.display = 'none'; if (all && pop) pop.style.display = 'none'; }
  function currentSelection() {
    const s = window.getSelection();
    if (!s || s.isCollapsed || !s.rangeCount) return null;
    const text = s.toString().trim();
    if (!text || !/[A-Za-z]/.test(text)) return null;
    const node = s.anchorNode && (s.anchorNode.nodeType === 1 ? s.anchorNode : s.anchorNode.parentElement);
    if (node && node.closest('.tr-pop, .tr-pill, input, textarea, select')) return null;
    const range = s.getRangeAt(0), rects = range.getClientRects();
    return { text, rect: rects.length ? rects[rects.length - 1] : range.getBoundingClientRect() };
  }
  async function openWeb(text) {
    const r = await api('/api/translate/open', { text });
    if (r.error) window.open(r.url || ('https://translate.google.com/?sl=auto&tl=vi&op=translate&text=' + encodeURIComponent(text)), '_blank');
    else toast('Đã mở Google Dịch trên trình duyệt');
  }
  function render(text, r) {
    pop.innerHTML = '';
    const head = mk('div', 'tr-head');
    head.append(mk('span', 'tr-lang', r && r.source ? esc(String(r.source).toUpperCase()) + ' → VI' : 'Google Dịch'));
    const actions = mk('span', 'tr-actions');
    if (r && r.translation) actions.append(button('Copy', () => copyText(r.translation)));
    actions.append(button('Google Dịch ↗', () => openWeb(text)), button('×', () => hide(true)));
    head.append(actions);
    pop.append(head);
    if (r && r.translation) {
      pop.append(mk('div', 'tr-body', esc(r.translation)));
    } else if (r && r.code === 'no_key') {
      const body = mk('div', 'tr-body', 'Chưa có Google API key nên chưa dịch ngay trong Studio được. ');
      const row = mk('div', 'row gap tr-row');
      row.append(button('Mở trên Google Dịch', () => openWeb(text), 'btn btn-small btn-primary'),
                 button('Cài API key', () => { location.href = '/settings#google-translate'; }, 'btn btn-small'));
      pop.append(body, row);
    } else {
      pop.append(mk('div', 'tr-body error', esc((r && r.error) || 'Không dịch được')));
      const row = mk('div', 'row gap tr-row');
      row.append(button('Mở trên Google Dịch', () => openWeb(text), 'btn btn-small btn-primary'),
                 button('Cài đặt', () => { location.href = '/settings#google-translate'; }, 'btn btn-small'));
      pop.append(row);
    }
    const foot = mk('label', 'tr-foot');
    const cb = mk('input'); cb.type = 'checkbox'; cb.checked = getAuto();
    cb.addEventListener('change', () => { setAuto(cb.checked); toast(cb.checked ? 'Bôi đen là tự dịch' : 'Bôi đen rồi bấm Dịch'); });
    foot.append(cb, document.createTextNode(' Tự dịch ngay khi bôi đen'));
    pop.append(foot);
  }
  async function translateSelection() {
    ensure(); hide(false);
    const text = selText; if (!text) return;
    pop.innerHTML = '<div class="tr-body muted">Đang dịch…</div>';
    pop.style.display = 'block'; place(pop);
    let r;
    try { r = await api('/api/translate', { text }); } catch (e) { r = { error: String(e) }; }
    if (r.error && String(r.error).includes('HTTP 404')) r = { error: 'Studio chưa nạp tính năng dịch: bấm Stop rồi Start Hổ Báo Studio trong Tool Manager' };
    render(text, r); place(pop);
  }
  document.addEventListener('mouseup', e => {
    if ((pop && pop.contains(e.target)) || (pill && pill.contains(e.target))) return;
    setTimeout(() => {
      const cur = currentSelection();
      if (!cur) { hide(false); return; }
      ensure(); selText = cur.text; selRect = cur.rect;
      if (getAuto() && selText.length <= 1500) { translateSelection(); return; }
      pill.style.display = 'block'; place(pill);
    }, 0);
  });
  document.addEventListener('mousedown', e => {
    if (pop && pop.style.display === 'block' && !pop.contains(e.target) && !(pill && pill.contains(e.target))) pop.style.display = 'none';
  });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') hide(true); });
  window.addEventListener('scroll', () => hide(false), { passive: true });
})();

(async function headerStats() {
  try { const s = await (await fetch('/api/stats')).json();
    document.getElementById('header-stats').textContent = `${s.episodes} tập · ${s.highlights} highlight · ${s.hooks} hook · ${s.zoomed} đã zoom · ${s.with_analysis} có phân tích`; } catch (e) {}
})();

// Search volume of core keywords (studio/kw_volume.py): price it, confirm, start, poll, reload
async function measureKw(body) {
  const est = await api('/api/keywords/measure', Object.assign({ dry: true }, body));
  if (est.error) return toast(String(est.error).includes('404') ? 'Studio chưa nạp tính năng này: bấm Stop rồi Start Hổ Báo Studio trong Tool Manager' : est.error);
  if (est.need_key) return toast('Chưa có API key vidIQ: dán key ở Cài đặt → Lượng tìm kiếm keyword');
  if (!est.n) return toast('Mọi keyword đã có số rồi');
  const ask = est.source === 'vidiq'
    ? 'Đo ' + est.n + ' keyword bằng vidIQ, tốn khoảng ' + est.credits + ' credit vidIQ?'
    : 'Đo ' + est.n + ' keyword bằng Google Trends (miễn phí, khoảng ' + Math.max(1, Math.ceil(est.n / 4 * 14 / 60)) + ' phút)?';
  if (!confirm(ask)) return;
  const r = await api('/api/keywords/measure', body);
  if (r.error && !r.running) return toast(r.error);
  pollKw();
}
async function pollKw() {
  const el = document.getElementById('kw-status');
  document.querySelectorAll('.js-kw').forEach(b => { b.disabled = true; });
  let r;
  try { r = await (await fetch('/api/keywords/measure')).json(); } catch (e) { setTimeout(pollKw, 4000); return; }
  if (r.running) { if (el) el.textContent = 'đang đo ' + r.done + '/' + r.total + ' · ' + r.message; setTimeout(pollKw, 1500); return; }
  if (r.error) alert(r.error);
  location.reload();
}
async function resumeKw() {       // a run started on another page is still going
  try { const r = await (await fetch('/api/keywords/measure')).json(); if (r.running) pollKw(); } catch (e) {}
}

// Delete a whole episode (every show): files go to the Recycle Bin, its database rows are removed for good.
async function deleteEpisode(id, label, after) {
  const msg = 'XÓA TẬP ' + id + (label ? ' (' + label + ')' : '') + '?\n\n' +
    '• Video gốc, transcript, cutlist, thư mục clip (clip, zoom, thumbnail) → Thùng rác\n' +
    '• Toàn bộ dữ liệu của tập trong Studio (highlight, hook, title, thumbnail, job) bị xóa hẳn, không khôi phục được\n\n' +
    'Gõ mã tập để xác nhận:';
  const typed = prompt(msg);
  if (typed === null) return;
  if (typed.trim().toUpperCase() !== id.toUpperCase()) { toast('Mã tập không khớp, chưa xóa'); return; }
  toast('Đang xóa ' + id + '…');
  const r = await api('/api/episodes/' + encodeURIComponent(id) + '/delete', {});
  if (r.error) { alert(r.error); return; }
  toast('Đã xóa ' + id + ': ' + r.segments + ' đoạn, ' + (r.trashed || []).length + ' file/thư mục vào Thùng rác');
  setTimeout(after || (() => location.reload()), 1200);
}

// Claude CLI logged out: show the banner on every page, "Đăng nhập lại Claude" opens `claude auth login`
// on this machine and the page polls until the login is back.
function showClaudeAuth(st) {
  const b = document.getElementById('claude-auth-banner');
  if (!b) return;
  const out = st && !st.logged_in && !st.token && st.reason !== 'chưa cài Claude CLI';
  b.hidden = !out;
  const r = document.getElementById('claude-auth-reason');
  if (r && st) r.textContent = st.reason || 'chưa đăng nhập';
}
async function checkClaudeAuth(force) {
  try { const st = await (await fetch('/api/claude/auth' + (force ? '?force=1' : ''))).json(); if (!st.error) showClaudeAuth(st); return st; }
  catch (e) { return null; }
}
let _claudeLoginPoll;
async function claudeLogin(btn) {
  if (btn) btn.disabled = true;
  const r = await api('/api/claude/login', {});
  if (r.error) { toast(r.error); if (btn) btn.disabled = false; return; }
  toast(r.message || 'Đã mở cửa sổ đăng nhập Claude');
  clearInterval(_claudeLoginPoll);
  const until = Date.now() + 10 * 60 * 1000;
  _claudeLoginPoll = setInterval(async () => {
    const st = await checkClaudeAuth(true);
    if (st && st.logged_in) {
      clearInterval(_claudeLoginPoll);
      if (btn) btn.disabled = false;
      toast('Đã đăng nhập lại Claude' + (st.email ? ' · ' + st.email : ''));
      document.querySelectorAll('[data-claude-auth]').forEach(el => { el.textContent = 'đã đăng nhập'; el.classList.remove('error'); el.classList.add('ok'); });
    } else if (Date.now() > until) { clearInterval(_claudeLoginPoll); if (btn) btn.disabled = false; }
  }, 4000);
}
document.addEventListener('DOMContentLoaded', () => checkClaudeAuth(false));
