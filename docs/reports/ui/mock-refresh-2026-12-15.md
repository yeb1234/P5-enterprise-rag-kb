# P5 知识库静态 Mock · 快照刷新与验收报告（2026-12-15）

## 1. 这次做了什么

把作品集里旧的 P5 静态 Demo（2026-11-16/19 的快照）整体换成「当前系统」的快照版，追加管理员 / 普通员工视角预览开关，并补一个可单文件直接打开、也可直接丢静态托管的版本。

- 旧版位置：`C:\FinalProjectYeb\_portfolio\demos\p5-kb\kb\`（更新前已整包备份到 `_portfolio\.backup\p5-kb-kb-20261215`）
- 新版多文件：`C:\FinalProjectYeb\_portfolio\demos\p5-kb\kb\`（9 个文件，前端与真实站同源）
- 新版单文件：`C:\FinalProjectYeb\P5F 企业级知识库项目\delivery\mock\p5-kb-mock.html`（约 914 KB，CSS/JS 全内联）
- 公网包：`C:\FinalProjectYeb\_portfolio\dist-public\`（`build-public.ps1` 重跑，142 文件 / 43.96 MB，已含新 Demo）

## 2. 数据从哪来

不是手写假数据，全部是 2026-12-15 对真实服务（12305）抓的运行快照：

| 来源 | 内容 | 落地文件 |
| --- | --- | --- |
| 33 个 GET 接口 | 文档 204 条、badcase 60 条、会话 389 条、审计 200 条、用户 40 条、知识路由 / 安全 / 评测等 | `runtime/work/mock-snapshot/snapshot.json` |
| 2 个 POST 演示接口 | 解析探针、文档结构化 | `api_parse_probe.json`、`api_docai_analyze.json` |
| 9 组检索变体 | 含 BOM / 物料清单 / 物料编码，及一条 0 命中的「量子纠缠」降级样本 | `search-variants.json` |

只在 GET 不存在的接口上做了合成：`/api/knowledge/policy`、`/api/parse/strategy`、`/api/runtime/cache-policy`、`/api/safety/policy` 都是只写接口；`/api/evaltest/runs/{id}` 详情由列表汇总合成。

## 3. 交互覆盖

`mock.js` 拦截 `/api/*`，按真实接口形状作答：

- 登录 / 注册 / 登出 / me；预置 `kb_token`，打开直接进工作台
- SSE 流式问答：逐字推送 + 三段式答案 + 3 条引用 + 「流式完成」
- 检索预览：按问题做二元字组匹配，返回对应快照；匹配不到走 0 命中降级
- badcase：状态 / 来源 / 任务 / 关键词 / 日期过滤，CSV / JSON 导出（CSV 是真 CSV，带 BOM）
- 上传探针与文档结构化：按上传文件名 / 大小改写快照结果
- 写操作统一回 `{ok:true}`，不落库；刷新回快照状态

## 4. 验收记录

| 项 | 结果 | 证据 |
| --- | --- | --- |
| 16 个视图逐个点击 | 通过，无 console error / warn | 浏览器冒烟（home/chat/docs/search/tasks/eval/evaltest/parsing/docai/knowledge/admin/audit/settings/system/runtime/safety） |
| 流式问答 | 通过：答案完整、3 条引用、尾部「流式完成」 | `assets/mock-chat-2026-12-15.png` |
| 检索 BOM 查询 | 通过：命中 4 块，最高分 0.285，首条为《合格供应商名录（2024版）》 | `assets/mock-search-2026-12-15.png` |
| badcase 筛选 | 通过：状态选「已解决」后 60 → 30 条 | `assets/mock-admin-2026-12-15.png` |
| CSV 导出 | 点击无报错（浏览器内 blob 下载） | 同页截图 |
| 管理员 / 员工视角开关 | 通过：导航收起管理后台/审计/模型设置，徽标「员工 · 预览」，蓝色提示条 | `assets/mock-employee-2026-12-15.png` |
| 单文件 `file://` | 通过：自动登录、问答流式、引用齐全、无 CORS 报错 | 浏览器实测（`?t=2` 强刷） |
| 多文件版解析台入口 | 保留 `../parse/index.html`（单文件版按设计禁用该入口） | 浏览器实测 href |
| 公网包一致性 | `mock-data.js` 源与 `dist-public` 副本 SHA256 前 12 位一致（`3A8F0A7534A6`） | `Get-FileHash` |

## 5. 过程中修掉的一个真实缺陷

单文件用 `file://` 打开时，`fetch('/api/auth/me')` 被解析成 `file:///C:/api/auth/me`，`URL.pathname` 带盘符（`/C:/api/...`），Mock 匹配不上 `/api/` 前缀，请求落到真实网络并被 CORS 拦截，页面报 `Failed to fetch`。

修复：拦截层统一 `url.pathname.replace(/^\/[A-Za-z]:/, '')` 后再匹配。同步改了 `build_p5_mock.py` 模板并重建，`file://` 复测通过。这条如果没测单文件，上传后现场演示会直接登录失败。

## 6. 边界（演示时主动说明）

- 数据是 2026-12-15 快照，不是实时库；写操作不落库，刷新即回滚
- 静态版不接真实模型：问答是预置话术 + 快照引用；真实耗时 / token 用量在「评估测试」页口径里
- 单文件版不含：知识图谱、部门权限、新版 React 控制台、解析工作台（多文件版保留解析台入口）
- 多文件版建议整目录上传；只传单个 `index.html` 会缺 `app.js` / `mock-data.js`

## 7. 以后怎么更新

```powershell
# 1) 真实服务起着（12305），重抓快照
python runtime\work\snap_mock_api.py
python runtime\work\snap_search.py

# 2) 重建多文件 + 单文件（内部会备份旧版、复制当前前端、注入 mock、打版本号）
python runtime\work\build_p5_mock.py

# 3) 需要公网包时
& C:\FinalProjectYeb\_portfolio\build-public.ps1
```

资源 URL 带 `?v=<日期>-<mock-data sha1 前 6 位>`，重建即换版本号，不会读到旧缓存。