# 上传 → 解析 → 检索问答 端到端验证（2026-12-15）

> 目的：证明「把一份 PDF 丢进知识库，能被解析入库并答对里面的事实」这条链路是真的通的，
> 而且能连跑多轮不塌。不是"服务在线"级别的证明，是"链路产出正确数据"级别的证明。
>
> 证据文件：`evidence/e2e-2026-12-15/`（`e2e_stability.json`、`e2e_qa_result.json`、`parse-meta.json`）

## 一、结论

| 项 | 结果 |
|---|---|
| 解析链路 | MinerU `flash` 档真实解析，6 份样本全部 `status=ready`、`parser=mineru`、`pages=2` |
| 事实问答 | 3 轮 × 2 题 = 6/6，全部命中原文数字（500 小时 / OF-500 / 2000 小时） |
| 流式完整性 | 修复前同题 8 次里 5 次只剩半句；修复后 5/5 完整 |
| 回归保护 | 新增 6 条用例；官方入口 `688 passed in 45.76s` |
| 观测 | 同期 Langfuse `events_core` 932 条事件（05:40–06:29） |

**一句话**：链路通，重复稳定；本轮修掉 3 个真实缺陷，其中 2 个会让用户看到"缺字/半句话"。

## 二、被测环境快照

| 组件 | 值 |
|---|---|
| 入口 | `http://127.0.0.1:12305`（webapp），API 直连 `12705` |
| 生成模型 | 本地 Strata `qwen4-35b-a3b-compact`，经中继 `18510` → 引擎 `18500` |
| 检索向量 / 重排 | 硅基流动 `BAAI/bge-m3` + `BAAI/bge-reranker-v2-m3`，经中继 `18080` |
| 解析服务 | MinerU `4.2.3`，`mineru-api --tier flash` @ `12800` |
| 参数档案 | `local-a3b-strata`，版本 `rp-local-a3b-strata@2026.12.15` |
| 镜像 | `kb-webapp:dev` = `kb-webapp:e2e-2026-12-15`（`cd021c67d09c`） |

链路：`POST /api/docs/upload` → `documents(status=queued)` → Celery `kb.ingest_document` →
`mineru.parse_pdf()`（建任务→上传→轮询→下载 zip）→ `chunk_text` → pgvector 索引 →
`POST /api/chat/stream` 检索 + 重排 + 生成。

## 三、本轮修掉的三个缺陷

| # | 现象 | 根因 | 修法 | 证据 |
|---|---|---|---|---|
| 1 | 上传后 `status=error`，提示"扫描件请确认 MinerU 已启动"，但 MinerU 是活的 | 服务端只开 `flash` 档，客户端默认请求 `basic`，`POST /v1/tasks` 直接 400 `Tier 'basic' is not available`；异常被当作"MinerU 崩了"回退 pypdf，而样本是 CID 字体 PDF，pypdf 抽不出文本层 → `no_text_layer` | `mineru.parse_pdf` 增加档位协商：遇到档位类 400 按 `flash → basic → standard` 换档重试 | 修复后 `parse_meta.tier=flash`、`pages=2`、6/6 `ready` |
| 2 | 用 PowerShell / curl 上传，文件名落库成 `=?utf-8?B?...?=`，扩展名变 `?=` | multipart 的 RFC 2047 编码串被 FastAPI 原样透传，`Path(name).suffix` 不再等于 `.pdf`，被判 `unsupported_format` | 上传入口 `_clean_filename()` 解一次编码，解不出回退原名 | 修复后落库文件名 `ka75-round1.pdf` |
| 3 | 同样的问题，答案有时只剩「油滤芯型号为」，`done.answer` 却是完整的 | 输出脱敏闸为"不把工号/型号切半"扣住尾部若干字符，`flush()` 只拼进 `done.answer`，**没有作为 token 帧下发**；只看 token 流的客户端就永远缺最后一段 | 流结束时把 flush 出的尾部补发一个 `data:` token 帧（index 顺延），再发 `done` | 同一问题 8 次：修复前 5 次截断 → 修复后 5/5 完整 |

第 3 个最值得记：排查时先怀疑模型（引擎直连 8/8 完整）、再怀疑中继（中继 8/8 完整），
最后靠 `WEBAPP_SSE_DEBUG=1` 把上游每一帧落盘才定位到是**我们自己的输出闸**——
上游流里 34 个字一个不少，是我们只把 7 个字发给了客户端。

## 四、证据一：三轮独立上传 + 问答

每轮都是新文档（`ka75-round1/2/3.pdf`），互不复用解析结果。

| 轮次 | doc_id | 状态 | 分块 | 解析等待 | 问答 |
|---|---|---|---|---|---|
| 1 | `3f5298ae…` | ready | 1 | 3.1s | 2/2 |
| 2 | `d37ca1d5…` | ready | 1 | 3.0s | 2/2 |
| 3 | `d081c7dd…` | ready | 1 | 3.0s | 2/2 |

问答判定用字面量，不判语气：

