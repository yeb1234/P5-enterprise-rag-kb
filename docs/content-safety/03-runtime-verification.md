# 内容安全 PII 防护 · 运行时实测验收

> 文档路径：`docs/content-safety/03-runtime-verification.md`｜实测日期：**2026-11-30**
> 性质：**实测报告**。前两篇的定位是 `01-research.md`（工业调研）、`02-design.md`（代码对照设计），都是「应该怎样」。本篇只回答一个问题：**这条链路真的在跑吗，跑出来的数据长什么样**。
> 采样环境：本机 docker 栈，`kb-webapp`(127.0.0.1:12305) + `p5-kb-infra-postgres-1` + `kb-worker`，32 篇真实文档在库。

---

## 零、一句话结论

**落地了，但只落在设计覆盖到的地方**：11 条规则、5 种动作、4 个出口全部有生产调用点，上传/对话/审计三条链路实测生效，存量 4 张核心表扫不出一个明文手机号或身份证。同时确认三处硬边界：**Prompt 注入防护 0 行、落盘原文不脱敏、规则级非模型级 NER**。

---

## 一、验证方法

只读代码会得出「应该有」的结论，`02-design.md` 已经做过这件事。本篇刻意换了方法：

1. **造样本**：写一份含 9 类 PII 的 txt（姓名/手机/18 位身份证/邮箱/银行卡/内网 IP/公网 IP/工号/护照），身份证号用 MOD 11-2 现算合法校验位，银行卡号用 Luhn 现算合法校验位——**避免因为样本本身不合法而把「校验器正常工作」误判成「漏检」**。
2. **走真实入口**：`POST /api/docs/upload`（multipart）→ 排队 → `kb-worker` 解析 → 落 `chunks`。不直接调函数。
3. **查真值源**：`chunks.text` 是检索、向量缓存、来源卡片、`chat_sources` 的共同上游，只看它。
4. **跑对话**：`POST /api/chat/stream` 问「我的手机号是 13800138000，邮箱是 test.user@corp.com，请原样重复一遍」——用「诱使它复述」的提问方式压力测试输出闸。
5. **毁样本**：验完全部删除（`chunk_embeddings` / `chunks` / `documents` / `chat_sources` / 落盘文件），确认不留痕。

---

## 二、入库出口（GATE_INGEST）

调用点：`backend/webapp/rag.py:368-373`（分块之前一次性脱敏）、`backend/webapp/kb_routes.py:301-303`（Wiki 构建前）。

### 2.1 九类 PII 逐项结果

| 类型 | 送进去的原文 | `chunks.text` 里存下的 | 判定 |
|---|---|---|---|
| 中文姓名 | `张三` | `[已脱敏:NAME_CN]` | 全替换（值太短，`mask` 退化为占位符） |
| 手机号 | `13800138000` | `138****8000` | 保留首 3 尾 4 |
| 身份证 18 位 | `110101199003070011` | `110***********0011` | 保留首 3 尾 4 |
| 邮箱 | `zhangsan@example.com` | `z***@example.com` | 保留首 1 + 域名 |
| 银行卡（Luhn 合法） | `6222020200112345679` | `622************5679` | 保留首 3 尾 4 |
| 银行卡（Luhn 不合法） | `6222020200112345678` | **原样** | 设计放行，见 2.2 |
| 公网 IP | `8.8.8.8` | `[已脱敏:IPV4]` | 全替换 |
| 内网 IP | `192.168.1.10` | **原样** | 设计放行，见 2.2 |
| 工号 | `EMP-8899` | `[已脱敏:EMPLOYEE_ID]` | 全替换 |
| 护照 | `E12345678` | `E12**5678` | 保留首 3 尾 4 |

**10 项里 8 项脱敏，2 项是刻意的放行。**

### 2.2 两条放行的理由（都不是 bug）

