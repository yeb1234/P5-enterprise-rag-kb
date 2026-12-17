import { lazy, Suspense, type ReactNode } from 'react';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { Spin } from 'antd';
import { useAuth } from './store/AuthContext';
import AppLayout from './components/AppLayout';
import LoginPage from './pages/LoginPage';

// 路由级懒加载：登录后的首页不再一次性拉下文档/上传/检索/版本对比/任务中心所有页面代码。
const DashboardPage = lazy(() => import('./pages/DashboardPage'));
const DocumentsPage = lazy(() => import('./pages/DocumentsPage'));
const UploadCenterPage = lazy(() => import('./pages/UploadCenterPage'));
const SearchPage = lazy(() => import('./pages/SearchPage'));
const VersionDiffPage = lazy(() => import('./pages/VersionDiffPage'));
const TaskCenterPage = lazy(() => import('./pages/TaskCenterPage'));

function PageFallback() {
  return <div className="center-spin"><Spin size="large" tip="页面加载中..." /></div>;
}

function LazyPage({ children }: { children: ReactNode }) {
  return <Suspense fallback={<PageFallback />}>{children}</Suspense>;
}

function Protected() {
  const { user, loading } = useAuth();
  if (loading) return <div className="center-spin"><Spin size="large" tip="恢复会话中..." /></div>;
  if (!user) return <Navigate to="/login" replace />;
  return <AppLayout />;
}

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route element={<Protected />}>
          <Route path="/" element={<LazyPage><DashboardPage /></LazyPage>} />
          <Route path="/documents" element={<LazyPage><DocumentsPage /></LazyPage>} />
          <Route path="/upload" element={<LazyPage><UploadCenterPage /></LazyPage>} />
          <Route path="/search" element={<LazyPage><SearchPage /></LazyPage>} />
          <Route path="/versions" element={<LazyPage><VersionDiffPage /></LazyPage>} />
          <Route path="/tasks" element={<LazyPage><TaskCenterPage /></LazyPage>} />
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  );
}