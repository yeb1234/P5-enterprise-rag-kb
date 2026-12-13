/* 文档结构化识别 · 四段流水线前端
 *
 * 设计动机：解析真正的风险不是「解析不出来」，而是「解析出来一份看起来对的错数据」。
 * 所以这一页刻意不折叠中间结果——版面块、引擎与字符数、表格 cells、抽取 JSON
 * 全部平铺，任何一步异常都能当场看出来。
 *
 * 依赖 app.js 里的全局 $ / api / toast（同作用域，非 module）。
 */

const DOCAI_CN = { heading: '标题', paragraph: '正文', table: '表格', list: '列表', code: '代码', image: '图片' };

function docaiEsc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}
function docaiBytes(n) {
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
  return (n / 1024 / 1024).toFixed(1) + ' MB';
}
function docaiBadge(status) {
  const map = { ok: 'badge-green', degraded: 'badge-amber', fallback: 'badge-amber',
    empty: 'badge-blue', no_table: 'badge-blue', failed: 'badge-red' };
  const label = { ok: '完成', degraded: '降级', fallback: '规则兜底',
    empty: '无内容', no_table: '无表格', failed: '失败' };
  return `<span class="badge ${map[status] || 'badge-blue'}">${docaiEsc(label[status] || status)}</span>`;
}

/* 四段流水线各自的实现边界（与后端 /methods 的 here 口径对齐，前端只做标注） */
const FLOW_BOUNDARY = {
  1: ['规则级', 'gray'],
  2: ['外部引擎', 'blue'],
  3: ['规则级', 'gray'],
  4: ['LLM / 规则兜底', 'purple'],
};

/* ---------------- ① 方法对照 ---------------- */
let DOCAI_METHODS = null;

async function loadDocaiMethods(force) {
  if (DOCAI_METHODS && !force) { renderDocaiFlow(DOCAI_METHODS); return; }
  try {
    DOCAI_METHODS = await api('/api/docai/methods');
    renderDocaiFlow(DOCAI_METHODS);
  } catch (e) {
    const box = $('docai-flow');
    if (box) box.innerHTML = `<div class="muted small">对照表加载失败：${docaiEsc(e.message)}</div>`;
  }
}

function renderDocaiFlow(m) {
  const nodes = (m.pipeline || []).map(p => {
    const [boundary, tone] = FLOW_BOUNDARY[p.step] || ['', 'gray'];
    const badge = boundary ? `<span class="badge badge-${tone}">${docaiEsc(t(boundary))}</span>` : '';
    return `
    <div class="docai-node">
      <div class="docai-node-h"><span class="docai-num">${p.step}</span><span>${docaiEsc(p.name)}</span>${badge}</div>
      <div class="docai-node-w">${docaiEsc(p.what)}</div>
      <div class="docai-node-row"><b>${docaiEsc(t('业界'))}</b><span>${docaiEsc(p.industry)}</span></div>
      <div class="docai-node-row"><b>${docaiEsc(t('这里'))}</b><span>${docaiEsc(p.here)}</span></div>
    </div>`;
  }).join('');

  const vendors = (m.vendors || []).map(v =>
    `<div class="docai-vendor"><b>${docaiEsc(v.name)}</b><span>${docaiEsc(v.strength)}</span><i>${docaiEsc(v.cost)}</i></div>`
  ).join('');

  $('docai-flow').innerHTML = `
    <div class="docai-flow-track">${nodes}</div>
    <details class="docai-vendors">
      <summary>${docaiEsc(t('业界方案速览（{n} 家）', { n: (m.vendors || []).length }))}</summary>
      <div class="docai-vendor-grid">${vendors}</div>
      <p class="muted small" style="margin:10px 0 0">${docaiEsc(m.warning || '')}</p>
    </details>`;
}