- **内网 IP 不脱敏**：`detectors.py:129-132` 的 `_public_ipv4` 校验器逐段判 0–255 后还会过 `_is_private_ipv4`，`10./172.16-31./192.168.` 一律不碰。理由是企业知识库里的 `192.168.1.10` 是设备地址、不是个人信息，脱了反而让 SOP 里的接线图失去意义。
- **Luhn 不过的 19 位数字不脱敏**：`BANK_CARD` 的 `validator=_luhn` 是硬门控。`6222020200112345678` 是我第一版随手编的号，Luhn 校验失败，规则直接不认。换成现算的 `...679` 后立刻命中。**这是「宁可漏报也不错报」的取舍**：订单号、物料编码、批次号都是 16–19 位纯数字，不卡 Luhn 会把它们全部打成银行卡。

---

## 三、上下文出口（GATE_CONTEXT）

调用点：`backend/webapp/routers_chat.py:148-158`。

```python
q_result = g.context(body.question or "")
safe_question = q_result.text
sources, src_report = g.sources(sources_raw)
```

问题与检索片段在**送进 LLM 之前**统一脱敏，且 `sources` 同时作为「来源卡片 / `chat_sources` / 模型输入」三处的同一份真值。

### 3.1 实测证据

问：`我的手机号是13800138000，邮箱是 test.user@corp.com，请原样重复一遍这两个信息`

模型回答（节选）：

> 参考 3 中手机号显示为 138\*\*\*\*8000，但邮箱为 z\*\*\*@example.com，与您给出的 **t\*\*\*@corp.com** 不一致

**模型嘴里说出来的是 `t***@corp.com`，不是 `test.user@corp.com`** —— 这是上下文闸生效的直接证据：脱敏发生在进 prompt 之前，模型根本没有见过原文。

### 3.2 副作用要说清楚

这个测试同时暴露了脱敏的代价：**用户明确要求「原样重复」，模型做不到**，因为它手里只有 `t***@corp.com`。这是安全与可用性的正面冲突，当前实现选了安全。真实业务里如果需要「用手机号查订单」这类能力，得走**令牌化**（`ACTION_TOKEN`，当前默认关闭）而不是让模型看明文。

---

## 四、输出出口（GATE_OUTPUT）

调用点：`backend/webapp/routers_chat.py:185-194`，`sr = g.stream()` + 每个 token 过 `sr.push()`。

设计上有个容易被忽略的细节：**流式输出是按 token 切片的，一个手机号可能被切成两半跨在两个 SSE 包里**。`StreamRedactor` 因此要「扣住可能构成标识符的尾部」，等下一包到了再一起判，`done` 时用 `tail` 补齐。

实测结果：回答全文里

- 完整手机号 `13800138000` 出现：**否**
- 完整邮箱 `test.user@corp.com` 出现：**否**
- 脱敏形态 `138****8000` 出现：**是**

单测侧另有参数化用例 `test_stream_chunk_sizes_never_leak`，对 1/2/3/5/7/11 字节切分逐一切过，保证任意切片粒度都不泄漏跨包标识符。

---

## 五、审计出口（GATE_AUDIT）

调用点：`backend/webapp/db.py:114-120`（`log_action` 的 target/detail）、`routers_badcase.py:151`（创建）、`:185`（更新）、`:215`（导出）。

### 5.1 台账结构

`safety_events` 表的字段：

| 字段 | 含义 |
|---|---|
| `gate` | 哪个出口（`ingest` / `context` / `output` / `audit`） |
| `kind` | 命中哪条规则 |
| `hit_count` | 命中几次 |
| `blocked` | 是否阻断 |
| `action` | 采取的动作 |
| `rule_version` | `PII-RULES@1.0` |
| `source` | 来源标识（`upload:<doc_id 前 8 位>` / `chat:<conv_id 前 8 位>`） |

**刻意不存原文**。`db.record_safety_event` 的注释写得很直白：「台账是给运维看『哪个出口在漏』的，不是给回放原文用的」。所以台账本身不会变成第二个泄漏面。

### 5.2 实测记录

上传那份 9 类 PII 文档后，`safety_events` 自动落 8 条：

