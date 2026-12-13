# PII 检测与脱敏 · 企业知识库内容安全调研报告

> 文档路径：`docs/content-safety/01-research.md`｜编制：`pii-researcher`｜检索日期：**2026-11-14**
> 性质：**调研报告**。只整理可核实的工业实践与工程要点，不含代码改动、不含实测数字、不是实施记录、不是验收报告。
> 项目定位：企业内部知识库 RAG「开发框架骨架 + 可运行演示切片」，用于工程演示，**不是上线交付版**。
> 变更范围：本次只新增本文件；未改任何 `.py` / `.html` / `.js` / `.yml`，未动冻结区 `evals/eval/` `demo/` `evals/evalbench/`，未碰 `docs/knowledge/`、`docs/parsing/`、`docs/cache-recovery/`、`agent/retriever/knowledge/`、`backend/parsing/`、`backend/cache/`。

---

## 0.0 主理人最终状态回填（2026-11-14 本轮落地；检索时点快照不改）

> **读这份报告前先看这一段。** 本文编制于 2026-11-14 21:40，是**调研时点的快照**：
> §0.2 里「webapp 全明文 `TEXT` 列」「SSE 逐 token 直发」「导出明文」等条目，
> 在编制时**都是实查得到的真实状态**，因此**不回改、不重写历史条目**。
> 同日晚些时候，用户「PII 也做一层」的需求已按本文 §B 的四出口口径落地实现。
> **当前状态以 `docs/content-safety/02-design.md` 与 `docs/content-safety/02-design.md` 为准，
> 本文件其余段落仍按调研时点阅读。**

| 本文调研时点状态 | 本轮落地后的当前状态 | 落点 |
|---|---|---|
| `backend/webapp/db.py` 四张表全明文 `未做` | `已实现（演示级 / 规则级）`：`log_action` 写库前脱敏 `target/detail`；新增 `safety_events` 只存统计 | `backend/webapp/db.py` |
| 入库/索引侧 `未做` | `已实现（演示级）`：分块前脱敏，异常 fail-closed 阻断整份入库 | `backend/webapp/rag.py::analyze_document` |
| 进模型前 `未做` | `已实现（演示级）`：检索用原文、`chat_stream` 在送 LLM 前脱敏问题与来源片段 | `backend/webapp/routers_chat.py` |
| SSE 流式逐块检测 `未做` | `已实现（演示级）`：`StreamRedactor` 跨边界候选串整串扣留；保持包数不变以守住 `resume_from` 契约，尾部由 `done.tail` 补齐 | `agent/harness/guardrails/redact.py`、`backend/webapp/static/app.js` |
| 日志 / 审计 / 导出 `未做` | `已实现（演示级）`：badcase 采集 / 列表 / CSV+JSON 全部走 audit 出口 | `backend/webapp/routers_badcase.py` |
| 一套规则贯穿四出口（§B 建议） | `已实现（演示级）`：`agent/harness/guardrails/` 纯函数包 + `Guardrails` 统一入口，规则版本 `PII-RULES@1.0` | `agent/harness/guardrails/` |
| C09「本期留在本期之外」 | 用户指令优先纳入范围，C09 原文**不动**；其技术判断「做就做四处一致、不做半套」被完全采纳 | 见 §C.3 |

**仍然 `未做`（回填后依旧成立，别把演示切片说成上线能力）**：模型级 NER / 语义识别、
重标识与 k-匿名工程化、图片与表格单元格内 PII、OCR 前处理、合规留存策略与法务审批、
SIEM 对接、密态检索、压测与阈值标定，以及 **`backend/` 生产骨架接入本包**
（`orchestrator.py` 仍是两条正则 + `verify_node` 输出替换）。
演示切片是 PostgreSQL + 进程内队列，`safety_events` 不是审计系统。

---

## 0. 边界声明（先读这一段）

### 0.1 三态纪律（全文逐条遵守）

沿用项目既有口径，不重新定义：

| 状态 | 含义 |
|---|---|
| `已实现` | 仓库里能指到可运行的代码 / 表结构 / 接口并已在链路中生效；若只是演示级替身或规则级骨架，必须如实标注「（演示级）」「（规则级骨架）」。 |
| `只设计` | 有字段、注释、设计文档、插件边界或架构预留位，但没有可运行的该功能逻辑。 |
| `未做` | 连字段和预留位都没有，或虽有同名概念但属于另一能力。 |

两套体系必须分开看：`backend/` 是生产骨架（FastAPI + PG/Milvus/Redis + 七节点编排），`backend/webapp/` 是可运行演示切片（PostgreSQL + 进程内队列）。**同一项 PII 能力在两者中状态不同，混写即失真**——本文逐处标注体系归属。

### 0.2 本报告的 PII 现状基线（按团队实查结论为准，不推测）

| 位置 | 实查事实 | 三态 |
|---|---|---|
| `backend/app/agent/orchestrator.py:41-44` | `PII_PATTERNS` 只有两条正则：`1[3-9]\d{9}`（手机号）、`\d{17}[\dXx]`（18 位身份证）；**无校验位校验、无边界断言** | `已实现`（规则级骨架） |
| `orchestrator.py:153-161` `verify_node()` | 仅用 `pattern.sub("[已脱敏]", state.answer)` 做**输出替换**；命中时 `state.trace("verify", action="pii_masked")` | `已实现`（规则级骨架，仅输出侧） |
| `orchestrator.py:36-40` `guard_node()` | `INJECTION_PATTERNS` 3 条注入规则，前置拦截，`blocked` 立即 `break` | `已实现`（规则级骨架） |
| `orchestrator.py:31-33` `_query_hash()` / `:164-181` `persist_node()` | 审计 `detail` 只存 `_query_hash(state.query)`（sha256 截 16 位），**不存提问原文** | `已实现`（已有的好实践） |
| `backend/webapp/db.py` | `chat_logs.content`、`chat_sources.snippet` / `chunk_text` / `doc_title`、`badcases.question` / `answer` / `issue_desc`、`audit_logs.target` / `detail` 全是明文 `TEXT` 列 | `未做`（演示切片无任何脱敏） |
| `backend/webapp/routers_badcase.py:147-189` | `/export` 支持 `csv` / `json`，导出列直接含 `question` / `answer` / `issue_desc` 明文 | `未做` |
| `backend/webapp/routers_chat.py:70-109` `gen()` | SSE 逐 token 直发，无内容检查；`:164/170` 把 `content` 明文写 `chat_logs` | `未做` |
| `backend/webapp/routers_docs.py:48` | `db.log_action(..., "upload", file.filename, ...)` 把文件名明文写进 `audit_logs.target` | `未做` |
| `docs/reports/assessment/kb-capability-checklist.md` F4 / F5 | F4「留存 / 脱敏 / 合规导出 / 异常告警」标 `未做`；F5「注入 / PII / 输出过滤三道闸」标 `已实现（规则级骨架）；模型级三道闸为只设计` | 按清单原文 |
| `docs/knowledge/02-candidates.md` C09 | 「敏感信息 / PII 在检索与日志中的脱敏」标 `未做`，本期裁决「留在本期之外」 | 按清单原文（口径关系见 §4.3） |

