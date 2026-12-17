# docker/ · 部署物料

| 文件 | 用途 |
|---|---|
| `nginx/nginx.conf` | 主栈反向代理：SSE 关缓冲、安全响应头 |
| `nginx/frontend-dual.conf` | dual 栈前端静态与 API 反代配置 |
| `Dockerfile.parse` | 独立解析服务镜像（`backend/parsing`，根上下文） |
| `Dockerfile.sandbox` | 沙盒执行服务镜像（`backend/sandbox`，根上下文） |

其余镜像 Dockerfile 位于各代码目录：`backend/Dockerfile`、`backend/webapp/Dockerfile`、`frontend/Dockerfile`、`delivery/showcase/Dockerfile`。

## 构建上下文与忽略规则

- 根 `.dockerignore` 负责 context=`.` 的栈（showcase/nginx/parser/sandbox）：排除 `.venv`、`.mineru-env`、`.data`、`runtime`、`docs`、评测大件等。
- `backend/.dockerignore` 负责 `./backend` 上下文（api/worker/beat/kb-api）。
- `frontend/.dockerignore` 负责 `./frontend` 上下文。
- 修改 Dockerfile 的 COPY 路径前，先同步检查对应 `.dockerignore` 与干净克隆构建。

运行依赖统一来自根 `requirements-base.txt`；前端使用 `npm ci` + 锁文件构建。五套 compose 的启动方式见根 README「快速开始」。`docker-compose.langfuse.yml` 需要先复制 `.env.langfuse.example` 为 `.env.langfuse`。