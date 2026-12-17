/* 企业级知识库 · 可运行演示切片 —— 全部前端逻辑（原生 JS，零构建）
 * 关键机制：Bearer 鉴权、SSE(fetch stream) 逐 token 渲染、断线续传、
 *           繁忙/离线横幅轮询、badcase 采集与按筛选导出。
 */
const S = {
  token: localStorage.getItem('kb_token') || '',
  user: null,
  view: 'docs',
  authMode: 'login',
  evalTasks: [],
  conversationId: '',
  msgCount: 0,
  badcaseCount: 0,
  offline: false,
  busy: false,
  needDocPoll: false,
  streaming: false,
  stickChat: true,   // 聊天区是否跟随最新输出；用户上滚即暂停，发新消息恢复
  _userScrollAt: 0,  // 最近一次真实输入事件的时刻，用来区分「用户滚动」和「程序/anchor 夹取」
  evalTab: 'config',
  _modalData: {},   // 弹窗参数注册表：避免把用户输入拼进 onclick 属性
  // 视角预览：'admin' | 'it' | 'user'。只对真管理员生效，存在本地，刷新后保持。
  // 它只影响**界面收窄**（导航、按钮、提示文案），不改变服务端权限——
  // 用途是演示「普通员工 / IT 员工打开这套系统看到什么」，不是给管理员降权。
  viewAs: ['admin', 'it', 'user'].includes(localStorage.getItem('kb_view_as'))
    ? localStorage.getItem('kb_view_as') : 'admin',
};

/* ---------------- 基础工具 ---------------- */
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

/* ---------- 全站公共展示 helper（各页直接复用，不要重复实现） ---------- */
// uiState(kind, title, desc, actionsHtml, compact) → .state-block HTML 字符串
// kind: empty | loading | error；actionsHtml 为可选的按钮 HTML 片段；
// compact=true 时渲染面板内二级空态（行内紧凑、左对齐、小图标）。
function uiState(kind, title, desc, actionsHtml, compact) {
  const k = ['empty', 'loading', 'error'].includes(kind) ? kind : 'empty';
  const cls = (k === 'loading' ? ' is-loading' : k === 'error' ? ' is-error' : '') + (compact ? ' compact' : '');
  const ico = k === 'loading' ? '<span class="spinner" aria-hidden="true"></span>'
    : k === 'error' ? '!' : '◫';
  const text = (title || desc)
    ? `<div class="st-text">` +
      (title ? `<div class="st-title">${esc(title)}</div>` : '') +
      (desc ? `<div class="st-desc">${esc(desc)}</div>` : '') + `</div>`
    : '';
  return `<div class="state-block${cls}">` +
    `<div class="st-ico">${ico}</div>` + text +
    (actionsHtml ? `<div class="st-actions">${actionsHtml}</div>` : '') +
    `</div>`;
}
// uiBadge(text, tone) → .badge HTML 字符串；tone: gray|blue|green|amber|red|purple
function uiBadge(text, tone) {
  const tones = ['gray', 'blue', 'green', 'amber', 'red', 'purple'];
  const c = tones.includes(tone) ? tone : 'gray';
  return `<span class="badge badge-${c}">${esc(text)}</span>`;
}
const fmtSize = (b) => b < 1024 ? b + ' B' : b < 1048576 ? (b / 1024).toFixed(1) + ' KB' : (b / 1048576).toFixed(1) + ' MB';
const fmtTime = (s) => (s || '').replace('T', ' ').replace('Z', '');

function toast(text, kind = '') {
  const el = document.createElement('div');
  el.className = 'toast ' + kind;
  el.textContent = text;
  $('toasts').appendChild(el);
  setTimeout(() => el.remove(), 3600);
}

function openModal(html) {
  $('modal-root').innerHTML = `<div class="modal-mask" onclick="if(event.target===this)closeModal()"><div class="card modal">${html}</div></div>`;
}
function closeModal() { $('modal-root').innerHTML = ''; }
/* 把含引号/换行的用户输入放进注册表，onclick 只传短 key，避免属性注入 */
function storeModalData(obj) {
  const k = 'k' + Math.random().toString(36).slice(2, 10);
  S._modalData[k] = obj;
  return k;
}
function takeModalData(k) { const d = S._modalData[k]; delete S._modalData[k]; return d; }

async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  if (S.token) headers['Authorization'] = 'Bearer ' + S.token;
  if (opts.body && typeof opts.body === 'string') headers['Content-Type'] = 'application/json';
  const res = await fetch(path, Object.assign({}, opts, { headers }));
  if (res.status === 401) {
    let detail = '认证失败';
    try { const j = await res.json(); detail = j.detail || detail; } catch (_) { }
    // 登录接口本身的 401 是「账号或密码错误」，不能误当成令牌过期
    if (!path.startsWith('/api/auth/')) {
      forceLogout('登录已过期，请重新登录');
      throw new Error('unauthorized');
    }
    throw new Error(detail);
  }
  if (res.status === 429) {
    // 统一 429 契约：区分可退避重试的 rate_limit_exceeded 与不重试的 quota_exceeded。
    // 后端 body 见 webapp/main.py 的 rate_limit_gate；这里不能只抛 detail，否则前端
    // 会把「额度耗尽」也提示成「稍后重试」，用户白等。
    let j = {};
    try { j = await res.json(); } catch (_) { }
    const ra = Number(res.headers.get('Retry-After') || j.retry_after || 0);
    const kind = j.kind || 'rate_limit_exceeded';
    const traceId = j.trace_id || res.headers.get('X-Trace-Id') || '';
    // IP 是「接入层防刷」附加维度（不进业务配额三维）。后端可能用专用码
    // RATE_LIMIT_IP_EXCEEDED，也可能回落通用 RATE_LIMIT_EXCEEDED + dimension=ip
    // （当前 main.py 实现）。两种判据任一命中都按 IP 提示，避免旧实现下提示不到。
    const isIp = (j.dimension === 'ip') || (j.code === 'RATE_LIMIT_IP_EXCEEDED');
    const tail = (j.code ? `（${j.code}）` : '') +
      (ra > 0 ? ` · retry_after=${ra}s` : '') +
      (traceId ? ` · trace_id=${traceId}` : '');
    if (isIp) {
      throw new Error('当前网络出口请求过多（同一出口共享限流），请稍后重试或更换网络' + tail);
    }
    const hint = kind === 'quota_exceeded'
      ? '额度已用尽，不会自动重试；请稍后重试或更换模型 / 供应商'
      : (ra > 0 ? `请 ${ra}s 后重试` : '请稍后重试');
    throw new Error(`${j.message || '请求被限流'}：${hint}${tail}`);
  }
  if (!res.ok) {
    let detail = '请求失败 (' + res.status + ')';
    try { const j = await res.json(); detail = j.detail || detail; } catch (_) { }
    throw new Error(detail);
  }
  return res.json();
}

/* ---------------- 认证 ---------------- */
function switchAuth(mode) {
  S.authMode = mode;
  $('tab-login').classList.toggle('active', mode === 'login');
  $('tab-register').classList.toggle('active', mode === 'register');
  $('auth-title').textContent = mode === 'login' ? '欢迎回来' : '创建账号';
  $('auth-sub').textContent = mode === 'login' ? '登录以进入知识库工作台' : '注册一个普通账号，体验问答与 badcase 采集';
  $('auth-email-field').classList.toggle('hidden', mode === 'login');
  $('auth-submit').textContent = mode === 'login' ? '登录' : '注册并登录';
  $('auth-error').classList.add('hidden');
}

async function submitAuth() {
  const username = $('auth-username').value.trim();
  const password = $('auth-password').value;
  const email = $('auth-email').value.trim();
  if (!username || !password) { showAuthError('请输入用户名和密码'); return; }
  $('auth-submit').disabled = true;
  try {
    const body = S.authMode === 'login' ? { username, password } : { username, password, email: email || null };
    const r = await api('/api/auth/' + (S.authMode === 'login' ? 'login' : 'register'),
      { method: 'POST', body: JSON.stringify(body) });
    S.token = r.access_token;
    localStorage.setItem('kb_token', S.token);
    $('auth-error').classList.add('hidden');
    await bootApp();
  } catch (e) {
    if (e.message !== 'unauthorized') showAuthError(e.message);
  } finally { $('auth-submit').disabled = false; }
}
function showAuthError(msg) { $('auth-error').textContent = msg; $('auth-error').classList.remove('hidden'); }

function forceLogout(msg) {
  S.token = ''; S.user = null;
  // 会话态必须随身份一起清空：否则 A 登出后 B 登录仍看到 A 的对话，
  // 且下一次发问会追加到 A 的 conversation_id（跨用户串号）。
  // 流式状态也要复位，避免 A 生成中途被踢出后 B 永久无法发问。
  S.conversationId = '';
  S.msgCount = 0;
  S.streaming = false;
  S._modalData = {};
  S.evalTasks = [];
  S._lastBusy = null;
  localStorage.removeItem('kb_token');
  if (S._timer) { clearInterval(S._timer); S._timer = null; }
  const chatLog = $('chat-log'); if (chatLog) chatLog.innerHTML = '';
  const send = $('chat-send'); if (send) send.disabled = false;
  $('app-view').classList.add('hidden');
  $('auth-view').classList.remove('hidden');
  if (msg) toast(msg, 'warn');
}
function logout() { forceLogout('已退出登录'); }

/* ---------------- 视角：真角色 vs 预览角色 ----------------
 * 系统里实际角色是 admin / dept_admin / user / viewer。前端过去直接用
 * `S.user.role === 'admin'` 判断，导致想看「员工视角」只能再开一个账号。
 * 这里引入「生效角色」：真管理员把视角切到普通员工 / IT 员工时，界面按对应角色渲染；
 * 非管理员无论本地存了什么，都按自己的真实角色走（预览开关不显示）。
 */
const PREVIEW_ROLES = ['admin', 'it', 'user'];
const ROLE_LABEL = { admin: '管理员', it: 'IT 员工', user: '普通员工' };
/* 页面可见所需的最低预览档位：0=普通员工，1=IT 员工，2=管理员。
 * 只影响界面；接口权限仍由服务端按真实 token 判定。 */
const VIEW_MIN_ROLE = {
  home: 0, chat: 0, docs: 0,
  search: 1, tasks: 1, eval: 1, evaltest: 1, parsing: 1, docai: 1, knowledge: 1,
  system: 1, runtime: 1, safety: 1,
  admin: 2, audit: 2, settings: 2,
};
const LINK_MIN_ROLE = { 'nav-kg': 1, 'nav-perm': 2, 'nav-showcase': 1, 'nav-react': 2 };

function realRole() { return (S.user && S.user.role) || ''; }
function isRealAdmin() { return realRole() === 'admin'; }
function roleRank(role) { return role === 'admin' ? 2 : role === 'it' ? 1 : 0; }
/* 生效角色：唯一给界面用的角色判断入口，别再各处直接读 S.user.role */
function effRole() {
  if (isRealAdmin()) return PREVIEW_ROLES.includes(S.viewAs) ? S.viewAs : 'admin';
  return realRole();
}
function minRankForView(view) { return VIEW_MIN_ROLE[view] == null ? 2 : VIEW_MIN_ROLE[view]; }
/* 语义化封装：界面里凡是要「只有管理员才显示」的地方都用它 */
function adminView() { return effRole() === 'admin'; }
function itView() { return roleRank(effRole()) >= 1; }
function isPreviewing() { return isRealAdmin() && S.viewAs !== 'admin'; }

function setViewAs(role) {
  S.viewAs = PREVIEW_ROLES.includes(role) ? role : 'admin';
  localStorage.setItem('kb_view_as', S.viewAs);
  applyRoleView();
  // 正在看当前档位进不去的页面时，必须退出去，否则界面会停在一个不该看到的页面
  if (roleRank(effRole()) < minRankForView(S.view)) switchView('home');
  else refreshCurrentView();
  toast(S.viewAs === 'admin'
    ? '已回到管理员视角'
    : '已切到' + ROLE_LABEL[S.viewAs] + '视角（界面预览，权限未变）', 'ok');
}

function applyRoleView() {
  const rank = roleRank(effRole());
  const admin = adminView();
  const canPreview = isRealAdmin();
  const previewing = isPreviewing();

  // 开关本身只有真管理员看得到；非管理员连「切换」这件事都不该出现
  const wrap = $('kb-viewas-wrap');
  if (wrap) {
    wrap.classList.toggle('hidden', !canPreview);
    wrap.classList.toggle('is-preview', previewing);
  }
  const sel = $('kb-viewas');
  if (sel && S.viewAs) sel.value = S.viewAs;

  if ($('user-avatar')) $('user-avatar').classList.toggle('admin', admin);
  if ($('user-role')) {
    // 预览时明确标「员工 · 预览 / IT · 预览」，别让人误以为账号真降权了
    $('user-role').classList.toggle('hidden', !canPreview);
    $('user-role').textContent = !previewing ? 'ADMIN'
      : (S.viewAs === 'it' ? 'IT · 预览' : '员工 · 预览');
  }

  // 主应用导航按档位收窄；按钮和链接分开处理（链接没有 data-view）
  document.querySelectorAll('.nav [data-view]').forEach((el) => {
    el.classList.toggle('hidden', rank < minRankForView(el.dataset.view));
  });
  Object.keys(LINK_MIN_ROLE).forEach((id) => {
    const el = $(id); if (el) el.classList.toggle('hidden', rank < LINK_MIN_ROLE[id]);
  });
  // 静态 Mock 里被禁用的知识资产入口（kg/perm）也要跟着档位收起来，
  // 否则普通员工会看到两个点不动的灰项，比没有还困惑。
  document.querySelectorAll('.nav .mock-off').forEach((el) => {
    el.classList.toggle('hidden', rank < 2);
  });
  // 分组标题只有在组内还有可见项时才显示，避免员工视角左侧留一串空标题
  document.querySelectorAll('.nav .nav-group').forEach((g) => {
    let n = g.nextElementSibling;
    let any = false;
    while (n && !n.classList.contains('nav-group')) {
      if ((n.matches('button, a')) && !n.classList.contains('hidden')) { any = true; break; }
      n = n.nextElementSibling;
    }
    g.classList.toggle('hidden', !any);
  });

  const banner = $('viewas-banner');
  if (banner) {
    banner.classList.toggle('hidden', !previewing);
    // 整段话放进一个 span：直接塞文本节点会被 flex 拆成多段，换行位置很难看
    banner.innerHTML = previewing
      ? '<div class="banner banner-note"><span class="banner-text">当前是<b>'
        + ROLE_LABEL[S.viewAs] + '视角预览</b>：导航、页面和操作按钮按「'
        + ROLE_LABEL[S.viewAs] + '」收窄，管理员专属入口已隐藏。'
        + '服务端权限仍是管理员，这里只是观察窗。</span>'
        + '<button class="btn btn-sm" type="button" onclick="setViewAs(\'admin\')">回到管理员视角</button></div>'
      : '';
  }
}

async function bootApp() {
  if (!S.token) { $('auth-view').classList.remove('hidden'); return; }
  try {
    S.user = await api('/api/auth/me');
  } catch (_) { return; }
  $('auth-view').classList.add('hidden');
  $('app-view').classList.remove('hidden');
  $('user-name').textContent = S.user.username;
  $('user-avatar').textContent = S.user.username.slice(0, 1).toUpperCase();
  applyRoleView();
  syncShowcaseLink();
  // 预取评估任务（chat 标记 badcase 与 admin 筛选共用）
  try { S.evalTasks = await api('/api/eval-tasks'); } catch (_) { S.evalTasks = []; }
  fillTaskSelect();
  if (!S.conversationId) newConversation();
  switchView('home');
  // 深链：子页面（/kg.html、/perm.html）的侧栏用 /?view=docs 这类地址跳回来，
  // 否则点了"文档管理"只会落在概览页。非法值静默忽略，保持概览。
  const want = new URLSearchParams(location.search).get('view');
  if (want && VIEWS.includes(want)) switchView(want);
  pollBusy();
  if (!S._timer) S._timer = setInterval(tick, 2500);
}

let _busyPollAt = 0;
function tick() {
  if (!S.token || document.hidden) return;   // 已登出 / 标签页后台：停止轮询
  const now = Date.now();
  // 繁忙或断线时 2.5s/5s 快轮询，空闲时 15s 慢轮询，避免每 2.5s 无条件打 /api/system/busy。
  const busyEvery = S.offline ? 5000 : (S.busy ? 2500 : 15000);
  if (!_busyPollAt || now - _busyPollAt >= busyEvery) {
    _busyPollAt = now;
    pollBusy();
  }
  if (S.view === 'docs' && S.needDocPoll && !S.offline) refreshDocs(true);
  // 任务中心：有积压时 2.5s 刷新；空闲时降到 10s，并防止并发重入。
  if (S.view === 'tasks' && !S.offline
      && (S._tasksFast || !S._tasksAt || now - S._tasksAt >= 10000)) {
    loadTasks();
  }
}
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) { _busyPollAt = 0; S._tasksAt = 0; tick(); }
});

/* ---------------- 视图切换 ---------------- */
const VIEW_META = {
  home:   ['工作台概览', '工作台 / 概览'],
  chat:   ['智能问答', '工作台 / 智能问答'],
  docs:   ['文档管理', '工作台 / 文档管理'],
  search: ['检索调试', '工作台 / 检索调试'],
  tasks:  ['任务中心', '质量与治理 / 任务中心'],
  eval:   ['评测中心', '质量与治理 / 评测中心'],
  evaltest: ['评估测试', '质量与治理 / 评估测试（可观测）'],
  parsing: ['解析实验室', '质量与治理 / 解析实验室（三级策略）'],
  docai:  ['文档结构化', '质量与治理 / 文档结构化（四段流水线）'],
  knowledge: ['知识治理', '质量与治理 / 知识治理（新鲜度与冲突检测）'],
  admin:  ['管理后台', '质量与治理 / 管理后台（仅 admin）'],
  audit:  ['审计日志', '质量与治理 / 审计日志（仅 admin）'],
  settings: ['模型设置', '系统 / 模型设置（仅 admin）'],
  system: ['系统设置与边界', '系统 / 设置与边界'],
  runtime: ['缓存与恢复', '系统 / 缓存与恢复（重启稳定性）'],
  safety: ['内容安全 / PII 防护', '系统 / 内容安全与 PII 防护（四出口）'],
};
const VIEWS = Object.keys(VIEW_META);
/* 每个视图进入时的数据加载器；chat / search 由用户动作触发，不自动拉数据 */
const LOADERS = {
  home: loadOverview, docs: refreshDocs, tasks: loadTasks, eval: loadEval,
  admin: loadAdmin, audit: loadAudit, settings: loadSettings, system: loadSystem,
  evaltest: loadEvalTest, parsing: loadParsing, knowledge: loadKnowledge,
  docai: () => loadDocaiMethods(),   // 定义在 docai.js（后加载），必须延迟到调用时解析
  runtime: loadRuntime,
  safety: loadSafety,
};
function switchView(view) {
  if (roleRank(effRole()) < minRankForView(view)) {
    toast(t('当前视角不能访问该页面，请切回管理员视角'), 'err'); return;
  }
  S.view = view;
  document.querySelectorAll('.nav button[data-view]').forEach(b => b.classList.toggle('active', b.dataset.view === view));
  VIEWS.forEach(v => $('view-' + v).classList.toggle('hidden', v !== view));
  $('page-title').textContent = t(VIEW_META[view][0]);
  $('page-crumb').textContent = t(VIEW_META[view][1]);
  const loader = LOADERS[view];
  if (loader) loader();
  if (view === 'chat') loadConversations();  // 进入问答页即加载历史会话列表
  if (window.applyI18n) applyI18n($('view-' + view));
}
function refreshCurrentView() { const l = LOADERS[S.view]; if (l) l(); }

/* 双向导航：解析工作台（showcase，宿主端口 12405）。
 * 用 <a> 同标签跳转，避免内嵌预览面板拦截 window.open；
 * 这里只按当前环境修正 href：本机回环按 hostname 拼，其余保留默认或环境变量覆盖。 */
function syncShowcaseLink() {
  const a = document.getElementById('nav-showcase');
  if (!a) return;
  const host = location.hostname;
  const isLoopback = host === '127.0.0.1' || host === 'localhost' || host === '::1' || host === '';
  if (isLoopback) a.href = location.protocol + '//' + host + ':12405';
  else if (window.WEBAPP_SHOWCASE_URL) a.href = window.WEBAPP_SHOWCASE_URL;
}
function openShowcase() {
  syncShowcaseLink();
  const a = document.getElementById('nav-showcase');
  if (a) location.href = a.href;
}

/* ---------------- 外观（语言 / 主题色 / 明暗） ---------------- */
const THEME_COLORS = {
  indigo: '#6366f1', teal: '#14b8a6', violet: '#8b5cf6',
  amber: '#f59e0b', rose: '#f43f5e', graphite: '#64748b'
};
function initAppearance() {
  const box = $('kb-swatches');
  if (box) {
    box.innerHTML = Object.keys(THEME_COLORS).map(k => {
      const label = (window.KBTheme.labels[k] || {})[getLang()] || k;
      return `<button class="swatch" type="button" data-theme-key="${k}" style="--sw:${THEME_COLORS[k]}" title="${esc(label)}" aria-label="${esc(label)}" onclick="setTheme('${k}')"></button>`;
    }).join('');
  }
  renderAppearance();
  document.addEventListener('kb:themechange', renderAppearance);
  document.addEventListener('kb:langchange', () => {
    renderAppearance();
    // 静态 DOM 已由 i18n 引擎重扫；这里只重渲染由 JS 生成的动态内容
    if (S.user) {
      $('page-title').textContent = t(VIEW_META[S.view][0]);
      $('page-crumb').textContent = t(VIEW_META[S.view][1]);
      renderBanners(S._lastBusy || null);
      refreshCurrentView();
      updateConvStats();
      loadConversations();
    }
  });
}
function renderAppearance() {
  const lang = getLang();
  if ($('kb-lang')) $('kb-lang').value = lang;
  document.querySelectorAll('.swatch[data-theme-key]').forEach(b => {
    b.setAttribute('aria-pressed', b.dataset.themeKey === KBTheme.getTheme() ? 'true' : 'false');
    const l = (KBTheme.labels[b.dataset.themeKey] || {})[lang] || b.dataset.themeKey;
    b.setAttribute('title', l); b.setAttribute('aria-label', l);
  });
  const dark = KBTheme.getMode() === 'dark';
  const btn = $('kb-mode');
  if (btn) {
    btn.innerHTML = dark
      ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M21 12.8A8.5 8.5 0 1 1 11.2 3a6.6 6.6 0 0 0 9.8 9.8z"/></svg>' + esc(t('深色'))
      : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5L19 19M19 5l-1.5 1.5M6.5 17.5L5 19"/></svg>' + esc(t('浅色'));
    btn.setAttribute('aria-label', t(dark ? '切换到浅色' : '切换到深色'));
    btn.title = t(dark ? '切换到浅色' : '切换到深色');
  }
}
function setTheme(k) { if (window.KBTheme) KBTheme.setTheme(k); }
function toggleMode() { if (window.KBTheme) KBTheme.toggleMode(); }

