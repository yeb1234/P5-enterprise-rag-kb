"""给 kb_v1 灌演示文档：6 篇 × 3 段，主题取自本项目真实设计。

为什么不用上传接口：Milvus 与 Celery worker 都没在双栈单元里起，
走上传链路会卡在 queued；这里直接落 indexed 状态的文档 + 切片，
让新版控制台的列表、检索、统计三处都有真实内容可看。
向量路仍不可用（Milvus 未起），演示时用「仅关键词」或看 hybrid 的降级行为。
"""
from __future__ import annotations

import app.models  # noqa: F401
from app.db.session import SessionLocal
from app.models.identity import Department, Tenant
from app.models.knowledge import Chunk, Document, KnowledgeBase

DOCS = [
    (
        "部署与端口规范",
        "运维手册",
        [
            "本项目所有对外端口遵循 1XX05 规则：中间两位标识服务角色，末两位固定 05。"
            "P5 占用 12105 到 12905 这一段：12105 新版 API，12305 旧版控制台，12405 解析工作台，"
            "12505 PostgreSQL，12605 Redis，12705 旧版 API，12805 解析服务，12905 新版控制台。",
            "之所以按服务而不是按项目顺序分配端口，是因为本机同时跑着 P1、P2、P4、P12 等多套栈，"
            "顺序分配迟早撞车。按末两位固定 05 之后，只要记住前缀就知道是哪套项目在跑。",
            "容器之间不通过宿主端口通信，一律走 compose 的服务名：webapp 连 kb-pg:5432，"
            "新版 API 连 kb-pg，Redis 用 p5-kb-infra-redis-1。宿主端口只用于本机浏览器和 curl 调试。",
        ],
    ),
    (
        "权限模型：部门、可见性与敏感度",
        "架构设计",
        [
            "权限判定分三层：第一层是租户隔离，所有查询强制带 tenant_id；第二层是部门可见性，"
            "文档有 visibility 字段，取值 dept、tenant、public，dept 只能本部门看到；"
            "第三层是敏感度偏序，public 0、internal 1、dept 2、confidential 3，角色有上限。",
            "敏感度用数值比较而不是 if/else 长链，是为了让新增等级只改常量表。"
            "dept_user 的上限是 1，也就是只能看到 public 和 internal；"
            "tenant_admin 上限 3，可以看到 confidential。",
            "检索阶段的权限过滤发生在召回之后、重排之前：先按租户和部门缩小候选集，"
            "再按敏感度上限剔除越权片段，最后才送进模型拼上下文。这样既不会漏权限，也不会把"
            "无权内容送进 LLM。",
        ],
    ),
    (
        "检索链路：三路召回与重排",
        "架构设计",
        [
            "检索分三路：关键词路走 PostgreSQL，中文用实词片段加 pg_trgm 相似度，英文用 websearch_to_tsquery；"
            "向量路走 Milvus，按 chunk 的 embedding 做近邻；图谱路走 Neo4j，用于实体关联扩展。",
            "三路结果用倒数排名融合合并，也就是 RRF，不依赖各路分数量纲一致。"
            "融合后按权限过滤，再交给 rerank 模型重排，最后取上下文预算内的前若干条。",
            "上下文预算单独配置：中文默认 3 篇文档、每篇 2 条引用、总计不超过 6 条。"
            "召回可以宽，送进模型的上下文必须窄，否则既贵又容易跑题。",
        ],
    ),
    (
        "大文件上传：分片、断点与秒传",
        "功能说明",
        [
            "上传走分片协议：前端按 8MB 切片，先初始化会话拿到 upload_id，再并发上传各分片，"
            "最后调用合并接口。会话有效期 48 小时，超时自动清理未完成的分片。",
            "秒传靠 checksum：初始化时带上整文件摘要，服务端在租户内查重，命中则直接返回 instant 状态，"
            "不再传输字节。摘要同时作为文档去重键，避免同一份文件重复入库。",
            "合并阶段做两件事：校验分片数量和顺序，然后写对象存储。对象存储只存原件，"
            "业务库只存元数据与索引，不存文件二进制。",
        ],
    ),
    (
        "异步解析流水线：Celery 队列",
        "功能说明",
        [
            "解析是分钟级任务，全部异步：上传完成后投递到 ingest 队列，worker 按 parse、chunk、embed、"
            "index、finalize 五个阶段推进，每阶段结束提交一次进度。",
            "进度条不是假的：各阶段有权重，解析 30%、分块 10%、向量化 40%、索引 15%、收尾 5%。"
            "前端按权重折算成百分比，所以大文件在向量化阶段停留最久是符合预期的。",
            "失败重试三次，软超时 10 分钟、硬超时 15 分钟。硬超时由队列强制终止，"
            "避免一个坏文件长期占用 worker；失败原因写进文档的 error_message 字段，前端可直接展示。",
        ],
    ),
    (
        "MCP 只读网关",
        "接口说明",
        [
            "MCP 网关是只读的，文件头明确写着 intentionally read-only。"
            "它实现 JSON-RPC 2.0 的三个方法：initialize、tools/list、tools/call。",
            "对外只暴露两个工具：文档结构化 _structure 和检索 _search。"
            "不提供写入、删除、重建索引这类能力，是为了让上层 Agent 只能消费知识、不能改知识。",
            "鉴权用 service key 加租户和用户标识，调用方是 P10 那套 Agent 平台。"
            "只读的另一个好处是审计简单：所有调用都落在 tool_calls 表，没有副作用需要回滚。",
        ],
    ),
]


