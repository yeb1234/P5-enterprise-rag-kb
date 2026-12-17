# 本地 MinerU 解析：从「只能读文本层」到「表格公式都能取」

> 一句话：PDF 解析从 pypdf 抽文本层，换成**本地 MinerU 常驻服务**。
> 3 页文档 1.7 秒解析，表格 8 行一行不丢，公式转成 LaTeX；
> 服务挂了自动回退 pypdf，并把降级原因写进 `documents.parse_meta`。

## 一、为什么换

原来 `_pdf_text()` 只用 pypdf 读文本层，代码里就写着它的边界：

> 扫描件（页数正常但抽不出字符）→ 返回 None。**这是有意的**：
> 与其塞一个「[无文本层 PDF]」占位分块污染检索结果，不如明确报错。

三个硬伤：

| 问题 | pypdf 的表现 |
|---|---|
| 扫描件 | 抽不出任何字，整份不可用 |
| 表格 | 压成一行行散字，行列关系丢失，检索命中也没法引用 |
| 公式 | 直接丢，或者变成乱码字符 |

知识库里的制度、规范、技术手册，恰恰全是表格密集的文档。

## 二、硬件与档位（3070 Ti 8GB 实测）

MinerU 4.2 的三档，硬件要求和实测表现差别很大：

| 档位 | 模型 | 官方最低显存 | 实测显存 | 3 页耗时（常驻） |
|---|---|---|---:|---:|
| `flash` | 原生文本解析 + Flash OCR | 无 | — | 毫秒级 |
| `basic` | ONNX 小模型（版面/OCR/公式/表格） | 4 GB | **约 1 GB** | **1.7 s** |
| `standard` | 小模型 + VLM（llama.cpp） | 8 GB | 约 2.9 GB | 2.0 s 推理 + 34 s 加载 |
| `advanced` | 更重的推理 | 8 GB+ | — | — |

**为什么默认用 basic**：3070 Ti 是 8GB 卡，但桌面常驻程序（LM Studio、浏览器、Docker）
平时就占掉 3.4GB，留给 MinerU 的只有 4.5GB。basic 只吃 1GB，留足余量；
standard 的 VLM 一旦并发两份就 OOM。

**Windows 上走的是 DirectML 而不是 CUDA**——`onnxruntime-directml` 通过 d3d12 识别显卡：

```
ONNX session ready: kind=layout, providers=['DmlExecutionProvider', 'CPUExecutionProvider'],
gpu=GpuAdapter(kind='discrete', name='NVIDIA GeForce RTX 3070 Ti', dedicated_memory_bytes=8406433792)
```

比 CUDA 慢一些，但零配置，不需要装 CUDA Toolkit 和配套 torch。

## 三、部署

独立 venv，不污染项目主环境（torch/onnx 动辄数 GB，和 webapp 的依赖版本容易打架）。

```powershell
# 1) 独立环境（Python 3.11，MinerU 要求 >=3.11,<3.15）
py -3.11 -m venv .mineru-env
.\.mineru-env\Scripts\python.exe -m pip install -U "mineru>=4.0,<5"

# 2) 起常驻服务
.\.mineru-env\Scripts\mineru-api.exe --host 127.0.0.1 --port 12800 `
    --tier basic --concurrency 1

# 3) 探活
curl http://127.0.0.1:12800/v1/health
```

端口用 **12800**，避开项目已占的 8000（backend）、1275（Langfuse）、8765（webapp）、8767（showcase）。

`.mineru-env/` 已进 `.gitignore`——里面是几 GB 的模型，不能入库。

## 四、为什么必须常驻，不能用 CLI

这是本轮最重要的一条实测结论：

| 方式 | 3 页耗时 | 拆解 |
|---|---:|---|
| CLI 每次调用 | **38.3 s** | 34.1 s 加载模型 + 2.0 s 推理 |
| 常驻服务 | **1.7 s** | 纯推理 |

**模型加载占 89%**。如果按 CLI 的方式接入，每上传一份文档就白等半分钟，
用户会以为解析坏了。

同理，也不能把模型塞进 webapp 进程：解析是 CPU/GPU 密集型，
一份扫描件就能把 SSE 问答的并发拖垮。

## 五、接入方式

```
上传 → analyze_document → extract_text_with_meta
                            ├─ MinerU 可用 → HTTP 常驻服务 → markdown + 页级 blocks
                            └─ 不可用/失败/空 → pypdf 文本层 → 降级标记
                                                    └─ 也读不出 → 明确报错
```

**代码位置**：

| 文件 | 作用 |
|---|---|
| `backend/webapp/mineru.py` | HTTP 客户端，标准库实现，零第三方依赖 |
| `backend/webapp/rag.py::_pdf_text` | 决策点：先 MinerU，失败回退 pypdf，原因写进 meta |
| `documents.parse_meta` | 落库：`{parser, tier, duration_ms, pages, degraded, reason}` |

**为什么客户端不引第三方库**：`webapp` 的依赖面已经不小（FastAPI / pgvector / pypdf），
再用 `requests` 只是为一个 HTTP 调用加依赖，标准库 `urllib` 够用。

**页级结构怎么来的**：MinerU 的结果 zip 里有 `middle_json.json`，本身按页组织：

```json
{"pages":[{"page_idx":0,"blocks":[
  {"type":"paragraph_title","level":2,"bbox":[...],"content":[{"type":"text","content":"一、总则"}]},
  {"type":"table","content":[{"type":"table","content":"| a | b |..."}]}
]}]}
```

映射规则：`paragraph_title` → `heading`、`text` → `paragraph`、
`table` → `table`、`interline_equation` → `equation`，`page_idx` 从 0 起、页码从 1 起。

## 六、实测

**质量对照（同一份 3 页 PDF，带表格和公式）**

basic 档输出：

```markdown
## 3. 接口定义