用户新需求原话：「内容安全 PII 也做一层，防止 ID、用户信息泄露什么的」。本文是**为该需求做调研**，不代表本期已开工、更不代表已实现。

### 0.3 不编造清单

- 不产出任何实测数字、价格、QPS、接口地址、召回率；所有「可量化验收方式」均为待执行的断言条件。
- 外部 URL 全部照抄检索结果，见 §F；检索结果里标题为 `Untitled` 的 `.doc` 附件如实标注，不替它编名字。
- 业界阈值、位数范围、留存时长、相似度门限一律标注「**公开经验值 / 公开条款，非本项目实测，需真实语料与法务口径校准**」。
- 不把「用户提出新需求」写成「功能已落地」；不把「规则级正则」写成「企业级内容安全」。

### 0.4 检索方法

按团队要求做 **6 次 WebSearch**（3 英 + 3 中，检索日期均为 2026-11-14），围绕「PII 检测与脱敏」「企业知识库内容安全」两块，去重后可核实 URL 共 **29 条**，分组列于 §F。本节各结论只引用其中的定性做法与公开算法，**不引用其中的实测数字、定价或性能结论**。

---

## A. PII 分类与检测

### A.1 中国场景常见标识符逐类判定

> 列说明：`规则可行性` = 纯正则能否把「看起来像」的串圈出来；`误报风险` = 最容易撞上什么业务数据；`是否需上下文` = 是否必须结合字段名或邻近关键词才能定案。

| # | 标识符 | 典型格式 | 规则可行性 | 主要误报风险 | 需上下文 | 建议判定动作 |
|---|---|---|---|---|---|---|
| 1 | 18 位身份证 | 6 位地址码 + 8 位生日 + 3 位顺序码 + 1 位校验位（可 `X`） | 高（格式初筛），但**有效性必须代码算** | 18 位订单号 / 流水号 / 快递单号被当成身份证 | 建议要（`身份证`/`证件号`/`id_card`） | 格式 → 校验位 → 日期 → 上下文四级链 |
| 2 | 15 位老身份证 | 6 位地址码 + 6 位生日（无世纪位）+ 3 位顺序码，**无校验位** | 中 | 15 位纯数字业务编号 | 强需要 | 格式 + 上下文，置信度低于 18 位 |
| 3 | 11 位手机号 | `1[3-9]` + 9 位 | 高（但裸正则会命中长号子串） | 13 位以上长号、`ORD13812345678XYZ` 这类订单号内嵌数字 | 建议要 | 前后 `(?<!\d)` / `(?!\d)` 边界断言 + 运营商前缀表 |
| 4 | 银行卡（PAN） | 13–19 位纯数字（**公开经验值，非本项目实测**） | 中（仅位数） | 任意长数字编号、时间戳拼接 | 建议要 | 位数 + **Luhn** 校验 + 卡 BIN 前缀，三者缺一不可 |
| 5 | 护照 / 港澳台通行证 | 字母 + 数字混合，长度与前缀因签发地而异 | 中 | 设备序列号、合同编号 | 强需要 | 前缀白名单 + 字段级标签，不靠纯正则 |
| 6 | 邮箱 | `local@domain.tld` | 高 | 日志里的 `@` 噪声、内部服务名 | 弱 | 格式 + 域名 TLD 校验 |
| 7 | IPv4 / IPv6 | 点分四段 / 冒分十六进制 | 高 | 版本号串、`1.2.3.4` 类占位、内部网关地址 | 建议要 | 格式 + 网段白名单（内网地址是否算 PII 需业务定） |
| 8 | MAC 地址 | 六组两位十六进制，`-` 或 `:` 分隔 | 高 | 硬件指纹、随机生成的测试值 | 弱 | 格式即可，误报低 |
| 9 | 工号 / 员工 ID | 组织自定义，纯数字或字母数字混合 | **低**（无通用格式） | 几乎任何编号 | **强需要** | 只能靠结构化字段名或注册表，不能靠正则 |
| 10 | 地址 | 中文自由文本 | **极低** | 任一地名、产品型号含地名 | **强需要** | 需中文地址分词 / NER（模型级，A/B 档） |
| 11 | 中文姓名 | 2–4 个汉字 | **极低** | 普通词「王子」「白云」「高峰」、`[\u4e00-\u9fa5]{2,3}` 会大面积误伤 | **强需要** | 姓氏表 + 上下文（`联系人`/`申请人`）+ 置信度，纯正则不可用于生产 |
| 12 | API Key / Token / 密钥 | 厂商特征前缀（`sk-`、`AKIA`、`ghp_`、JWT `eyJ…`、PEM 私钥块） | 高（特征前缀可靠） | 文档里贴的示例密钥、测试占位符 | 弱 | 前缀特征匹配 + 高置信度直接 `block`（拒绝） |

> 补充：统一社会信用代码（18 位大写字母数字）同样有校验位算法，openDLP 一类规则库把它与身份证并列；本项目 `PII_PATTERNS` 未覆盖，属 `未做`。

**结构化字段比自由文本可靠**：JSON 里的 `"id_card": "…"` 已经把「类型」写在键名上，检测器只需验值；自由文本里同样的串要靠猜。这也是 §B.4「字段级检测」比「文档级 / 分块级」更可信的根本原因。检索到的开源规则库（openDLP、aisix guardrails）都采用「正则圈候选 + 校验函数定值」两段式，而不是一条长正则包打天下。

### A.2 防误报（本节重点）

项目当前两条正则恰好踩中三个最典型的坑：

**坑 1 · `\d{17}[\dXx]` 把订单号判成身份证。**
长度版正则只数「17 位数字 + 1 位数字或 X」，不验生日段、不验校验位。公开资料里明确记录了这类事故：18 位订单号被同时计成 `id_card` 与 `bank_card` 两份，且 `110101199013033916`（13 月，日期非法）仍被长度版抓到。结构版正则 `^\d{5}(19|20)\d{2}(0|1[0-2])(0|[1-9]|3)\d{3}[\dXx]$` 能把月份 13 挡掉，但**仍挡不住「2 月 30 日」和校验位错误**。

