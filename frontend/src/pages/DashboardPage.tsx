import { lazy, Suspense, useEffect, useState } from 'react';
import { Button, Spin, Empty, Tag, message } from 'antd';
import { DownloadOutlined } from '@ant-design/icons';
import { statsApi } from '../api/endpoints';
import { getAccessToken } from '../api/client';
import type { Report } from '../types';

// 图表（recharts+d3）按需加载，首页先渲染数字卡片。
const DashboardCharts = lazy(() => import('./DashboardCharts'));

function fmtBytes(n: number) {
  if (!n) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.min(Math.floor(Math.log(n) / Math.log(1024)), units.length - 1);
  return `${(n / Math.pow(1024, i)).toFixed(1)} ${units[i]}`;
}

export default function DashboardPage() {
  const [report, setReport] = useState<Report | null>(null);
  const [loading, setLoading] = useState(true);
  const [showCharts, setShowCharts] = useState(false);

  useEffect(() => {
    statsApi.report(14).then((r) => setReport(r.data)).catch((e) => message.error(e.message))
      .finally(() => setLoading(false));
    // 图表块（recharts+d3 ~425KB）等浏览器空闲时再加载，先让数字卡片完成首屏绘制。
    const w = window as any;
    if (typeof w.requestIdleCallback === 'function') {
      const id = w.requestIdleCallback(() => setShowCharts(true), { timeout: 1500 });
      return () => w.cancelIdleCallback?.(id);
    }
    const timer = window.setTimeout(() => setShowCharts(true), 200);
    return () => window.clearTimeout(timer);
  }, []);

  const exportCsv = async () => {
    const res = await fetch(statsApi.exportCsv(), { headers: { Authorization: `Bearer ${getAccessToken()}` } });
    if (!res.ok) { message.error('导出失败'); return; }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = 'kb-report.csv'; a.click();
    URL.revokeObjectURL(url);
  };

  if (loading) return <Spin />;
  if (!report) return <Empty description="暂无数据，请稍后刷新" />;

  const o = report.overview;
  const cards = [
    { label: '文档总数', value: o.total_documents, hint: `已索引 ${o.indexed_documents} · 失败 ${o.failed_documents}` },
    { label: '知识切片', value: o.total_chunks.toLocaleString(), hint: 'Milvus 语义检索单元' },
    { label: '存储占用', value: fmtBytes(o.total_storage_bytes), hint: '原始文件 + 版本快照' },
    { label: '今日问答', value: o.queries_today, hint: `活跃用户 ${o.active_users_today}` },
    { label: '入库成功率', value: `${o.ingest_success_rate.toFixed(1)}%`, hint: `待处理任务 ${o.pending_jobs}` },
    { label: 'P95 查询延迟', value: `${o.p95_query_latency_ms} ms`, hint: '来自每日预聚合' },
  ];

  return (
    <div>
      <div className="page-header" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <div><h2>知识库数据看板</h2><p>口径统一来自 PG 预聚合日报；明细埋点在 metric_events，可供回溯</p></div>
        <Button icon={<DownloadOutlined />} onClick={exportCsv}>导出报表 CSV</Button>
      </div>

      <div className="card-grid" style={{ marginBottom: 16 }}>
        {cards.map((c) => (
          <div className="stat-card" key={c.label}>
            <div className="label">{c.label}</div>
            <div className="value">{c.value}</div>
            <div className="hint">{c.hint}</div>
          </div>
        ))}
      </div>

      <Suspense fallback={<div className="panel"><Spin tip="图表加载中..." /></div>}>
        {showCharts && <DashboardCharts report={report} />}
      </Suspense>

      <div className="panel" style={{ marginTop: 16 }}>
        <h3>入库任务概览</h3>
        <div className="tag-row">
          <Tag>总任务 {report.ingest.total_jobs}</Tag>
          <Tag color="green">成功 {report.ingest.succeeded}</Tag>
          <Tag color="red">失败 {report.ingest.failed}</Tag>
          <Tag color="blue">进行中 {report.ingest.running}</Tag>
          <Tag>P95 耗时 {report.ingest.p95_duration_ms} ms</Tag>
        </div>
        <p className="muted" style={{ marginTop: 12 }}>
          看板读预聚合表 daily_stats，不扫明细；审计日志只追加，导出报表会写入审计。
        </p>
      </div>
    </div>
  );
}