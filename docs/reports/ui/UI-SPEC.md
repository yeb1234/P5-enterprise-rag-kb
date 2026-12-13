# P5F 前端精修 · 并行施工契约（SPEC）

> 本文件是并行改前端的唯一口径。所有子智能体只按本契约干活，冲突由合并脚本按标记裁决。
> 目标：16 个入口全部真实可用、视觉一致、五档宽度不破版；不改后端语义、不编造能力。

## 0. 事实基线

- 项目根：`C:\FinalProjectYeb\P5F 企业级知识库项目`
- 前端只有 4 个共享文件：`index.html`（各视图 markup 在 `<section id="view-*">`）、`style.css`、`app.js`（各视图 loader/render）、`i18n.js`（中文原文即 key 的英文字典）。`docai.css` / `docai.js` 只服务「文档结构化」页。
- 已完成、**谁都不要碰**：`view-home`（工作台概览）、`view-chat`（智能问答）、侧栏以外的全局壳逻辑、`.nav` 的品牌/头像/页脚结构（导航密度只由地基统一改一次）。
- 静态文件不进 dev server：所有验证都走「独立预览端口 + 无头截图」，**不要 docker cp、不要 restart 容器、不要提交 Git**（线上容器由 Organizer 统一部署一次）。
- 真实数据现象（**不是 UI bug，别去"修"**）：169 条文档（137 ready / 32 error）、chat_logs 有重复 schema 行、历史会话 293 条且重复、问答引用里混入 sample-manual.txt 之类不相关文档。这些是检索/数据层问题，本轮只负责让页面把这些真实状态呈现清楚。

## 1. 每人一套独立预览环境（互不干扰）

```powershell
# 起自己的预览端口（静态文件读自己的工作副本，/api 反代到 8765 真实后端）
.venv\Scripts\python.exe scripts\ui_preview.py --root work\ui\<你的目录> --port <你的端口>
# 浏览器打开 http://127.0.0.1:<端口>/?demo=admin 会自动登录演示管理员

# 装帧 + 版面自检（本机无头 Chrome，独立进程，不抢别人的浏览器）
node scripts\ui_shot.js --url "http://127.0.0.1:<端口>/" --views <view,view> `
     --out-dir report\ui\<你的目录> --width 1440 --height 900
```

`ui_shot.js` 会打印每个视图的自检 JSON：`docOverflowX`（页面级横向溢出，必须 false）、
`offenders`（越界元素）、`tableScroll`（在容器内滚动的宽表，这是**允许**的）、`navScroll`。
`node` 路径：`C:\Users\yeb12\AppData\Local\Doubao\User Data\sandbox_runtime\bases\fa694f517e5995233c80a9a8db5212c2\node\node.exe`。

改完随手跑 `node --check webapp\static\app.js`（工作副本同名文件）自检语法。

## 2. 只写自己那一格（合并脚本靠这个裁决冲突）

| 文件 | 你能改的 | 你不能改的 |
|---|---|---|
| `index.html` | 你名下 `<section id="view-*">` 内部；`<section>` 起止行本身不许动 | 其他 section、`<nav>`、顶栏、登录页、`<script>` 标签 |
| `style.css` | 只在 `/* >>> UI:<你的组> START >>> */` 与你组的 END 之间追加 | 标记之外任何一行（要改公共规则就在报告里提出来） |
| `i18n.js` | 只在你组 `/* >>> UI:<组> START >>> */` 之间加 `'中文': 'English',` 条目 | 标记之外任何一行 |
| `app.js` | 你名下视图的 loader / render 函数体（函数签名行保持不动） | 其他视图的函数、`VIEW_META`、`switchView`、`initAppearance`、登录/鉴权、`api()` |
| `docai.css` / `docai.js` | 只有 G1 可改（文档结构化页专属） | 其他人一律不碰 |

新写的样式必须在组标记内；新写的中文文案必须在 `i18n.js` 补英文条目（漏了英文不会报错，但英文模式会露中文，算缺陷）。
**不要写 inline style 表达布局**（历史遗留的行内样式可以就地清理成 class）。

## 3. 视觉语言（唯一一套，谁都别另起）

沿用现有变量体系（`--primary/--surface/--border/--muted/--radius/--sp-*`），六套主题色 + 明暗两模式都要自然跟随。密度：卡片间距 16px，卡片内边距 18–20px，表格行高约 44px，正文 13–14px，标题层级只有三级。

### 3.1 页面骨架

```html
<section id="view-x" class="hidden">
  <div class="page-head">
    <div><h2>页面名</h2><p>一句话说清这页真实口径（不是营销文案）</p></div>
    <div class="head-actions">…刷新/导出等…</div>
  </div>

  <!-- 可选：顶部关键口径条（真实数字，来自接口或已渲染的统计） -->
  <div class="meta-strip">
    <div class="meta-item"><span>已上传文档</span><b>169</b></div>
    …
  </div>

  <section class="panel">
    <header class="panel-head"><h3>区块标题</h3><span class="ph-sub">副标题/口径</span>
      <div class="ph-actions">…</div></header>
    <div class="panel-body">…</div>              <!-- 表格用 <div class="panel-body flush"> -->
  </section>

  <p class="note"><b>口径边界：</b>…</p>