/* ---------------- 繁忙 / 断线状态 ---------------- */
async function pollBusy() {
  try {
    const r = await api('/api/system/busy');
    const wasOffline = S.offline;
    S.offline = false; S.busy = r.busy;
    S._lastBusy = r;
    renderBanners(r);
    if (wasOffline) { toast(t('服务连接已恢复，数据已刷新'), 'ok'); refreshCurrentView(); }
  } catch (_) {
    S.offline = true;
    renderBanners(null);
  }
}

function renderBanners(r) {
  const box = $('banners');
  let html = '';
  if (S.offline) {
    html += `<div class="banner banner-offline"><span class="spin"></span>${esc(t('服务连接中断，正在自动重连…（每 2.5 秒尝试一次，恢复后自动刷新数据）'))}</div>`;
  } else if (r && r.busy) {
    html += `<div class="banner banner-busy"><span class="spin"></span>${esc(t('上传分析繁忙，超出并发闸的请求已排队。'))}<span class="queue-pill">${esc(t('处理中 {a} · 排队 {q}', { a: r.active_count, q: r.queue_count }))}</span></div>`;
  }
  box.innerHTML = html;
  // 侧边栏与顶栏状态
  const dot = $('sys-dot');
  dot.className = 'sys-dot' + (S.offline ? ' off' : (S.busy ? ' busy' : ''));
  $('sys-text').textContent = t(S.offline ? '连接中断' : (S.busy ? '上传分析繁忙' : '系统运行中'));
  const inline = $('busy-inline');
  inline.classList.toggle('hidden', !S.busy || S.offline);
  if (S.busy && !S.offline && r) {
    inline.className = 'badge badge-amber';
    inline.textContent = t('繁忙 · 排队 {n}', { n: r.queue_count });
  }
  // 文档页运行详情：只读 busy / active_count / queue_count，不读 active/queued 的 filename
  // （busy 接口已对普通用户裁剪 filename；文件名明细统一在「任务中心」按权限展示）
  if (r) {
    $('busy-detail').innerHTML = S.offline ? `<span style="color:var(--danger)">${esc(t('后端不可达'))}</span>` :
      (r.busy
        ? `${esc(t('当前 {a} 个任务正在分析，{q} 个排队。', { a: r.active_count, q: r.queue_count }))}<br/>${esc(t('繁忙期间每 2.5 秒自动刷新；文件名明细见「任务中心」（仅管理员可见）。'))}`
        : esc(t('系统空闲，上传文档将即时开始分析。')));
  }
}

/* ---------------- 文档管理 ---------------- */
async function refreshDocs(silent) {
  try {
    const docs = await api('/api/docs');
    S.docsCache = docs;
    S.needDocPoll = docs.some(d => d.status === 'queued' || d.status === 'analyzing');
    $('stat-docs').textContent = docs.length;
    $('stat-ready').textContent = docs.filter(d => d.status === 'ready').length;
    $('stat-chunks').textContent = docs.reduce((a, d) => a + (d.chunk_count || 0), 0);
    $('stat-error').textContent = docs.filter(d => d.status === 'error').length;
    $('stat-queue').textContent = docs.filter(d => d.status === 'queued' || d.status === 'analyzing').length;
    renderDocs(docs);
  } catch (e) { if (!silent && e.message !== 'unauthorized') toast('读取文档失败：' + e.message, 'err'); }
}

const DOC_BADGE = {
  queued: ['badge-amber', '排队中'], analyzing: ['badge-blue', '分析中'],
  ready: ['badge-green', '已就绪'], error: ['badge-red', '降级/失败'],
};
const DOC_FILTER = { q: '', status: '', type: '' };
function docExt(d) {
  const f = d.filename || '';
  const dot = f.lastIndexOf('.');
  return dot >= 0 ? f.slice(dot + 1).toLowerCase() : '';
}
function docsFilterSync() {
  DOC_FILTER.q = ($('docs-q').value || '').trim().toLowerCase();
  DOC_FILTER.status = $('docs-status').value;
  DOC_FILTER.type = $('docs-type').value;
  renderDocs(S.docsCache || []);
}
function clearDocsFilter() {
  $('docs-q').value = ''; $('docs-status').value = ''; $('docs-type').value = '';
  DOC_FILTER.q = ''; DOC_FILTER.status = ''; DOC_FILTER.type = '';
  renderDocs(S.docsCache || []);
}
function renderDocs(docs) {
  const all = docs && docs.length ? docs : (S.docsCache || []);
  const box = $('docs-table');
  if (!all.length) {
    box.innerHTML = uiState('empty', t('还没有文档'), t('先上传一份，或点击「生成示例说明书」。'),
      `<button class="btn btn-sm btn-primary" onclick="seedSample()">${esc(t('生成示例说明书'))}</button>`);
    return;
  }
  const typeSel = $('docs-type');
  const exts = Array.from(new Set(all.map(docExt).filter(Boolean))).sort();
  typeSel.innerHTML = `<option value="">全部类型</option>` +
    exts.map(x => `<option value="${esc(x)}">${esc(x.toUpperCase())}</option>`).join('');
  typeSel.value = DOC_FILTER.type;

  const q = DOC_FILTER.q;
  const filtered = all.filter(d => {
    if (DOC_FILTER.status && d.status !== DOC_FILTER.status) return false;
    if (DOC_FILTER.type && docExt(d) !== DOC_FILTER.type) return false;
    if (q && !(d.filename || '').toLowerCase().includes(q)) return false;
    return true;
  });
  $('docs-count').textContent = t('显示 {n} / {m}', { n: filtered.length, m: all.length });

  if (!filtered.length) {
    box.innerHTML = uiState('empty', t('当前筛选没有匹配'), t('调整关键词或筛选条件，或清空筛选后重试。'),
      `<button class="btn btn-sm" onclick="clearDocsFilter()">${esc(t('清空筛选'))}</button>`);
    return;
  }

  const rows = filtered.map(d => {
    const [cls, label] = DOC_BADGE[d.status] || ['badge-gray', d.status];
    const ext = docExt(d) || '—';
    let stateCell = `<span class="badge ${cls}">${esc(t(label))}</span>`;
    if (d.status === 'queued') stateCell += `<div class="progress-mini"><i style="width:12%"></i></div>`;
    if (d.status === 'analyzing') stateCell += `<div class="progress-mini"><i style="width:62%"></i></div>`;
    if (d.status === 'error') {
      const reason = d.error_msg || t('未返回失败原因');
      stateCell += `<div class="doc-error-reason"><span class="badge badge-gray">${esc(t('演示级'))}</span><span>${esc(reason)}</span></div>`;
    }
    const retryBtn = d.status === 'error'
      ? `<button class="btn btn-sm btn-retry" onclick="retryDoc('${esc(d.id)}')">${esc(t('重试'))} · ${esc(t('演示级'))}</button>` : '';
    return `<tr>
      <td><div class="file-cell"><span class="file-ico">${esc(ext.slice(0, 3).toUpperCase())}</span>
        <div class="file-name" title="${esc(d.filename)}">${esc(d.filename)}</div></div></td>
      <td class="small muted">${esc(ext.toUpperCase())}</td>
      <td class="small muted">${fmtSize(d.size_bytes)}</td>
      <td>${stateCell}</td>
      <td class="small">${esc(t('{n} 块', { n: d.chunk_count }))}</td>
      <td class="small muted">${esc(fmtTime(d.created_at))}</td>
      <td class="doc-actions">${retryBtn}<button class="btn btn-sm btn-danger" onclick="removeDoc('${esc(d.id)}')">${esc(t('删除'))}</button></td>
    </tr>`;
  }).join('');

  box.innerHTML = `<div class="table-wrap"><table><thead><tr>
    <th>${esc(t('文件名'))}</th><th>${esc(t('类型'))}</th><th>${esc(t('大小'))}</th><th>${esc(t('状态'))}</th>
    <th>${esc(t('分块'))}</th><th>${esc(t('上传时间'))}</th><th>${esc(t('操作'))}</th>
  </tr></thead><tbody>${rows}</tbody></table></div>`;
}

async function retryDoc(id) {
  toast(t('后端未提供单文档重试接口：请删除后重新上传（演示级入口）'), 'warn');
}

async function handleFiles(files) {
  if (!files || !files.length) return;
  for (const f of files) {
    const fd = new FormData(); fd.append('file', f);
    try {
      await api('/api/docs/upload', { method: 'POST', body: fd });
      toast(t('已接收「{n}」，进入分析队列', { n: f.name }), 'ok');
    } catch (e) { toast(t('上传「{n}」失败：', { n: f.name }) + e.message, 'err'); }
  }
  $('file-input').value = '';
  S.busy = true; pollBusy(); refreshDocs();
}
async function seedSample() {
  try {
    await api('/api/docs/seed-sample', { method: 'POST' });
    toast(t('示例说明书已生成并进入分析队列'), 'ok');
    pollBusy(); refreshDocs();
  } catch (e) { toast(e.message, 'err'); }
}
async function removeDoc(id) {
  try { await api('/api/docs/' + id, { method: 'DELETE' }); toast(t('文档已删除'), 'ok'); refreshDocs(); }
  catch (e) { toast(e.message, 'err'); }
}

/* 拖拽上传 */
document.addEventListener('DOMContentLoaded', () => {
  const z = $('drop-zone');
  if (z) {
    z.addEventListener('dragover', (e) => { e.preventDefault(); z.classList.add('drag'); });
    z.addEventListener('dragleave', () => z.classList.remove('drag'));
    z.addEventListener('drop', (e) => { e.preventDefault(); z.classList.remove('drag'); handleFiles(e.dataTransfer.files); });
  }
  $('auth-password').addEventListener('keydown', (e) => { if (e.key === 'Enter') submitAuth(); });
  // 演示快捷入口：?demo=admin 自动用内置演示管理员登录，一键看到含管理后台的全貌。
  // 仅用于本地离线演示切片；生产环境必须删掉该分支，绝不内置任何口令。
  if (new URLSearchParams(location.search).get('demo') === 'admin') {
    history.replaceState({}, '', location.pathname);
    localStorage.removeItem('kb_token');
    S.token = '';
    autoLoginAdmin();
    return;
  }
  if (S.token) bootApp();
});

async function autoLoginAdmin() {
  try {
    const r = await api('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify({ username: 'admin', password: 'admin123' }),
    });
    S.token = r.access_token;
    localStorage.setItem('kb_token', S.token);
    await bootApp();
    toast('已自动登录演示管理员账号', 'ok');
  } catch (_) {
    $('auth-view').classList.remove('hidden');
  }
}

/* ---------------- Chat：流式 + 断线续传 ---------------- */
function newConversation() {
  if (S.streaming) { toast('正在生成回答，请稍候', 'warn'); return; }
  S.conversationId = '';
  S.msgCount = 0; S.badcaseCount = 0; S.stickChat = true;
  $('chat-log').innerHTML = `<div class="chat-empty">
    <div class="empty-mark">KB</div>
    <span class="kpi-eyebrow">${esc(t('知识库助手'))}</span>
    <h3>${esc(t('先问一个具体问题'))}</h3>
    <p>${esc(t('我会先检索已入库文档，再组织回答；没有命中时会明确说明。'))}</p>
    <div class="empty-prompts">
      <div class="empty-label">${esc(t('试试这些问题'))}</div>
      <button class="empty-prompt" data-q="如何给设备配网？" onclick="askSuggestion(this)"><span>${esc(t('如何给设备配网？'))}</span><span>→</span></button>
      <button class="empty-prompt" data-q="badcase 谁能查看？" onclick="askSuggestion(this)"><span>${esc(t('badcase 谁能查看？'))}</span><span>→</span></button>
      <button class="empty-prompt" data-q="设备点检的标准流程是什么？" onclick="askSuggestion(this)"><span>${esc(t('设备点检的标准流程是什么？'))}</span><span>→</span></button>
    </div>
  </div>`;
  $('conv-id').textContent = t('尚未开始');
  $('chat-status-text').textContent = t('就绪 · Enter 发送，Shift+Enter 换行');
  $('chat-status').classList.remove('is-busy', 'is-error');
  setConvActive();
  updateConvStats();
}
function askSuggestion(btn) {
  const q = btn.getAttribute('data-q') || btn.textContent.trim();
  $('chat-q').value = q;
  sendChat();
}
function paragraphsToHtml(text) {
  return text.split(/\n{2,}/).map(p => p.trim()).filter(Boolean).map(p => {
    const body = esc(p).replace(/\n/g, '<br>');
    return /^（演示为离线占位生成/.test(p) ? `<p class="answer-note">${body}</p>` : `<p>${body}</p>`;
  }).join('');
}
function formatAnswerHtml(text) {
  if (!text) return '';
  const hit = text.search(/【参考\s*\d+/);
  const main = hit > 0 ? text.slice(0, hit).trim() : (hit < 0 ? text.trim() : '');
  const refs = hit >= 0 ? text.slice(hit).trim() : '';
  let html = paragraphsToHtml(main);
  if (refs) {
    const blocks = refs.split(/\n{2,}/).map(b => b.trim()).filter(Boolean);
    const items = blocks.map(block => {
      const m = block.match(/^【参考\s*(\d+)\s*·\s*([^】]+)】/);
      if (!m) return `<p>${esc(block).replace(/\n/g, '<br>')}</p>`;
      const body = block.slice(m[0].length).trim();
      const expand = body.length > 180 ? `<button class="ref-toggle" onclick="toggleAnswerRef(this)">${esc(t('展开全文'))}</button>` : '';
      return `<section class="answer-ref"><div class="answer-ref-head"><span>${esc(t('参考'))} ${esc(m[1])}</span><b>${esc(m[2])}</b></div><p>${esc(body).replace(/\n/g, '<br>')}</p>${expand}</section>`;
    }).join('');
    const substantial = main.replace(/\s/g, '').length >= 120;
    html += substantial
      ? `<details class="answer-evidence"><summary>${esc(t('回答引用的原文摘录'))}</summary><div class="answer-evidence-body">${items}</div></details>`
      : `<div class="answer-ref-list"><div class="answer-ref-lead">${esc(t('本次回答以检索原文为依据：'))}</div>${items}</div>`;
  }
  return html;
}
function toggleAnswerRef(btn) {
  const p = btn.previousElementSibling;
  if (!p) return;
  const open = p.classList.toggle('open');
  btn.textContent = t(open ? '收起' : '展开全文');
}
function updateConvStats() {
  $('conv-msgs').textContent = S.msgCount;
  $('conv-bc').textContent = S.badcaseCount;
  $('conv-conn').textContent = S.offline ? '连接中断' : (S.streaming ? '流式传输中' : '正常');
}

/* 流式输出的滚动策略：只跟「正文气泡」，不跟它后面的引用来源。
 *
 * 为什么不能滚 scrollHeight：DOM 顺序是 .bubble（打字中）→ .sources
 * （5 条来源，meta 阶段就渲染）。滚到 scrollHeight 等于滚过来源区，
 * 正文被顶出视口——表现就是「一直在滚，但看不见正在打的字」。
 *
 * 另一个约束：用户上滚看历史时不能被强行拉回。所以维护 S.stickChat：
 * 距底 < 96px 视为「在跟随」，否则视为「在回看」，停止自动滚动；
 * 发新消息时在 appendMsg 里恢复。
 */
let _followRaf = 0;
function keepBubbleInView(bubble) {
  if (!bubble || !S.stickChat) return;
  if (_followRaf) return;          // 同一帧只算一次，避免每个 token 都触发布局
  _followRaf = requestAnimationFrame(() => {
    _followRaf = 0;
    const log = $('chat-log');
    if (!log || !S.stickChat) return;
    const lr = log.getBoundingClientRect();
    const br = bubble.getBoundingClientRect();
    const overflow = br.bottom - lr.bottom + 24;   // 24px 呼吸位
    if (overflow > 0) log.scrollTop += overflow;
  });
}

(function bindChatStick() {
  const bind = () => {
    const log = $('chat-log');
    if (!log || log.dataset.stickBound) return;
    log.dataset.stickBound = '1';
    // 只有真实输入事件才算「用户想滚动」。为什么需要这层：
    // renderSources 用 innerHTML 替换节点，中间态高度会瞬间塌陷，
    // 浏览器随即把 scrollTop 夹小——那也会触发 scroll，看起来就像用户上滚。
    // 不区分的话，每次收尾渲染来源都会把跟随状态误关掉。
    const markUser = () => { S._userScrollAt = Date.now(); };
    ['wheel', 'touchstart', 'pointerdown', 'keydown'].forEach((ev) =>
      log.addEventListener(ev, markUser, { passive: true }));

    let lastTop = log.scrollTop;
    log.addEventListener('scroll', () => {
      const top = log.scrollTop;
      const gap = log.scrollHeight - top - log.clientHeight;
      const userRecent = Date.now() - (S._userScrollAt || 0) < 500;
      if (userRecent && top < lastTop - 2) S.stickChat = false;   // 上滚 = 回看
      else if (userRecent && gap < 96) S.stickChat = true;        // 滚回底部 = 恢复跟随
      lastTop = top;
    }, { passive: true });
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind);
  else bind();
})();

function appendMsg(role, text) {
  const wrap = document.createElement('div');
  wrap.className = 'msg ' + (role === 'user' ? 'user' : 'bot');
  wrap.innerHTML = `<div class="m-avatar">${role === 'user' ? esc(t('我')) : 'KB'}</div>
    <div class="msg-body"><div class="msg-name">${role === 'user' ? esc(S.user.username) : esc(t('知识库助手'))}</div>
    <div class="bubble"></div></div>`;
  const bubble = wrap.querySelector('.bubble');
  bubble.textContent = text || '';
  $('chat-log').appendChild(wrap);
  S.stickChat = true;   // 新消息一律回到最新，覆盖「用户在回看历史」的暂停状态
  $('chat-log').scrollTop = $('chat-log').scrollHeight;
  return { wrap, bubble, body: wrap.querySelector('.msg-body') };
}