/* ---------------- 上传与运行 ---------------- */
function docaiBindDrop() {
  const input = $('docai-file');
  const drop = $('docai-drop');
  if (!input || !drop) return;

  input.addEventListener('change', () => {
    const f = input.files[0];
    $('docai-picked').textContent = f ? `已选择：${f.name} · ${docaiBytes(f.size)}` : '';
  });
  ['dragenter', 'dragover'].forEach(ev => drop.addEventListener(ev, e => {
    e.preventDefault(); drop.classList.add('over');
  }));
  ['dragleave', 'drop'].forEach(ev => drop.addEventListener(ev, e => {
    e.preventDefault(); drop.classList.remove('over');
  }));
  drop.addEventListener('drop', e => {
    const f = e.dataTransfer.files[0];
    if (!f) return;
    const dt = new DataTransfer(); dt.items.add(f);
    input.files = dt.files;
    $('docai-picked').textContent = `已选择：${f.name} · ${docaiBytes(f.size)}`;
  });
}

async function runDocai() {
  const input = $('docai-file');
  const f = input && input.files[0];
  const msg = $('docai-msg');
  if (!f) { toast('请先选择文件', 'warn'); return; }

  const btn = $('docai-run');
  btn.disabled = true;
  msg.textContent = '识别中…（PDF 会先过 MinerU，语义抽取会调一次 LLM，约 10-20 秒）';
  $('docai-result').innerHTML = '<div class="card padded"><div class="muted small">流水线运行中…</div></div>';
  const t0 = Date.now();

  try {
    const fd = new FormData(); fd.append('file', f);
    const r = await api('/api/docai/analyze', { method: 'POST', body: fd });
    msg.textContent = `完成：${r.engine} · ${r.total_ms} ms`;
    renderDocaiResult(r);
  } catch (e) {
    msg.textContent = '识别失败：' + e.message;
    $('docai-result').innerHTML =
      `<div class="card padded"><div class="muted small">失败：${docaiEsc(e.message)}（前端 ${Date.now() - t0} ms）</div></div>`;
    if (window.safeToast) safeToast(e);
  } finally {
    btn.disabled = false;
  }
}

/* ---------------- 结果渲染 ---------------- */
function renderDocaiResult(d) {
  const head = `
    <div class="card padded docai-head">
      <div class="docai-head-grid">
        <div><span class="muted small">文件</span><b>${docaiEsc(d.file.name)}</b></div>
        <div><span class="muted small">大小 / 类型</span><b>${docaiBytes(d.file.bytes)} · ${docaiEsc(d.file.kind)}</b></div>
        <div><span class="muted small">识别引擎</span><b>${docaiEsc(d.engine)}</b></div>
        <div><span class="muted small">全链路</span><b>${d.total_ms} ms</b></div>
      </div>
    </div>`;
  const stages = (d.stages || []).map((s, i) =>
    renderDocaiStage(s, i === (d.stages || []).length - 1)).join('');
  $('docai-result').innerHTML = head + docaiOverlayBlock(d.overlay)
    + `<div class="docai-timeline">${stages}</div>`;
  docaiBindOverlay();
}

/* ---------------- 版面坐标：左原图 / 右标注 ---------------- */
const DOCAI_BOX_COLOR = {
  paragraph: 'p', table: 't', title: 'h', list: 'l',
  image: 'g', formula: 'f', header: 'm', footer: 'm', '整图': 'g',
};
const DOCAI_BOX_LABEL = {
  paragraph: '正文', table: '表格', title: '标题', list: '列表',
  image: '图', formula: '公式', header: '页眉页脚', footer: '页眉页脚', '整图': '整图',
};