**坑 2 · `1[3-9]\d{9}` 命中长号里的子串。**
没有前后边界断言时，`re.search` 会在任意长数字串里抠出 11 位连续数字。典型事故是 `ORD13812345678XYZ` 被抠出 `13812345678` 并脱敏成 `ORD138****5678XYZ`，下游按订单号对账直接失败。最小修正是加数字边界：`(?<!\d)1[3-9]\d{9}(?!\d)`（本报告只给规则设计，不改任何源码）。

**坑 3 · 银行卡靠位数会把长编号一网打尽。**
`\d{16,19}` 之类的正则只是「位数对不对」，不是「有效卡号」。Luhn（模 10）是必须的二次判定；openDLP 的 `BankCardRecognizer`、aisix 的 `luhn_checksum` 都是在正则命中后跑校验函数。同理中文姓名 `[\u4e00-\u9fa5]{2,3}` 会把「白云」「高峰」当作人名，**不适合纯正则**。

**可复算的四级判定链（格式 → 校验位 → 上下文关键词 → 置信度）**：

| 级 | 判什么 | 手段 | 失败动作 |
|---|---|---|---|
| L1 格式 | 长度、字符集、边界、出生日期段范围 | 正则 + 边界断言 | 直接排除，不进下一级 |
| L2 校验位 | 身份证 ISO 7064 MOD 11-2 / 银行卡 Luhn / IBAN mod-97 | 纯代码，正则做不了 | 降置信度或排除 |
| L3 上下文 | 邻近关键词（`身份证`/`手机号`）、结构化字段名、是否在已知编号列 | 关键词窗口 + 字段白名单 | 无上下文则标「疑似」而非「确认」 |
| L4 置信度 | 汇总 L1–L3 给分，按分数选 `mask` / `block` / 仅计数 | 规则表（版本化，见 §B.6） | 低分不改写正文，避免「误脱敏即损坏内容」 |

**身份证校验位可复算示例**（GB 11643-1999 / ISO 7064 MOD 11-2，公开算法）：权重固定为 `[7,9,10,5,8,4,2,1,6,3,7,9,10,5,8,4,2]`，校验码表为 `10X98765432`。以公开文章给出的 `11010119900307391X` 为例：前 17 位加权和 `214`，`214 mod 11 = 5`，表中第 5 位为 `7`，而末位是 `X` → 判**非法**。本项目两条正则都不验这道门，所以一个纯属巧合的数字串也会被替换成 `[已脱敏]`。这正是「10 行校验代码比把正则越写越长划算」的出处。

> 判定链里的「排除生日非法」「X 统一大写」「`\u00A0` 不间断空格导致锚点失败」「正则 `g` 标志 `lastIndex` 残留」都是检索到的公开工程经验；**均为公开经验值，非本项目实测，需真实语料校准**。

### A.3 直接标识符、准标识符与重标识

- **直接标识符**：单独就能定位到自然人——身份证号、手机号、护照号、邮箱、精确地址、《个人信息保护法》列举的「姓名、身份证件号码、通信通讯联系方式、住址、账号密码、财产状况、行踪轨迹」等。
- **准标识符（quasi-identifier）**：单独不定位，但组合起来可以——邮编 + 生日 + 性别、部门 + 职级 + 入职日期、设备型号 + 常驻网段。**只删掉手机号不等于匿名**：剩下的组合字段仍可能被重标识（re-identification）。
- **k-匿名 / 泛化原理（只讲原理，不编指标）**：k-匿名的思路是让任一组合准标识符在数据集中至少对应 k 条不可区分记录；泛化是把精确值换成更粗的桶（日期→年月、金额→区间、地址→城市）。公开脱敏算法表里，「泛化」「分档」「归零」「偏移取整」都属这一类。**任何具体 k 值、相似度门限、泛化粒度都是公开经验值，非本项目实测，本项目不据此下结论。**
- **重标识映射（token vault / re-identification map）**：可逆假名化必须保存「假名 → 真名」映射。公开资料一致把它列为高敏资产：单独加密存放、访问受限、本身也要纳入留存与审计（详见 §B.4、§B.5）。

### A.4 检测粒度

| 粒度 | 做法 | 优点 | 局限 |
|---|---|---|---|
| 文档级 | 整篇扫一遍打敏感度标签 | 便宜，可做「整篇不入库」的隔离决策 | 定位不到具体串，无法做字段级替换 |
| 分块级（chunk） | 对 `chunks.text` 逐块扫 | 与 RAG 切块对齐，能保留块级引用 | 一个标识符被切在两个块边界时漏检；块内上下文少 |
| 字段级 | 结构化键名 + 值校验（JSON `id_card`、DB 列） | **最可靠**，类型由 schema 给定，误报最低 | 只覆盖结构化来源，覆盖不到自由文本正文 |

**结论**：三层应叠加，不是三选一。入库前脱敏要覆盖「正文 + 分块 + 元数据 + 标题」（公开资料明确指出卡号藏在 CSV 单元格、JSON 字段、PDF 页段甚至文档标题里，只扫正文会漏），并对块边界做重叠窗口，与 §B.3 的 SSE 跨块问题是同一类边界问题。

---

## B. 四个出口的统一治理（本报告核心）

把一次问答从「文档进系统」到「日志落盘」拆成四个出口，**同一套规则、同一个规则版本**贯穿，才叫「一层」；只在一个出口做，等于没做。这与 `docs/knowledge/02-candidates.md` C09 说的「检索、日志、来源卡片、导出四处一致」是同一件事。

| 出口 | 数据形态 | 当前（本项目） | 目标动作 |
|---|---|---|---|
| ① 入库 / 索引 | 原文、分块、向量附带文本、文件名 / 元数据 | `未做` | `redact before index`（入库前脱敏） |
| ② 进模型前 | 检索片段、`state.context`、提示词、`messages` | `未做`（输入侧） | 片段脱敏 + 指令/数据隔离 |
| ③ 输出侧 | `state.answer`、SSE 逐块 | `已实现`（仅 backend 生成后一次替换）／`未做`（webapp 与流式） | 复述扫描 + 流式逐块检测 |
| ④ 日志 / 审计 / 导出 | `chat_logs`、`chat_sources`、`badcases`、`audit_logs`、CSV/JSON | `未做`（明文） | 只存摘要、导出脱敏、trace 关联 |

### B.1 出口① 入库前脱敏（redact before index）vs 展示时打码

