# frontend/ · React 管理端

Vite + React 18 + Ant Design 管理端，默认由 `frontend/Dockerfile` 构建后经 nginx 提供服务（dual 栈宿主端口 `12905`）。

## 目录

| 路径 | 职责 |
|---|---|
| `src/pages/` | 登录、总览、文档、检索、任务中心、上传中心、版本对比等页面 |
| `src/components/` | 布局与通用组件 |
| `src/api/` | Axios 客户端与接口封装 |
| `src/store/` | 登录态上下文 |
| `src/hooks/` | 进度流等 hooks |
| `vite.config.ts` | 开发代理与构建分包配置 |
| `nginx.conf` | 容器内静态托管与 `/api` 反代 |

## 开发与构建

```bash
cd frontend
npm ci
npm run dev      # http://localhost:5173
npm run build    # tsc --noEmit && vite build → dist/
```

- 依赖锁文件 `package-lock.json` 已入库；Docker 构建与 CI 均使用 `npm ci`。
- 修改 API 路径以外的前端行为后，至少跑一次 `npm run build`；前端目前没有独立 lint/test 脚本，后续可在 `package.json` 增加。