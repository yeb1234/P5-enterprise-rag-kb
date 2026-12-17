/* 子页面共用外壳（kg.html / perm.html）
 * ---------------------------------------------------------------------------
 * 目的：这两页原来是自带顶栏、自带配色、自带"主应用 ↗"外链的独立页，
 * 看起来像另一个产品，而且离开后只能靠浏览器后退。
 * 现在统一由本文件注入：主应用同款侧栏 + 同款顶栏（标题 / 面包屑 / 返回工作台 /
 * 主题色 / 明暗 / 当前账号）+ 同款提示条。
 *
 * 页面只需要：
 *   <body data-kb-title="部门权限" data-kb-crumb="知识资产 / 部门权限" data-kb-nav="perm">
 *   <aside id="kb-sidebar"></aside>
 *   <header id="kb-topbar"></header>
 *   <script src="/shell.js"></script>   （放在页面自己的脚本之前）
 *
 * 为什么用 JS 注入而不是复制两份侧栏：侧栏项会变（这次就加了两个知识资产页），
 * 复制三份必然漂移；一处定义，三页一致。
 */
(function () {
  'use strict';

  var body = document.body;
  var NAV = body.dataset.kbNav || '';
  var TITLE = body.dataset.kbTitle || document.title;
  var CRUMB = body.dataset.kbCrumb || '';
  var TOKEN = '';
  try { TOKEN = localStorage.getItem('kb_token') || ''; } catch (_) {}

  /* 图标：与 index.html 完全同一套线性图标（viewBox 24），值直接是 svg 内联片段，
   * 这样圆/折线都能写，不用再区分 path 与 circle。 */
  var ICON = {
    home: '<path d="M3 10l9-7 9 7v10H3z"/><path d="M9 20v-6h6v6"/>',
    chat: '<path d="M21 12a8 8 0 0 1-8 8H7l-4 3V12a8 8 0 0 1 8-8h2a8 8 0 0 1 8 8z"/>',
    docs: '<path d="M4 4h10l6 6v10H4z"/><path d="M14 4v6h6"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/>',
    tasks: '<path d="M4 6h16M4 12h16M4 18h10"/><circle cx="19" cy="18" r="2"/>',
    eval: '<path d="M4 19V9M10 19V5M16 19v-7M22 19H2"/>',
    evaltest: '<path d="M3 3v18h18"/><path d="M7 15l4-5 3 3 5-7"/><circle cx="19" cy="6" r="1.5"/>',
    parsing: '<path d="M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z"/>',
    docai: '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/><path d="M9 12h6M9 16h6"/>',
    knowledge: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/><path d="M5 5l14 14"/>',
    admin: '<path d="M12 3l8 4v5c0 5-3.5 8-8 9-4.5-1-8-4-8-9V7z"/><path d="M9 12l2 2 4-4"/>',
    audit: '<path d="M5 4h14v16H5z"/><path d="M9 9h6M9 13h6M9 17h4"/>',
    settings: '<path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/>',
    system: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M19 5l-2 2M7 17l-2 2"/>',
    runtime: '<path d="M4 7h16v12H4z"/><path d="M8 7V4h8v3M8 13h8M8 16h5"/>',
    safety: '<path d="M12 2l8 4v6c0 5-3.5 8.5-8 10-4.5-1.5-8-5-8-10V6z"/><path d="M9 12l2 2 4-4"/>',
    kg: '<circle cx="6" cy="6" r="2.4"/><circle cx="18" cy="8" r="2.4"/><circle cx="9" cy="18" r="2.4"/><path d="M8.2 7.2l7.4 .8M7 8.3l1.4 7.4M16.6 10.2l-6 6"/>',
    perm: '<circle cx="12" cy="7" r="3"/><path d="M5 20c0-3.5 3.1-6 7-6s7 2.5 7 6"/><path d="M18 8l2 2 3-3" transform="translate(-3 -1)"/>',
    showcase: '<path d="M4 4h7v16H4z"/><path d="M13 4h7v16h-7z"/><path d="M7 9h1M7 13h1M16 9h1M16 13h1"/>',
    react: '<rect x="3" y="4" width="18" height="14" rx="2"/><path d="M3 9h18M8 21h8"/>'
  };

  /* 侧栏与主应用保持同一顺序、同一分组：主应用有的项这里都有，
   * 只是子页面把"当前页"标成 active，admin 项等 /api/auth/me 回来再决定显隐。
   * href 里的 ?view= 靠 app.js 的深链生效，点回来就落在对应页而不是概览。 */
  var GROUPS = [
    ['工作台', [
      { id: 'home', label: '工作台概览', href: '/?view=home', icon: 'home', min: 0 },
      { id: 'chat', label: '智能问答', href: '/?view=chat', icon: 'chat', min: 0 },
      { id: 'docs', label: '文档管理', href: '/?view=docs', icon: 'docs', min: 0 },
      { id: 'search', label: '检索调试', href: '/?view=search', icon: 'search', tag: 'DEV', soft: true, min: 1 }
    ]],
    ['质量与治理', [
      { id: 'tasks', label: '任务中心', href: '/?view=tasks', icon: 'tasks', min: 1 },
      { id: 'eval', label: '评测中心', href: '/?view=eval', icon: 'eval', min: 1 },
      { id: 'evaltest', label: '评估测试', href: '/?view=evaltest', icon: 'evaltest', tag: 'OBS', soft: true, min: 1 },
      { id: 'parsing', label: '解析实验室', href: '/?view=parsing', icon: 'parsing', tag: 'NEW', soft: true, min: 1 },
      { id: 'docai', label: '文档结构化', href: '/?view=docai', icon: 'docai', tag: 'NEW', soft: true, min: 1 },
      { id: 'knowledge', label: '知识治理', href: '/?view=knowledge', icon: 'knowledge', tag: 'NEW', soft: true, min: 1 },
      { id: 'admin', label: '管理后台', href: '/?view=admin', icon: 'admin', tag: 'ADMIN', min: 2 },
      { id: 'audit', label: '审计日志', href: '/?view=audit', icon: 'audit', tag: 'ADMIN', min: 2 }
    ]],
    ['系统', [
      { id: 'settings', label: '模型设置', href: '/?view=settings', icon: 'settings', tag: 'ADMIN', min: 2 },
      { id: 'system', label: '系统设置与边界', href: '/?view=system', icon: 'system', min: 1 },
      { id: 'runtime', label: '缓存与恢复', href: '/?view=runtime', icon: 'runtime', tag: 'NEW', soft: true, min: 1 },
      { id: 'safety', label: '内容安全 / PII', href: '/?view=safety', icon: 'safety', tag: 'NEW', soft: true, min: 1 }
    ]],
    ['知识资产', [
      { id: 'kg', label: '本体 · 引用 · 实体图', href: '/kg.html', icon: 'kg', tag: 'NEW', soft: true, min: 1 },
      { id: 'perm', label: '部门权限', href: '/perm.html', icon: 'perm', tag: 'NEW', soft: true, min: 2 },
      { id: 'showcase', label: '解析工作台', href: '//HOST:12405', icon: 'showcase', tag: '12405', soft: true, ext: true, min: 1 },
      { id: 'react', label: '新版控制台', href: '//HOST:12905', icon: 'react', tag: '12905', soft: true, ext: true, min: 2 }
    ]]
  ];

  function svg(key) {
    return '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">' +
      (ICON[key] || '') + '</svg>';
  }

  /* 预览档位与主应用共用 localStorage.kb_view_as：admin / it / user。
   * 子页面不做另一套状态，否则主站切了员工、点进知识资产又变回管理员。 */
  function storedView() {
    try {
      var v = localStorage.getItem('kb_view_as');
      return v === 'user' || v === 'it' ? v : 'admin';
    } catch (_) { return 'admin'; }
  }
  function rankFromRole(role) {
    return role === 'admin' ? 2 : (role === 'dept_admin' || role === 'it') ? 1 : 0;
  }
  function previewRank() { return rankFromRole(storedView()); }
  function minForNav(id) {
    var m = 0;
    GROUPS.forEach(function (g) { g[1].forEach(function (it) { if (it.id === id) m = it.min || 0; }); });
    return m;
  }
  function labelForView(v) { return v === 'it' ? 'IT 员工' : v === 'user' ? '普通员工' : '管理员'; }

  function renderSidebar(rank) {
    var host = document.getElementById('kb-sidebar');
    if (!host) return;
    var hostName = location.hostname || '127.0.0.1';
    var r = typeof rank === 'number' ? rank : previewRank();
    var nav = GROUPS.map(function (g) {
      var items = g[1].filter(function (it) { return r >= (it.min || 0); });
      if (!items.length) return '';
      return '<div class="nav-group">' + g[0] + '</div>' + items.map(function (it) {
        var active = it.id === NAV ? ' active' : '';
        var tagHtml = it.tag ? '<span class="nav-tag' + (it.soft ? ' soft' : '') + '">' + it.tag + '</span>' : '';
        var open = it.ext ? ' target="_blank" rel="noopener"' : '';
        var href = it.href.replace('//HOST', '//' + hostName);
        return '<a class="nav-item' + active + '" href="' + href + '"' + open +
          ' data-nav="' + it.id + '" data-min="' + (it.min || 0) +
          '" title="' + href + '">' + svg(it.icon) + '<span>' + it.label + '</span>' + tagHtml + '</a>';
      }).join('');
    }).join('');
    host.className = 'sidebar';
    host.innerHTML =
      '<div class="brand"><span class="brand-mark">KB</span> 企业级知识库</div>' +
      '<nav class="nav">' + nav + '</nav>' +
      '<div class="side-foot">' +
        '<div class="sys-line"><span class="sys-dot"></span><span>系统运行中</span></div>' +
        '<div class="env-note">离线演示切片 · PostgreSQL 真值<br />占位 LLM / 进程内队列</div>' +
      '</div>';
    /* 侧栏项多到要滚动时，把当前页滚进可视区，否则进来第一眼看不到自己在哪 */
    revealActive();
  }

  /* admin 项是后放出来的，会把当前页顶出视野，所以放出来之后再滚一次 */
  function revealActive() {
    var act = document.querySelector('#kb-sidebar .nav-item.active');
    if (act && act.scrollIntoView) act.scrollIntoView({ block: 'center' });
  }

  var THEME_COLORS = {
    indigo: '#6366f1', teal: '#14b8a6', violet: '#8b5cf6',
    amber: '#f59e0b', rose: '#f43f5e', graphite: '#64748b'
  };
  var MODE_SUN = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5L19 19M19 5l-1.5 1.5M6.5 17.5L5 19"/></svg>';
  var MODE_MOON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M21 12.8A8.5 8.5 0 1 1 11.2 3a6.6 6.6 0 0 0 9.8 9.8z"/></svg>';

  function renderTopbar() {
    var host = document.getElementById('kb-topbar');
    if (!host) return;
    var crumb = '<a href="/">工作台</a>' + (CRUMB ? ' / ' + CRUMB : '');
    host.className = 'topbar';
    host.innerHTML =
      '<button class="tb-back" type="button" id="kb-back" title="返回主应用工作台">' +
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M15 5l-7 7 7 7"/></svg>返回工作台</button>' +
      '<div class="tb-head"><h3>' + TITLE + '</h3><div class="crumb">' + crumb + '</div></div>' +
      '<div class="spacer"></div>' +
      '<div class="appearance">' +
        '<span class="appearance-label">主题色</span>' +
        '<div class="swatches" id="kb-swatches" role="group" aria-label="主题色"></div>' +
        '<span class="sep"></span>' +
        '<button class="mode-btn" type="button" id="kb-mode" onclick="KBShell.toggleMode()"></button>' +
      '</div>' +
      '<label class="viewas-wrap hidden" id="kb-viewas-wrap" title="切换视角预览：只改界面，不改服务端权限">' +
        '<span class="viewas-label">视角</span>' +
        '<select class="select viewas-select" id="kb-viewas" aria-label="视角预览" onchange="KBShell.setViewAs(this.value)">' +
          '<option value="admin">管理员</option>' +
          '<option value="it">IT 员工</option>' +
          '<option value="user">普通员工</option>' +
        '</select>' +
      '</label>' +
      '<div class="tb-user" id="kb-user" hidden></div>';

    var sw = document.getElementById('kb-swatches');
    if (sw && window.KBTheme) {
      sw.innerHTML = Object.keys(THEME_COLORS).map(function (k) {
        var lab = (KBTheme.labels[k] || {}).zh || k;
        return '<button class="swatch" type="button" data-theme-key="' + k + '" style="--sw:' + THEME_COLORS[k] +
          '" title="' + lab + '" aria-label="' + lab + '" onclick="KBShell.setTheme(\'' + k + '\')"></button>';
      }).join('');
    }
    syncAppearance();
    document.getElementById('kb-back').onclick = function () { location.href = '/'; };
    document.addEventListener('kb:themechange', function () { syncAppearance(); });
  }

  function syncAppearance() {
    if (!window.KBTheme) return;
    var dark = KBTheme.getMode() === 'dark';
    document.querySelectorAll('.swatch[data-theme-key]').forEach(function (b) {
      b.setAttribute('aria-pressed', b.dataset.themeKey === KBTheme.getTheme() ? 'true' : 'false');
    });
    var btn = document.getElementById('kb-mode');
    if (btn) {
      btn.innerHTML = dark ? MODE_MOON + '深色' : MODE_SUN + '浅色';
      btn.title = dark ? '切换到浅色' : '切换到深色';
      btn.setAttribute('aria-label', btn.title);
    }
  }

  /* 顶栏右侧显示当前登录人：进子页不丢身份，也顺便验证 token 是否还有效 */
  function loadUser() {
    if (!TOKEN) return;
    fetch(location.origin + '/api/auth/me', { headers: { Authorization: 'Bearer ' + TOKEN } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (u) {
        if (!u) return;
        /* 真管理员才给预览开关；其他人按真实角色（dept_admin 视作 IT 档）。
         * 预览只改界面，所以这里用「界面档位」重绘侧栏，而不是改接口权限。 */
        var canPreview = u.role === 'admin';
        var view = canPreview ? storedView() : (u.role === 'dept_admin' ? 'it' : 'user');
        var rank = rankFromRole(view);
        renderSidebar(rank);
        if (minForNav(NAV) > rank) { location.href = '/?view=home'; return; }
        var wrap = document.getElementById('kb-viewas-wrap');
        var sel = document.getElementById('kb-viewas');
        if (wrap && sel) {
          wrap.classList.toggle('hidden', !canPreview);
          wrap.classList.toggle('is-preview', canPreview && view !== 'admin');
          sel.value = view;
        }
        var el = document.getElementById('kb-user');
        if (!el) return;
        var admin = view === 'admin';
        el.hidden = false;
        el.innerHTML = '<span class="avatar' + (admin ? ' admin' : '') + '">' +
          (u.username || '?').slice(0, 1).toUpperCase() + '</span>' +
          '<span class="name">' + u.username + '</span>' +
          (admin ? '<span class="role-pill">ADMIN</span>'
                 : '<span class="role-pill">' + (view === 'it' ? 'IT · 预览' : '员工 · 预览') + '</span>');
        el.title = (u.display_name || u.username) + ' · ' + u.role;
      })
      .catch(function () { /* 离线或未登录：不显示即可，页面自己会弹登录提示 */ });
  }

  /* 统一提示条：复用主应用的 .toast 样式与 #toasts 容器 */
  function toast(msg, kind) {
    var box = document.getElementById('toasts');
    if (!box) {
      box = document.createElement('div');
      box.id = 'toasts';
      document.body.appendChild(box);
    }
    var el = document.createElement('div');
    el.className = 'toast' + (kind ? ' ' + kind : '');
    el.textContent = msg;
    box.appendChild(el);
    setTimeout(function () { el.remove(); }, 2800);
  }

  window.KBShell = {
    toast: toast,
    setTheme: function (k) { if (window.KBTheme) KBTheme.setTheme(k); },
    toggleMode: function () { if (window.KBTheme) KBTheme.toggleMode(); },
    isDark: function () { return !!(window.KBTheme && KBTheme.getMode() === 'dark'); },
    setViewAs: function (v) {
      var next = v === 'it' || v === 'user' ? v : 'admin';
      try { localStorage.setItem('kb_view_as', next); } catch (_) {}
      /* 子页面是静态外壳，没有主应用那套局部重绘；直接 reload 最稳，
       * 保证侧栏、顶栏徽标、返回地址都按新档位重新算一遍。 */
      location.reload();
    },
    nav: NAV
  };

  /* 主站另一个标签页切了视角，这里跟着重载，避免同一账号两个页面档位不一致 */
  window.addEventListener('storage', function (e) {
    if (e.key === 'kb_view_as') location.reload();
  });

  renderSidebar();
  renderTopbar();
  loadUser();
})();