async function sendChat() {
  if (S.streaming) { toast('正在生成回答，请稍候', 'warn'); return; }
  const q = $('chat-q').value.trim();
  if (!q) return;
  $('chat-q').value = '';
  S.streaming = true;
  $('chat-send').disabled = true;
  const empty = $('chat-log').querySelector('.chat-empty');
  if (empty) empty.remove();
  const userMsg = appendMsg('user', q);
  S.msgCount++;
  const bot = appendMsg('bot', '');
  bot.bubble.innerHTML = '<span class="cursor-blink"></span>';
  updateConvStats();

  let resumeFrom = 0, retries = 0, finished = false, degrade = false, reason = '', convId = S.conversationId;
  let authExpired = false;
  let lastSources = [];
  // token 按帧批量写入 DOM：本地模型流式会高频吐短 token，逐个 insertAdjacentText
  // 会触发大量布局/重排；先攒进字符串，每帧最多写一次、滚一次。
  let pendingTokens = '';
  let flushScheduled = false;
  const flushTokens = () => {
    if (!pendingTokens) return;
    bot.bubble.insertAdjacentText('beforeend', pendingTokens);
    pendingTokens = '';
    keepBubbleInView(bot.bubble);
  };
  const queueToken = (tok) => {
    pendingTokens += tok;
    if (!flushScheduled) {
      flushScheduled = true;
      requestAnimationFrame(() => { flushScheduled = false; flushTokens(); });
    }
  };
  const setStatus = (t) => {
    const el = $('chat-status-text');
    if (el) el.innerHTML = t; else $('chat-status').innerHTML = t;
    const box = $('chat-status');
    if (box) {
      box.classList.toggle('is-busy', /检索|续传|生成|正在/.test(t));
      box.classList.toggle('is-error', /中断|异常|过期|用尽/.test(t));
    }
    $('conv-conn').textContent = t.replace(/<[^>]+>/g, '');
  };

  while (retries <= 3 && !finished) {
    try {
      setStatus(retries === 0 ? esc(t('正在检索知识库并流式生成…'))
        : esc(t('连接中断，正在续传（第 {r} 次重试，已续 {n} 个 token）…', { r: retries, n: resumeFrom })));
      const res = await fetch('/api/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + S.token },
        body: JSON.stringify({ question: q, conversation_id: convId || null, resume_from: resumeFrom }),
      });
      if (res.status === 401) {
        forceLogout('登录已过期，请重新登录');
        authExpired = true;
        break;  // 不能直接 return：会跳过下面的流式状态复位
      }
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const reader = res.body.getReader();
      const dec = new TextDecoder();
      let buf = '', lastIndex = resumeFrom - 1, received = 0;
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        const parts = buf.split('\n\n');
        buf = parts.pop();
        for (const part of parts) {
          if (!part.trim() || part.trim().startsWith(':')) continue;
          let ev = 'message', data = '';
          for (const line of part.split('\n')) {
            if (line.startsWith('event:')) ev = line.slice(6).trim();
            else if (line.startsWith('data:')) data += line.slice(5).trim();
          }
          if (!data) continue;
          const obj = JSON.parse(data);
          if (ev === 'meta') {
            convId = obj.conversation_id;
            S.conversationId = convId;
            $('conv-id').textContent = convId.slice(0, 8) + '…';
            // 指代消解是「系统替你补全了一句话」，必须让用户看见改成了什么：
            // 改对了是贴心，改错了用户能立刻纠正，藏在日志里就变成静默篡改。
            if (obj.rewrite && obj.rewrite.mode === 'llm' && userMsg) {
              const chip = document.createElement('div');
              chip.className = 'rewrite-chip';
              chip.innerHTML = `<span class="rw-k">按上下文理解为</span> ${esc(obj.rewrite.query)}`;
              userMsg.body.appendChild(chip);
              keepBubbleInView(userMsg.bubble);
            }
            // 流式过程中先渲染已命中的来源，让用户实时看到回答依据
            if (obj.sources && obj.sources.length) { lastSources = obj.sources; ensureSources(bot); renderSources(bot.sourcesEl, obj.sources); }
            if (obj.degraded) { degrade = true; if (obj.degrade_reason) reason = obj.degrade_reason; }
            // 运行策略：这一问到底用了哪套参数、哪版提示词。
            // 不写进气泡正文，挂在气泡下方一行小字，避免干扰阅读。
            if (obj.profile && !bot.profileEl) {
              bot.profileEl = document.createElement('div');
              bot.profileEl.className = 'run-profile';
              bot.profileEl.innerHTML =
                `<span class="rp-k">运行策略</span><b>${esc(obj.profile_label || obj.profile)}</b>` +
                `<span class="rp-sep">·</span>参数 <code>${esc(obj.params_version || '—')}</code>` +
                `<span class="rp-sep">·</span>提示词 <code>${esc(obj.prompt_key || '—')}@v${esc(String(obj.prompt_version == null ? '—' : obj.prompt_version))}</code>` +
                `<span class="rp-sep">·</span>top ${esc(String(obj.top_k == null ? '—' : obj.top_k))}` +
                `<span class="rp-sep">·</span>重排 ${esc(obj.rerank || 'off')}` +
                (obj.rerank_forced ? ` <span class="rp-warn">已从 LLM 重排回落</span>` : '');
              bot.body.insertBefore(bot.profileEl, bot.bubble.nextSibling);
            }
          } else if (ev === 'done') {
            finished = true;
            flushTokens();
            // 流式脱敏闸会扣住尾部若干字符等右边界确认；收尾时由 done.tail 补齐，
            // 这样「一个原始 token 一个包」的续传索引契约与内容安全两者都不破。
            if (obj.tail) bot.bubble.insertAdjacentText('beforeend', obj.tail);
            // done 一定带 sources（可能为空数组，对应检索未命中）
            if (obj.sources) { lastSources = obj.sources; ensureSources(bot); renderSources(bot.sourcesEl, obj.sources); }
            if (obj.degraded) { degrade = true; if (obj.degrade_reason) reason = obj.degrade_reason; }
            // 收尾再对一次：done 会补 tail、也可能第一次渲染 sources，
            // 不补这一下最后一段可能停在输入框下面。
            keepBubbleInView(bot.bubble);
          } else {
            if (received === 0 && bot.bubble.querySelector('.cursor-blink')) bot.bubble.innerHTML = '';
            queueToken(obj.token);
            lastIndex = obj.index;
            if (obj.degraded) { degrade = true; if (obj.degrade_reason) reason = obj.degrade_reason; }
            received++;
          }
        }
      }
      resumeFrom = lastIndex + 1;
      if (!finished) { retries++; degrade = false; reason = ''; }
    } catch (e) {
      flushTokens();
      retries++;
      if (retries > 3) { bot.bubble.insertAdjacentText('beforeend', '\n\n' + t('[连接中断，重试次数已用尽，请重新发送]')); }
      else await new Promise(r => setTimeout(r, 600));
    }
  }
  flushTokens();

  // 401 提前退出时没有答案可展示，但必须在返回前复位流式状态；
  // 否则重新登录后 sendChat() 开头的 if (S.streaming) 守卫会永久拦截。
  if (authExpired) {
    const c = bot.bubble.querySelector('.cursor-blink'); if (c) c.remove();
    S.streaming = false;
    $('chat-send').disabled = false;
    setStatus(esc(t('登录已过期，请重新登录后重试')));
    return;
  }

  // 收尾
  const cursor = bot.bubble.querySelector('.cursor-blink');
  if (cursor) cursor.remove();
  const answer = bot.bubble.textContent;
  if (answer.trim()) {
    bot.bubble.innerHTML = formatAnswerHtml(answer);
    bot.bubble.classList.add('formatted');
    keepBubbleInView(bot.bubble);
  }
  if (degrade) {
    const d = document.createElement('div');
    d.className = 'degrade-note';
    const DEGRADE_KEYS = {
      model_error: '降级提示：模型服务暂时不可用或触发限流，已自动降级为本地拼接回答（仍基于检索片段）。稍后可重试以获取完整生成。',
      quota_exceeded: '降级提示：当前模型额度（墨点）已用尽，未自动重试，本次为本地拼接回答。可在「模型设置」换模型或换供应商后重试。',
      stream_interrupted: '降级提示：流式生成中途中断，以上为已收到的部分内容。可重新提问以获取完整回答。',
      empty_model_output: '降级提示：当前模型未返回正文（可能只输出了推理过程），已自动降级为本地拼接回答。可在「模型设置」换成非推理模型（如 qwen2.5-coder-7b-instruct）后重试。',
      retrieval_empty: '降级提示：知识库未命中相关内容，本次为占位拒答话术（不编造）。可上传文档后重试。',
    };
    const dk = DEGRADE_KEYS[reason] || '降级提示：本次回答已降级处理。';
    d.setAttribute('data-i18n', dk);
    d.textContent = t(dk);
    bot.body.appendChild(d);
  }
  const tools = document.createElement('div');
  tools.className = 'msg-tools';
  const bcKey = storeModalData({ q, answer });
  tools.innerHTML = `<button class="btn btn-sm" data-i18n="标记为 badcase" onclick="openBadcaseFromKey('${bcKey}')">${esc(t('标记为 badcase'))}</button>
    <span class="muted small">${esc(fmtTime(new Date().toISOString().replace(/\.\d+Z$/, 'Z')))} ${esc(t(' · 流式完成'))}</span>`;
  bot.body.appendChild(tools);
  S.msgCount++;
  S.streaming = false;
  $('chat-send').disabled = false;
  setStatus(finished ? esc(t('完成 · Enter 发送，Shift+Enter 换行')) : esc(t('连接异常结束')));
  updateConvStats();
  loadConversations();  // 刷新左侧历史会话列表（含来源标记）
}

/* 确保 bot 消息体里有一个来源容器（紧跟在气泡之后） */
function ensureSources(bot) {
  if (!bot.sourcesEl) {
    bot.sourcesEl = document.createElement('div');
    bot.body.appendChild(bot.sourcesEl);
  }
  return bot.sourcesEl;
}

/* 渲染来源卡片（每条助手回答下方的「引用来源」面板） */
function renderSources(container, sources) {
  if (!sources || !sources.length) {
    container.innerHTML = `<div class="sources-empty" data-i18n="无引用来源 · 本次回答未命中知识库（占位拒答或降级，不编造）">${esc(t('无引用来源 · 本次回答未命中知识库（占位拒答或降级，不编造）'))}</div>`;
    return;
  }
  const cards = sources.map((s, i) => {
    const key = storeModalData(s);
    const score = (s.score == null ? '' : t('得分 {n}', { n: (typeof s.score === 'number' ? s.score.toFixed(3) : s.score) }));
    return `<div class="source-card" onclick="openSourceFromKey('${key}')">
      <div class="sc-head"><span class="sc-idx">${i + 1}</span><b class="sc-title">${esc(s.doc_title || t('未知文档'))}</b></div>
      <div class="sc-meta">
        <span class="badge badge-blue"><i style="font-style:normal" data-i18n="分块">${esc(t('分块'))}</i> #${esc(s.idx)}</span>
        ${score ? `<span class="badge badge-gray">${esc(score)}</span>` : ''}
        ${s.retrieval_mode ? `<span class="badge badge-purple">${esc(s.retrieval_mode)}</span>` : ''}
      </div>
      <div class="sc-snippet">${esc((s.snippet || '').replace(/\s+/g, ' ').trim())}…</div>
    </div>`;
  }).join('');
  const title = esc(t('引用来源（{n} 条）', { n: sources.length }));
  const body = `<div class="source-list">${cards}</div>`;
  container.innerHTML = sources.length > 2
    ? `<details class="sources sources-fold"><summary class="sources-title">${title}</summary>${body}</details>`
    : `<div class="sources"><div class="sources-title">${title}</div>${body}</div>`;
}

function openSourceFromKey(k) {
  const s = takeModalData(k);
  if (s) openSourceModal(s);
}
function openSourceModal(s) {
  openModal(`<h3>引用来源详情</h3>
    <div class="sub">${esc(s.doc_title || '未知文档')} · 分块 #${esc(s.idx)}</div>
    <div class="stack">
      <div class="kv-line"><span>来源文档</span><b>${esc(s.doc_title || '—')}</b></div>
      <div class="kv-line"><span>分块序号</span><b>#${esc(s.idx)}（chunk_id ${esc((s.chunk_id || '').slice(0, 8))}…）</b></div>
      <div class="kv-line"><span>相关度得分</span><b>${s.score == null ? '—' : (typeof s.score === 'number' ? s.score.toFixed(4) : s.score)}</b></div>
      <div class="kv-line"><span>检索方式</span><b>${esc(s.retrieval_mode || '—')}</b></div>
      <div class="kv-line"><span>重排</span><b>${esc(s.rerank || 'off')}</b></div>
      <div class="quoted" style="white-space:pre-wrap">${esc(s.text || s.snippet || '')}</div>
    </div>
    <div class="actions"><button class="btn btn-primary" onclick="closeModal()">关闭</button></div>`);
}

/* ---------------- 问答历史与会话追溯 ---------------- */
async function loadConversations() {
  const box = $('conv-list');
  if (!box) return;
  try {
    const list = await api('/api/chat/conversations');
    $('conv-count').textContent = list.length;
    if (!list.length) { box.innerHTML = '<div class="muted small">还没有历史会话</div>'; return; }
    box.innerHTML = list.map(c => {
      const key = storeModalData(c);
      return `<div class="conv-item" data-conv="${esc(c.conversation_id)}" data-q="${esc(c.first_question || '')}" onclick="openConversation('${key}')">
        <div class="conv-q">${esc((c.first_question || '').slice(0, 38))}${(c.first_question || '').length > 38 ? '…' : ''}</div>
        <div class="conv-sub small muted">${esc(fmtTime(c.last_at))} · ${esc(t(c.has_sources ? '{n} 条 · 含来源' : '{n} 条', { n: c.msg_count }))}</div>
      </div>`;
    }).join('');
    setConvActive();
    filterConversations();
  } catch (_) { /* 静默：历史列表不影响当前问答 */ }
}

function setConvActive() {
  const cid = S.conversationId || '';
  document.querySelectorAll('#conv-list .conv-item').forEach(el => {
    el.classList.toggle('active', !!cid && el.getAttribute('data-conv') === cid);
  });
}

function filterConversations() {
  const box = $('conv-list');
  if (!box) return;
  const kw = ($('conv-search')?.value || '').trim().toLowerCase();
  let shown = 0;
  box.querySelectorAll('.conv-item').forEach(el => {
    const hit = !kw || (el.getAttribute('data-q') || '').toLowerCase().includes(kw);
    el.classList.toggle('hidden', !hit);
    if (hit) shown++;
  });
  let empty = box.querySelector('.conv-empty');
  if (!shown) {
    if (!empty) {
      empty = document.createElement('div');
      empty.className = 'muted small conv-empty';
      empty.textContent = t('没有匹配的历史问题');
      box.appendChild(empty);
    }
    empty.classList.remove('hidden');
  } else if (empty) empty.classList.add('hidden');
}

function openConversation(key) {
  const c = takeModalData(key);
  if (c) loadHistory(c.conversation_id);
}

async function loadHistory(convId) {
  try {
    const r = await api('/api/chat/history?conversation_id=' + encodeURIComponent(convId));
    S.conversationId = convId;
    $('conv-id').textContent = convId.slice(0, 8) + '…';
    S.msgCount = 0; S.badcaseCount = 0;
    $('chat-log').innerHTML = '';
    const msgs = r.messages || [];
    for (let i = 0; i < msgs.length; i++) {
      const m = msgs[i];
      const node = appendMsg(m.role, m.content);
      if (m.role === 'assistant' && m.content) {
        node.bubble.innerHTML = formatAnswerHtml(m.content);
        node.bubble.classList.add('formatted');
      }
      if (m.role === 'assistant' && m.sources) {
        const sc = document.createElement('div');
        node.body.appendChild(sc);
        renderSources(sc, m.sources);
      }
      if (m.role === 'assistant' && m.content) {
        const q = i > 0 ? (msgs[i - 1].content || '') : '';
        const bcKey = storeModalData({ q, answer: m.content });
        const tools = document.createElement('div');
        tools.className = 'msg-tools';
        tools.innerHTML = `<button class="btn btn-sm" data-i18n="标记为 badcase" onclick="openBadcaseFromKey('${bcKey}')">${esc(t('标记为 badcase'))}</button>
          ${m.created_at ? `<span class="muted small">${esc(fmtTime(m.created_at))}</span>` : ''}`;
        node.body.appendChild(tools);
      }
      S.msgCount++;
    }
    S.stickChat = false;
    $('chat-log').scrollTop = 0;
    setConvActive();
    updateConvStats();
    toast('已载入历史会话（含来源追溯）', 'ok');
  } catch (e) { toast('载入历史失败：' + e.message, 'err'); }
}
function fillTaskSelect() {
  const sel = $('f-task');
  if (!sel) return;
  const cur = sel.value;
  sel.innerHTML = '<option value="">全部任务</option>' + S.evalTasks.map(t =>
    `<option value="${esc(t.id)}">${esc(t.name)} (${esc(t.id)})</option>`).join('');
  sel.value = cur;
}

function openBadcaseFromKey(k) {
  const d = takeModalData(k);
  if (d) openBadcaseModal(d.q, d.answer);
}

function openBadcaseModal(question, answer) {
  if (!S.evalTasks.length) { toast('评估任务列表未加载，请刷新页面', 'err'); return; }
  const submitKey = storeModalData({ question, answer });
  openModal(`<h3>标记为 badcase</h3><div class="sub">该记录会关联到指定评估任务，并进入管理员后台的完成度统计与导出。</div>
    <div class="stack">
      <div class="quoted"><b>原始问题：</b>${esc(question)}<br/><b>模型回答：</b>${esc((answer || '').slice(0, 220))}${(answer || '').length > 220 ? '…' : ''}</div>
      <div class="field"><label>关联评估任务 *</label><select id="bc-task" class="select">${S.evalTasks.map(t => `<option value="${esc(t.id)}">${esc(t.name)} (${esc(t.id)})</option>`).join('')}</select></div>
      <div class="field"><label>标注 / 判定结果</label><select id="bc-verdict" class="select"><option value="错误">错误</option><option value="部分正确">部分正确</option><option value="不确定">不确定</option><option value="正确">正确</option></select></div>
      <div class="field"><label>问题说明</label><textarea id="bc-issue" class="textarea" placeholder="例如：引用缺失 / 检索未命中 / 回答超时 / 事实错误"></textarea></div>
      <div class="field"><label>来源</label><select id="bc-source" class="select"><option value="chat">问答标记</option><option value="manual">手工录入</option><option value="eval">评测批次</option></select></div>
    </div>
    <div class="actions"><button class="btn" onclick="closeModal()">取消</button>
      <button class="btn btn-primary" id="bc-submit" onclick="submitBadcaseFromKey('${submitKey}')">保存记录</button></div>`);
}

async function submitBadcaseFromKey(k) {
  const d = takeModalData(k);
  if (d) await submitBadcase(d.question, d.answer);
}

async function submitBadcase(question, answer) {
  const body = {
    eval_task_id: $('bc-task').value,
    question, answer,
    verdict: $('bc-verdict').value,
    issue_desc: $('bc-issue').value.trim() || null,
    source: $('bc-source').value,
  };
  $('bc-submit').disabled = true;
  try {
    await api('/api/badcases', { method: 'POST', body: JSON.stringify(body) });
    closeModal();
    S.badcaseCount++; updateConvStats();
    toast('badcase 已保存并关联评估任务', 'ok');
    if (S.view === 'admin') loadAdmin();
  } catch (e) { toast('保存失败：' + e.message, 'err'); $('bc-submit').disabled = false; }
}

/* ---------------- Admin：完成度 + 筛选 + 导出 ---------------- */
function filterQuery() {
  const p = new URLSearchParams();
  const map = { 'f-task': 'eval_task_id', 'f-status': 'status', 'f-source': 'source', 'f-start': 'start', 'f-end': 'end', 'f-q': 'q' };
  for (const [id, key] of Object.entries(map)) {
    const v = $(id).value.trim();
    if (v) p.set(key, v);
  }
  return p.toString();
}

async function loadAdmin() {
  if (!adminView()) return;
  try {
    S.evalTasks = await api('/api/eval-tasks');
    fillTaskSelect();
  } catch (_) { }
  $('admin-stats').innerHTML = uiState('loading', '正在读取完成度…', '', '', true);
  $('task-cards').innerHTML = uiState('loading', '', '', '', true);
  try {
    const c = await api('/api/admin/completion');
    renderStats(c.overall);
    renderTaskCards(c.tasks);
  } catch (e) {
    $('admin-stats').innerHTML = uiState('error', '读取完成度失败', e.message, '<button class="btn btn-sm" onclick="loadAdmin()">重试</button>', true);
    $('task-cards').innerHTML = '';
  }
  await loadBadcases();
}

const TASK_BADGE = { draft: ['badge-gray', '草稿'], running: ['badge-blue', '进行中'], paused: ['badge-amber', '已暂停'], done: ['badge-green', '已完成'] };
function renderStats(o) {
  $('admin-stats').innerHTML = `
    <div class="metric"><div class="m-label">任务总数（目标样本）</div><div class="m-value">${o.target_total}</div><div class="m-hint">全部评估任务合计目标样本</div></div>
    <div class="metric"><div class="m-label">已完成</div><div class="m-value" style="color:var(--success)">${o.completed_total}</div><div class="m-hint">计入目标的样本数；超额采集不重复计入</div></div>
    <div class="metric"><div class="m-label">待处理</div><div class="m-value" style="color:var(--warn)">${o.pending_total}</div><div class="m-hint">目标 − 已完成</div></div>
    <div class="metric"><div class="m-label">目标样本完成度</div><div class="m-value" style="color:var(--primary)">${o.completed_total}<span style="font-size:14px;color:var(--muted);font-weight:600"> / ${o.target_total}</span></div><div class="m-hint">已评测 ${o.completed_total} 个 · 待补齐 ${o.pending_total} 个；超额采集不重复计入</div></div>`;
}
function renderTaskCards(tasks) {
  if (!tasks || !tasks.length) {
    $('task-cards').innerHTML = uiState('empty', '暂无评估任务', '在评测中心创建任务后，这里会显示各任务的完成度。', '', true);
    return;
  }
  $('task-cards').innerHTML = tasks.map(t => {
    const [cls, label] = TASK_BADGE[t.status] || ['badge-gray', t.status];
    const pct = Math.min(100, t.completion_rate * 100).toFixed(1);
    const rateText = t.completed ? `${pct}%` : (t.status === 'paused' ? '待恢复' : '待启动');
    const rateStyle = t.completed ? '' : ' style="color:var(--muted);font-size:13px"';
    return `<div class="task-card">
      <div class="tc-head"><b>${esc(t.name)}</b><span class="tc-id">${esc(t.eval_task_id || t.id)}</span><span class="badge ${cls}" style="margin-left:auto">${label}</span></div>
      <div class="small muted">${esc(t.description || '')}</div>
      <div class="tc-nums">
        <div><span>任务总数</span><b>${t.target_count}</b></div>
        <div><span>已完成</span><b style="color:var(--success)">${t.completed}</b></div>
        <div><span>待处理</span><b style="color:var(--warn)">${t.pending}</b></div>
        <div><span>完成率</span><b class="rate-num"${rateStyle}>${rateText}</b></div>
      </div>
      <div class="progress-mini"><i style="width:${pct}%"></i></div>
    </div>`;
  }).join('');
}

let BC_ROWS = [];
const BC_EXPANDED = new Set();

// 首页 BAD CASE 卡片入口：跳到管理后台的明细表；预览成 IT/员工时不给越权入口
function openBadcases() {
  if (roleRank(effRole()) < 2) { toast('badcase 明细仅管理员可查看', 'warn'); return; }
  switchView('admin');
  setTimeout(() => {
    const el = $('bc-panel') || $('bc-table');
    if (el) el.scrollIntoView({ behavior: 'auto', block: 'start' });
  }, 500);
}

async function loadBadcases() {
  $('bc-table').innerHTML = uiState('loading', '正在检索 badcase…', '', '', true);
  $('bc-count').textContent = '…';
  try {
    const rows = await api('/api/badcases?' + filterQuery());
    BC_ROWS = rows;
    renderBadcases(rows);
  } catch (e) {
    if (e.message === 'unauthorized') return;
    $('bc-count').textContent = '—';
    $('bc-table').innerHTML = uiState('error', '查询 badcase 失败', e.message, '<button class="btn btn-sm" onclick="loadBadcases()">重试</button>', true);
  }
}
function resetFilter() {
  ['f-task', 'f-status', 'f-source', 'f-start', 'f-end', 'f-q'].forEach(id => $(id).value = '');
  loadBadcases();
}

const BC_BADGE = { pending: ['badge-amber', '待处理'], in_review: ['badge-blue', '复核中'], resolved: ['badge-green', '已解决'] };
const SRC_LABEL = { chat: '问答', manual: '手工', eval: '评测' };
function renderBadcases(rows) {
  $('bc-count').textContent = t('共 {n} 条记录（当前筛选条件）', { n: rows.length });
  if (!rows.length) {
    $('bc-table').innerHTML = uiState('empty', '当前筛选下没有 badcase 记录', '去「智能问答」里对一条回答点「标记为 badcase」即可产生数据；也可以放宽上方筛选条件。', '', true);
    return;
  }
  const body = rows.map(r => {
    const [cls, label] = BC_BADGE[r.status] || ['badge-gray', r.status];
    const editKey = storeModalData(r);
    const open = BC_EXPANDED.has(r.id);
    return `<tr class="bc-row${open ? ' is-open' : ''}">
      <td class="bc-toggle"><button class="btn btn-sm bc-expand" onclick="toggleBc('${r.id}')" aria-label="展开详情">${open ? '−' : '+'}</button></td>
      <td class="bc-question truncate" title="${esc(r.question)}">${esc(r.question)}</td>
      <td class="bc-answer truncate" title="${esc(r.answer || '')}">${esc(r.answer || '—')}</td>
      <td><span class="badge badge-purple">${esc(r.verdict || '未标注')}</span></td>
      <td class="small">${esc(SRC_LABEL[r.source] || r.source)}</td>
      <td><span class="badge ${cls}">${label}</span></td>
      <td class="small" style="font-family:ui-monospace,monospace">${esc(r.eval_task_id)}</td>
      <td class="small muted">${esc(fmtTime(r.created_at))}</td>
      <td><button class="btn btn-sm" onclick="openEditFromKey('${editKey}')">处理</button></td>
    </tr>${open ? bcDetailRow(r) : ''}`;
  }).join('');
  $('bc-table').innerHTML = `<table class="table"><thead><tr><th></th><th>原始问题</th><th>模型回答</th><th>判定</th><th>来源</th><th>状态</th><th>关联任务</th><th>时间</th><th>操作</th></tr></thead><tbody>${body}</tbody></table>`;
}
function bcDetailRow(r) {
  return `<tr class="bc-detail"><td></td><td colspan="8">
    <div class="bc-detail-grid">
      <div><span class="dd-k">问题原文</span><div class="dd-v">${esc(r.question)}</div></div>
      <div><span class="dd-k">模型回答原文</span><div class="dd-v">${esc(r.answer || '—')}</div></div>
      <div class="dd-meta">
        <span>关联任务：<code>${esc(r.eval_task_id)}</code></span>
        <span>来源：${esc(SRC_LABEL[r.source] || r.source)}</span>
        <span>判定：${esc(r.verdict || '未标注')}</span>
        <span>说明：${esc(r.issue_desc || '—')}</span>
        <span>记录人：${esc(r.created_by || '—')}</span>
        <span>时间：${esc(fmtTime(r.created_at))}</span>
      </div>
    </div></td></tr>`;
}
function toggleBc(id) {
  if (BC_EXPANDED.has(id)) BC_EXPANDED.delete(id); else BC_EXPANDED.add(id);
  renderBadcases(BC_ROWS);
}