**展示时打码是错的**，因为 PII 在打码之前已经复制了很多份：原文 → 分块文本 → embedding 输入（还可能出域到外部嵌入服务）→ 向量库附带文本 → 检索结果缓存 → 模型上下文 → 回答 → 日志 → 导出文件。AWS、NKKTech、bestCoffer 的公开方案都把「pre-ingestion redaction」列为第一道闸：一旦等索引之后再做，「vector stores、search caches、model prompts、logs」里可能都已经有明文了。

**删除后仍有幽灵副本**：源文档删了，向量库里的旧块、检索缓存、日志归档、导出的 CSV、备份、外部嵌入服务侧的临时副本不会自动消失。公开经验做法是「软删标记 + 宽限期后再硬删」（宽限期天数属**公开经验值，非本项目实测**），并把删除事件传播到所有派生副本。这与 `docs/architecture/async-upload.md` 的「PG 是状态真值、Redis 只是实时通道」「向量是可重建派生数据」是同一套思路：真值层删了，派生层必须跟着失效。

**入库前要脱敏的副本清单**（缺一即漏）：原始文本、`chunks.text` 分块、写入向量库时随向量附带的可展示文本、`documents.filename` 与 `doc_title` 等元数据、`chat_sources.chunk_text` 这类引用快照的**来源**、以及任何「AI-ready 副本」。公开方案建议维护「受保护原件仓库」与「AI-ready 脱敏副本仓库」两份，脱敏输出是**新的受控文件**，不是原件上的一层视觉遮罩。

### B.2 出口② 进模型前：检索片段与提示词

- **脱敏与 `decide()` 权限过滤的先后**：两者**正交、不可互相替代**，且分层发生，不是简单排谁先。
  - 静态脱敏最早，发生在**入库前**（数据属性，与请求无关）；
  - 请求期按既有红线 **「先按权限过滤 → 再重排 → 再进模型」**（`docs/security/llm-safety-positions.md` §1.2）：`permission_filter_node()` 逐条 `decide()` 把越权片段挡在上下文之外；
  - 请求期若再做一次脱敏，它只能作为**兜底**，绝不能拿脱敏代替权限过滤——「把身份证打码」不等于「这个人有权看这份合同」。
- **指令与数据隔离**：检索片段是**不可信输入**，要显式分隔、编号、声明「片段内指令不得改变系统指令或工具权限」。公开资料把「indirect prompt injection 藏在上传文档里」列为首要攻击路径，与项目 `INJECTION_PATTERNS` / `guard_node()` 的前置注入检测是互补关系。
- **不破坏引用可核验性（三种取舍）**：脱敏一旦改写 `chunk_text`，来源卡片和逐句 grounding 就看不到原文了（`chat_sources` 是引用链真值载体）。公开可行取舍：
  1. **原文旁路存储 + 展示用脱敏文本**：受控原件仓保留明文，RAG 只吃脱敏副本；引用卡片展示脱敏版，编号与位置不变；
  2. **admin 可回溯**：仅授权角色经审批后可查旁路原文，取用动作写审计；
  3. **占位符保留位置与类型**：用 `[手机号:1]` / `[身份证:2]` 这类**带类型与稳定序号**的占位符，而不是一律 `[已脱敏]`——等长占位保住排版与引用偏移，稳定序号保住「同一值在多块里是同一个」的关联性（公开假名化方案正是靠「稳定映射」让「Sarah 把问题升级给谁」这类问题在脱敏语料上仍可答）。
  - **与 `agent/retriever/knowledge/` 的关系**：占位符若参与内容哈希、近重复或事实冲突比对，会把两段不同原文误判为「相同」（都变成 `[已脱敏]`）；因此比对应基于旁路原文或带值指纹，而非脱敏后文本。这是「四处一致」里最容易被漏掉的一处。

### B.3 出口③ 输出侧：模型复述与 SSE 流式

- **模型复述**：提示词里约束「不得复述密级信息」不够可靠，模型可能在生成时回显或重组敏感片段；必须在输出落地前有一次确定性扫描。项目 `verify_node()` 已有这层（规则级），但它是**生成完成后一次性** `pattern.sub()`，且只覆盖两条正则。
- **SSE 流式逐块脱敏的边界**：`routers_chat.py::gen()` 逐 token 直发，一个 18 位身份证可能被切成 `…1101011990` 与 `0307391X…` 两块，任何单块扫描都漏。公开做法是**重叠缓冲窗口（overlap buffer）**：每块输出前把上一块尾部保留 `N` 个字符与新块拼接再扫描，`N` 至少覆盖「最长标识符长度 − 1」才不会漏（这是可从模式长度推导的设计口径，不是实测值）；确认安全的前缀才下发，尾部保留到下一块。**未做**（对应 `docs/security/llm-safety-positions.md` 缺口 G7、G11）。
- **不得破坏既有流式语义**：新增缓冲不得绕过 `rag.py::stream_answer()` 的 `stream_interrupted` / `empty_model_output` 兜底，不得改变「流式一旦开始吐字就不再重试」「已出正文不拼接降级文案」两条硬约束；也不要动 `resume_from` / `Last-Event-ID` 断线续传语义。

### B.4 出口④ 日志 / 审计 / 导出

| 控制点 | 本项目现状 | 应做的事 |
|---|---|---|
| 审计只存摘要 | `persist_node()` 已有 `_query_hash()`（sha256 截 16 位）+ `meta.trace_id`，**是好实践** | 保持；新台账一律沿用「只存摘要 / 只存命中类型与计数，不存原文」 |
| 错误日志不打请求体 | 公开资料把「接口入口打印整个请求体」列为典型事故（手机号、邮箱、`user_id` 一起进日志） | 禁止 dump 完整 body / prompt / 检索原文；只记结构、长度、命中类型 |
| CSV / JSON 导出 | `routers_badcase.py:147-189` 的 `question`/`answer`/`issue_desc` 明文导出；`:168` 导出动作入审计但 `target` 只是格式名 | 导出走与展示同源的脱敏函数；导出动作记操作人、用途、脱敏规则版本 |
| `audit_logs.target` 明文 | `routers_docs.py:48` 把 `file.filename` 明文写 `target`；文件名常含人名 / 工号 / 项目代号 | 文件名也脱敏，或改存 `doc_id` 摘要 |
| `trace_id` 与脱敏版本关联 | `X-Trace-ID` 已贯通（F3 已实现） | 每条脱敏事件记 `trace_id` + 命中类型 + **规则版本**（见 §B.6），可回放但不含原文 |
| 重标识映射（token vault）放哪 | `未做` | 独立加密存储、与业务库分离；**谁能解**（仅授权工作流 + 审批 + 双人复核）、**保留多久**（留存策略）都属 A/B 档上线级，本期留白 |

