import { Empty } from 'antd';
import {
  AreaChart, Area, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer,
  BarChart, Bar, PieChart, Pie, Cell, Legend,
} from 'recharts';
import type { Report } from '../types';

const COLORS = ['#2563eb', '#16a34a', '#f59e0b', '#dc2626', '#7c3aed', '#0891b2'];

/**
 * 看板图表单独拆成异步块：recharts + d3 约 350KB，首页先出数字卡片，图表再加载。
 */
export default function DashboardCharts({ report }: { report: Report }) {
  const pieData = Object.entries(report.overview.status_distribution).map(([name, value]) => ({ name, value }));

  return (
    <>
      <div className="panel">
        <h3>14 天趋势 · 文档入库与检索量</h3>
        {report.trend.length ? (
          <ResponsiveContainer width="100%" height={270}>
            <AreaChart data={report.trend}>
              <defs>
                <linearGradient id="g1" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="#2563eb" stopOpacity={0.25} />
                  <stop offset="95%" stopColor="#2563eb" stopOpacity={0} />
                </linearGradient>
              </defs>
              <CartesianGrid strokeDasharray="3 3" stroke="#eef1f6" />
              <XAxis dataKey="date" tick={{ fontSize: 11 }} />
              <YAxis tick={{ fontSize: 11 }} />
              <Tooltip />
              <Legend />
              <Area type="monotone" dataKey="docs_indexed" name="成功入库" stroke="#2563eb" fill="url(#g1)" />
              <Area type="monotone" dataKey="queries" name="检索次数" stroke="#16a34a" fill="#16a34a" fillOpacity={0.08} />
            </AreaChart>
          </ResponsiveContainer>
        ) : <Empty description="尚无日报数据，Celery beat 每天 01:00 预聚合" />}
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 16 }}>
        <div className="panel">
          <h3>部门文档分布</h3>
          <ResponsiveContainer width="100%" height={220}>
            <BarChart data={report.by_department}>
              <CartesianGrid strokeDasharray="3 3" stroke="#eef1f6" />
              <XAxis dataKey="name" tick={{ fontSize: 11 }} />
              <YAxis tick={{ fontSize: 11 }} />
              <Tooltip />
              <Bar dataKey="value" name="文档数" fill="#2563eb" radius={[5, 5, 0, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </div>
        <div className="panel">
          <h3>热门标签</h3>
          <ResponsiveContainer width="100%" height={220}>
            <BarChart data={report.by_tag.slice(0, 8)} layout="vertical">
              <XAxis type="number" tick={{ fontSize: 11 }} />
              <YAxis dataKey="name" type="category" width={78} tick={{ fontSize: 11 }} />
              <Tooltip />
              <Bar dataKey="value" name="文档数" fill="#16a34a" radius={[0, 5, 5, 0]} />
            </BarChart>
          </ResponsiveContainer>
        </div>
        <div className="panel">
          <h3>文档状态构成</h3>
          {pieData.length ? (
            <ResponsiveContainer width="100%" height={220}>
              <PieChart>
                <Pie data={pieData} dataKey="value" nameKey="name" outerRadius={78} label>
                  {pieData.map((_, i) => <Cell key={i} fill={COLORS[i % COLORS.length]} />)}
                </Pie>
                <Tooltip /><Legend />
              </PieChart>
            </ResponsiveContainer>
          ) : <Empty description="暂无文档" />}
        </div>
      </div>
    </>
  );
}