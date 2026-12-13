# showcase 站点镜像（阿里云上线指导素材，可选）。
# 只 COPY delivery/showcase 与它依赖的纯函数包；不 COPY frontend、backend/webapp、evals、delivery/demo。
# 密钥只从环境变量注入：本文件不含任何密钥值，也不读取 .env。
#
# 国内网络构建（可选，本机已用 DaoCloud 加速）：
#   docker build -f delivery/showcase/Dockerfile -t kb-showcase:dev \
#     --build-arg BASE_IMAGE=docker.m.daocloud.io/library/python:3.11-slim \
#     --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple .
ARG BASE_IMAGE=python:3.11-slim
FROM ${BASE_IMAGE}
ARG PIP_INDEX_URL=https://pypi.org/simple

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend:/app/agent/retriever:/app/agent/harness:/app/delivery

WORKDIR /app

# 站点运行依赖（backend/parsing 的可选增强 pypdf / Pillow 也在其中）
RUN pip install --no-cache-dir -i ${PIP_INDEX_URL} \
      "fastapi>=0.110" \
      "uvicorn>=0.29" \
      "python-multipart>=0.0.9" \
      "pypdf>=4.0" \
      "Pillow>=10.0"

# 只读纯函数包（依赖方向 delivery/showcase -> backend/parsing / agent/harness/guardrails / backend/cache / agent/retriever/knowledge）
COPY backend/parsing/ ./backend/parsing/
COPY agent/harness/guardrails/ ./agent/harness/guardrails/
COPY backend/cache/ ./backend/cache/
COPY agent/retriever/knowledge/ ./agent/retriever/knowledge/

# 站点本体（含已落盘的真实样本；static/ 由前端成员并行提供）
COPY delivery/showcase/ ./delivery/showcase/

# 运行产物目录：.gitignore 已忽略 delivery/showcase/out/*，镜像内只需占位
RUN mkdir -p /app/delivery/showcase/out

EXPOSE 12405

# 健康检查只打 /api/health（A1 只回布尔，不回密钥值）
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; r=urllib.request.urlopen('http://127.0.0.1:12405/api/health', timeout=4); exit(0 if r.status == 200 else 1)"

# 默认离线：站点本身恒定 offline=True；如需凭证由使用者 `-e` 注入，镜像不含值
CMD ["python", "-m", "uvicorn", "showcase.server:app", "--host", "0.0.0.0", "--port", "12405"]