function docaiOverlayBlock(o) {
  if (!o || !o.image) return '';
  const boxes = o.blocks || [];
  const pct = v => (Math.max(0, Math.min(1, Number(v) || 0)) * 100).toFixed(2) + '%';

  const head = `
      <div class="docai-overlay-h">
        <b>版面坐标总览</b>
        <span class="muted small">第 ${o.page_no} / ${o.page_count} 页 · ${boxes.length ? boxes.length + ' 个版面块' : '无版面块'}${o.width ? ` · 渲染 ${o.width}×${o.height}` : ''}</span>
      </div>`;
  const note = o.note ? `<div class="docai-note">${docaiEsc(o.note)}</div>` : '';

  // 没有坐标就只放原图，不硬凑一个贴边的整图框
  if (!boxes.length) {
    return `
    <div class="card padded docai-overlay">${head}
      <div class="docai-overlay-grid solo">
        <figure class="docai-pane">
          <figcaption>原始页面</figcaption>
          <div class="docai-canvas" data-pane="0"><div class="docai-canvas-in">
            <img src="${o.image}" alt="原图" loading="lazy">
          </div></div>
        </figure>
      </div>
      ${note}
    </div>`;
  }

  const rects = boxes.map(b => {
    const [x0, y0, x1, y1] = b.bbox || [0, 0, 0, 0];
    const cls = DOCAI_BOX_COLOR[b.type] || 'p';
    return `<rect class="docai-bx docai-bx-${cls}"
      x="${pct(x0)}" y="${pct(y0)}"
      width="${pct(Math.max(0, x1 - x0))}" height="${pct(Math.max(0, y1 - y0))}"
      data-i="${b.i}" data-type="${docaiEsc(DOCAI_BOX_LABEL[b.type] || b.type)}"
      data-text="${docaiEsc(b.text)}" data-chars="${b.chars || 0}"></rect>`;
  }).join('');

  const kinds = {};
  boxes.forEach(b => { kinds[b.type] = (kinds[b.type] || 0) + 1; });
  const legend = Object.entries(kinds).map(([k, n]) => {
    const cls = DOCAI_BOX_COLOR[k] || 'p';
    return `<span class="docai-lg"><i class="docai-lg-dot docai-lg-${cls}"></i>${docaiEsc(DOCAI_BOX_LABEL[k] || k)} × ${n}</span>`;
  }).join('');

  return `
    <div class="card padded docai-overlay">${head}
      <div class="docai-overlay-grid">
        <figure class="docai-pane">
          <figcaption>原始页面</figcaption>
          <div class="docai-canvas" data-pane="0"><div class="docai-canvas-in">
            <img src="${o.image}" alt="原页面" loading="lazy">
          </div></div>
        </figure>
        <figure class="docai-pane">
          <figcaption>识别区域<span class="muted small">悬停看块内容</span></figcaption>
          <div class="docai-canvas" data-pane="1"><div class="docai-canvas-in">
            <img src="${o.image}" alt="标注页面" loading="lazy">
            <svg class="docai-svg" xmlns="http://www.w3.org/2000/svg">${rects}</svg>
            <div class="docai-tip" id="docai-tip"></div>
          </div></div>
        </figure>
      </div>
      ${legend ? `<div class="docai-legend">${legend}</div>` : ''}
      ${note}
    </div>`;
}

function docaiBindOverlay() {
  const tip = $('docai-tip');
  if (!tip) return;
  document.querySelectorAll('#view-docai .docai-bx').forEach(r => {
    r.addEventListener('mouseenter', () => {
      const text = r.dataset.text || '（空）';
      tip.innerHTML = `<b>${docaiEsc(r.dataset.type)}</b> · ${r.dataset.chars} 字`
        + `<div>${docaiEsc(text)}${text.length >= 120 ? '…' : ''}</div>`;
      tip.classList.add('on');
    });
    r.addEventListener('mousemove', e => {
      const cv = r.closest('.docai-canvas-in').getBoundingClientRect();
      const left = Math.min(e.clientX - cv.left + 12, cv.width - 240);
      const top = Math.max(8, e.clientY - cv.top - 10);
      tip.style.left = Math.max(8, left) + 'px';
      tip.style.top = top + 'px';
    });
    r.addEventListener('mouseleave', () => tip.classList.remove('on'));
  });

  // 两栏同步滚动：只按比例同步、并且锁一下，
  // 否则 A 的 scroll 事件改了 B、B 又反过来改 A，会互相打架抖成弹簧。
  const panes = Array.from(document.querySelectorAll('#view-docai .docai-canvas'));
  if (panes.length < 2) return;
  let lock = false;
  panes.forEach(src => {
    src.addEventListener('scroll', () => {
      if (lock) return;
      lock = true;
      const max = src.scrollHeight - src.clientHeight;
      const ratio = max > 0 ? src.scrollTop / max : 0;
      panes.forEach(dst => {
        if (dst === src) return;
        const dmax = dst.scrollHeight - dst.clientHeight;
        if (dmax > 0) dst.scrollTop = ratio * dmax;
      });
      requestAnimationFrame(() => { lock = false; });
    });
  });
}