</section>
```

### 3.2 类名词汇表（地基已实现，直接用，不要自造同义类名）

| 类 | 用途 |
|---|---|
| `.page-head` / `.head-actions` | 页头（已有，勿重写） |
| `.meta-strip` / `.meta-item`(span+b) | 页头下的关键口径条，横向可换行 |
| `.panel` / `.panel-head`(h3+.ph-sub+.ph-actions) / `.panel-body` / `.panel-body.flush` | 带标题的区块，替代旧 `<div class="card"><div class="section-title padded">` 写法 |
| `.toolbar` (`input.input` + `select.select` + `.tb-right`) | 列表页工具栏：搜索 / 筛选 / 右侧操作 |
| `.chip-row` / `.chip` / `.chip.active` | 状态快筛（如 全部/已就绪/失败） |
| `.metric-grid` / `.metric`(`.m-label`/`.m-value`/`.m-hint`) | 指标卡 |
| `.table-wrap` | 宽表容器，**唯一**允许横向滚动的地方 |
| `.state-block`(`.state-block.is-loading/.is-error`) + `.st-ico`/`.st-title`/`.st-desc`/`.st-actions` | 空态 / 加载 / 错误 / 禁用态，全站统一 |
| `.note` | 口径边界、设计说明（灰底 + 左竖线，不抢主视觉） |
| `.split` | 2 列自适应（窄屏自动单列），替代硬塞 `.grid-2` |
| `.kv-line` / `.badge`(`-gray/-blue/-green/-amber/-red/-purple`) | 已有，继续用 |
| `.sub-tabs` / `.sub-tab` / `.sub-tab.active` | 页内分段切换（评估测试等多段页） |

JS 侧地基提供两个公共 helper，禁止各页重复实现：
`uiState(kind, title, desc, actionsHtml)` → 返回 `.state-block` 的 HTML 字符串（kind: `empty|loading|error`）；
`uiBadge(text, tone)` → `tone: gray|blue|green|amber|red|purple`。

### 3.3 状态与边界（硬要求）

1. 每页都要有：加载中（首屏骨架或 `.state-block.is-loading`）、空（说清"为什么空、下一步点哪里"）、错误（说清失败原因 + 重试按钮）。
2. 禁用/未实现的能力必须挂 badge：`只设计` / `演示级` / `仅管理员`，**不许说成已实现**。
3. 真实数字一律来自当前接口/已有内存态，宁可显示「—」也不编。
4. 表格列多时：`.table-wrap` 内 `overflow-x:auto`，首列不 sticky（避免深色/英文下错位）。

### 3.4 响应式（五档都要过）

1440 / 1280 桌面：首屏结构清楚，主信息不被挤到折线下；
1024 / 900：栏数降级（`.split`→单列），工具栏换行；
390 手机：`page-head` 竖排、指标卡 2 列、`.table-wrap` 内滚、点击目标 ≥ 36px。
英文（`setLang('en')`）与深色（`KBTheme.setMode('dark')`）三档主题色抽检不破版、不裁字。

## 4. 每组交付物（回答里必须给）

1. 改了哪几个视图、每个视图解决了什么真问题（一句一条，别写形容词）；
2. `ui_shot.js` 的 1440 自检 JSON（`docOverflowX` 必须 false）；
3. 390 与英文/深色的抽检结论（有截图路径更好）；
4. 你新增的类名清单 + 你**想改但没权限改**的公共规则（交回 Organizer 裁决）；
5. 任何"我没做到/做了但不确定"的边界，实话实说。

## 5. 禁止事项

- 引第三方库、改构建、改后端 API 语义、改 `webapp/` 之外的代码；
- 用假数据、假进度条、假图表充数；把占位能力写成已实现；
- `docker cp` / `docker restart` / `git commit`；
- 改动别的组的 section、组标记外追加样式、删除全局既有规则。