| 问题 | 必须出现 | 实际答案（节选） |
|---|---|---|
| KA-75 首次保养多少小时？ | `500` | 「首次保养在新机累计运行 500 小时后进行」 |
| 日常点检气压不得低于多少？ | `0.6` | 「气压不得低于 0.6 MPa」 |
| 油滤芯型号与更换周期？ | `OF-500`、`2000` | 「型号为 OF-500，每 2000 小时更换一次」 |

样本本身是自造的两页手册（`runtime/work/make_test_pdf.py`，正文 395 字可抽取），
埋了 4 个只可能来自文档的事实；模型没有这些事实的先验，答对即证明解析正文真的进了检索与生成。

## 五、证据二：解析元数据（6 份全部走 MinerU）

```
ka75-round3.pdf  ready 1  {tier: flash, pages: 2, parser: mineru, duration_ms: 46,  parser_version: 4.2.3}
ka75-round2.pdf  ready 1  {tier: flash, pages: 2, parser: mineru, duration_ms: 78,  parser_version: 4.2.3}
ka75-round1.pdf  ready 1  {tier: flash, pages: 2, parser: mineru, duration_ms: 125, parser_version: 4.2.3}
（第二轮复跑的 3 份同为 flash / 2 页 / ready）
```

`duration_ms` 是 MinerU 自己的解析耗时（纯文本层，几十毫秒级），端到端 3 秒主要花在
建任务、上传、轮询与服务端排队上——这也是为什么"解析慢"不能只看解析器耗时。

## 六、证据三：流式完整性对照

| 阶段 | 样本 | 完整 | 说明 |
|---|---|---|---|
| 修复前 | 8 次同题 | 3/8 | 截断样本 `completion_tokens=27`，正文只剩 7 字；`done.answer` 完整 |
| 修复后 | 5 次同题 | 5/5 | token 流与 `done.answer` 逐字一致 |
| 三轮演练（修复后） | 6 次问答 | 6/6 | 与上面同源 |

归因排除过程（都可复跑）：

- 直连引擎 8/8 完整 → 不是模型早停；
- 经中继 8/8 完整 → 不是中继截流；
- 上游 SSE 原文 4 路重建，每路 34 字齐全 → 丢在 webapp 出口。

## 七、证据四：全量回归

```
pwsh -NoProfile -File scripts\run_all_tests.ps1
688 passed in 45.76s
```

比 12-15 早些时候的 682 多 6 条，全部是本轮新增：

- `backend/webapp/tests/test_mineru_tier.py`（5 条）：档位链顺序、换档重试成功、全档被拒时报错、RFC 2047 文件名解码、ASCII 文件名不动；
- `backend/webapp/tests/test_stream_tail.py`（1 条）：把流固定成"正文 + 型号串"，断言 token 流拼起来必须含型号串，且与 `done.answer` 一致。

## 八、复现命令

```powershell
# 1) 解析服务（flash 档，不占显存；Strata 正在用 7.7/8G）
.\.mineru-env\Scripts\mineru-api.exe --host 127.0.0.1 --port 12800 --tier flash

# 2) 造样本 + 上传 + 轮询 + 问答
.\.venv\Scripts\python.exe runtime\work\make_test_pdf.py
.\.venv\Scripts\python.exe runtime\work\e2e_qa.py           # 3 题事实核对
.\.venv\Scripts\python.exe runtime\work\e2e_stability.py    # 3 轮上传→解析→问答

# 3) 流式完整性（可复现第 3 个缺陷）
.\.venv\Scripts\python.exe runtime\work\strata_trunc_probe.py 8

# 4) 排障开关（默认关闭，会写用户内容）
#    compose 里给 webapp 加 WEBAPP_SSE_DEBUG: "1"，日志在容器 /tmp/sse_debug.log
```

## 九、边界与后续

1. **只验了 `flash` 档**。Strata 占 7.6–7.8G/8G 显存，MinerU `basic` 档起不来（约 1G 起）。
   所以本轮证明的是"文本层 PDF + 轻量 OCR"这条路通，**没有**证明表格结构还原、扫描件版面分析。
   要验表格/BOM，得先腾显存（停 Strata）再换 `basic`/`standard` 档。
2. **样本是自造的两页手册**，不是真实客户文档。它够用来验链路与回归，不足以支撑"解析质量"结论；
   解析质量要看 `docs/reports/evaluation/` 下的语料评测。
3. **表格与 BOM 仍是最薄的一环**：`chunk_text` 按 Markdown 结构切，表格会被整块保留，
   但没有任何"表头—行—列"的结构化抽取，检索也按文本相似度而不是按物料编码精确匹配。
   下一步应做 BOM 专项：表头映射、跨页续表、合并单元格、编码精确检索。
4. **解析服务没有独立监控**：`/v1/health` 只在有人调用时才被探，档位不匹配这类错误
   要到上传失败才暴露。P0 监控清单里的 blackbox 探针应把 `12800/v1/health` 也纳入。
5. 图像/OCR 场景（扫描件、图纸）本轮未覆盖，需要 `basic` 以上档位与专门的样本。