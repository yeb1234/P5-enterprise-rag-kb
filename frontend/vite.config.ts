import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      // 本地开发直连后端；SSE 需要关闭代理缓冲，vite 默认支持流式转发
      '/api': { target: 'http://localhost:8000', changeOrigin: true },
      '/health': { target: 'http://localhost:8000', changeOrigin: true },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    // HTML 首屏只预加载入口与 vendor；charts 这类按需块由路由/组件动态 import 时再拉。
    modulePreload: {
      resolveDependencies(_filename: string, deps: string[], ctx: { hostType: string }) {
        if (ctx.hostType === 'html') return deps.filter((d) => !/[/\\]charts-[^/\\]+\.js$/.test(d));
        return deps;
      },
    },
    rollupOptions: {
      output: {
        // 只固定「首屏公共运行时」与「重型图表库」两个块：
        // - vendor：react / react-dom / router，长期缓存且与业务包解耦；
        // - charts：recharts + d3，由 DashboardCharts 异步块按需加载；
        // - antd / rc-* 交给 Rollup 按路由懒加载自动拆，不再强制整包塞进一个 876KB antd 块。
        manualChunks(id: string) {
          const p = id.replace(/\\/g, '/');
          if (!p.includes('node_modules')) return;
          if (p.includes('/node_modules/recharts/') || p.includes('/node_modules/d3-')) return 'charts';
          if (p.includes('/node_modules/react/') || p.includes('/node_modules/react-dom/')
              || p.includes('/node_modules/scheduler/') || p.includes('/node_modules/react-router')
              || p.includes('/node_modules/@remix-run/')) return 'vendor';
          return;
        },
      },
    },
  },
});