function docaiStageIO(s) {
  const d = s.detail || {};
  let io = '';
  if (s.id === 'layout') {
    io = t('输入：上一步识别出的 Markdown 文本 → 输出：{n} 个区块（标题 / 正文 / 表格 / 列表 / 代码）', { n: d.block_count || 0 });
  } else if (s.id === 'recognize') {
    const src = d.input === 'pdf' ? t('PDF 文件') : t('图片文件');
    io = t('输入：{src} → 输出：{n} 字识别文本', { src, n: s.output_chars || 0 });
  } else if (s.id === 'structure') {
    io = t('输入：区块列表与 Markdown 管道表 → 输出：{t} 张表，{c} 个单元格', { t: d.table_count || 0, c: d.cells_total || 0 });
  } else if (s.id === 'semantic') {
    const mode = d.mode === 'llm' ? t('LLM 抽取') : t('规则兜底 mode=rule');
    io = t('输入：结构化 Markdown → 输出：字段 JSON（{mode}）', { mode });
  }
  return io ? `<div class="docai-stage-io">${docaiEsc(io)}</div>` : '';
}

function renderDocaiStage(s, last) {
  return `
    <div class="docai-stage${last ? ' last' : ''}">
      <div class="docai-rail"><span class="docai-dot"></span></div>
      <div class="card padded docai-stage-card">
        <div class="docai-stage-h">
          <span class="docai-num">${s.step}</span>
          <b>${docaiEsc(s.label)}</b>
          ${docaiBadge(s.status)}
          <span class="docai-ms">${s.ms} ms</span>
        </div>
        ${docaiStageIO(s)}
        <div class="docai-stage-b">${docaiStageBody(s)}</div>
      </div>
    </div>`;
}

function docaiStageBody(s) {
  if (s.id === 'layout') return docaiLayoutBody(s);
  if (s.id === 'recognize') return docaiRecognizeBody(s);
  if (s.id === 'structure') return docaiStructureBody(s);
  if (s.id === 'semantic') return docaiSemanticBody(s);
  return '';
}

function docaiLayoutBody(s) {
  const d = s.detail || {};
  const bars = Object.entries(d.share_pct || {})
    .sort((a, b) => b[1] - a[1])
    .map(([k, v]) => `
      <div class="docai-bar-row">
        <span class="docai-bar-k">${docaiEsc(DOCAI_CN[k] || k)}</span>
        <div class="docai-bar"><i style="width:${Math.max(v, 1)}%"></i></div>
        <b>${v}%</b>
        <i class="muted small">${(d.chars_by_type || {})[k] || 0} 字</i>
      </div>`).join('');

  const blocks = (s.blocks || []).map(b => `
    <div class="docai-block">
      <span class="docai-block-t t-${b.type}">${docaiEsc(DOCAI_CN[b.type] || b.type)}</span>
      <span class="docai-block-o">#${b.order}</span>
      <span class="docai-block-p">${docaiEsc(b.preview || '')}</span>
      <span class="docai-block-c">${b.chars}</span>
    </div>`).join('');

  return `
    <div class="docai-metrics">
      <div><span class="muted small">区块数</span><b>${d.block_count || 0}</b></div>
      <div><span class="muted small">标题层级</span><b>H${d.heading_depth || 0}</b></div>
      <div><span class="muted small">类型分布</span><b>${Object.entries(d.by_type || {}).map(([k, v]) => `${DOCAI_CN[k] || k}×${v}`).join(' · ') || '—'}</b></div>
    </div>
    <div class="docai-bars">${bars}</div>
    <div class="docai-blocks">${blocks || '<div class="muted small">没有切出区块</div>'}</div>
    ${s.truncated ? '<div class="muted small">只展示前 40 块</div>' : ''}`;
}

function docaiRecognizeBody(s) {
  const d = s.detail || {};
  const warn = d.degraded
    ? `<div class="docai-note warn">${d.engine === 'failed' ? t('失败原因') : t('降级原因')}：${docaiEsc(d.reason || '未给出原因')}</div>` : '';
  return `
    <div class="docai-metrics">
      <div><span class="muted small">引擎</span><b>${docaiEsc(d.engine || '—')}</b></div>
      <div><span class="muted small">字符数</span><b>${d.chars || 0}</b></div>
      <div><span class="muted small">页数</span><b>${d.pages || '—'}</b></div>
    </div>
    ${warn}
    <details class="docai-out"><summary>看识别原文（${s.output_chars || 0} 字）</summary>
      <pre class="docai-pre">${docaiEsc(s.output || '')}</pre></details>`;
}