def main() -> None:
    db = SessionLocal()
    try:
        tenant = db.query(Tenant).filter(Tenant.slug == "demo").one()
        dept = (
            db.query(Department)
            .filter(Department.tenant_id == tenant.id, Department.name.in_(["研发中心", "研发部"]))
            .first()
        )
        if dept is None:
            dept = db.query(Department).filter(Department.tenant_id == tenant.id, Department.level == 2).first()
        if dept is None:
            dept = db.query(Department).filter(Department.tenant_id == tenant.id).first()

        kb = db.query(KnowledgeBase).filter(KnowledgeBase.tenant_id == tenant.id).first()
        if kb is None:
            kb = KnowledgeBase(
                tenant_id=tenant.id,
                department_id=dept.id,
                name="产品与研发知识库",
                description="新版控制台演示用；与旧版 kb 库互不影响",
                visibility="tenant",
            )
            db.add(kb)
            db.flush()

        created = 0
        for title, doc_type, paragraphs in DOCS:
            exists = db.query(Document).filter(Document.tenant_id == tenant.id, Document.title == title).one_or_none()
            if exists is not None:
                continue
            doc = Document(
                tenant_id=tenant.id,
                kb_id=kb.id,
                department_id=dept.id,
                title=title,
                doc_type="file",
                mime_type="text/markdown",
                size_bytes=sum(len(p.encode("utf-8")) for p in paragraphs),
                sensitivity="internal",
                status="indexed",
                current_version=1,
                content_text="\n\n".join(paragraphs),
                chunk_count=len(paragraphs),
                page_count=1,
                attributes={"seed": "dual-demo", "category": doc_type},
            )
            db.add(doc)
            db.flush()

            for i, text in enumerate(paragraphs, start=1):
                db.add(
                    Chunk(
                        tenant_id=tenant.id,
                        kb_id=kb.id,
                        document_id=doc.id,
                        department_id=dept.id,
                        sensitivity="internal",
                        version_no=1,
                        seq=i,
                        content=text,
                        token_count=max(1, len(text) // 2),
                        page_no=1,
                        section_path=f"{title} / 第{i}段",
                        block_type="paragraph",
                        source_level="L1",
                    )
                )
            created += 1

        db.commit()
        print(f"docs created={created}")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    main()