function openEditFromKey(k) {
  const r = takeModalData(k);
  if (r) openEditModal(r);
}
function openEditModal(r) {
  openModal(`<h3>处理 badcase</h3><div class="sub">${esc(r.id)} · 关联 ${esc(r.eval_task_id)}</div>
    <div class="stack">
      <div class="quoted"><b>问题：</b>${esc(r.question)}<br/><b>回答：</b>${esc((r.answer || '').slice(0, 260))}</div>
      <div class="field"><label>判定结果</label><select id="ed-verdict" class="select">${['错误', '部分正确', '不确定', '正确'].map(v => `<option ${v === r.verdict ? 'selected' : ''}>${v}</option>`).join('')}</select></div>
      <div class="field"><label>状态</label><select id="ed-status" class="select">${[['pending', '待处理'], ['in_review', '复核中'], ['resolved', '已解决']].map(([v, l]) => `<option value="${v}" ${v === r.status ? 'selected' : ''}>${l}</option>`).join('')}</select></div>
      <div class="field"><label>问题说明</label><textarea id="ed-issue" class="textarea">${esc(r.issue_desc || '')}</textarea></div>
    </div>
    <div class="actions"><button class="btn" onclick="closeModal()">取消</button>
      <button class="btn btn-primary" id="ed-submit" onclick="submitEdit('${esc(r.id)}')">保存</button></div>`);
}
async function submitEdit(id) {
  $('ed-submit').disabled = true;
  try {
    await api('/api/badcases/' + id, {
      method: 'PATCH',
      body: JSON.stringify({ verdict: $('ed-verdict').value, status: $('ed-status').value, issue_desc: $('ed-issue').value.trim() }),
    });
    closeModal(); toast('记录已更新', 'ok'); loadAdmin();
  } catch (e) { toast(e.message, 'err'); $('ed-submit').disabled = false; }
}

async function exportBadcases(format) {
  try {
    const res = await fetch('/api/badcases/export?format=' + format + '&' + filterQuery(),
      { headers: { 'Authorization': 'Bearer ' + S.token } });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = 'badcases.' + format; a.click();
    URL.revokeObjectURL(url);
    toast(t('已按当前筛选下载 badcases.{n}', { n: format }), 'ok');
  } catch (e) { toast('下载失败：' + e.message, 'err'); }
}

/* ================= 新增分组导航的数据加载器 ================= */
const statCard = (label, value, foot, color) =>
  `<div class="card stat"><div class="label">${label}</div><div class="value"${color ? ' style="color:' + color + '"' : ''}>${value}</div><div class="foot">${foot}</div></div>`;
const safeToast = (e) => { if (e.message !== 'unauthorized') toast(e.message, 'err'); };

/* ---------- 工作台概览 ---------- */
async function loadOverview() {
  try {
    const o = await api('/api/overview');
    const docsTotal = o.docs.total || 0;
    const readyRate = docsTotal ? Math.round((o.docs.ready / docsTotal) * 100) : 0;
    const degradedRate = o.chat.conversations
      ? (o.chat.degraded / o.chat.conversations) * 100 : 0;
    const avgMessages = o.chat.conversations
      ? (o.chat.messages / o.chat.conversations).toFixed(1) : '0.0';

    const healthCard = `
      <article class="health-card">
        <div class="health-main">
          <div class="health-head">
            <span class="kpi-eyebrow">知识库健康度</span>
            <span class="live-tag">实时</span>
          </div>
          <div class="health-ring" style="--val:${readyRate}%">
            <div class="health-ring-in">
              <b>${readyRate}<span>%</span></b>
              <small>文档就绪率</small>
            </div>
          </div>
          <p class="health-caption"><b>${o.docs.ready}</b> / ${docsTotal} 份文档已进入检索，<b>${o.chunks}</b> 个分块可召回。</p>
          <div class="health-meta">
            <span>${o.docs.queued} 排队</span>
            <span>${o.docs.analyzing} 分析中</span>
            <span class="${o.system.busy ? 'is-warn' : 'is-ok'}">${o.system.busy ? '队列繁忙' : '队列空闲'}</span>
          </div>
        </div>
        <div class="health-grid">
          <div class="health-tile">
            <span>文档总量</span>
            <b>${docsTotal}</b>
            <em>${o.chunks} 个分块</em>
          </div>
          <div class="health-tile">
            <span>问答会话</span>
            <b>${o.chat.conversations}</b>
            <em>${o.chat.messages} 条消息 · ${avgMessages}/会话</em>
          </div>
          <div class="health-tile">
            <span>降级回答</span>
            <b class="${o.chat.degraded ? 'is-warn' : ''}">${o.chat.degraded}</b>
            <em>${degradedRate.toFixed(1)}% 会话</em>
          </div>
          <div class="health-tile">
            <span>解析失败</span>
            <b class="${o.docs.error ? 'is-danger' : ''}">${o.docs.error}</b>
            <em>${o.docs.error ? '需要处理' : '当前为 0'}</em>
          </div>
        </div>
      </article>`;

    const rank = roleRank(effRole());
    const evalTarget = o.admin ? (o.admin.eval_target || 0) : 0;
    const evalDone = o.admin ? (o.admin.eval_done || 0) : 0;
    const evalPending = Math.max(0, evalTarget - evalDone);
    const evalPct = evalTarget ? Math.min(100, o.admin.completion_rate * 100) : 0;
    const qualityCard = rank >= 2 && o.admin ? `
      <article class="quality-card">
        <div class="quality-head">
          <span class="kpi-eyebrow">评测闭环</span>
          <span class="quality-state">LIVE · 已入库</span>
        </div>
        <div class="quality-main">
          <div class="quality-score">
            <div class="quality-rate"><b>${o.badcases}</b></div>
            <div class="quality-label">条 BAD CASE 已归档</div>
            <p class="quality-caption">支持按问题、任务、状态筛选；从错案反推检索与生成问题。</p>
          </div>
          <div class="quality-progress">
            <div class="quality-meta"><span>目标样本覆盖</span><b>${evalTarget ? `${evalDone} / ${evalTarget}` : '暂无任务'}</b></div>
            <div class="quality-bar"><i style="width:${evalPct}%"></i></div>
            <div class="quality-meta"><span>已评测 ${evalDone} 个</span><span>待补齐 ${evalPending} 个</span></div>
          </div>
        </div>
        <div class="quality-actions">
          <button class="quality-badcase-link" data-i18n="查看明细" onclick="openBadcases()">查看明细 <span>→</span></button>
          <button class="quality-link" onclick="switchView('eval')">查看评测任务 <span>→</span></button>
        </div>
      </article>` : rank >= 1 ? `
      <article class="quality-card">
        <span class="kpi-eyebrow">BAD CASE</span>
        <div class="quality-rate"><b>${o.badcases}</b></div>
        <div class="quality-label">badcase 记录</div>
        <div class="quality-meta"><span>用于补评测集</span><span>实时入库</span></div>
        <button class="quality-link" onclick="switchView('eval')">进入评测中心 <span>→</span></button>
      </article>` : '';

    $('home-stats').classList.toggle('single', rank === 0);
    $('home-stats').innerHTML = healthCard + qualityCard;

    const actions = [];
    if (rank === 0) {
      // 普通员工不背解析/评测指标：这些是 IT 与管理员的工作台待办
      $('home-attention').innerHTML = '';
    } else {
    if (o.docs.error) actions.push({
      cls: 'is-danger', n: o.docs.error, unit: '份文档', label: '解析失败',
      hint: '去任务中心', view: 'tasks'
    });
    if (o.chat.degraded) actions.push({
      cls: 'is-warn', n: o.chat.degraded, unit: '次回答', label: '检索为空后降级',
      hint: '去智能问答', view: 'chat'
    });
    if (adminView() && o.admin && o.admin.eval_target > o.admin.eval_done) actions.push({
      cls: 'is-info', n: o.admin.eval_target - o.admin.eval_done, unit: '个样本', label: '评测目标待补齐',
      hint: '去评测中心', view: 'eval'
    });
    $('home-attention').innerHTML = actions.length ? `
      <div class="attention-card">
        <div class="attention-copy">
          <span class="kpi-eyebrow">待办队列</span>
          <b>需要处理</b>
          <span>${actions.length} 项异常等待收敛</span>
        </div>
        <div class="attention-list">
          ${actions.map(a => `
            <button class="attention-item ${a.cls}" onclick="switchView('${a.view}')">
              <span class="attention-num">${a.n}</span>
              <span class="attention-label">${a.unit}${a.label}</span>
              <span class="attention-go">${a.hint} →</span>
            </button>`).join('')}
        </div>
      </div>` : `
      <div class="attention-card is-clear">
        <span class="clear-mark">✓</span>
        <div><b>当前没有待处理异常</b><span>文档、问答与评测队列都在正常区间。</span></div>
      </div>`;
    }

    const allShortcuts = [
      ['chat', '智能问答', '流式输出与 badcase 采集'],
      ['docs', '文档管理', '上传、排队、状态'],
      ['search', '检索调试', '看命中与降级'],
      ['tasks', '任务中心', '队列与恢复'],
      ['eval', '评测中心', '任务进度与对象'],
      ['system', '系统边界', '替身映射与档次'],
      ['admin', '管理后台', '查看 / 导出'],
      ['audit', '审计日志', '按人回放'],
    ];
    const shortcuts = allShortcuts.filter(([v]) => minRankForView(v) <= rank);
    $('home-shortcuts').innerHTML = shortcuts.map(([v, t, d], i) => `
      <button class="shortcut" onclick="switchView('${v}')">
        <span class="shortcut-idx">${String(i + 1).padStart(2, '0')}</span>
        <span class="shortcut-text"><b>${t}</b><span>${d}</span></span>
        <span class="shortcut-arrow">→</span>
      </button>`).join('');

    // 口径必须说真话：预览员工视角时数据仍是按管理员权限查的全局数据，
    // 写成「全局（员工视角）」会让人误判权限。这里显式标注「真实权限 + 预览」。
    const previewing = isPreviewing();
    $('home-scope').innerHTML = `
      <div class="kv-line"><span>当前账号</span><b>${esc(o.user.username)}（${esc(o.user.role)}${previewing ? ' · 预览' + ROLE_LABEL[S.viewAs] + '视角' : ''}）</b></div>
      <div class="kv-line"><span>统计范围</span><b>${esc(o.scope)}${previewing ? '（真实权限；员工登录时按 owner 过滤）' : ''}</b></div>
      <div class="kv-line"><span>数据来源</span><b>PostgreSQL 实时聚合</b></div>
      ${(adminView() && o.admin) ? '<div class="kv-line"><span>评测口径</span><b>关联任务 badcase / 目标样本</b></div>' : ''}
      <div class="note-box">普通用户统计按 owner 过滤，不是隐藏全局数字，而是不查询。
        ${rank > 0 ? '评测完成率按任务封顶后加权，整体不会超过 100%。' : ''}</div>`;
  } catch (e) { safeToast(e); }
}

/* ---------- 检索调试 ---------- */
async function runSearch() {
  const q = $('sq').value.trim();
  if (!q) { toast(t('请输入检索词'), 'warn'); return; }
  const btn = $('sq-btn');
  if (btn) btn.disabled = true;
  $('search-hits').innerHTML = uiState('loading', t('正在召回…'), t('按关键词重叠打分，只扫 ready 文档的分块。'));
  try {
    const r = await api('/api/search/preview?q=' + encodeURIComponent(q));
    // 顶部口径条：检索后由提示行展开为实测数字，全部来自接口返回
    $('search-meta-hint').classList.add('hidden');
    $('search-meta').classList.remove('hidden');
    const scores = (r.hits || []).map(h => Number(h.score) || 0);
    $('sm-hits').textContent = r.hit_count;
    $('sm-top').textContent = scores.length ? Math.max(...scores).toFixed(3) : '—';
    $('sm-pool').textContent = `${r.eligible_chunks} / ${r.indexed_chunks}`;
    $('sm-degrade').innerHTML = r.degraded
      ? uiBadge(t('retrieval_empty · 拒答不编造'), 'red')
      : uiBadge(t('正常生成'), 'green');
    renderRoutes(r);
    if (!r.hits.length) {
      $('search-hits').innerHTML = uiState('error', t('没有命中任何分块'),
        t('这正是问答页触发降级的条件：检索为空时拒答、不编造。分词：{terms}。', { terms: (r.terms || []).join(' / ') || '—' }),
        `<button class="btn btn-sm" onclick="runSearch()">${esc(t('换个词重试'))}</button>`);
      return;
    }
    $('search-hits').innerHTML = '<div class="source-list">' +
      r.hits.map((h, i) => `
        <div class="source-card">
          <div class="sc-head">
            <span class="sc-idx">${i + 1}</span>
            <b class="sc-title">${esc(h.doc_title)}</b>
            ${uiBadge(t('ready'), 'green')}
            ${routeBadges(h.routes)}
          </div>
          <div class="sc-meta">
            <span class="badge badge-blue">${esc(t('分块'))} #${h.idx}</span>
            <span class="badge badge-gray">${esc(t('分数'))} ${h.score}</span>
          </div>
          <div class="sc-snippet">${esc(h.snippet)}…</div>
        </div>`).join('') + '</div>';
  } catch (e) {
    $('search-hits').innerHTML = uiState('error', t('召回失败'), e.message || String(e));
    safeToast(e);
  } finally { if (btn) btn.disabled = false; }
}

/* ---------- 三路取证：每一路的状态与证据 ---------- */
const ROUTE_LABEL = { vector: '向量', graph: '图谱', wiki: 'Wiki' };
const GATE_LABEL = { scenario: '业务场景', sources: '信源', freshness: '新鲜度' };
const ROUTE_STATUS = {
  ok: '正常', empty: '无命中', no_entity: '问题里没有图内的术语', unavailable: '不可用',
  gate_blocked: '门禁未通过', error: '出错', off: '已关闭',
};
function routeBadges(routes) {
  const cls = { vector: 'badge-blue', graph: 'badge-purple', wiki: 'badge-green' };
  const list = (routes && routes.length) ? routes : ['vector'];
  return list.map(k => `<span class="badge ${cls[k] || 'badge-gray'}">${esc(t(ROUTE_LABEL[k] || k))}</span>`).join(' ')
    + (list.length > 1 ? ' <span class="badge badge-amber">' + esc(t('多路命中')) + '</span>' : '');
}
function routeStatusText(k, x) {
  if (!x) return t('未开启');
  let s = t(ROUTE_STATUS[x.status] || x.status);
  if (x.status === 'ok') {
    s += k === 'graph'
      ? esc(t('：{n} 个术语命中，返回 {m} 个候选', { n: (x.matched_entities || []).length, m: (x.candidates || {}).returned }))
      : esc(t('：{n} 个候选', { n: x.candidates }));
  }
  if (x.reason) s += ' — ' + esc(x.reason);
  return s + '（' + Math.round(x.elapsed_ms || 0) + ' ms）';
}
function graphSvg(sg) {
  // 不引第三方图库：实体排内圈、分块排外圈，连线即关系。演示规模（几十个节点）一眼能看清。
  const W = 680, H = 260, cx = W / 2, cy = H / 2;
  const ents = sg.nodes.filter(n => n.kind === 'entity'), chunks = sg.nodes.filter(n => n.kind === 'chunk');
  const pos = {};
  const ring = (list, rx, ry) => list.forEach((n, i) => {
    const a = -Math.PI / 2 + (2 * Math.PI * i / Math.max(list.length, 1));
    pos[n.id] = [cx + rx * Math.cos(a), cy + ry * Math.sin(a)];
  });
  ring(ents, 150, 82); ring(chunks, 310, 108);
  const lines = sg.edges.map(e => (pos[e.from] && pos[e.to])
    ? `<line x1="${pos[e.from][0].toFixed(1)}" y1="${pos[e.from][1].toFixed(1)}" x2="${pos[e.to][0].toFixed(1)}" y2="${pos[e.to][1].toFixed(1)}" stroke="var(--border-strong)" stroke-width="1" />` : '').join('');
  const dots = sg.nodes.map(n => {
    const p = pos[n.id]; if (!p) return '';
    const isEnt = n.kind === 'entity';
    return `<g><circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="${isEnt ? 5 : 4}" fill="${isEnt ? 'var(--info)' : 'var(--muted)'}" />` +
      `<text x="${p[0].toFixed(1)}" y="${(p[1] - 8).toFixed(1)}" text-anchor="middle" font-size="11" fill="var(--text)">${esc(n.label)}</text></g>`;
  }).join('');
  return `<svg viewBox="0 0 ${W} ${H}" width="100%" style="max-width:${W}px" role="img" aria-label="图谱线索子图">${lines}${dots}</svg>`;
}
function renderRoutes(r) {
  const routes = r.routes || {}, fusion = r.fusion;
  const graphBox = $('search-graph'), wikiBox = $('search-wiki');
  graphBox.classList.add('hidden'); wikiBox.classList.add('hidden');
  if (!fusion) {
    const v = routes.vector || {};
    if (v.status === 'ok') {
      $('search-routes').innerHTML = uiState('empty', t('仅向量检索已开启'),
        t('从原文分块里找证据；打开图谱检索或 LLM Wiki 后，这里显示每一路的状态、图谱线索与 Wiki 证据。'), null, true);
    } else {
      $('search-routes').innerHTML = uiState('error', t('检索结果为空'),
        t('状态：{status}。空召回会在问答页触发降级，拒答不编造。', { status: ROUTE_STATUS[v.status] || v.status || '—' }));
    }
    return;
  }
  // 路名整词进字典：不能写成 t('向量') + '检索'，英文模式下会拼出「Vector检索」这种中英混排
  const rows = Object.keys(routes).map(k =>
    `<div class="kv-line"><span>${esc(t(ROUTE_LABEL[k] + '检索'))}</span><b class="small">${routeStatusText(k, routes[k])}</b></div>`).join('');
  $('search-routes').innerHTML = rows +
    `<div class="kv-line"><span>${esc(t('融合'))}</span><b class="small">${esc(t('{n} 条被多路同时命中（排在最前）· 候选池 {m}', { n: fusion.multi_hit_count, m: fusion.pool }))}</b></div>`;
  const sg = routes.graph && routes.graph.subgraph;
  if (sg && sg.nodes.length) {
    graphBox.classList.remove('hidden');
    graphBox.innerHTML = '<div class="section-title">' + esc(t('图谱线索（术语 → 分块）')) + '</div>' + graphSvg(sg);
  }
  const pages = (routes.wiki && routes.wiki.pages) || [];
  if (pages.length) {
    wikiBox.classList.remove('hidden');
    wikiBox.innerHTML = '<div class="section-title">' + esc(t('Wiki 证据（命中的页面 → 结论 → 原文分块）')) + '</div>' +
      pages.map(p => `<div class="kv-line"><span>${esc(p.section)}</span><b>${esc(p.title)}</b></div>
        <div class="small muted" style="margin:-4px 0 6px">${esc(p.excerpt || '')}</div>`).join('');
  }
}

/* ---------- 任务中心（全局队列聚合 /api/system/queue + 自己的文档状态 /api/docs） ----------
 * 队列真值取自 documents.status（queued/analyzing），不是内存队列，进程重启后可重建。
 * 隐私边界：普通用户 scope=aggregate，只拿部门 + 用户短码 + 计数；
 *           文件名 / 邮箱 / 完整用户名仅 admin（scope=full, details[]）可见。
 * 不再依赖 /api/system/busy 的 filename（该接口已对普通用户裁剪 active/queued）。 */