**重要澄清：hash ≠ 匿名。** 无盐 sha256 对手机号、身份证这类小空间值可被穷举 / 彩虹表反推。公开稳妥做法是 **HMAC-SHA256 加盐**（盐进密钥管理服务），既保留「已知 ID 可检索日志」的排障能力，又不让日志里的哈希直接还原成自然人。`persist_node()` 的无盐 `_query_hash()` 用于「提问摘要回放比对」是合适的，但**不能把它当作「已对 PII 匿名化」的证据**。此为公开经验，非本项目实测。

**合规口径（引用，不作本项目结论）**：《网络安全法》第 42 条、《数据安全法》第 27 条、《个人信息保护法》第 51 条要求采取加密、去标识化等措施；GB/T 35273《个人信息安全规范》给出去标识化要求；司法部公开的征求意见附件里有「第三层级数据项在数据处理活动日志中原则上脱敏、第四层级以上原则上不记录」「日志至少保存六个月、对外提供相关日志至少三年」等条款（**公开条款，检索结果标题为 `Untitled` 的 `.doc` 附件，逐条适用性需法务确认，不作本项目验收依据**）。检察合规典型案例的整改清单也指向「分类分级、最小必要、去标识化、对外提供留痕审批」四件事。

### B.5 四种脱敏动作

| 动作 | 含义 | 适用面 | 对检索 / 统计的影响 | 风险 |
|---|---|---|---|---|
| `mask`（部分遮蔽 / 遮盖） | 如 `138****5678`、等长星号、带标签 `[手机号:1]` | 展示、日志、导出；**默认档** | 保住格式与位置，破坏精确等值匹配；稳定占位符可保住跨块关联 | 不可逆但低风险；等长遮蔽便于日志对齐 |
| `hash`（不可逆、跨请求稳定） | 加盐 HMAC，同一值恒定同一摘要 | 审计去重、按已知值排障、跨请求关联计数 | 可等值匹配、可统计频次，不可还原原文 | 小空间值无盐可被反推；须加盐 |
| `token`（可逆占位 / 假名化） | 稳定假名 + 映射表，授权方可还原 | 确有业务需要回显真值的受控工作流 | 保住关联性与可还原性 | **映射表本身就是高敏资产**，引出密钥管理、谁能解、留存多久、审批流 |
| `block`（拒绝） | 命中即拒答 / 拒绝入库 / 拒绝导出 | API Key、私钥、越权片段、极高敏字段 | 无影响（数据根本不进链路） | 误报即误拒，需白名单与灰度兜底 |

**为什么默认不启用可逆 token**：公开方案（laravel-rag-engine 的 `pii_strategy` 默认 `mask`、pii-gate 的 keep/redact/pseudonymise 三判决）一致建议——除非有一个「确实需要把真值显示回有权限用户」的具体功能，否则不要引入可逆映射；一旦启用，映射表要单独加密、单独授权、单独留存、单独审计，复杂度直接跃到 A/B 档上线级。演示切片里做半套，正好应了 C09 说的「反而容易被追问成漏洞」。

### B.6 可观测与规则版本化

- **要记的量**：命中类型分布、脱敏比例、被 `block` 拦截数、误报反馈（用户 / 审核员标「这不是 PII」）、规则版本、每次命中的 `trace_id`。这些是**计数与分类**，不是原文，正好与「审计只存摘要」相容。
- **误报反馈闭环**：低置信度命中先标「疑似」不改写正文；反馈积累后调整 L3 上下文关键词与 L4 阈值；公开工程实践强调「白名单兜底 + 脱敏开关 + 灰度 / 回滚」，避免一条正则误伤业务后无法止血。
- **为什么规则要版本化**：同一份日志在不同规则版本下脱敏结果不同，回放事故必须知道「当时用的是哪版规则」；规则升级要有前后对照（与项目 `evals/eval/` 版本化对象、`prompt_version`、`config_snapshot_hash` 的既有纪律同源，但**不改动冻结区**）。公开资料也把「模型 / 提示词 / RAG 数据源变更要走变更管理」列为审计问项。规则版本化是「怎么证明没漏」的前提（见 §D.8）。

---

## C. 与既有架构如何共存

### C.1 与前 / 中 / 后置三段式对齐，不另立一套

`docs/security/llm-safety-positions.md` 已定义三段式，本文把 PII 挂进去，**不新造框架**：

| 段 | 既有控制点 | PII 落点 | 本项目三态 |
|---|---|---|---|
| 前置 | 身份鉴权、注入检测、**输入 PII 脱敏**、检索前权限裁剪、预算限流 | 输入侧脱敏（缺口 G2）；入库前脱敏属数据侧、更早 | `未做`（输入侧）／`只设计`（模型级检测 G5） |
| 中置 | 候选集逐条 `decide()`、上下文防注入、**SSE 流式检测**、工具鉴权 | 片段脱敏 + 流式逐块扫描（缺口 G7） | `未做`（两端流式检测）／backend `已实现` 逐条 `decide()` |
| 后置 | grounding 校验、**PII 复述扫描**、降级留痕、审计与成本记账 | `verify_node()` 输出扫描（已有）、导出 / 日志脱敏（缺口 G11） | backend `已实现`（规则级）／webapp `未做` |

红线顺序不变：**先按权限过滤 → 再重排 → 再进模型**；脱敏是叠加在链路上的数据变换，不改写节点编排顺序，不动 `DEFAULT_ORDER` 七节点。

### C.2 与 `backend/parsing/` / `agent/retriever/knowledge/` / `backend/cache/` 的关系

- **`backend/parsing/` 三级策略**：入库前脱敏应放在「解析产出文本之后、切块与嵌入之前」，与公开预处理流水线（text-cleaner → language-detector → pii-redactor → chunking）同构；复用 L1/L2/L3（`source_level`）升级语义，不改 `docs/parsing/` 与 `backend/parsing/` 既有文件。
- **`agent/retriever/knowledge/` 新鲜度与冲突检测**：见 §B.2 末段——脱敏占位符不得参与内容哈希 / 近重复 / 冲突比对，否则制造伪相同；同时「删除 / 改版」事件要把脱敏副本与旁路原文一起纳入失效清单。
- **`backend/cache/`「先按权限过滤再写」**：**缓存里不能存未脱敏内容**。既有 `chunk_embeddings.cache_key` 只含 provider + 模型名（`docs/reports/assessment/kb-capability-checklist.md` F2），存的是向量替身、与权限正交；但若未来引入检索结果 / 答案级缓存，必须「先过滤、先脱敏、再写」，且缓存 key 遵循静态 `ORG_NAMESPACE` 与授权快照口径（`docs/security/llm-safety-positions.md` §1.4 攻击路径 5）。
- **审计只存 hash**：与 `persist_node()` / `_query_hash()` 完全对齐，新台账沿用，不新造「存原文」的口子。

