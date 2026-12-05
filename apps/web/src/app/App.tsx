import { Navigate, NavLink, Route, Routes, useNavigate } from "react-router-dom";
import { getToken, setToken } from "../lib/api-client";
import Dashboard from "../pages/Dashboard";
import ProjectWorkspace from "../pages/ProjectWorkspace";
import Knowledge from "../pages/Knowledge";
import JobsApprovals from "../pages/JobsApprovals";
import SettingsPage from "../pages/Settings";
import Login from "../pages/Login";

export default function App() {
  if (!getToken()) {
    return (
      <Routes>
        <Route path="*" element={<Login onLogin={() => window.location.reload()} />} />
      </Routes>
    );
  }
  return (
    <div className="shell">
      <aside className="sidebar" aria-label="主导航">
        <div className="brand">ResearchOS</div>
        <nav>
          <NavLink to="/" end>总览 Dashboard</NavLink>
          <NavLink to="/knowledge">知识集合</NavLink>
          <NavLink to="/jobs">任务与审批</NavLink>
          <NavLink to="/settings">设置</NavLink>
        </nav>
        <button
          className="logout"
          onClick={() => {
            setToken(null);
            window.location.reload();
          }}
        >
          退出登录
        </button>
      </aside>
      <main className="content">
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/projects/:projectId/*" element={<ProjectWorkspace />} />
          <Route path="/knowledge" element={<Knowledge />} />
          <Route path="/jobs" element={<JobsApprovals />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="*" element={<Navigate to="/" />} />
        </Routes>
      </main>
    </div>
  );
}
