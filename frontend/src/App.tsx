import { useEffect, type ReactNode } from 'react';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { EvalDashboardPage } from '@/pages/EvalDashboardPage';
import { LoginPage } from '@/pages/LoginPage';
import { WorkbenchPage } from '@/pages/WorkbenchPage';
import { useAuthStore } from '@/stores/authStore';

function RequireAuth({ children }: { children: ReactNode }) {
  const { user, initialized, hydrate } = useAuthStore();

  useEffect(() => {
    void hydrate();
  }, [hydrate]);

  if (!initialized) {
    return (
      <div
        className="flex h-full w-full items-center justify-center text-[13px]"
        style={{ backgroundColor: 'var(--bg-tonal-2)', color: 'var(--fg-muted)' }}
      >
        正在校验会话身份…
      </div>
    );
  }

  if (!user) {
    return <Navigate to="/login" replace />;
  }

  return <>{children}</>;
}

export function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route
          path="/workbench"
          element={
            <RequireAuth>
              <WorkbenchPage />
            </RequireAuth>
          }
        />
        <Route
          path="/workbench/:projectId"
          element={
            <RequireAuth>
              <WorkbenchPage />
            </RequireAuth>
          }
        />
        <Route
          path="/workbench/:projectId/:sessionId"
          element={
            <RequireAuth>
              <WorkbenchPage />
            </RequireAuth>
          }
        />
        <Route
          path="/eval"
          element={
            <RequireAuth>
              <EvalDashboardPage />
            </RequireAuth>
          }
        />
        <Route
          path="/eval/:runId"
          element={
            <RequireAuth>
              <EvalDashboardPage />
            </RequireAuth>
          }
        />
        <Route path="*" element={<Navigate to="/workbench" replace />} />
      </Routes>
    </BrowserRouter>
  );
}