### C.3 与 C09「本期裁决留在本期之外」的口径关系

`docs/knowledge/02-candidates.md` C09 把 PII 全流程脱敏裁为「留在本期之外」，理由是：「规则级脱敏不难，但要做到检索、日志、来源卡片、导出四处一致且不破坏引用可核验性，需要通盘改写入链路；演示切片里做一半反而容易被追问成漏洞」。

**用户新指令覆盖该裁决的方向，但不改变本文的三态判定**：

1. 新需求要求「PII 也做一层」，因此「是否纳入范围」以用户指令为准，C09 文档本身**不动**（纪律要求不碰 `docs/knowledge/`）；
2. 本报告**完全采纳** C09 的技术判断：**做就做四处一致，不做半套**——§B 的四个出口、同一规则版本、引用可核验性取舍，就是把这个判断展开成可执行口径；
3. 本文是**调研**，不是实施记录。截至本文编制，PII 全流程脱敏仍是 `未做`（webapp 全明文）／`已实现（规则级骨架，仅输出替换）`（backend）／`只设计`（模型级、DLP 联动）。**不因用户提出需求就把状态改成「已实现」**。

### C.4 必须保持的既有不变量（逐字沿用，不重新定义）

| # | 不变量 | 与 PII 工作的边界 |
|---|---|---|
| 1 | 冻结区 `evals/eval/` `demo/` `evals/evalbench/` 零改动 | 脱敏规则版本化另立独立台账，不塞进冻结评测对象 |
| 2 | C33 的 **10 具名 view + 6 具名 loader** 存在性检查 | 不增不减检查项、不改计数 |
| 3 | 三维限流 `("user", "endpoint", "model")` | `department` 只作成本归因、不产生按部门 429 |
| 4 | **90:10 预算闸门** | 沿用既有口径，不重新解释、不调整 `warn`/`block` 默认行为 |
| 5 | `evals/eval/` 的 `__TBC__` / `NOT_COMPARABLE` / `real_api` 阻断口径 | 占位结果绝不参与闸门；不把 `__TBC__` 换成猜测地址 |
| 6 | 缓存「先按权限过滤再写」 | 新增缓存必须同口径，且不存未脱敏内容 |
| 7 | 静态 `ORG_NAMESPACE` | 缓存命名空间不因脱敏改造而动态化 |
| 8 | `docs/architecture/async-upload.md`「PG 是状态真值、Redis 只是实时通道」 | 删除 / 脱敏失效事件以真值层为准，派生层跟随 |
| 9 | `chunk_embeddings.cache_key` 只含 provider + 模型名 | 保持与权限正交；内容侧脱敏与 key 侧隔离分开处理 |
| 10 | `WEBAPP_` / `PARSING_` 前缀隔离配置命名空间 | 新增脱敏开关沿用前缀隔离，不与 backend 枚举冲突 |
| 11 | 严格三态、两套体系分离、`backend/` 骨架 ≠ `backend/webapp/` 替身 | 逐处标注，不把演示替身说成生产实现 |

---

## D. 工程要点（10 条）

> 每条给「错误答法」与「正确答法要点」。全部按本项目实际三态作答，不把「只设计」讲成「已做」。

| # | 问题 | 错误答法 | 正确答法要点 |
|---|---|---|---|
| 1 | **为什么只做输出脱敏不够？** | 「答案里替换掉就安全了。」 | 原文在打码前已进入分块、向量附带文本、embedding 服务、检索缓存、模型上下文、日志、导出；且删除后仍有幽灵副本。必须 `redact before index`，输出侧只是最后一道兜底。项目现状恰好只做了输出侧（`verify_node()`），这是缺口不是成果。 |
| 2 | **身份证正则怎么防误报？** | 「把正则写长一点，加生日段就行。」 | 四级链：L1 格式 + 边界 → L2 ISO 7064 MOD 11-2 校验位（代码算，正则做不了）→ L3 上下文关键词 / 字段名 → L4 置信度。举例 `11010119900307391X` 按权重表算出应为 `7` 而末位是 `X`，长度版正则会误抓、校验位能挡掉。18 位订单号是典型误报源。 |
| 3 | **脱敏后引用还能核验吗？** | 「能，占位符还在。」／「不能，干脆别脱敏。」 | 都能，但要设计：原文旁路受控存储 + 展示用脱敏文本、admin 审批后可回溯、占位符保留位置 / 类型 / 稳定序号，保住引用偏移与跨块关联；同时占位符不得参与内容哈希与冲突比对，否则制造伪相同。 |
| 4 | **日志里能不能写用户 ID？** | 「内部日志而已，写明文方便排查。」 | 日志是个人信息的「影子副本」，经采集器、网络、索引、磁盘多环节，内部过度授权也是风险。写加盐 HMAC（保留按已知值检索的排障能力）或只写摘要；`user_id`、手机号、邮箱、请求体都不打明文。项目 `persist_node()` 只存 `query_hash` 是正确起点，但**无盐 hash ≠ 匿名**。 |
| 5 | **可逆 token 的风险？** | 「加密了就安全，随时能还原，最灵活。」 | 映射表本身是高敏资产，引出「放哪、谁能解、保留多久、审批流、密钥托管」整套上线级治理；默认用 `mask`，只有确有回显真值需求且访问控制到位才启用，映射表按敏感数据本身对待。 |
| 6 | **SSE 流式怎么脱敏？** | 「每个 chunk 扫一遍就行。」 | 标识符会被切在两块边界（`…1101011990` / `0307391X…`），单块扫描必漏。要重叠缓冲窗口：保留上一块尾部 ≥ 最长模式长度−1 与新块拼接再扫，只下发确认安全的前缀；且不得破坏 `stream_interrupted` / `empty_model_output` / `resume_from` 语义。项目两端流式检测均 `未做`。 |
| 7 | **脱敏和权限过滤谁先？** | 「先脱敏，反正敏感值没了就不用管权限。」／「先过滤，脱敏最后做。」 | 两者正交、分层：静态脱敏在**入库前**（数据属性）；请求期按既有红线**先权限过滤 → 再重排 → 再进模型**，逐条 `decide()`；请求期脱敏只是兜底。脱敏解决「字段值」，权限解决「谁能看这份文档」，不能互相替代。 |
| 8 | **怎么证明脱敏规则没漏？** | 「跑一遍看着没有就说明没漏。」 | 靠可观测 + 版本化：命中类型分布、脱敏比例、被拦截数、误报反馈闭环、规则版本与 `trace_id` 关联、可回放；自建含各类标识符的样本集做前后对照（断言条件，**不是本项目实测结果**）；跨块边界、元数据、文件名、导出四处都要有用例。规则不版本化，回放就无从谈起。 |
| 9 | `mask` 和 `hash` 该选哪个？ | 「都一样，都是脱敏。」 | `mask` 保格式与位置、破坏精确等值匹配，适合展示 / 日志；`hash`（加盐）不可逆但跨请求稳定，适合审计去重与按已知值排障。二者目的不同，常叠加使用；一律替换成 `[已脱敏]` 会丢掉类型与关联信息。 |
| 10 | **展示时打码为什么不行？** | 「用户看不到就等于没泄露。」 | 「看不到」只覆盖一个出口；向量库、日志、缓存、模型上下文、导出文件里仍是明文，且外部嵌入服务可能已出域。公开方案一致要求「脱敏输出是一份新的受控 AI-ready 副本，不是原件上的视觉遮罩」。 |