async function loadTasks() {
  if (S._tasksLoading) return;       // 10s 慢轮询与手动点击可能重叠，禁止并发重入
  S._tasksLoading = true;
  const statsEl = $('task-stats'), queueEl = $('task-queue');
  if (!statsEl.dataset.ready) {
    statsEl.innerHTML = uiState('loading', '', '', '', true);
    queueEl.innerHTML = uiState('loading', '', '', '', true);
  }
  try {
    const [q, docs] = await Promise.all([api('/api/system/queue'), api('/api/docs')]);
    // 有积压时回到 2.5s 快轮询，空闲时降到 10s，减少任务页对两个接口的空转请求。
    S._tasksFast = ((q.total_pending || 0) > 0 || (q.active_count || 0) > 0
      || (q.queue_count || 0) > 0);
    const isAdmin = adminView();

    // 1) 顶部口径条：排队 / 分析中来自队列真值，已就绪 / 失败来自自己的 documents.status
    const ready = docs.filter(d => d.status === 'ready').length;
    const error = docs.filter(d => d.status === 'error').length;
    const statItems = [
      ['排队中', q.queue_count, '超出并发闸'],
      ['分析中', q.active_count, '并发上限 2'],
      ['已就绪', ready, '自己的文档'],
      ['失败', error, '自己的文档'],
    ];
    statsEl.innerHTML = statItems.map(([label, value, hint]) =>
      `<div class="meta-item"><span>${esc(t(label))}</span><b>${value == null ? '—' : value}</b><span class="muted small">${esc(t(hint))}</span></div>`).join('');
    statsEl.dataset.ready = '1';

    // 2) 当前队列：状态 + 后端 message + note；绝不渲染 busy.active/queued 的文件名
    if ((q.total_pending || 0) > 0) {
      queueEl.innerHTML = `
        <div class="kv-line"><span>${esc(t('状态'))}</span><b>${esc(q.busy ? t('繁忙') : t('空闲'))}</b></div>
        <div class="kv-line"><span>${esc(t('积压合计'))}</span><b>${q.total_pending}（${esc(t('处理'))} ${q.active_count} · ${esc(t('排队'))} ${q.queue_count}）</b></div>
        <p class="note">${esc(q.message || '')}${q.note ? '<br/>' + esc(q.note) : ''}</p>`;
    } else {
      queueEl.innerHTML = uiState('empty', t('系统空闲，可即时分析'), q.note || '', '', true);
    }

    // 3) 按用户积压（后端已按 total 降序）
    const bu = q.by_user || [];
    $('task-by-user').innerHTML = bu.length
      ? '<table class="table"><thead><tr>' +
        [t('部门'), t('用户'), t('处理中'), t('排队'), t('合计')].map(h => `<th>${esc(h)}</th>`).join('') +
        '</tr></thead><tbody>' +
        bu.map(x => `<tr><td>${esc(x.department)}</td><td><b>${esc(x.username)}</b><div class="small muted">${esc(x.user_id_short)}</div></td><td>${x.active}</td><td>${x.queued}</td><td><b>${x.total}</b></td></tr>`).join('') +
        '</tbody></table><p class="note" style="margin-top:10px">' +
        (isAdmin ? t('管理员可见完整用户名与文件名明细。') : t('普通用户只看到部门与用户短码，文件名 / 邮箱不可见。')) + '</p>'
      : uiState('empty', t('暂无积压任务'), '', '', true);

    // 4) 按部门：仅管理员区块
    const bd = q.by_department || [];
    if (isAdmin && bd.length) {
      $('task-by-dept-card').classList.remove('hidden');
      $('task-by-dept').innerHTML = '<table class="table"><thead><tr>' +
        [t('部门'), t('处理中'), t('排队'), t('合计')].map(h => `<th>${esc(h)}</th>`).join('') +
        '</tr></thead><tbody>' +
        bd.map(x => `<tr><td>${esc(x.department)}</td><td>${x.active}</td><td>${x.queued}</td><td><b>${x.total}</b></td></tr>`).join('') +
        '</tbody></table>';
    } else {
      $('task-by-dept-card').classList.add('hidden');
      $('task-by-dept').innerHTML = '';
    }

    // 5) 文件名明细：仅 admin（scope=full）且有明细时渲染；普通用户不渲染
    const det = q.details || [];
    if (q.scope === 'full' && det.length) {
      $('task-details-card').classList.remove('hidden');
      $('task-details').innerHTML = '<table class="table"><thead><tr>' +
        [t('文档'), t('状态'), t('大小'), t('提交时间'), t('部门'), t('用户')].map(h => `<th>${esc(h)}</th>`).join('') +
        '</tr></thead><tbody>' +
        det.map(d => {
          const [c, l] = DOC_BADGE[d.status] || ['badge-gray', d.status];
          return `<tr><td>${esc(d.filename)}</td><td><span class="badge ${c}">${l}</span></td>` +
            `<td class="small muted">${fmtSize(d.size_bytes || 0)}</td><td class="small muted">${esc(fmtTime(d.created_at))}</td>` +
            `<td>${esc(d.department)}</td><td>${esc(d.username)}</td></tr>`;
        }).join('') + '</tbody></table>';
    } else {
      $('task-details-card').classList.add('hidden');
      $('task-details').innerHTML = '';
    }

    // 6) 最近文档状态（/api/docs 只含自己的文档，保持不变）
    const recent = docs.slice(0, 8);
    $('task-docs').innerHTML = recent.length
      ? '<table class="table"><thead><tr>' +
        [t('文档'), t('状态'), t('分块'), t('说明 / 时间')].map(h => `<th>${esc(h)}</th>`).join('') +
        '</tr></thead><tbody>' +
        recent.map(d => {
          const [c, l] = DOC_BADGE[d.status] || ['badge-gray', d.status];
          return `<tr><td>${esc(d.filename)}</td><td><span class="badge ${c}">${l}</span></td><td>${d.chunk_count}</td><td class="small">${esc(d.error_msg || fmtTime(d.updated_at))}</td></tr>`;
        }).join('') + '</tbody></table>'
      : uiState('empty', t('暂无文档'), t('去「文档管理」上传。'), '', true);
  } catch (e) {
    safeToast(e);
    queueEl.innerHTML = uiState('error', t('队列读取失败'), e.message,
      `<button class="btn btn-sm" onclick="loadTasks()">${esc(t('重试'))}</button>`, true);
  } finally {
    S._tasksLoading = false;
    S._tasksAt = Date.now();
  }
}

/* ---------- 评测中心 ---------- */
async function loadEval() {
  const box = $('eval-objects');
  box.innerHTML = uiState('loading', '', '', '', true);
  let r;
  try {
    r = await api('/api/eval/objects');
  } catch (e) {
    safeToast(e);
    box.innerHTML = uiState('error', t('对象清单读取失败'), e.message,
      `<button class="btn btn-sm" onclick="loadEval()">${esc(t('重试'))}</button>`, true);
    return;
  }
  const isAdmin = adminView();
  const objects = r.objects || [];

  $('eval-banner').innerHTML = `<div class="banner banner-note">${esc(t('档位 offline_placeholder · 质量结论 NOT_COMPARABLE · comparable=false · 真实 API 字段仍 __TBC__'))}</div>`;
  const statItems = [
    ['版本化对象', r.count == null ? '—' : r.count, t('注册表') + ' ' + esc(r.registry_id || '—') + '@' + esc(r.registry_version || '—')],
    ['可比性', r.comparable === false ? 'NOT_COMPARABLE' : '—', r.quality_verdict || '—'],
    ['质量基线', '未冻结', '占位结果不写基线'],
  ];
  $('eval-stats').innerHTML = statItems.map(([label, value, hint]) =>
    `<div class="meta-item"><span>${esc(t(label))}</span><b>${esc(String(value))}</b><span class="muted small">${hint}</span></div>`).join('');

  if (isAdmin) {
    try {
      const c = await api('/api/admin/completion');
      $('eval-stats').innerHTML += `<div class="meta-item"><span>${esc(t('评测完成率'))}</span><b>${(c.overall.completion_rate * 100).toFixed(1)}%</b><span class="muted small">${c.overall.completed_total} / ${c.overall.target_total} ${esc(t('样本'))}</span></div>`;
    } catch (_) { /* 完成度拿不到不阻塞清单 */ }
  }

  if (!objects.length) {
    box.innerHTML = uiState('empty', t('注册表暂无对象'), r.note || '', '', true);
  } else {
    const head = ['#', '对象 ID', '类型', '版本', '状态', '可比性', '文件'];
    box.innerHTML = '<table class="table"><thead><tr>' +
      head.map(h => `<th>${esc(t(h))}</th>`).join('') + '</tr></thead><tbody>' +
      objects.map((o, i) => {
        const cmpFalse = (o.comparable === false) || (r.comparable === false);
        const cmpBadge = cmpFalse ? `<span class="badge badge-red" title="NOT_COMPARABLE">${esc(t('不可比'))}</span>` : uiBadge(t('可比'), 'green');
        const status = o.status ? uiBadge(t(o.status), 'gray') : '—';
        return `<tr>
          <td>${i + 1}</td>
          <td><b>${esc(o.object_id)}</b></td>
          <td>${esc(o.object_type)}</td>
          <td><span class="mono">${esc(o.version)}</span></td>
          <td>${status}</td>
          <td>${cmpBadge}</td>
          <td class="small truncate">${esc(o.file || '—')}</td></tr>`;
      }).join('') + '</tbody></table>';
  }
  $('eval-note').innerHTML = `<b>${esc(t('口径边界：'))}</b>${esc(r.note || '')} ${esc(t('占位档不可作为质量基线，禁止据此冻结阈值；评测 CI 闸门只落地了 badcase 数据侧，闸门接 CI 仍未做。'))}`;
}

/* ---------- 审计日志（仅 admin） ---------- */
const ACT_LABEL = {
  login: '登录', register: '注册', upload: '上传', delete: '删除',
  chat: '问答', search: '检索调试', badcase: 'badcase', export: '导出',
};
const AUDIT_PAGE = 20;
let AUDIT_ROWS = [];
let AUDIT_PAGE_NO = 1;

function resetAuditFilter() {
  ['a-action', 'a-actor', 'a-start', 'a-end'].forEach(id => $(id).value = '');
  AUDIT_PAGE_NO = 1;
  loadAudit();
}

async function loadAudit() {
  if (!adminView()) return;
  $('audit-table').innerHTML = uiState('loading', '正在读取审计台账…', '', '', true);
  $('audit-pager').innerHTML = '';
  $('audit-count').textContent = '…';
  const p = new URLSearchParams();
  if ($('a-action').value) p.set('action', $('a-action').value);
  if ($('a-actor').value.trim()) p.set('actor', $('a-actor').value.trim());
  try {
    const rows = await api('/api/admin/audit?' + p.toString());
    // 后端未提供 start/end：时间窗在前端按落库日期裁剪
    const s = $('a-start').value, e = $('a-end').value;
    AUDIT_ROWS = rows.filter(x => {
      const t = (x.created_at || '').slice(0, 10);
      if (s && t < s) return false;
      if (e && t > e) return false;
      return true;
    });
    AUDIT_PAGE_NO = 1;
    renderAudit();
  } catch (e) {
    if (e.message === 'unauthorized') return;
    $('audit-count').textContent = '—';
    $('audit-table').innerHTML = uiState('error', '读取审计台账失败', e.message, '<button class="btn btn-sm" onclick="loadAudit()">重试</button>', true);
  }
}
function renderAudit() {
  const total = AUDIT_ROWS.length;
  $('audit-count').textContent = t('共 {n} 条', { n: total });
  if (!total) {
    $('audit-table').innerHTML = uiState('empty', '还没有审计事件', '做一次受审计的操作（登录、上传、问答、标记 badcase、导出）就会在这里出现。', '', true);
    $('audit-pager').innerHTML = '';
    return;
  }
  const shown = AUDIT_ROWS.slice(0, AUDIT_PAGE_NO * AUDIT_PAGE);
  const body = shown.map(x => {
    const roleBadge = x.role === 'admin' ? 'badge-purple' : 'badge-gray';
    return `<tr>
      <td class="small" style="font-family:ui-monospace,monospace">${esc(fmtTime(x.created_at))}</td>
      <td><b>${esc(x.actor)}</b></td>
      <td><span class="badge ${roleBadge}">${esc(x.role)}</span></td>
      <td><b>${esc(ACT_LABEL[x.action] || x.action)}</b></td>
      <td class="small">${esc(x.target || '—')}</td>
      <td class="small">${esc(x.detail || '—')}</td>
    </tr>`;
  }).join('');
  $('audit-table').innerHTML = `<table class="table"><thead><tr><th>时间</th><th>操作人</th><th>角色</th><th>动作</th><th>对象</th><th>结果 / 详情</th></tr></thead><tbody>${body}</tbody></table>`;
  const more = total > shown.length;
  $('audit-pager').innerHTML = more
    ? `<button class="btn btn-sm" onclick="auditMore()">${t('加载更多（已显示 {a} / {b}）', { a: shown.length, b: total })}</button>`
    : `<span class="muted small">${t('已显示全部 {n} 条', { n: total })}</span>`;
}
function auditMore() { AUDIT_PAGE_NO += 1; renderAudit(); }

/* ---------- 系统设置与边界 ---------- */
const SYS_BOUNDARY = [
  { cap: '状态真值', here: 'PostgreSQL 16 + pgvector：documents / chunk_embeddings / audit_logs / runtime_state 全部落库', prod: 'PostgreSQL：ingest_jobs、审计台账；向量另上 Milvus 集群', link: ['docs', '文档管理'] },
  { cap: '任务投递', here: '进程内信号量 + 2.5s 轮询；队列真值取自 documents.status，重启后可重建', prod: 'Celery + Redis broker → v0.2 RabbitMQ；页级 chord 与 SSE 权威快照', link: ['tasks', '任务中心'] },
  { cap: '限流', here: '进程内窗口（内存 deque），Redis 不可用时的降级实现', prod: 'Redis zset 滑动窗口；生产建议 Redis Cluster / 网关层令牌桶 + 全局限流', link: ['evaltest', '评估测试 · 限流与插件'] },
  { cap: '检索', here: '词法门禁 + 本地 / 云端 bge-m3 向量排序（可切离线词法），未接重排', prod: 'PG 全文 + Milvus 向量 + RRF 融合 + 权限双过滤，P0 才加 Rerank', link: ['search', '检索调试'] },
  { cap: '生成', here: '外部 DeepSeek / 本地 LM Studio / 离线占位（可切），离线档不外发请求', prod: '外部 DeepSeek SSE 流式接口', link: ['settings', '模型设置'] },
  { cap: '实时进度', here: '2.5s 轮询 + SSE 心跳', prod: 'Redis pub/sub + SSE 权威快照', link: ['tasks', '任务中心'] },
  { cap: '缓存', here: 'L1 内存 LRU + L2 PostgreSQL，版本感知懒失效', prod: 'L2 + Redis 实时通道；严禁 FLUSHALL', link: ['runtime', '缓存与恢复'] },
  { cap: '前端', here: '无构建静态页（原生 JS）', prod: 'React + Vite', link: [] },
];

function renderBoundaryRows() {
  $('sys-boundary-rows').innerHTML = SYS_BOUNDARY.map(r => `
    <tr>
      <td><b>${esc(r.cap)}</b></td>
      <td class="small">${esc(r.here)}</td>
      <td class="small">${esc(r.prod)}</td>
      <td class="small">${r.link.length ? `<button class="btn btn-sm sys-link" onclick="switchView('${r.link[0]}')">${esc(r.link[1])}</button>` : '<span class="muted">—</span>'}</td>
    </tr>`).join('');
}

async function loadSystem() {
  const isAdmin = adminView();
  $('sys-me').innerHTML = `
    <div class="kv-line"><span>账号</span><b>${esc(S.user.username)}</b></div>
    <div class="kv-line"><span>角色</span><b>${esc(S.user.role)}</b></div>
    <div class="kv-line"><span>${esc(t('可见入口'))}</span><b>${esc(t(isAdmin ? '全部 {n} 项' : '{n} 项（无管理后台 / 审计日志 / 模型设置）', { n: isAdmin ? VIEWS.length : 8 }))}</b></div>
    <div class="state-block compact"><div class="st-ico">!</div><div class="st-text">
      <div class="st-title">${t('权限判定边界')}</div>
      <div class="st-desc">${t('生产骨架把权限判定收敛到 decide() 一个纯函数；本切片是 admin 门禁 + owner 过滤。')} ${t('逐行 / 逐段落 ACL 与多租户行级权限')} <b>${t('只预留架构，未实现')}。</b></div>
    </div></div>`;
  try {
    const b = await api('/api/system/busy');
    $('sys-live').innerHTML = `
      <div class="kv-line"><span>连接</span><b style="color:var(--success)">正常</b></div>
      <div class="kv-line"><span>分析队列</span><b>${b.busy ? '处理 ' + b.active_count + ' / 排队 ' + b.queue_count : '空闲'}</b></div>
      <div class="kv-line"><span>真值存储</span><b>PostgreSQL 16 + pgvector</b></div>
      <div class="kv-line"><span>外部依赖</span><b>可离线；可选外部 DeepSeek / 本地 LM Studio</b></div>
      <div class="kv-line"><span>断线恢复</span><b>2.5s 探测 + 自动刷新</b></div>`;
  } catch (_) {
    $('sys-live').innerHTML = uiState('error', '后端不可达', '顶部横幅正在自动重连。', '', true);
  }
  renderBoundaryRows();
  $('sys-users-badge').innerHTML = isAdmin ? '' : uiBadge('仅管理员', 'purple');
  if (!isAdmin) {
    $('sys-users').innerHTML = uiState('empty', '成员列表仅管理员可见', '普通用户调用 /api/admin/users 同样返回 403。', '', true);
    return;
  }
  try {
    const rows = await api('/api/admin/users');
    $('sys-users').innerHTML = '<table class="table"><thead><tr><th>账号</th><th>角色</th><th>文档数</th><th>badcase 数</th><th>注册时间</th></tr></thead><tbody>' +
      rows.map(x => `<tr><td><b>${esc(x.username)}</b><div class="small muted">${esc(x.email || '—')}</div></td><td><span class="badge ${x.role === 'admin' ? 'badge-purple' : 'badge-gray'}">${esc(x.role)}</span></td><td>${x.doc_count}</td><td>${x.badcase_count}</td><td class="small">${esc(fmtTime(x.created_at))}</td></tr>`).join('') +
      '</tbody></table>';
  } catch (e) { safeToast(e); }
  $('sys-tier').innerHTML = `
    <div class="kv-line"><span>A 档（当前）</span><b>离线可跑、闭环可演示、降级可见</b></div>
    <div class="kv-line"><span>B 档（增强演示）</span><b>真实 embedding / 中文分词 / Rerank / 压测 / 越权用例 / trace 全链路</b></div>
    <div class="kv-line"><span>C 档（团队质量工作）</span><b>容灾演练、容量基线、审计留存合规、监控告警、灰度回滚</b></div>
    <p class="note"><b>明确不做：</b>真实 API 上线口径、UI 框架迁移、多租户行级权限、压测、质量基线、物理隔离。</p>`;
}

/* ---------- 模型设置（仅 admin） ---------- */
async function loadSettings() {
  if (!adminView()) return;
  try {
    const r = await api('/api/settings');
    S.settings = r;
    const c = r.config;
    $('st-llm-provider').value = c.llm_provider;
    $('st-llm-thinking').value = c.llm_thinking || 'disabled';
    $('st-deepseek-base').value = c.deepseek_base_url || '';
    $('st-deepseek-model').value = c.deepseek_model || '';
    $('st-local-llm-base').value = c.local_llm_base_url;
    $('st-local-emb-base').value = c.local_embedding_base_url;
    $('st-external-emb-base').value = c.external_embedding_base_url;
    $('st-external-emb-model').value = c.external_embedding_model;
    $('st-external-rerank-base').value = c.external_rerank_base_url;
    $('st-external-rerank-model').value = c.external_rerank_model;
    const ds = r.deepseek || {};
    $('st-deepseek-state').textContent = ds.configured ? '密钥已配置' : '未配置密钥，请求会降级为离线占位';
    $('st-deepseek-state').style.color = ds.configured ? 'var(--success)' : 'var(--danger)';
    $('st-emb-provider').value = c.embedding_provider;
    $('st-rerank-provider').value = c.rerank_provider;
    fillModelSelect('st-local-llm-model', r.local.models, c.local_llm_model);
    fillModelSelect('st-local-emb-model', r.local.models, c.local_embedding_model);
    // 三路取证开关
    $('st-route-vector').value = c.rag_route_vector || 'on';
    $('st-route-graph').value = c.rag_route_graph || 'off';
    $('st-route-wiki').value = c.rag_route_wiki || 'off';
    $('st-graph-hops').value = c.rag_graph_hops || '2';
    $('st-graph-cypher').value = c.rag_graph_cypher || 'template';
    $('st-graph-extractor').value = c.rag_graph_extractor || 'offline';
    $('st-wiki-scenario').value = c.wiki_scenario || '';
    $('st-wiki-stale').value = c.wiki_stale_ratio_max || '0.1';
    onLlmProviderChange(); onEmbProviderChange(); onRerankProviderChange(); onRouteChange();
    renderRouteChips();
    loadRouteStatus();
    loadProfiles();
    const routesOn = Object.keys(ROUTE_KEYS).filter(k => c[ROUTE_KEYS[k]] === 'on').map(k => t(ROUTE_LABEL[k])).join(' + ');
    const okColor = r.local.reachable ? 'var(--success)' : 'var(--danger)';
    const extEmb = r.external_embedding || {};
    const extColor = extEmb.configured ? 'var(--success)' : 'var(--danger)';
    $('st-effective').innerHTML =
      `LLM：<b>${esc(r.effective.llm)}</b>（${esc(r.effective.llm_provider)}） · ` +
      `推理：<b>${esc(r.effective.thinking || '—')}</b> · ` +
      `向量：<b>${esc(r.effective.embedding)}</b> · 重排：<b>${esc(r.effective.rerank)}</b><br/>` +
      `检索路由：<b>${esc(routesOn)}</b> · ` +
      `硅基流动密钥：<b style="color:${extColor}">${extEmb.configured ? '已配置（嵌入 + 重排共用）' : '未配置'}</b>` +
      ` · ${esc(t('本地 LM Studio'))}：<b style="color:${okColor}">${esc(t(r.local.reachable ? '可达' : '不可达'))}</b>` +
      esc(t('（{n} 个模型）', { n: r.local.models.length }));
    $('st-llm-result').innerHTML = ''; $('st-emb-result').innerHTML = ''; $('st-rerank-result').innerHTML = '';
  } catch (e) { safeToast(e); }
}
/* 检索策略档案：四档参数 + 版本，设置页要把「这套模型用哪套参数」摊开 */
async function loadProfiles() {
  const box = $('st-profiles'); if (!box) return;
  try {
    const p = await api('/api/settings/profiles');
    S.profiles = p;
    const sel = $('st-retrieval-profile');
    if (sel) sel.value = p.forced || 'auto';
    box.innerHTML = p.items.map(it => `
      <div class="profile-card ${it.active ? 'is-active' : ''}">
        <div class="pc-head"><b>${esc(it.label)}</b>${it.active ? '<span class="badge badge-green">当前生效</span>' : ''}</div>
        <div class="pc-code">${esc(it.params_version)}</div>
        <div class="pc-params">top_k ${esc(String(it.top_k))} · 重排候选 ${esc(String(it.rerank_depth))} · 上下文 ${esc(String(it.ctx_total_chars))} 字符 · 生成上限 ${esc(String(it.max_tokens))} token · 温度 ${esc(String(it.temperature == null ? '—' : it.temperature))}</div>
        <div class="pc-params">问句改写 ${it.rewrite === 'on' ? '开' : '关'} · 图谱 ${esc(String(it.graph_hops))} 跳 · 提示词 <code>${esc(it.prompt_key)}@v${esc(String(it.prompt_version == null ? '—' : it.prompt_version))}</code></div>
        <div class="pc-why">${esc(it.why)}</div>
      </div>`).join('');
    const rule = $('st-rerank-rule');
    if (rule && p.rerank_rule) rule.textContent = p.rerank_rule;
  } catch (e) {
    box.innerHTML = `<div class="muted small">读取失败：${esc(e.message)}</div>`;
  }
}
function fillModelSelect(id, models, current) {  const sel = $(id); if (!sel) return;
  const list = Array.from(new Set([...(models || []), ...(current ? [current] : [])]));
  sel.innerHTML = list.length
    ? list.map(m => `<option value="${esc(m)}">${esc(m)}</option>`).join('')
    : `<option value="">（未检测到本地模型）</option>`;
  if (current) sel.value = current;
}
function onLlmProviderChange() {
  const v = $('st-llm-provider').value;
  $('st-deepseek-box').classList.toggle('hidden', v !== 'deepseek');
  $('st-local-llm-box').classList.toggle('hidden', v !== 'local');
  $('st-offline-note').style.display = v === 'offline' ? '' : 'none';
  const think = $('st-llm-thinking');
  if (think) {
    // DeepSeek 官方固定低思考；只有内网/离线渠道才允许改档。
    think.disabled = v === 'deepseek';
    if (v === 'deepseek') think.value = 'disabled';
  }
}
function onEmbProviderChange() {
  const v = $('st-emb-provider').value;
  $('st-local-emb-box').classList.toggle('hidden', v !== 'local');
  $('st-external-emb-box').classList.toggle('hidden', v !== 'external');
}
function onRerankProviderChange() {
  const v = $('st-rerank-provider').value;
  $('st-external-rerank-box').classList.toggle('hidden', v !== 'external');
  $('st-llm-rerank-box').classList.toggle('hidden', v !== 'llm');
}
async function testProvider(target) {
  const map = { llm: ['st-llm-result', 'st-llm-test'], embedding: ['st-emb-result', 'st-emb-test'], rerank: ['st-rerank-result', 'st-rerank-test'] };
  const [resId, btnId] = map[target] || [];
  const el = $(resId), btn = $(btnId);
  if (btn) btn.disabled = true;
  if (el) el.innerHTML = uiBadge(t('测试中…'), 'gray');
  try {
    const r = await api('/api/settings/test', { method: 'POST', body: JSON.stringify({ target }) });
    if (el) el.innerHTML = r.ok ? uiBadge('✓ ' + r.message, 'green') : uiBadge('✗ ' + r.message, 'red');
  } catch (e) { if (el) el.innerHTML = uiBadge(t('测试失败：') + e.message, 'red'); }
  finally { if (btn) btn.disabled = false; }
}
async function saveSettings() {
  const patch = {
    llm_provider: $('st-llm-provider').value,
    retrieval_profile: ($('st-retrieval-profile') || {}).value || 'auto',
    llm_thinking: $('st-llm-thinking').value,
    deepseek_base_url: $('st-deepseek-base').value.trim(),
    deepseek_model: $('st-deepseek-model').value.trim(),
    local_llm_base_url: $('st-local-llm-base').value.trim(),
    local_llm_model: $('st-local-llm-model').value.trim(),
    embedding_provider: $('st-emb-provider').value,
    local_embedding_base_url: $('st-local-emb-base').value.trim(),
    local_embedding_model: $('st-local-emb-model').value.trim(),
    external_embedding_base_url: $('st-external-emb-base').value.trim(),
    external_embedding_model: $('st-external-emb-model').value.trim(),
    rerank_provider: $('st-rerank-provider').value,
    external_rerank_base_url: $('st-external-rerank-base').value.trim(),
    external_rerank_model: $('st-external-rerank-model').value.trim(),
    rag_route_vector: $('st-route-vector').value,
    rag_route_graph: $('st-route-graph').value,
    rag_route_wiki: $('st-route-wiki').value,
    rag_graph_hops: $('st-graph-hops').value,
    rag_graph_cypher: $('st-graph-cypher').value,
    rag_graph_extractor: $('st-graph-extractor').value,
    wiki_scenario: $('st-wiki-scenario').value.trim(),
    wiki_stale_ratio_max: $('st-wiki-stale').value.trim(),
  };
  const btn = $('st-save-btn');
  if (btn) { btn.disabled = true; btn.textContent = t('保存中…'); }
  try {
    await api('/api/settings', { method: 'PUT', body: JSON.stringify({ patch }) });
    toast(t('设置已保存，已即时生效'), 'ok');
    await loadSettings();
  } catch (e) { safeToast(e); }
  finally { if (btn) { btn.disabled = false; btn.textContent = t('保存设置'); } }
}