| 编号 | 接口 | 类型 | 速率 | 说明 |
| --- | --- | --- | --- | --- |
| J1 | 电源输入 | 端子 | - | 220 VAC，L/N/PE |
| J2 | 以太网上行 | RJ45 | 10/100/1000 | 接厂区交换机 |
| J3 | RS-485 A | 端子 | 9600-115200 | Modbus RTU 主站 |
...
## 4. 散热计算

$\Delta \mathsf{T} = \mathsf{P} / (\mathsf{h} \times \mathsf{A})$
```

表格 8 行完整、公式转 LaTeX、标题层级保留——这三样 pypdf 一样做不到。

**端到端入库**

```json
{"parser":"mineru","tier":"basic","pages":3,"duration_ms":1718,"parser_version":"4.2.3"}
```

chunks 保留了 `##` 标题与整张表格；检索「散热温升怎么算」直接命中公式那条 chunk（0.570）。

**踩过的坑：测试 PDF 里的中文全是方块**

第一次跑出来满屏 `■`，一度以为是 OCR 坏了。实际是 reportlab 生成样本时
没注册中文字体，Helvetica 不含中文字形，PDF 里存的就是方块——MinerU 看到的也是方块。
造测试样本时显式注册 `msyh.ttc` 后恢复正常。**先确认输入是对的，再怀疑解析器。**

## 七、已知限制

1. **短标识符召回弱。** 问「J3 接口的速率」，`J3` 只有两个字符，词法门禁过滤后
   向量检索被其他文档的表格带偏，没召回本文档。这是检索层的问题，不是解析层。
2. **表格同时产出图片。** 结果 zip 里有 `images/page_1_table_2.jpg`（表格区域截图），
   当前只入 Markdown 表格，图片未接入多模态检索。
3. **8GB 卡跑不了 standard 并发。** VLM 单份约 2.9GB，加上桌面常驻程序，
   并发 2 份就有 OOM 风险。要提并发得先腾显存，或换 16GB+ 的卡。
4. **`--concurrency 1` 是刻意的。** 单卡串行解析，避免显存竞争；吞吐不够时优先加 GPU，而不是加并发。

## 八、调优清单

| 想解决的问题 | 怎么调 |
|---|---|
| 首次请求慢 | `mineru-api` 加 `--preload-models`，启动时就把模型读进显存 |
| 扫描件识别差 | `WEBAPP_MINERU_TIER=standard`（需要腾出 8GB 显存） |
| 解析超时 | `WEBAPP_MINERU_TIMEOUT` 调大（默认 180s，百页文档要放宽） |
| 并发不够 | 加显卡，或起多个 `mineru-api` 用 `mineru-router` 做负载均衡 |
| 完全不要 OCR | `WEBAPP_MINERU_URL` 留空，回退 pypdf 文本层，零显存占用 |

## 九、怎么复现

```powershell
# 造一份带表格/公式的样本（需要 reportlab，在 .mineru-env 里）
.\.mineru-env\Scripts\python.exe scripts\gen_mineru_sample.py

# 直接测客户端
.\.mineru-env\Scripts\python.exe scripts\probe_mineru_api.py

# 端到端：上传 → 入库 → 检索
$env:WEBAPP_MINERU_URL='http://127.0.0.1:12800'
.\.venv\Scripts\python.exe scripts\e2e_mineru_upload.py

# 看每份文档到底走了哪条解析路径
docker exec p5-kb-infra-postgres-1 psql -U kb -d kb `
  -c "SELECT filename, status, chunk_count, parse_meta FROM documents ORDER BY created_at DESC LIMIT 5"
```

## 档位协商（2026-12-15 补）

`mineru-api --tier flash` 只提供 flash 一档，而健康检查 `/v1/health` 不返回档位列表。
客户端如果死按 `WEBAPP_MINERU_TIER`（默认 `basic`）发 `POST /v1/tasks`，会拿到
`400 Tier 'basic' is not available`，上层再当成「MinerU 崩了」回退 pypdf；
遇到扫描件就是 `no_text_layer`，看起来像解析器坏了，实际只是档位对不上。

现在 `mineru.parse_pdf()` 会按 `flash → basic → standard → advanced` 换档重试一次：
**宁可降画质，也不让整条链路失败**，实际生效的档位写进 `parse_meta.tier`。
排查时先看这个字段——它是「这一份到底用了哪档」的唯一真值。

同一轮还修了上传文件名：非浏览器客户端（PowerShell / curl）会按 RFC 2047 把文件名编成
`=?utf-8?B?...?=`，FastAPI 原样透传后 `Path(name).suffix` 变成 `?=`，PDF 会被判成
`unsupported_format`。上传入口现在先解一次编码再落库。

端到端证据见 [`../reports/verification/e2e-upload-parse-2026-12-15.md`](../reports/verification/e2e-upload-parse-2026-12-15.md)。
