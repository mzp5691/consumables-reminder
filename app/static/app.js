/* 全局 JS 助手：统一 API 调用 / toast / modal */
async function api(method, url, body) {
  const opts = { method, headers: { 'Content-Type': 'application/json' } };
  if (body !== undefined) opts.body = JSON.stringify(body);
  const resp = await fetch(url, opts);
  let data = null;
  try { data = await resp.json(); } catch (e) {
    data = { code: 4001, message: '响应解析失败（HTTP ' + resp.status + '）' };
  }
  if (data.code !== 0) {
    const msg = data.message || '操作失败';
    toast(msg, false);
    throw new Error(msg);
  }
  return data;
}

function toast(msg, okFlag = true) {
  const box = document.getElementById('toast-box') || document.body;
  const el = document.createElement('div');
  el.className = 'px-4 py-2.5 rounded-lg shadow-lg text-sm text-white '
    + (okFlag ? 'bg-emerald-500' : 'bg-red-500');
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), 3500);
}

function openModal(id) {
  document.getElementById(id).classList.remove('hidden');
}
function closeModal(id) {
  document.getElementById(id).classList.add('hidden');
}

async function logout() {
  try { await fetch('/api/auth/logout', { method: 'POST' }); } catch (e) { /* ignore */ }
  location.href = '/login';
}