function docaiMarkdownTable(md) {
  const lines = String(md || '').split('\n').filter(l => l.trim().startsWith('|'));
  if (!lines.length) return '';
  const split = l => l.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim());
  const head = split(lines[0]);
  const body = lines.slice(1).filter(l => !/^\|?[\s:\-|]+$/.test(l.trim())).map(split);
  const th = head.map(h => `<th>${docaiEsc(h)}</th>`).join('');
  const tr = body.map(r => `<tr>${r.map(c => `<td>${docaiEsc(c)}</td>`).join('')}</tr>`).join('');
  return `<div class="table-wrap docai-table"><table class="table"><thead><tr>${th}</tr></thead><tbody>${tr}</tbody></table></div>`;
}

function docaiStructureBody(s) {
  const d = s.detail || {};
  if (!(s.tables || []).length) {
    return `<div class="docai-metrics"><div><span class="muted small">表格</span><b>0</b></div></div>
      <div class="docai-note">这一份没有可还原的表格（图片走视觉模型时，表格要靠模型自己输出管道表）。</div>`;
  }
  const tables = s.tables.map(t => `
    <div class="docai-tablecard">
      <div class="docai-tablecard-h">
        <b>表 ${t.order}</b>
        <span class="muted small">${t.rows} 行 × ${t.cols} 列 · ${t.cells_total} 个非空单元格</span>
        <span class="badge ${t.ragged_rows ? 'badge-amber' : 'badge-green'}">${t.ragged_rows ? '列数不齐 ' + t.ragged_rows + ' 行' : '结构稳定'}</span>
      </div>
      ${docaiMarkdownTable(t.markdown)}
    </div>`).join('');
  return `
    <div class="docai-metrics">
      <div><span class="muted small">表格数</span><b>${d.table_count || 0}</b></div>
      <div><span class="muted small">单元格</span><b>${d.cells_total || 0}</b></div>
      <div><span class="muted small">阅读顺序</span><b class="docai-order">${docaiEsc(d.reading_order || '—')}</b></div>
    </div>
    ${tables}`;
}

function docaiSemanticBody(s) {
  const d = s.detail || {};
  const j = s.json || {};
  const modeBadge = `<span class="badge badge-${d.mode === 'llm' ? 'purple' : 'amber'}">${docaiEsc(d.mode === 'llm' ? t('LLM 抽取') : t('规则兜底 mode=rule'))}</span>`;
  const chips = [
    j.document_type ? `<span class="docai-chip">类型 · ${docaiEsc(j.document_type)}</span>` : '',
    j.title ? `<span class="docai-chip">标题 · ${docaiEsc(j.title)}</span>` : '',
    `<span class="docai-chip">章节 ${(j.sections || []).length}</span>`,
    `<span class="docai-chip">表格 ${(j.tables || []).length}</span>`,
    `<span class="docai-chip">参数 ${(j.metrics || []).length}</span>`,
  ].join('');

  const metrics = (j.metrics || []).length ? `
    <div class="docai-kv">${(j.metrics).map(m =>
      `<div class="docai-kv-row"><span>${docaiEsc(m.name)}</span><b>${docaiEsc(m.value)}<i>${docaiEsc(m.unit || '')}</i></b></div>`).join('')}</div>` : '';

  return `
    <div class="docai-metrics">
      <div><span class="muted small">抽取方式</span><b>${modeBadge}</b></div>
      <div><span class="muted small">说明</span><b>${docaiEsc(d.note || '—')}</b></div>
    </div>
    <div class="docai-chips">${chips}</div>
    ${metrics}
    <details class="docai-out"><summary>看完整 JSON</summary>
      <pre class="docai-pre">${docaiEsc(JSON.stringify(j, null, 2))}</pre></details>`;
}

/* 视图首次进入时兜底绑定拖拽 */
document.addEventListener('DOMContentLoaded', () => {
  if ($('docai-file')) docaiBindDrop();
});