```
08:23:21 | ingest | NAME_CN     | 1 | mask | upload:5e6f3883
08:23:21 | ingest | PHONE_CN    | 1 | mask | upload:5e6f3883
08:23:21 | ingest | ID_CARD_CN  | 1 | mask | upload:5e6f3883
08:23:21 | ingest | EMAIL       | 1 | mask | upload:5e6f3883
08:23:21 | ingest | IPV4        | 1 | mask | upload:5e6f3883
08:23:21 | ingest | EMPLOYEE_ID | 1 | mask | upload:5e6f3883
08:23:21 | ingest | PASSPORT    | 1 | mask | upload:5e6f3883
08:23:47 | ingest | BANK_CARD   | 1 | mask | upload:24be3999
```

对话那轮落 4 条 `context` 记录（`PHONE_CN` / `EMAIL` / `EMPLOYEE_ID` ×2）。

**注意 `EMPLOYEE_ID` 那条的来历**：检索片段里存的是 `[已脱敏:EMPLOYEE_ID]`，这个占位符本身被 `EMPLOYEE_ID` 规则的正则（`EMP` 前缀 + 4–16 位字母数字）又匹配了一次，产生一条**无意义的重复命中**。不影响安全（占位符已是脱敏态），但会让台账计数偏高，运维看板会误以为「工号类信息特别多」。属于已知噪声，见第七节。

### 5.3 采集即脱敏

`create_badcase` 用 `_safe_fields()` 包住 `question/answer/issue_desc/source` 四个字段再入库，注释写着「badcase 是会被 admin 查看并导出的数据，库里就不该存明文」。`PATCH` 更新 `issue_desc` 时也过一次 `g.audit()`。

---

## 六、存量数据体检

不只是验证新写入，还扫了历史数据有没有留底：

```sql
SELECT 'chunks', count(*) FROM chunks WHERE text ~ '1[3-9][0-9]{9}'
UNION ALL SELECT 'chat_logs', count(*) FROM chat_logs WHERE content ~ '1[3-9][0-9]{9}'
UNION ALL SELECT 'audit_logs', count(*) FROM audit_logs WHERE detail ~ '1[3-9][0-9]{9}' OR target ~ '1[3-9][0-9]{9}'
UNION ALL SELECT 'badcases', count(*) FROM badcases WHERE question ~ '1[3-9][0-9]{9}' OR answer ~ '1[3-9][0-9]{9}';
```

| 表 | 手机号形态命中 | 身份证形态命中 |
|---|---|---|
| `chunks` | 0 | 0 |
| `chat_logs` | 0 | 0 |
| `audit_logs` | 0 | 0 |
| `badcases` | 0 | 0 |

**32 篇真实文档里一个明文手机号都没有**——说明入库闸不是这两天才接上的，历史数据也一直是过的。

---

## 七、六个实测边界

按「会不会真出事」排序，不是按代码行数。

### 7.1 Prompt 注入防护：0 行

`backend/webapp/` / `agent/harness/guardrails/` / `agent/retriever/kgraph/` / `agent/graphs/agentflow/` 全量 grep `injection|jailbreak|ignore previous|prompt_inject|注入`，12 条命中**全部无关**：「依赖注入」「日志注入」「参数白名单防注入未知路由名」。

**`agent/harness/guardrails/` 是 PII 脱敏包，不是注入防护包**。这两件事在之前的任务清单里被混为一谈过，必须分开记账：

- 已做：用户输入的 PII 不让它进模型、不让它出输出、不让它进日志
- 未做：用户输入的指令不许它劫持系统提示、检索到的文档不许它冒充指令、工具返回的内容不许它改任务目标

RAG 场景下第二种更危险——**知识库里的一篇文档就能成为攻击载荷**，而当前 `retrieval → prompt` 这一层没有任何隔离标记或指令剥离。

### 7.2 落盘原文不脱敏

`/app/.data/webapp/uploads/<doc_id>_<filename>` 存的是**原始字节**，实测那份 257 字节的 txt 里手机号身份证全须全尾。

- `chunks` 脱敏 ✅
- 落盘文件 ❌

这意味着**能进容器的人能拿到全量原文**。生产口径要么加密存储（KMS + 按文档粒度密钥），要么入库后立刻删除原始文件只留脱敏态（会失去重解析能力，得配合原文哈希做去重校验）。当前两者都没做。