/* ---------- 三路取证的开关与构建动作（仅 admin） ---------- */
const ROUTE_KEYS = { vector: 'rag_route_vector', graph: 'rag_route_graph', wiki: 'rag_route_wiki' };
let routePollTimer = null;

const ROUTE_CHIP_META = {
  vector: { label: '向量检索', tone: 'green', note: '已接入' },
  graph:  { label: '图谱检索', tone: 'amber', note: '演示级 · 依赖 Neo4j' },
  wiki:   { label: 'LLM Wiki', tone: 'amber', note: '演示级 · 门禁 + 后台构建' },
};
function renderRouteChips() {
  const box = $('route-chips'); if (!box) return;
  const vals = {
    vector: $('st-route-vector').value,
    graph: $('st-route-graph').value,
    wiki: $('st-route-wiki').value,
  };
  box.innerHTML = Object.keys(ROUTE_CHIP_META).map(k => {
    const m = ROUTE_CHIP_META[k];
    const on = vals[k] === 'on';
    return `<span class="chip${on ? ' active' : ''}">${esc(t(m.label))}${uiBadge(t(m.note), m.tone)}</span>`;
  }).join('');
}
function onRouteChange() {
  $('st-graph-box').classList.toggle('hidden', $('st-route-graph').value !== 'on');
  $('st-wiki-box').classList.toggle('hidden', $('st-route-wiki').value !== 'on');
  renderRouteChips();
}

function jobText(job, label) {
  if (!job || job.status === 'idle') return '';
  if (job.status === 'running') return job.progress ? t('{label}进行中（{p} 批）…', { label, p: job.progress }) : t('{label}进行中…', { label });
  if (job.status === 'failed') return t('{label}失败：{why}', { label, why: job.error || '' });
  const r = job.result || {};
  return job.name === 'wiki_build'
    ? t('{label}完成：{pages} 页 / {claims} 条结论', { label, pages: r.pages, claims: r.claims })
    : t('{label}完成：{n} 个术语', { label, n: r.entities });
}

// 任务在后台线程里跑，状态只存进程内存；页面每 3 秒轮询一次，直到没有进行中的任务
async function loadRouteStatus() {
  if (!adminView()) return;
  clearTimeout(routePollTimer);
  try {
    const r = await api('/api/kb/routes');
    S.routeStatus = r;
    const g = r.graph || {}, probe = g.probe || {}, cnt = (g.counts || {}).nodes || {}, rels = (g.counts || {}).rels || {};
    $('st-graph-status').innerHTML =
      `Neo4j：<b style="color:var(${probe.ok ? '--success' : '--danger'})">${probe.ok ? esc(t('可达')) : esc(t('不可用'))}</b>` +
      (probe.error ? ' · ' + esc(probe.error) : '') +
      (probe.ok ? ' · ' + esc(t('{terms} 个术语 · {chunks} 个分块 · {co} 条共现边', { terms: cnt.Entity || 0, chunks: cnt.Chunk || 0, co: rels.CO_MENTION || 0 })) : '');
    const w = r.wiki || {}, gate = w.gate || {}, checks = gate.checks || {};
    $('st-wiki-gate').innerHTML =
      `<div class="kv-line"><span>门禁</span><b style="color:var(${gate.allowed ? '--success' : '--warn'})">${gate.allowed ? esc(t('通过')) : esc(t('未通过'))}</b></div>` +
      ['scenario', 'sources', 'freshness'].map(k => `<div class="kv-line"><span>${esc(t(GATE_LABEL[k]))}</span><b class="small">${esc(t((checks[k] || {}).reason || '—'))}</b></div>`).join('') +
      (w.meta ? `<div class="kv-line"><span>上次构建</span><b class="small">${esc(w.meta.built_at)} · ${esc(t('{pages} 页 / {claims} 条结论', { pages: w.meta.pages, claims: w.meta.claims }))}</b></div>` : '');
    const jobs = r.jobs || {};
    $('st-graph-job').textContent = jobText(jobs.graph_sync, t('图谱同步'));
    $('st-wiki-job').textContent = jobText(jobs.wiki_build, t('Wiki 构建'));
    if (Object.values(jobs).some(j => j.status === 'running')) {
      routePollTimer = setTimeout(loadRouteStatus, 3000);
    }
  } catch (e) { /* 状态读不到不打断设置页；点构建按钮时会再报一次 */ }
}

async function syncGraph() {
  $('st-graph-job').textContent = t('提交中…');
  try {
    await api('/api/kb/graph/sync', { method: 'POST', body: JSON.stringify({}) });
    toast(t('图谱同步已开始在后台执行'), 'ok');
    loadRouteStatus();
  } catch (e) { $('st-graph-job').textContent = ''; safeToast(e); }
}

async function buildWiki() {
  $('st-wiki-job').textContent = t('提交中…');
  try {
    await api('/api/kb/wiki/build', { method: 'POST' });
    toast(t('Wiki 构建已开始在后台执行，通常需要几分钟'), 'ok');
    loadRouteStatus();
  } catch (e) { $('st-wiki-job').textContent = ''; safeToast(e); }
}