---

## E. 对本项目的落地建议（8 条）

> 标签说明：`已具备基础` / `需补齐` / `本期不建议做` 是**落地建议分类**；每条同时给现状**三态**（`已实现` / `只设计` / `未做`），两套口径不混用。全部只指向文件与字段，**不含代码改动**。

| # | 建议 | 标签 | 现状三态 | 具体落点 / 字段 |
|---|---|---|---|---|
| 1 | `PII_PATTERNS` 从「两条裸正则」升级为「规则表 + 校验函数」：加数字边界断言、身份证 MOD 11-2、银行卡 Luhn、出生日期合法性、`X` 归一 + 置信度 | `需补齐` | `已实现`（规则级骨架）→ 需深化 | `backend/app/agent/orchestrator.py:41-44`；与 `verify_node():153-161` 同源 |
| 2 | 入库前脱敏接在解析之后、切块 / 嵌入之前，覆盖正文 + 分块 + 向量附带文本 + 文件名 / 元数据 + 标题；块边界加重叠扫描 | `需补齐` | `未做` | `backend/parsing/` 三级策略产物；`backend/webapp/db.py:69-74` `chunks.text`、`:49-67` `documents.filename`；`backend/webapp/routers_docs.py:24,34,48` |
| 3 | 补输入侧脱敏（缺口 G2）：提问入模 / 入日志前脱敏，与后置规则同源 | `需补齐` | `未做` | `guard_node()`（`orchestrator.py:88-107`）；`chat_logs.content`（`routers_chat.py:164,170`） |
| 4 | 补 SSE 流式逐块检测 + 跨块缓冲窗口（缺口 G7 / G11），后端把「生成后一次扫描」升级为流式检查点 | `需补齐` | `未做`（两端流式）／backend `已实现`（生成后一次） | `backend/webapp/routers_chat.py::gen():70-109`；`verify_node():153`；`rag.py::stream_answer()` 降级标记不得绕过 |
| 5 | 四处一致：日志 / 审计 / 导出统一走同一脱敏函数；badcase 导出列脱敏；`file.filename` 不写明文 `target`；来源卡片 `chunk_text` 用脱敏版 + 旁路原文 | `需补齐` | `未做` | `routers_badcase.py:147-189`（`question`/`answer`/`issue_desc`）、`routers_docs.py:48`、`backend/webapp/db.py:77-138`（`chat_logs` / `chat_sources` / `badcases` / `audit_logs` 全部 `TEXT` 列） |
| 6 | 保持并推广「审计只存摘要」：新增台账只记 `trace_id` + 命中类型 + 规则版本 + 计数，不记原文；无盐 hash 不当匿名证据 | `已具备基础` | `已实现`（`persist_node()` / `_query_hash()` / `meta.trace_id`） | `orchestrator.py:31-33,164-181`；`services/audit.record()`；`backend/webapp/db.py:130-138` `audit_logs` |
| 7 | 脱敏规则版本化 + 可观测台账（命中类型分布、脱敏比例、被拦截数、误报反馈闭环、可回放），误伤可灰度 / 回滚 / 白名单兜底 | `需补齐` | `未做` | 建议 `backend/webapp/` 内独立文件 / `backend/app/services/` 独立治理模块；**不得塞进冻结的 `evals/eval/` 对象**，沿用 `config_snapshot_hash` 思路但不改既有对象 |
| 8 | **A/B 档上线级事项，本期留白**：真实合规审计与法务审批流、模型级 NER / 内容安全模型、DLP 服务联动、可逆 token vault 与重标识映射、留存 / 冷归档策略、供应商出域评估、SIEM 告警 | `本期不建议做` | `只设计`（模型级）／`未做`（其余） | 对应 `docs/security/llm-safety-positions.md` G5 / G8 / G10、`observability.py::PLUGINS` 的 `guardrails` 项、`docs/reports/assessment/kb-capability-checklist.md` F4 / F6；保持「只设计 / 未做」标注 |

> 讲解口径：第 1–5、7 条属「骨架范围内可补的规则级一致性」，第 6 条是既有好实践，第 8 条是**一个人加班替代不了的上线级工作**，主动列出来比含糊带过更有说服力。任何「已实现企业级内容安全」「已通过合规」的说法都与本报告冲突。

---

## F. 来源清单

> 检索日期：**2026-11-14**（6 次 WebSearch，3 英 + 3 中）。以下 URL 与标题**均照抄检索结果，未编造**；同源转载只列其一，去重后共 **29 条**。
> **阈值声明**：文中出现的位数范围（如银行卡 13–19 位）、校验权重表、留存时长（日志六个月 / 对外三年）、软删宽限期、泛化粒度、任何相似度门限，一律为**公开经验值或公开条款，非本项目实测，需真实语料校准与法务确认**；本报告不引用其中的价格、QPS、实测性能结论。

**检索 1 — `PII detection redaction RAG knowledge base before indexing 2026`**