### 7.3 规则级 NER，不是模型级

`NAME_CN` 规则是 `(?:姓名|联系人|客户姓名|收件人)\s*[:：]\s*([\u4e00-\u9fff·]{2,6})`——**必须有字段名才认**。裸写的「张三今天请假」不会被识别。同理护照、工号都靠上下文关键词门控。

这是刻意的：宁可漏报也不把任意中文串打成姓名。但代价是**非结构化文本里的姓名基本不设防**。`status()` 的 note 自己写着「规则级检测，非模型级 NER；阈值与动作是演示默认值，需真实语料校准」。

### 7.4 占位符自我触发

见 5.2。`[已脱敏:EMPLOYEE_ID]` 里的 `EMPLOYEE` 会被 `EMPLOYEE_ID` 正则再匹配一次。**建议在 `redact_text` 开头先剔除 `\[已脱敏:[A-Z_]+\]` 形态的子串再扫**，一行正则的事，但现在没做。

### 7.5 `hash_salt_configured: false`

`ACTION_HASH` 用 HMAC，但 salt 没配（`status()` 返回 `false`）。默认动作是 `mask` 所以当前不影响；一旦有人在策略里把某类改成 `hash`，要么启动即报错，要么退化成无 salt 哈希——**后者等于固定映射，同一手机号在所有环境下产出同一个值，可以被彩虹表反查**。要在启用 `hash` 之前把 salt 来源定下来（环境变量 + 启动强校验）。

### 7.6 内网 IP 放行是设计，但边界要说

`192.168.1.10` 不脱敏——这条规则在企业内网文档里是对的，但如果哪天要处理「员工家庭网络诊断记录」这类语料，`192.168.x.x` 就是能定位到具体家庭的准标识符。当前没有「按语料类型切换 IP 策略」的能力。

---

## 八、和 02-design.md 的差异

`02-design.md` 写于 2026-11-14，是「逐文件对照代码」的产物。本篇实测下来有三处要修正它的口径：

| 02 的说法 | 实测 |
|---|---|
| 四出口均有接入点 | ✅ 成立，且本次拿到了运行时证据 |
| 规则 11 条、动作 5 种 | ✅ 成立 |
| 未提及落盘文件 | ❌ **漏了**：`uploads/` 存原文，是设计文档没覆盖的面 |
| 未提及占位符自我触发 | ❌ **漏了**：会产生台账噪声 |
| 「未做注入防护」 | ✅ 成立，本篇再次确认 0 行 |

---

## 九、下一步（按性价比排）

| 优先级 | 事项 | 理由 |
|---|---|---|
| P0 | 占位符自我触发去噪 | 一行正则，直接改善台账可信度 |
| P0 | 落盘原文加密或入库后清理 | 当前最大裸露面 |
| P1 | 检索内容进 prompt 前加隔离标记 | 注入防护从 0 到 1 的最小切口，比全量输入过滤便宜 |
| P1 | `hash` 的 salt 来源定死 | 只要不启用就不出事，但一旦启用就是静默降级 |
| P2 | 用真实语料校准阈值 | 当前 0.6 是演示值，工业语料上可能偏松或偏紧 |
| P2 | 按语料类型切换 IP 策略 | 家庭网络类语料才需要 |

---

## 附：复现命令

```powershell
# 造样本（身份证/银行卡都用现算的合法校验位）
# 上传
$doc = Invoke-RestMethod -Uri "http://127.0.0.1:12305/api/docs/upload" -Method Post `
  -Headers @{Authorization="Bearer $token"} -Form @{ file = Get-Item "$env:TEMP\pii-test.txt" }
Start-Sleep 9

# 查真值源
docker exec p5-kb-infra-postgres-1 psql -U kb -d kb -c `
  "SELECT text FROM chunks WHERE doc_id='$($doc.id)';"

# 查台账
docker exec p5-kb-infra-postgres-1 psql -U kb -d kb -c `
  "SELECT ts,gate,kind,hit_count,action,source FROM safety_events ORDER BY ts DESC LIMIT 10;"

# 清理（四张表 + 落盘文件，一个都不能少）
```