/* ================= 评估测试子页（可观测） ================= */
const ET_TABS = ['config', 'runs', 'metrics', 'gov'];
const ET_LOADED = {};
function switchEvalTab(tab) {
  if (!ET_TABS.includes(tab)) return;
  S.evalTab = tab;
  document.querySelectorAll('#et-tabs .sub-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  ET_TABS.forEach(x => $('et-' + x).classList.toggle('active', x === tab));
  loadEvalTest();
  if (window.applyI18n) applyI18n($('et-' + tab));
}
function loadEvalTest(force) {
  const map = {
    config: loadEtConfig,
    runs: () => { loadEtRuns(); loadEtLogs(); },
    metrics: () => { loadEtMetrics(); loadEtUsage(); },
    gov: () => { loadEtBudget(); loadEtGov(); },
  };
  const tab = ET_TABS.includes(S.evalTab) ? S.evalTab : 'config';
  // 分段懒加载：首次进入才拉该段接口，切回复用已有数据；页面头刷新（force）才重拉当前段
  if (force || !ET_LOADED[tab]) {
    const fn = map[tab];
    if (fn) fn();
    ET_LOADED[tab] = true;
  }
  const isAdmin = adminView();
  ['et-save', 'et-run', 'et-budget-save'].forEach(id => {
    if ($(id)) $(id).classList.toggle('hidden', !isAdmin);
  });
  $('et-banner').innerHTML = `<div class="banner banner-note">${esc(t(isAdmin
    ? '管理员：可修改评估配置、预算与限流规则，并发起离线评估运行。'
    : '只读视图：用量与日志按本人范围过滤；配置与预算仅管理员可改。'))}</div>`;
}
function etTh(key) { return `<th data-i18n="${esc(key)}">${esc(t(key))}</th>`; }
function etEmpty(key) { return uiState('empty', t(key), '', '', true); }

async function loadEtConfig() {
  try {
    const r = await api('/api/evaltest/config');
    const c = r.config || {}, o = r.options || {};
    const fill = (id, list, cur) => {
      const el = $(id); if (!el) return;
      el.innerHTML = list.map(v => `<option value="${esc(v)}">${esc(v)}</option>`).join('');
      if (cur && list.includes(cur)) el.value = cur;
    };
    fill('et-prompt', o.prompts || [], c.prompt_version);
    fill('et-params', o.params || [], c.params_id);
    fill('et-samples', o.samples || ['all'], c.samples);
    if ($('et-profile')) $('et-profile').value = c.profile || 'offline_placeholder';
    const rows = [
      [t('评估档位'), esc(c.profile || '—')], [t('提示词版本'), esc(c.prompt_version || '—')],
      [t('参数组'), esc(c.params_id || '—')], [t('样本范围'), esc(c.samples || '—')],
      [t('项目'), esc(c.project || 'default')], [t('部门'), esc(c.department || 'default')],
      [t('统计范围'), esc(t(r.is_admin ? '全局（admin）' : '仅本人数据'))],
    ];
    $('et-config-view').innerHTML = rows.map(([k, v]) => `<div class="kv-line"><span>${k}</span><b>${v}</b></div>`).join('');
    $('et-config-msg').textContent = t('只读事实源：evalbench/ 资产 + eval_configs 表');
  } catch (e) { safeToast(e); }
}
async function saveEvalConfig() {
  const patch = {
    profile: $('et-profile').value, prompt_version: $('et-prompt').value,
    params_id: $('et-params').value, samples: $('et-samples').value,
  };
  try {
    await api('/api/evaltest/config', { method: 'PUT', body: JSON.stringify({ patch }) });
    $('et-config-msg').textContent = t('配置项已保存');
    toast(t('配置项已保存'), 'ok');
    await loadEtConfig();
  } catch (e) { $('et-config-msg').textContent = t('配置保存失败：') + e.message; }
}
async function runEvalOnce() {
  try {
    const r = await api('/api/evaltest/run', { method: 'POST' });
    if (!r.ok) { toast(t('预算超限：新的付费调用已被拒绝'), 'err'); return; }
    toast(t('评估已完成（离线，comparable=false）') + ' · ' + r.run_id, 'ok');
    $('et-config-msg').textContent = `${r.run_id} · ${esc(r.branch)}/${esc(r.commit)} · ${r.n_records} records`;
    await Promise.all([loadEtRuns(), loadEtUsage(), loadEtLogs()]);
  } catch (e) { toast(t('评估运行失败：') + e.message, 'err'); }
}

async function loadEtRuns() {
  try {
    const r = await api('/api/evaltest/runs?limit=60');
    const runs = r.runs || [];
    $('et-runs-table').innerHTML = runs.length
      ? '<table class="table"><thead><tr>' +
        [etTh('运行 ID'), etTh('时间'), etTh('模型'), etTh('样本'), etTh('状态'), etTh('操作')].join('') +
        '</tr></thead><tbody>' + runs.map(x => {
          const k = storeModalData(x);
          const sc = x.status_counts || {};
          const ok = sc.ok != null ? sc.ok : x.n_records;
          return `<tr><td class="small mono">${esc(x.run_id)}</td>
            <td class="small">${esc(fmtTime(x.created_at))}</td>
            <td><span class="badge ${x.comparable ? 'badge-green' : 'badge-gray'}">${esc(x.mode)}</span></td>
            <td class="small">${esc(x.n_records)} · ${x.comparable ? 'comparable' : 'NOT_COMPARABLE'}</td>
            <td class="small">${esc(ok)} ok · ${esc(x.git_branch || '—')}/${esc(x.git_commit || '—')}</td>
            <td><button class="btn btn-sm" data-i18n="查看明细" onclick="openRunDetail('${k}')">${esc(t('查看明细'))}</button></td></tr>`;
        }).join('') + '</tbody></table>'
      : etEmpty('暂无运行记录');
    // 同步指标 / 日志的 run 下拉
    ['et-metric-run', 'et-log-run'].forEach(id => {
      const el = $(id); if (!el) return;
      const cur = el.value;
      el.innerHTML = '<option value="">' + esc(t('全部')) + '</option>' + runs.map(x =>
        `<option value="${esc(x.run_id)}">${esc(x.run_id)}</option>`).join('');
      if (cur) el.value = cur;
    });
  } catch (e) { safeToast(e); }
}
async function openRunDetail(key) {
  const x = takeModalData(key);
  if (!x) return;
  try {
    const [d, m, lg] = await Promise.all([
      api('/api/evaltest/runs/' + encodeURIComponent(x.run_id)),
      api('/api/evaltest/metrics?run_id=' + encodeURIComponent(x.run_id)),
      api('/api/evaltest/logs?run_id=' + encodeURIComponent(x.run_id) + '&limit=50'),
    ]);
    const s = d.summary || {};
    const groups = m.groups || [];
    const logs = lg.logs || [];
    const metricRows = groups.length
      ? '<table class="table"><thead><tr>' +
        [etTh('模型'), etTh('任务类别'), etTh('维度'), etTh('均值'), etTh('记录数')].join('') +
        '</tr></thead><tbody>' +
        groups.map(g => `<tr><td class="small">${esc(g.model)}</td><td>${esc(g.task_category)}</td><td>${esc(g.dimension)}</td><td><b>${Number(g.mean).toFixed(4)}</b></td><td class="small">${esc(g.n)}</td></tr>`).join('') +
        '</tbody></table>'
      : uiState('empty', t('该 run 暂无指标'), '', '', true);
    const logRows = logs.length
      ? '<table class="table"><thead><tr>' +
        [etTh('时间'), etTh('级别'), etTh('事件'), etTh('详情')].join('') +
        '</tr></thead><tbody>' +
        logs.map(l => `<tr><td class="log-time">${esc(fmtTime(l.ts))}</td><td><span class="badge ${l.level === 'ERROR' ? 'badge-red' : (l.level === 'WARN' ? 'badge-amber' : 'badge-blue')}">${esc(l.level)}</span></td><td class="small mono">${esc(l.event)}</td><td class="small">${esc(l.detail || '—')}</td></tr>`).join('') +
        '</tbody></table>'
      : uiState('empty', t('该 run 暂无日志'), '', '', true);
    openModal(`<h3>${esc(t('运行记录'))}</h3><div class="sub mono">${esc(d.run_id || x.run_id)}</div>
      <div class="stack">
        <div class="kv-line"><span>${esc(t('时间'))}</span><b>${esc(fmtTime(x.created_at))}</b></div>
        <div class="kv-line"><span>${esc(t('状态'))}</span><b>${esc(x.mode)} · ${x.comparable ? 'comparable' : 'NOT_COMPARABLE'}</b></div>
        <div class="kv-line"><span>${esc(t('样本'))}</span><b>${esc(d.n_records == null ? '—' : d.n_records)}</b></div>
        <div class="kv-line"><span>Git</span><b class="small mono">${esc(x.git_branch || '—')} / ${esc(x.git_commit || '—')}</b></div>
        <div class="kv-line"><span>${esc(t('主指标'))}</span><b class="small">${esc(JSON.stringify(s.status_counts || {}))}</b></div>
      </div>
      <div class="panel" style="margin-top:14px"><div class="panel-body">${metricRows}</div></div>
      <div class="panel" style="margin-top:14px"><div class="panel-body">${logRows}</div></div>
      <div class="actions"><button class="btn btn-primary" data-i18n="关闭" onclick="closeModal()">${esc(t('关闭'))}</button></div>`);
  } catch (e) { toast(e.message, 'err'); }
}

async function loadEtMetrics() {
  try {
    const rid = $('et-metric-run') ? $('et-metric-run').value : '';
    const model = $('et-metric-model') ? $('et-metric-model').value : '';
    const r = await api('/api/evaltest/metrics?run_id=' + encodeURIComponent(rid) +
      '&model=' + encodeURIComponent(model));
    const groups = r.groups || [];
    const models = Array.from(new Set(groups.map(g => g.model)));
    const sel = $('et-metric-model');
    if (sel) {
      const cur = sel.value;
      sel.innerHTML = '<option value="">' + esc(t('全部')) + '</option>' +
        models.map(m => `<option value="${esc(m)}">${esc(m)}</option>`).join('');
      if (cur && models.includes(cur)) sel.value = cur;
    }
    $('et-metrics-table').innerHTML = groups.length
      ? '<table class="table"><thead><tr>' +
        [etTh('模型'), etTh('任务类别'), etTh('维度'), etTh('均值'), etTh('记录数')].join('') +
        '</tr></thead><tbody>' + groups.map(g =>
          `<tr><td class="small">${esc(g.model)}</td><td>${esc(g.task_category)}</td>
           <td>${esc(g.dimension)}</td><td><b>${Number(g.mean).toFixed(4)}</b>
           <div class="progress-mini"><i style="width:${Math.min(100, g.mean * 100)}%"></i></div></td>
           <td class="small">${esc(g.n)}</td></tr>`).join('') + '</tbody></table>'
      : uiState('empty', t('暂无指标数据'), r.note || '', '', true);
  } catch (e) { safeToast(e); }
}

async function loadEtLogs() {
  try {
    const rid = $('et-log-run') ? $('et-log-run').value : '';
    const lv = $('et-log-level') ? $('et-log-level').value : '';
    const r = await api('/api/evaltest/logs?run_id=' + encodeURIComponent(rid) +
      '&level=' + encodeURIComponent(lv) + '&limit=200');
    const logs = r.logs || [];
    $('et-logs-table').innerHTML = logs.length
      ? '<table class="table"><thead><tr>' +
        [etTh('时间'), etTh('级别'), etTh('事件'), etTh('详情')].join('') +
        '</tr></thead><tbody>' + logs.map(x =>
          `<tr><td class="log-time">${esc(fmtTime(x.ts))}</td>
           <td><span class="badge ${x.level === 'ERROR' ? 'badge-red' : (x.level === 'WARN' ? 'badge-amber' : 'badge-blue')}">${esc(x.level)}</span></td>
           <td class="small mono">${esc(x.event)}</td>
           <td class="small">${esc(x.detail || '—')}</td></tr>`).join('') + '</tbody></table>'
      : etEmpty('暂无日志');
  } catch (e) { safeToast(e); }
}

async function loadEtUsage() {
  try {
    const dim = $('et-cost-dim') ? $('et-cost-dim').value : 'project';
    const u = await api('/api/evaltest/usage?dim=' + encodeURIComponent(dim));
    const rows = u.rows || [], t0 = u.totals || {};
    $('et-cost-summary').innerHTML =
      `<div class="kv-line"><span>${esc(t('调用次数'))}</span><b>${esc(t0.calls ?? 0)}</b></div>
       <div class="kv-line"><span>${esc(t('输入 token'))} / ${esc(t('输出 token'))}</span><b>${esc(t0.prompt_tokens ?? 0)} / ${esc(t0.completion_tokens ?? 0)}</b></div>
       <div class="kv-line"><span>${esc(t('总 token'))}</span><b>${esc(t0.total_tokens ?? 0)}</b></div>
       <div class="kv-line"><span>${esc(t('统计范围'))}</span><b>${esc(t(u.scope || '仅本人调用'))}</b></div>`;
    const max = Math.max(1, ...rows.map(x => x.cost_cny || 0));
    $('et-cost-rows').innerHTML = rows.length
      ? '<div class="cost-bar-row cost-head"><span>' + esc(t('按维度聚合')) + '</span><span>' +
        esc(t('成本（估算）')) + '</span><span>' + esc(t('调用次数')) + '</span><span>' +
        esc(t('总 token')) + '</span><span>' + esc(t('输入 token')) + '</span></div>' +
        rows.map(x => `<div class="cost-bar-row">
          <span class="truncate" title="${esc(x.key)}">${esc(x.key)}</span>
          <span><div class="cost-bar"><i style="width:${Math.round((x.cost_cny / max) * 100)}%"></i></div></span>
          <span class="mono">¥${Number(x.cost_cny).toFixed(4)}</span>
          <span>${esc(x.calls)}</span><span>${esc(x.total_tokens)}</span></div>`).join('')
      : uiState('empty', t('暂无用量数据'), '', '', true);
  } catch (e) { safeToast(e); }
}

async function loadEtBudget() {
  try {
    const b = await api('/api/evaltest/budget');
    $('et-budget-spend').textContent = '¥' + Number(b.spend_cny || 0).toFixed(4);
    $('et-budget-limit').textContent = Number(b.limit_cny || 0).toFixed(2);
    $('et-budget-rate').textContent = (Number(b.usage_rate || 0) * 100).toFixed(1) + '%';
    $('et-budget-left').textContent = '¥' + Number(b.remaining_cny || 0).toFixed(4);
    const track = $('et-budget-track');
    track.className = 'budget-track' + (b.exceeded ? ' over' : (b.usage_rate > 0.8 ? ' warn' : ''));
    track.querySelector('i').style.width = Math.min(100, Number(b.usage_rate || 0) * 100) + '%';
    if ($('et-budget-input') && document.activeElement !== $('et-budget-input')) {
      $('et-budget-input').value = b.limit_cny;
    }
    if ($('et-budget-policy')) $('et-budget-policy').value = b.policy || 'warn';
    $('et-budget-msg').textContent = b.exceeded
      ? t('预算超限：新的付费调用已被拒绝') + ' · policy=' + b.policy
      : t('超限处理') + ': ' + t('告警并拒绝新的付费调用（留痕）') + ' · policy=' + b.policy;
  } catch (e) { safeToast(e); }
}
/* 兼容旧调用名：预算段入口 */
async function loadEtCost() { loadEtBudget(); }

async function saveBudget() {
  const limit = Number($('et-budget-input').value);
  if (!isFinite(limit) || limit < 0) { toast(t('预算保存失败：') + 'invalid limit', 'err'); return; }
  const policy = $('et-budget-policy') ? $('et-budget-policy').value : 'warn';
  try {
    await api('/api/evaltest/budget', {
      method: 'PUT', body: JSON.stringify({ limit_cny: limit, policy }),
    });
    toast(t('预算已更新'), 'ok');
    await loadEtBudget();
  } catch (e) { toast(t('预算保存失败：') + e.message, 'err'); }
}

async function loadEtGov() {
  try {
    const [r, p] = await Promise.all([
      api('/api/evaltest/ratelimit'), api('/api/evaltest/plugins'),
    ]);
    const rules = r.rules || [], hits = r.hits || [];
    // 业务配额三维 + 历史维度别名 + IP 接入层防刷附加维度。
    // ip 不进 RATE_DIMENSIONS，仅作接入层防刷，不计入业务配额三维。
    const dimKey = { user: '用户', endpoint: '接口', model: '模型调用', ip: 'IP 出口',
                     department_id: '部门', project: '项目', call_type: '调用类型' };
    const hitCount = {};
    hits.forEach(h => { hitCount[h.dimension] = (hitCount[h.dimension] || 0) + 1; });
    $('et-rate-table').innerHTML = '<table class="table"><thead><tr>' +
      [etTh('配额维度'), etTh('限额'), etTh('窗口'), etTh('命中次数')].join('') +
      '</tr></thead><tbody>' + rules.map(x => {
        const ipTag = x.dimension === 'ip'
          ? ` <span class="badge badge-gray">${esc(t('接入层防刷，不计入业务配额三维'))}</span>` : '';
        return `<tr><td>${esc(t(dimKey[x.dimension] || x.dimension))}${ipTag}</td>
         <td class="mono">${esc(x.limit_count)}</td><td>${esc(x.window_s)} s</td>
         <td><span class="badge ${hitCount[x.dimension] ? 'badge-amber' : 'badge-green'}">${esc(hitCount[x.dimension] || 0)}</span></td></tr>`;
      }).join('') +
      '</tbody></table>';
    const stBadge = { '已落地': 'badge-green', '已落地（演示级）': 'badge-green',
      '演示级': 'badge-blue', '架构预留': 'badge-amber', '未做': 'badge-gray' };
    $('et-plugins').innerHTML = (p.plugins || []).map(x =>
      `<div class="plugin-card"><h5>${esc(x.name)}<span class="badge ${stBadge[x.status] || 'badge-gray'}">${esc(t(x.status))}</span></h5>
       <p><b>${esc(t('接入模块'))}：</b><span class="mono">${esc(x.module)}</span></p>
       <p><b>${esc(t('边界'))}：</b>${esc(x.boundary)}</p>
       <p><b>${esc(t('设计关注点'))}：</b>${esc(x.why)}</p></div>`).join('');
  } catch (e) { safeToast(e); }
}

/* ================= 解析实验室（可插拔三级策略） ================= */
let PS_STATUS = null;
const PARSE_LEVEL_FIT = {
  local: '纯文本 / Markdown / 带文本层 PDF',
  ocr_api: '扫描件、图片、复杂版面（需外接 OCR / 版面解析端点）',
  multimodal: '图片兜底、图文混排页面（多模态模型传图）',
};
const PARSE_CONTRACT_LABEL = {
  endpoint: '接入端点', auth: '鉴权', request_schema: '请求契约',
  response_schema: '响应契约', image_sources: '图片来源',
  quotas: '配额', error_codes: '错误码', model_version: '模型版本', pricing: '计价',
};

async function loadParsing() {
  try {
    const r = await api('/api/parse/status');
    PS_STATUS = r;
    const sel = $('ps-strategy');
    if (sel) {
      sel.innerHTML = (r.strategies || []).map(s =>
        `<option value="${esc(s.id)}">${esc(s.label)}</option>`).join('');
      sel.value = r.strategy;
    }
    $('ps-current-strategy').textContent = t('当前策略：{v}', { v: r.strategy || '—' });

    $('ps-levels').innerHTML = (r.levels || []).map(x => {
      const ok = !!x.available;
      const badge = ok ? uiBadge(t('可用'), 'green') : uiBadge(t('未接通'), 'red');
      const contract = x.contract || {};
      const tbc = Object.keys(contract).length > 0 &&
        Object.values(contract).every(v => String(v).includes('__TBC__'));
      const designBadge = (!ok && tbc) ? uiBadge(t('只设计'), 'gray') : '';
      const contractRows = Object.entries(contract).map(([k, v]) => {
        const val = String(v).includes('__TBC__') ? '<span class="muted">__TBC__</span>' : esc(v);
        const label = PARSE_CONTRACT_LABEL[k] || k;
        return `<div class="kv-line"><span>${esc(t(label))}</span><b class="small">${val}</b></div>`;
      }).join('');
      const reason = !ok && x.reason ? `<div class="doc-error-reason"><span>${esc(x.reason)}</span></div>` : '';
      return `<div class="parse-level-card">
        <div class="plc-head"><b>${esc(x.name)}</b>${badge}${designBadge}</div>
        <div class="kv-line"><span>${esc(t('引擎 / 来源'))}</span><b class="small">${esc(x.source || '—')}</b></div>
        <div class="kv-line"><span>${esc(t('适用文件（设计口径）'))}</span><b class="small">${esc(t(PARSE_LEVEL_FIT[x.level] || '—'))}</b></div>
        <div class="kv-line"><span>${esc(t('成本'))}</span><b class="small">${esc(x.cost || '—')}</b></div>
        ${reason}${contractRows}
      </div>`;
    }).join('');

    const th = r.thresholds || {}, bud = r.budget || {};
    $('ps-budget').innerHTML =
      `<div class="kv-line"><span>${esc(t('最贵链路占比上限'))}</span><b>${esc(String((bud.vision_escalation_ratio ?? 0.1) * 100) + '%')}</b></div>` +
      `<div class="kv-line"><span>${esc(t('单次任务最小名额'))}</span><b>${esc(String(bud.vision_min_slots ?? 1))} ${esc(t('页'))}</b></div>` +
      `<div class="kv-line"><span>${esc(t('质量门禁置信度阈值'))}</span><b>${esc(String(th.confidence_min ?? '—'))}</b></div>` +
      `<div class="kv-line"><span>${esc(t('OCR 字符阈值'))}</span><b>${esc(String(th.ocr_text_chars_min ?? '—'))}</b></div>` +
      `<p class="muted small" style="margin:10px 0 0">${esc(bud.meaning || '')}<br/>${esc(th.threshold_note || '')}</p>`;
    const vp = r.vision_models_probe || {};
    $('ps-vision').innerHTML =
      `<div class="kv-line"><span>${esc(t('探测端点'))}</span><b>${esc(vp.gateway || '—')}</b></div>` +
      `<div class="kv-line"><span>${esc(t('可用模型数'))}</span><b>${esc(String((vp.models || []).length))}</b></div>` +
      `<div class="kv-line"><span>${esc(t('视觉模型'))}</span><b style="color:var(${vp.has_vision ? '--success' : '--danger'})">${vp.has_vision ? ((vp.vision_capable || []).length + ' 个支持 image') : t('无')}</b></div>` +
      `<p class="muted small" style="margin:10px 0 0">${esc(vp.note || '')}</p>`;
  } catch (e) { safeToast(e); }
}

async function saveParsingStrategy() {
  const v = $('ps-strategy').value;
  try {
    const r = await api('/api/parse/strategy', { method: 'PUT', body: JSON.stringify({ strategy: v }) });
    $('ps-strategy-msg').textContent = '当前策略：' + r.strategy + '（' + r.effective + '）';
    toast(t('设置已保存，已即时生效'), 'ok');
    await loadParsing();
  } catch (e) { safeToast(e); }
}

async function runParsingProbe() {
  const f = $('ps-file').files[0];
  if (!f) { toast('请先选择文件', 'warn'); return; }
  const msg = $('ps-probe-msg');
  msg.textContent = '解析中…（本演示不会发起任何外部 OCR / 视觉请求）';
  try {
    const fd = new FormData(); fd.append('file', f);
    const r = await api('/api/parse/probe', { method: 'POST', body: fd });
    msg.textContent = `完成：${r.page_count} 页，策略 ${r.strategy}，总耗时 ${r.summary.total_latency_ms} ms`;
    renderParsingReport(r);
    await loadParsing();
  } catch (e) { msg.textContent = '解析失败：' + e.message; safeToast(e); }
}

function renderParsingReport(rep) {
  const s = rep.summary || {};
  const byLevel = Object.entries(s.by_level || {}).map(([k, v]) => `${k}: ${v}`).join(' · ');
  $('ps-summary').innerHTML =
    `<div class="kv-line"><span>文件 / 页数</span><b>${esc(rep.filename)} · ${rep.page_count} 页</b></div>` +
    `<div class="kv-line"><span>级别分布</span><b>${esc(byLevel || '—')}</b></div>` +
    `<div class="kv-line"><span>升级 / 预算拦截 / 降级</span><b>${s.upgrades || 0} / ${s.budget_blocked || 0} / ${s.degraded || 0}</b></div>` +
    `<div class="kv-line"><span>视觉预算用量</span><b>${rep.budget.used} / ${rep.budget.slots} 页</b></div>` +
    `<p class="muted small" style="margin:8px 0 0">${esc(rep.note || '')}</p>`;
  const rows = (rep.traces || []).map(t => {
    const notes = (t.notes || []).slice(0, 3).join('；');
    return `<tr><td>${t.page_no}</td><td><span class="badge ${t.level === 'local' ? 'badge-green' : t.level === 'multimodal' ? 'badge-purple' : 'badge-blue'}">${esc(t.level)}</span></td>` +
      `<td>${esc(String(t.confidence))}</td><td>${t.latency_ms} ms</td>` +
      `<td>${esc(t.upgraded_from || '—')}</td><td>${t.budget_blocked ? '是' : '—'}</td>` +
      `<td class="small">${esc(t.reason || '—')}</td><td class="small">${esc(t.degraded || '—')}</td>` +
      `<td class="small">${esc(notes || '—')}</td></tr>`;
  }).join('');
  $('ps-traces').innerHTML =
    `<table class="table"><thead><tr><th>页</th><th>级别</th><th>置信度</th><th>耗时</th><th>升级自</th><th>预算拦截</th><th>原因</th><th>降级</th><th>判定依据</th></tr></thead><tbody>${rows}</tbody></table>`;
  const first = (rep.results || [])[0];
  if (!first) { $('ps-preview').textContent = '无结果'; return; }
  const sig = first.signals || {};
  const bomBlocks = (first.blocks || []).filter(b => (b.facts || {}).table_type === 'bom');
  const bomHtml = bomBlocks.map((block, idx) => {
    const b = block.facts.bom || {};
    const cols = Object.entries(b.columns || {})
      .map(([k, v]) => `${k}=${v.label || v.index}`).join(' · ');
    const preview = (b.items || []).slice(0, 5).map(i => {
      const name = i.part_number || i.description || '未命名物料';
      const qty = `${i.quantity == null ? '?' : i.quantity}${i.unit || ''}`;
      return `${name} × ${qty}${i.level != null ? ` · L${i.level}` : ''}`;
    }).join('；');
    const failed = (b.checks || []).filter(c => !c.passed).map(c => c.name).join('、');
    return `<div class="kv-line"><span>BOM ${idx + 1} 物料行 / 置信度</span><b>${b.item_count || 0} 行 · ${b.confidence == null ? '—' : b.confidence}</b></div>` +
      `<div class="muted small" style="margin:2px 0 6px">列映射：${esc(cols || '—')}</div>` +
      `<div class="small" style="margin-bottom:8px">${esc(preview || '—')}</div>` +
      (failed ? `<div class="small" style="color:var(--danger)">专项检查未通过：${esc(failed)}</div>` : '');
  }).join('');
  $('ps-preview').innerHTML =
    `<div class="kv-line"><span>结构化块数 / 表格单元格</span><b>${(first.blocks || []).length} / ${sig.table_cells || 0}</b></div>` +
    `<div class="kv-line"><span>字符数 / 密度 / 置信度</span><b>${sig.text_chars || 0} / ${sig.text_density || 0} / ${sig.confidence || 0}</b></div>` +
    bomHtml +
    `<pre class="small" style="white-space:pre-wrap;margin:10px 0 0;max-height:220px;overflow:auto">${esc((first.text || '').slice(0, 1200))}</pre>`;
}

/* ================= 知识治理（新鲜度 + 事实冲突） ================= */
let KN_DATA = null;
const KN_INT_LABEL = {
  algorithm_package: '算法包（knowledge/）',
  demo_scenario: '演示场景',
  retrieval_chain: '检索链路叠加',
  generation_chain: '生成链路注入',
  frontend: '前端视图',
};
function knIntBadge(v) {
  if (String(v).includes('只设计')) return uiBadge(t('只设计'), 'gray');
  if (String(v).includes('已实现')) return uiBadge(t('已实现'), 'green');
  if (String(v).includes('默认关闭') || String(v).includes('可选')) return uiBadge(t('可选关闭'), 'amber');
  return uiBadge('—', 'gray');
}

async function loadKnowledge() {
  try {
    const [st, sc] = await Promise.all([
      api('/api/knowledge/status'), api('/api/knowledge/scenario'),
    ]);
    KN_DATA = sc;
    const p = st.policy;
    $('kn-enabled').value = p.enabled ? '1' : '0';
    $('kn-half').value = p.half_life_days;
    $('kn-expired').value = p.expired_action;
    $('kn-blend').value = p.blend;
    $('kn-policy-msg').textContent = '当前策略：' + (p.enabled ? '启用' : '关闭') +
      ' · 阈值说明：' + p.note;

    const int = st.integration || {};
    $('kn-integration').innerHTML = Object.entries(int).map(([k, v]) =>
      `<div class="kn-int-item">
        <div class="kn-int-h"><b>${esc(t(KN_INT_LABEL[k] || k))}</b>${knIntBadge(v)}</div>
        <div class="muted small">${esc(v)}</div>
      </div>`).join('');

    const fmtP = (v) => v == null ? '—' : String(v);
    $('kn-policy-current').innerHTML =
      `<div class="section-title g1-sub-title g1-policy-title">${esc(t('当前生效值'))}</div>` +
      `<div class="kv-line"><span>${esc(t('时间衰减'))}</span><b>${p.enabled ? t('启用') : t('关闭')}</b></div>` +
      `<div class="kv-line"><span>${esc(t('半衰期（天）'))}</span><b>${fmtP(p.half_life_days)}</b></div>` +
      `<div class="kv-line"><span>stale_after_days（天）</span><b>${fmtP(p.stale_after_days)}</b></div>` +
      `<div class="kv-line"><span>${esc(t('过期处置'))}</span><b>${esc(p.expired_action)}</b></div>` +
      `<div class="kv-line"><span>demote_floor</span><b>${fmtP(p.demote_floor)}</b></div>` +
      `<div class="kv-line"><span>blend</span><b>${fmtP(p.blend)}</b></div>` +
      `<div class="kv-line"><span>${esc(t('stale 告警线'))}</span><b>${fmtP(p.stale_alert_ratio)}</b></div>`;

    const s = sc.freshness.summary;
    $('kn-summary').innerHTML =
      `<div class="kv-line"><span>候选文档 / stale / 已过期</span><b>${s.count} / ${s.stale} / ${s.expired}</b></div>` +
      `<div class="kv-line"><span>未生效 / 被排除</span><b>${s.not_yet_effective} / ${s.excluded}</b></div>` +
      `<div class="kv-line"><span>stale 占比 / 告警线</span><b style="color:var(${s.alert ? '--danger' : '--success'})">${(s.stale_ratio * 100).toFixed(1)}% / ${(s.alert_threshold * 100).toFixed(0)}%</b></div>` +
      `<div class="kv-line"><span>年龄分布</span><b>${Object.entries(s.buckets).map(([k, v]) => k + ':' + v).join(' · ')}</b></div>` +
      `<p class="muted small" style="margin:8px 0 0">${esc(s.note)}</p>`;

    const ow = sc.freshness.order_with || [], owoff = sc.freshness.order_without || [];
    $('kn-order').innerHTML =
      `<div class="kv-line"><span>开启新鲜度</span><b>${esc(ow.join(' → ') || '—')}</b></div>` +
      `<div class="kv-line"><span>关闭（仅关衰减）</span><b>${esc(owoff.join(' → ') || '—')}</b></div>` +
      `<p class="muted small" style="margin:8px 0 0">${esc(sc.freshness.note)}</p>`;

    const rows = (sc.freshness.results || []).map(r =>
      `<tr><td><b>${esc(r.doc_id)}</b><br/><span class="small muted">${esc(r.title)}</span></td>` +
      `<td>${esc(String(r.age_days))}d</td><td>${esc(String(r.decay))}</td>` +
      `<td>${esc(String(r.base_score))}</td><td><b>${esc(String(r.effective_score))}</b></td>` +
      `<td>${esc(r.action)}${r.excluded ? ' · 排除' : ''}${r.is_expired ? ' · 已过期' : ''}${r.not_yet_effective ? ' · 未生效' : ''}</td>` +
      `<td class="small">${esc(r.reason)}</td></tr>`).join('');
    $('kn-freshness').innerHTML = rows
      ? `<table class="table"><thead><tr><th>文档</th><th>年龄</th><th>衰减</th><th>原分</th><th>有效分</th><th>处置</th><th>判定依据</th></tr></thead><tbody>${rows}</tbody></table>`
      : uiState('empty', t('暂无新鲜度记录'), t('合成场景未返回文档样本。'), null, true);

    const ev = sc.evidence;
    $('kn-warnings').innerHTML = (ev.warnings || []).length
      ? ev.warnings.map(w => `<div class="banner banner-warn" style="margin-bottom:6px">${esc(w)}</div>`).join('')
      : uiState('empty', t('未检测到冲突'), t('当前合成场景下没有命中 claim 级互斥取值。'), null, true);
    const cRows = (ev.conflicts || []).map(c =>
      `<tr><td class="small">${esc(c.key)}</td><td><b>${esc(c.values.join(' vs '))}</b></td>` +
      `<td>${esc(c.kind)}</td><td>${esc(c.resolution)}</td>` +
      `<td>${c.needs_review ? '<span class="badge badge-amber">需复核</span>' : '<span class="badge badge-green">可按规则</span>'}</td>` +
      `<td>${esc(c.winner_id || '并列转人工')}</td><td class="small">${esc(c.reason)}</td></tr>`).join('');
    $('kn-conflicts').innerHTML = cRows
      ? `<table class="table"><thead><tr><th>冲突键</th><th>互斥取值</th><th>类型</th><th>裁决</th><th>复核</th><th>胜出</th><th>理由</th></tr></thead><tbody>${cRows}</tbody></table>`
      : uiState('empty', t('无冲突'), t('检测器在负向对照样本上未误报。'), null, true);
    $('kn-evidence').innerHTML =
      `<div class="kv-line"><span>claim 数 / 冲突数 / conflict_signal</span><b>${ev.claims.length} / ${ev.conflicts.length} / ${ev.conflict_signal}</b></div>` +
      `<div class="kv-line"><span>选中 / 排除 claim</span><b>${ev.selected_claim_ids.length} / ${ev.excluded_claim_ids.length}</b></div>` +
      `<p class="muted small" style="margin:8px 0 0">${esc(ev.note)}</p>` +
      `<pre class="small" style="white-space:pre-wrap;max-height:180px;overflow:auto;margin:10px 0 0">${esc(JSON.stringify(ev.resolution_log, null, 2).slice(0, 1800))}</pre>`;

    $('kn-controls').innerHTML = '<ul class="small" style="padding-left:18px;margin:0">' +
      (sc.controls.negative_controls || []).map(x => `<li>${esc(x)}</li>`).join('') +
      `</ul><p class="muted small" style="margin:8px 0 0">${esc(sc.controls.note)}</p>`;
    $('kn-docs').innerHTML = (sc.documents || []).map(d =>
      `<div style="margin-bottom:8px"><b>${esc(d.doc_id)} · ${esc(d.title)}</b>` +
      `<span class="small muted">（revision=${esc(d.revision)}, authority=${esc(String(d.authority))}, scope=${esc(JSON.stringify(d.scope))}）</span>` +
      `<pre class="small" style="white-space:pre-wrap;margin:4px 0 0">${esc(d.text)}</pre></div>`).join('');
  } catch (e) { safeToast(e); }
}

async function saveKnowledgePolicy() {
  const patch = {
    enabled: $('kn-enabled').value === '1',
    half_life_days: Number($('kn-half').value),
    expired_action: $('kn-expired').value,
    blend: Number($('kn-blend').value),
  };
  try {
    await api('/api/knowledge/policy', { method: 'PUT', body: JSON.stringify(patch) });
    toast(t('设置已保存，已即时生效'), 'ok');
    await loadKnowledge();
  } catch (e) { safeToast(e); }
}

/* ================= 缓存与恢复（运行时状态） ================= */
let RT_DATA = null;

function setRtBusy(btnId, busy, label) {
  const btn = $(btnId); if (!btn) return;
  btn.disabled = busy;
  if (label) btn.textContent = label;
}

async function loadRuntime() {
  $('rt-policy').innerHTML = uiState('loading', '正在读取缓存状态…', '', '', true);
  $('rt-recovery').innerHTML = uiState('loading', '正在读取恢复报告…', '', '', true);
  try {
    const r = await api('/api/runtime/status');
    RT_DATA = r;
    const p = r.cache_policy;
    $('rt-l1').value = p.l1_capacity; $('rt-l2').value = p.l2_capacity;
    $('rt-ttl').value = p.ttl_seconds;
    renderRuntimePolicy(r);
    renderRuntimeRecovery(r.recovery_report);
    renderRuntimeIntegration(r.integration);
    if (!$('rt-demo').innerHTML.trim()) {
      $('rt-demo').innerHTML = uiState('empty', '尚未运行缓存演示', '输入查询后点击「运行缓存演示」，依次展示首次命中、先过滤后写、清 L1 后的 L2 命中与版本变化懒失效。', '', true);
    }
  } catch (e) {
    if (e.message === 'unauthorized') return;
    $('rt-policy').innerHTML = uiState('error', '读取缓存状态失败', e.message, '<button class="btn btn-sm" onclick="loadRuntime()">重试</button>', true);
    $('rt-recovery').innerHTML = '';
  }
}

function renderRuntimePolicy(r) {
  const p = r.cache_policy, st = r.stats, v = r.versions, ke = r.key_example;
  $('rt-policy').innerHTML =
    `<div class="kv-line"><span>L1 / L2 容量</span><b>${p.l1_capacity} / ${p.l2_capacity}</b></div>` +
    `<div class="kv-line"><span>正常 TTL / 负缓存 TTL</span><b>${p.ttl_seconds}s / ${p.negative_ttl_seconds}s</b></div>` +
    `<div class="kv-line"><span>命中 / 未命中 / 命中率</span><b>${st.hits} / ${st.misses} / ${(st.hit_rate * 100).toFixed(1)}%</b></div>` +
    `<div class="kv-line"><span>L1 / L2 命中</span><b>${st.l1_hits} / ${st.l2_hits}</b></div>` +
    `<div class="kv-line"><span>写入 / 淘汰 / 过期清理</span><b>${st.writes} / ${st.evictions} / ${st.expired_purged}</b></div>` +
    `<div class="kv-line"><span>版本 data / grant / policy</span><b class="small">${esc(v.data_version)} / ${esc(v.grant_version)} / ${esc(v.policy_version)}</b></div>` +
    `<div class="kv-line"><span>L2 持久化条目</span><b>${r.l2_entries}</b></div>` +
    `<div class="section-title" style="margin-top:6px">缓存 key 逐段拆解</div>` +
    `<div class="kv-line"><span>key</span><b class="small">${esc(ke.key)}</b></div>` +
    `<div class="table-wrap" style="max-height:220px"><table class="table"><thead><tr><th>段</th><th>取值</th></tr></thead><tbody>` +
    Object.entries(ke.parts).map(([k, val]) => `<tr><td class="small">${esc(k)}</td><td class="small">${esc(String(val))}</td></tr>`).join('') +
    `</tbody></table></div>` +
    `<p class="note">${esc(p.note)}；${esc(ke.note)}</p>`;
}

function renderRuntimeRecovery(rep) {
  if (!rep) {
    $('rt-recovery').innerHTML = uiState('empty', '尚未启动自检', '服务启动时会自动跑一遍启动自检。', '', true);
    $('rt-recovery-meta').textContent = '';
    return;
  }
  const CAT = { discardable: '可安全丢弃', rebuildable: '可从真值重建', must_persist: '必须持久化' };
  $('rt-recovery-meta').textContent = rep.healthy ? '自检通过' : '自检异常';
  $('rt-recovery').innerHTML =
    `<div class="kv-line"><span>启动健康 / 启动次数</span><b style="color:var(${rep.healthy ? '--success' : '--danger'})">${rep.healthy ? t('正常') : t('异常')} · ${rep.boot_count}</b></div>` +
    `<div class="kv-line"><span>孤儿任务重投 / 幽灵向量清理</span><b>${rep.requeued} / ${rep.ghost_vectors}</b></div>` +
    `<div class="kv-line"><span>过期缓存清理 / 容量淘汰</span><b>${rep.expired_cache_purged} / ${rep.capacity_evicted}</b></div>` +
    `<div class="kv-line"><span>上次优雅关闭</span><b>${rep.graceful_last_shutdown ? '是' : '否（强停不写标记，真值层仍完好）'}</b></div>` +
    `<div class="kv-line"><span>恢复的策略</span><b class="small">${esc((rep.restored_policies || []).join(', ') || '无（使用默认值）')}</b></div>` +
    `<div class="evidence-list">` +
    (rep.checks || []).map(c => `
      <div class="evidence-row ${c.passed ? 'ok' : 'bad'}">
        <span class="ev-ico">${c.passed ? '✓' : '✗'}</span>
        <div class="ev-body">
          <div class="ev-title">${esc(c.name)} ${uiBadge(CAT[c.category] || c.category, 'gray')}</div>
          <div class="ev-desc">${esc(c.detail)}</div>
        </div>
      </div>`).join('') +
    `</div><p class="note">${esc(rep.note)}</p>`;
}

function runtimeIntegrationBadge(text) {
  if (text.includes('未做')) return uiBadge('未做', 'red');
  if (text.includes('演示级')) return uiBadge('演示级', 'amber');
  return uiBadge('已实现', 'green');
}
function renderRuntimeIntegration(integration) {
  $('rt-integration').innerHTML = Object.entries(integration || {}).map(([k, v]) => `
    <div class="kv-line"><span class="small">${esc(k)}</span><b class="small">${runtimeIntegrationBadge(v)} ${esc(v)}</b></div>`).join('');
}

async function runCacheDemo() {
  const q = $('rt-query').value.trim() || '配网';
  setRtBusy('rt-demo-btn', true, '运行中…');
  $('rt-demo').innerHTML = uiState('loading', '正在跑缓存演示…', '', '', true);
  try {
    const d = await api('/api/runtime/cache-demo?question=' + encodeURIComponent(q));
    renderCacheDemo(d);
    await loadRuntime();
  } catch (e) {
    if (e.message === 'unauthorized') return;
    $('rt-demo').innerHTML = uiState('error', '缓存演示失败', e.message, '', true);
  } finally { setRtBusy('rt-demo-btn', false, '运行缓存演示'); }
}

function renderCacheDemo(d) {
  const l2 = d.after_l1_cleared, vc = d.after_version_change;
  const firstHit = d.first_lookup === 'hit';
  $('rt-demo').innerHTML =
    `<div class="evidence-list">
      <div class="evidence-row ${firstHit ? 'ok' : ''}">
        <span class="ev-ico">${firstHit ? '✓' : '◫'}</span>
        <div class="ev-body">
          <div class="ev-title">首次查询：${firstHit ? '命中' : '未命中'}</div>
          <div class="ev-desc">key: ${esc(d.key)}</div>
        </div>
      </div>
      <div class="evidence-row ok">
        <span class="ev-ico">✓</span>
        <div class="ev-body">
          <div class="ev-title">先过滤后写：${d.permission_filter.before} → ${d.permission_filter.after} 条可见</div>
          <div class="ev-desc">${esc(d.permission_filter.note)}</div>
        </div>
      </div>
      <div class="evidence-row ${l2.hit ? 'ok' : 'bad'}">
        <span class="ev-ico">${l2.hit ? '✓' : '✗'}</span>
        <div class="ev-body">
          <div class="ev-title">清 L1 后（模拟重启）：${l2.level} ${l2.hit ? '命中，缓存可恢复' : '未命中'}</div>
          <div class="ev-desc">${esc(l2.note)}</div>
        </div>
      </div>
      <div class="evidence-row ${!vc.hit ? 'ok' : 'bad'}">
        <span class="ev-ico">${!vc.hit ? '✓' : '✗'}</span>
        <div class="ev-body">
          <div class="ev-title">data_version 变化后：${vc.hit ? '命中（异常）' : '未命中（懒失效生效）'}</div>
          <div class="ev-desc">${esc(vc.note)}</div>
        </div>
      </div>
    </div>` +
    `<div class="table-wrap" style="max-height:220px"><table class="table"><thead><tr><th>key 段</th><th>取值</th></tr></thead><tbody>` +
    Object.entries(d.parts).map(([k, val]) => `<tr><td class="small">${esc(k)}</td><td class="small">${esc(String(val))}</td></tr>`).join('') +
    `</tbody></table></div>`;
}

async function simulateRuntimeRestart() {
  setRtBusy('rt-restart-btn', true, '重启中…');
  $('rt-demo').innerHTML = uiState('loading', '正在模拟重启…', '', '', true);
  try {
    const d = await api('/api/runtime/simulate-restart', { method: 'POST' });
    $('rt-demo').innerHTML =
      `<div class="evidence-list">
        <div class="evidence-row ok"><span class="ev-ico">✓</span><div class="ev-body">
          <div class="ev-title">L1 已清空</div>
          <div class="ev-desc">${d.l1_cleared ? '内存 LRU 已清空，重启必然丢弃' : '未清空'}</div>
        </div></div>
        <div class="evidence-row ${d.healthy ? 'ok' : 'bad'}"><span class="ev-ico">${d.healthy ? '✓' : '✗'}</span><div class="ev-body">
          <div class="ev-title">L2 条目 ${d.l2_entries} · 自检 ${d.healthy ? '通过' : '异常'}</div>
          <div class="ev-desc">${esc(d.note)}</div>
        </div></div>
      </div>` +
      `<div class="table-wrap" style="max-height:220px"><table class="table"><thead><tr><th>检查项</th><th>分类</th><th>结论</th></tr></thead><tbody>` +
      (d.checks || []).map(c => `<tr><td class="small">${esc(c.name || '')}</td><td class="small">${esc(c.category || '')}</td><td class="small">${c.passed ? '✓' : '✗'} ${esc(c.detail || '')}</td></tr>`).join('') +
      `</tbody></table></div>`;
    await loadRuntime();
  } catch (e) {
    if (e.message === 'unauthorized') return;
    $('rt-demo').innerHTML = uiState('error', '模拟重启失败', e.message, '', true);
  } finally { setRtBusy('rt-restart-btn', false, '模拟重启'); }
}

async function invalidateRuntime() {
  setRtBusy('rt-inval-btn', true, '失效中…');
  try {
    const d = await api('/api/runtime/invalidate', { method: 'POST' });
    $('rt-msg').textContent = t('已主动清空 {n} 条缓存（{reason}）', { n: d.purged, reason: d.reason });
    toast(d.note, 'ok');
    await loadRuntime();
  } catch (e) {
    if (e.message === 'unauthorized') return;
    safeToast(e);
  } finally { setRtBusy('rt-inval-btn', false, '主动失效'); }
}

async function saveRuntimePolicy() {
  const patch = {
    l1_capacity: Number($('rt-l1').value), l2_capacity: Number($('rt-l2').value),
    ttl_seconds: Number($('rt-ttl').value),
  };
  try {
    await api('/api/runtime/cache-policy', { method: 'PUT', body: JSON.stringify(patch) });
    $('rt-msg').textContent = '缓存策略已保存并落 runtime_state，重启后可恢复';
    toast(t('设置已保存，已即时生效'), 'ok');
    await loadRuntime();
  } catch (e) { safeToast(e); }
}

/* ================= 内容安全 / PII 防护（四出口） ================= */
let SF_DATA = null;
const SF_GATE_LABEL = { ingest: '入库前', context: '进模型前', output: '输出前', audit: '日志与导出前' };

async function loadSafety() {
  $('sf-policy').innerHTML = uiState('loading', '正在读取安全策略…', '', '', true);
  $('sf-gates').innerHTML = uiState('loading', '正在读取四出口台账…', '', '', true);
  $('sf-rules').innerHTML = uiState('loading', '正在读取规则…', '', '', true);
  try {
    const r = await api('/api/safety/status');
    SF_DATA = r;
    renderSafetyPolicy(r);
    renderSafetyGates(r);
    renderSafetyRules(r);
    if (!$('sf-demo').innerHTML.trim()) {
      $('sf-demo').innerHTML = uiState('empty', '尚未运行规则演示', '点击「运行规则演示」跑一遍正向命中、防误报负向对照、四出口链路与流式跨界验证。', '', true);
    }
    if (!$('sf-check').innerHTML.trim()) {
      $('sf-check').innerHTML = uiState('empty', '尚未检测文本', '在上方输入一段文本，点击「检测」查看四出口命中、类别、动作与脱敏后文本。', '', true);
    }
  } catch (e) {
    if (e.message === 'unauthorized') return;
    $('sf-policy').innerHTML = uiState('error', '读取安全策略失败', e.message, '<button class="btn btn-sm" onclick="loadSafety()">重试</button>', true);
  }
}

function safetyBadge(text) {
  if (text.includes('未做')) return uiBadge('未做', 'red');
  if (text.includes('规则级') || text.includes('未接')) return uiBadge('演示级', 'amber');
  if (text.includes('已接入') || text.includes('已实现')) return uiBadge('已接入', 'green');
  return uiBadge('演示级', 'gray');
}

function renderSafetyPolicy(r) {
  const p = r.policy, led = r.ledger;
  $('sf-enabled').value = p.enabled ? '1' : '0';
  $('sf-action').value = p.default_action;
  $('sf-minconf').value = p.min_confidence;
  $('sf-policy').innerHTML =
    `<div class="kv-line"><span>规则版本 / 启用状态</span><b>${esc(r.rule_version || '')} · ${p.enabled ? '开启' : '关闭（对照演示）'}</b></div>` +
    `<div class="kv-line"><span>默认动作 / 最小置信度</span><b>${esc(p.default_action)} / ${p.min_confidence}</b></div>` +
    `<div class="kv-line"><span>拦截类别 / 可逆 token</span><b>${esc(p.block_kinds.join(', ') || '无')} / ${p.reversible_token ? '开启（有风险）' : '关闭'}</b></div>` +
    `<div class="kv-line"><span>哈希盐已配置</span><b style="color:var(${p.hash_salt_configured ? '--success' : '--danger'})">${p.hash_salt_configured ? '是' : '否（演示占位盐）'}</b></div>` +
    `<div class="kv-line"><span>台账事件行 / 只存统计</span><b>${led.event_rows} / 是</b></div>` +
    `<div class="section-title" style="margin-top:6px">链路接入状态</div>` +
    Object.entries(r.integration).map(([k, v]) =>
      `<div class="kv-line"><span class="small">${esc(k)}</span><b class="small">${safetyBadge(v)} ${esc(v)}</b></div>`).join('') +
    `<p class="note">${esc(p.note)}</p>`;
}

function renderSafetyGates(r) {
  const led = r.ledger, recent = led.recent || [];
  $('sf-gates').innerHTML = ['ingest', 'context', 'output', 'audit'].map(g => {
    const stat = led.by_gate[g] || {};
    const hits = stat.hits || 0;
    const rows = recent.filter(x => x.gate === g);
    const integ = r.integration[g] || '';
    return `<div class="gate-card">
      <div class="gate-head"><b>${esc(SF_GATE_LABEL[g])}</b><span class="muted small">${g}</span><span class="tb-right">${safetyBadge(integ)}</span></div>
      <div class="gate-hits">${uiBadge(t('命中 {n}', { n: hits }), hits ? 'amber' : 'gray')}</div>
      <div class="gate-recent">${rows.length ? rows.map(x =>
        `<div class="gate-row"><span>${esc(x.kind)}</span><span class="small muted">${x.hits} ${t('次 ·')} ${esc(fmtTime(x.last_at))}</span></div>`).join('')
        : '<span class="muted small">暂无最近命中</span>'}</div>
    </div>`;
  }).join('');
}

function renderSafetyRules(r) {
  $('sf-rules').innerHTML =
    `<table class="table"><thead><tr><th>类别</th><th>名称</th><th>置信度</th><th>校验 / 门控</th><th>备注</th></tr></thead><tbody>` +
    r.rules.map(x => `<tr><td class="small">${esc(x.kind)}</td><td class="small">${esc(x.label)}</td>` +
      `<td class="small">${x.confidence}</td><td class="small">${esc(x.validator || (x.context_gated ? '上下文门控' : '格式'))}</td>` +
      `<td class="small">${esc(x.note || '')}</td></tr>`).join('') +
    `</tbody></table>` +
    `<p class="note">${t('共')} <b>${r.rules.length}</b> ${t('条规则；每条命中都带规则版本，便于回放比对。')}${esc(r.samples_note)}</p>`;
}

async function runSafetyDemo() {
  setRtBusy('sf-demo-btn', true, '运行中…');
  $('sf-demo').innerHTML = uiState('loading', '正在运行规则演示…', '', '', true);
  try {
    const d = await api('/api/safety/demo', { method: 'POST' });
    $('sf-demo').innerHTML =
      `<div class="kv-line"><span>规则版本 / 样本总命中</span><b>${esc(d.rule_version)} / ${d.total_hits}</b></div>` +
      `<div class="kv-line"><span>防误报负向对照</span><b style="color:var(${d.negative_controls.length === 4 ? '--success' : '--danger'})">${d.negative_controls.length} / 4 通过</b></div>` +
      `<div class="table-wrap" style="max-height:240px"><table class="table"><thead><tr><th>样本</th><th>命中</th><th>类别</th><th>脱敏后</th></tr></thead><tbody>` +
      d.rows.map(x => `<tr><td class="small">${esc(x.label)}</td><td class="small">${x.hit_count}</td>` +
        `<td class="small">${esc(Object.keys(x.by_kind).join(', ') || '—')}</td><td class="small">${esc(x.redacted)}</td></tr>`).join('') +
      `</tbody></table></div>` +
      `<div class="section-title" style="margin-top:14px">四出口链路（同一段文本依次穿过）</div>` +
      `<div class="table-wrap" style="max-height:200px"><table class="table"><thead><tr><th>出口</th><th>命中</th><th>结果文本</th></tr></thead><tbody>` +
      d.chain.map(c => `<tr><td class="small">${esc(SF_GATE_LABEL[c.gate] || c.gate)}</td><td class="small">${c.hit_count}</td>` +
        `<td class="small">${esc(c.text)}</td></tr>`).join('') +
      `</tbody></table></div>` +
      `<div class="section-title" style="margin-top:14px">流式逐 token 跨界验证</div>` +
      `<div class="kv-line"><span>下发字符数 / 扣留边界 / 命中</span><b>${d.stream.chunks} / ${d.stream.held_boundaries} / ${d.stream.hits}</b></div>` +
      `<div class="kv-line"><span>原文是否泄漏</span><b style="color:var(${d.stream.leaked ? '--danger' : '--success'})">${d.stream.leaked ? '是（异常）' : '否'}</b></div>` +
      `<pre class="small" style="white-space:pre-wrap;max-height:160px;overflow:auto;margin:8px 0 0">${esc(d.stream.output)}</pre>` +
      `<p class="note">${esc(d.note)}</p>`;
  } catch (e) {
    if (e.message === 'unauthorized') return;
    $('sf-demo').innerHTML = uiState('error', '规则演示失败', e.message, '', true);
  } finally { setRtBusy('sf-demo-btn', false, '运行规则演示'); }
}

async function runSafetyCheck() {
  const text = $('sf-text').value.trim();
  if (!text) { toast(t('请输入待检测文本'), 'err'); return; }
  setRtBusy('sf-check-btn', true, '检测中…');
  $('sf-check').innerHTML = uiState('loading', '正在检测…', '', '', true);
  try {
    const d = await api('/api/safety/check', { method: 'POST', body: JSON.stringify({ text }) });
    const rep = d.report;
    const gateRows = rep.results.map(x => {
      const kinds = Object.keys(x.by_kind).join(', ') || '—';
      const actions = Object.entries(x.actions || {}).map(([k, v]) => `${k}×${v}`).join(', ');
      return `<tr>
        <td class="small">${esc(SF_GATE_LABEL[x.gate] || x.gate)}</td>
        <td class="small">${x.hit_count}</td>
        <td class="small">${esc(kinds)}</td>
        <td class="small">${esc(actions || '—')}</td>
        <td class="small">${x.blocked ? uiBadge('拦截', 'red') : uiBadge('放行', 'green')}</td>
        <td class="small">${esc(x.text)}</td>
      </tr>`;
    }).join('');
    $('sf-check').innerHTML =
      `<div class="kv-line"><span>总命中（四出口合计）</span><b>${rep.total_hits}</b></div>` +
      `<div class="kv-line"><span>整体结果</span><b>${rep.blocked ? uiBadge('命中即拒', 'red') : uiBadge('未拦截，已脱敏放行', 'green')}</b></div>` +
      `<div class="table-wrap" style="max-height:260px"><table class="table"><thead><tr><th>出口</th><th>命中</th><th>类别</th><th>动作</th><th>结果</th><th>脱敏后文本</th></tr></thead><tbody>${gateRows}</tbody></table></div>` +
      `<p class="note">${esc(d.note)}</p>`;
  } catch (e) {
    if (e.message === 'unauthorized') return;
    $('sf-check').innerHTML = uiState('error', '检测失败', e.message, '', true);
  } finally { setRtBusy('sf-check-btn', false, '检测'); }
}

async function saveSafetyPolicy() {
  const patch = {
    enabled: $('sf-enabled').value === '1',
    default_action: $('sf-action').value,
    min_confidence: Number($('sf-minconf').value),
  };
  if (!(patch.min_confidence >= 0 && patch.min_confidence <= 1)) {
    toast(t('最小置信度必须在 0 到 1 之间'), 'err'); return;
  }
  try {
    const d = await api('/api/safety/policy', { method: 'PUT', body: JSON.stringify(patch) });
    $('sf-msg').textContent = d.effective + (d.warning ? ' · ' + d.warning : '');
    toast(t('设置已保存，已即时生效'), 'ok');
    await loadSafety();
  } catch (e) { safeToast(e); }
}

/* 语言切换后，评估页与解析页的动态内容需要重渲染 */
document.addEventListener('kb:langchange', () => { if (S.user && S.view === 'evaltest') loadEvalTest(); });

/* 启动外观控件（DOMContentLoaded 里已在下方调用） */
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initAppearance);
} else {
  initAppearance();
}