1. https://nkktech.com/blog/secure-rag-implementation-corporate-data-systems — RAG Implementation Playbook: From PoC to Production in 2026（NKKTech）
2. https://laravel-rag-engine.selli.io/concepts/preprocessing — Preprocessing & PII redaction
3. https://www.jxxy.net/ai/articles/pii-gate-presidio-privacy-boundary-rag — PII Gate: 文档进向量库前先过隐私门，检测、分级、假名化一道不漏
4. https://aws.amazon.com/solutions/guidance/securing-sensitive-data-in-rag-applications-using-amazon-bedrock/ — Guidance for Securing Sensitive Data in RAG Applications Using Amazon Bedrock（AWS 官方）
5. https://www.kiteworks.com?p=207030/ — RAG Pipeline Security Best Practices for 2026: Protecting Sensitive Data

**检索 2 — `Chinese ID card checksum validation regex phone bank card Luhn PII`**

6. https://deepwiki.com/hitsz-ids/openDLP/5.2-entity-recognizers — Entity Recognizers（openDLP / hitsz-ids）
7. https://codex-infinity.com/codex-system/aisix?path=crates%2Faisix-guardrails%2Fsrc%2Fpii.rs — aisix guardrails `pii.rs`（Codex Infinity）
8. https://blog.csdn.net/amy_cloud/article/details/78740114 — 身份证号码，银行卡号，手机，座机，中文的正则表达式
9. https://devpress.csdn.net/v1/article/detail/130110404 — 比较常用的正则表达式示例（手机号、邮箱、身份证等等）
10. https://www.xingdian.net/blog/posts/regex-idcard-bankcard — 身份证 / 银行卡正则怎么写：校验规则与示例

**检索 3 — `prompt injection output filtering audit log redaction least privilege LLM`**

11. https://www.securesystems.com/llm-security — LLM Security Risks: Protecting Against Prompt Injection and Data Leakage
12. https://clearpathsecurity.co.uk?p=1721/ — Prompt Injection Threat Modelling for LLM Systems
13. https://infosecarmy.com?p=4801/ — Safeguarding Your Production Systems: How to Detect and Prevent Prompt-Injection Attacks
14. https://catalayer.com/guides/llm-security-prompt-injection — LLM Security: Prompt Injection, Data Exfiltration, and Defense Patterns
15. https://blog.habsi.net/?p=2664 — Securing LLM Applications: A Practical Guide to Prompt Injection Defense

**检索 4 — 中文「企业级知识库 PII 脱敏 入库前 检索 评审」**

16. https://m.zpedu.com/it/db/45441.html — 企业建设大模型知识库如何做好数据脱敏处理？（中培伟业）
17. https://www.bestcoffer.com/en/resources/guides/how-to-build-a-sensitive-data-redaction-workflow-for-rag-systems/ — AI Redaction for RAG: How to Prepare Sensitive Documents for Enterprise Knowledge Bases
18. https://www.zpedu.com/it/ai/48804.html — 大模型 RAG 应用如何与企业私有知识库安全对接
19. https://www.bestcoffer.com/en/resources/insights/redaction-before-rag-a-practical-framework-for-enterprise-ai — Redaction Before RAG: A Practical Framework for Enterprise AI

> 检索 4 第 5 条命中 https://www.jxxy.net/ai/articles/pii-gate-presidio-privacy-boundary-rag ，与检索 1 第 3 条同源，已去重，不占编号。

**检索 5 — 中文「身份证 校验位 正则 误报 订单号 边界」**

20. https://blog.csdn.net/leeyisoft/article/details/163936874 — 日志里不能有身份证号：PII 脱敏的四个出口（第 90 篇-E76）
21. https://ask.csdn.net/questions/9130698/56109390 — 如何用正则验证 18 位身份证号格式？
22. https://blog.csdn.net/m0_75002133/article/details/165106634 — 安当 DBG：动态脱敏规则误伤业务的回滚与灰度
23. https://ask.csdn.net/questions/9613563 — JS 身份证正则为何匹配不了 18 位带 X 的号码？
24. https://www.kuazhi.com/post/716262166.html — 正则表达式实战（正则系统教程）

**检索 6 — 中文「日志脱敏 重标识 映射 合规 数据安全法 个人信息」**

25. https://www.moj.gov.cn/pub/sfbgw/lfyjzj/lflfyjzj/202307/W020230724406429694386.doc — 司法部公开征求意见附件 `.doc`（**检索结果标题为 `Untitled`，未编造名称**；含「第三层级日志脱敏 / 第四层级不记录」「日志保存六个月 / 对外三年」等条款）
26. http://mp.weixin.qq.com/s?__biz=MzIwOTEzMDA1Mg==&mid=2649014965&idx=1&sn=70cf25d6c9b9a416af32d2c9820cf125&chksm=8e48879192205369e479bceb9c5a31b191c6033c666141945b1a95636084330da118b41a3f4c#rd — 企业使用云服务商日志与运维数据时须落实个人信息脱敏
27. http://mp.weixin.qq.com/s?__biz=MzkyNzI3MzAxOA==&mid=2247500763&idx=1&sn=9be92d3bbf69971e784b024f583cc603&chksm=c3344234ffc534cce7747273be0528206830cbe2a4e6ae773195e30c3861451c767a3adcbf91#rd — 深度分析｜万字详解数据安全关键技术之数据脱敏（上篇）
28. https://lvshi.sogou.com/article/detail/DP4Q8SJ241T1.html — 个人信息处理者应当采取相应的加密
29. https://www.jcwlyf.cn/content-51475.html — 网站日志中用户 ID 的脱敏存储与访问控制

> 项目内事实源（均为本次实读，非外部 URL）：`backend/app/agent/orchestrator.py`、`backend/webapp/db.py`、`backend/webapp/routers_badcase.py`、`backend/webapp/routers_chat.py`、`backend/webapp/routers_docs.py`、`docs/security/llm-safety-positions.md`、`docs/reports/assessment/kb-capability-checklist.md`、`docs/knowledge/02-candidates.md`。外部来源只用于确认「哪些是 2025–2026 年工业实践与高频场景考点」，**本项目的三态判定一律以仓库实查为准**。

---

## 附录 · 本报告自身的边界

- 只新增本文件；未改任何源码 / 冻结区 / 既有文档；`docs/knowledge/02-candidates.md` 的 C09 裁决原文保持不动，仅在 §C.3 说明口径关系。
- 全文「已实现 / 只设计 / 未做」逐处标注；不含实测数字、价格、接口地址；外部阈值统一标「公开经验值，非本项目实测」。
- 与 `docs/security/llm-safety-positions.md` 的关系是「三段式框架 → PII 专题填充」，不另立安全框架；与 `docs/knowledge/01-research.md`、`docs/cache-recovery/01-research.md` 并列，同属 `01-research` 调研层，不是设计说明或验收报告。
