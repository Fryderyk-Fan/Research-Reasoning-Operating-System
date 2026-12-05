import { NavLink, Route, Routes, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api-client";
import Overview from "../features/projects/Overview";
import Discussion from "../features/discussion/Discussion";
import HypothesisGraphPage from "../features/hypothesis-graph/HypothesisGraphPage";
import EvidenceExplorer from "../features/evidence/EvidenceExplorer";
import ExperimentWorkspace from "../features/experiments/ExperimentWorkspace";
import TimelinePage from "../features/timeline/TimelinePage";
import Reports from "../features/projects/Reports";

interface OverviewData {
  project: { id: string; title: string; status: string };
  contract: { id: string; version: number; title: string; status: string } | null;
  branches: Array<{ id: string; name: string; status: string }>;
}

export default function ProjectWorkspace() {
  const { projectId } = useParams<{ projectId: string }>();
  const { data } = useQuery({
    queryKey: ["project", projectId],
    queryFn: () => api.get<OverviewData>(`/projects/${projectId}`),
    enabled: !!projectId,
  });

  return (
    <div>
      <h1>{data?.project.title ?? "加载中…"}</h1>
      <p className="sub">
        {data?.contract
          ? `Contract v${data.contract.version} · ${data.contract.status}`
          : "尚无已批准的 Research Contract"}
        {data?.branches && ` · ${data.branches.length} 个研究分支`}
      </p>
      <div className="tabs" role="tablist">
        <NavLink end to={`/projects/${projectId}`}>概览</NavLink>
        <NavLink to={`/projects/${projectId}/discussion`}>科研讨论</NavLink>
        <NavLink to={`/projects/${projectId}/hypotheses`}>假设图谱</NavLink>
        <NavLink to={`/projects/${projectId}/evidence`}>证据浏览</NavLink>
        <NavLink to={`/projects/${projectId}/experiments`}>实验</NavLink>
        <NavLink to={`/projects/${projectId}/timeline`}>时间线</NavLink>
        <NavLink to={`/projects/${projectId}/reports`}>报告导出</NavLink>
      </div>
      <Routes>
        <Route index element={<Overview />} />
        <Route path="discussion" element={<Discussion />} />
        <Route path="hypotheses" element={<HypothesisGraphPage />} />
        <Route path="evidence" element={<EvidenceExplorer />} />
        <Route path="experiments" element={<ExperimentWorkspace />} />
        <Route path="timeline" element={<TimelinePage />} />
        <Route path="reports" element={<Reports />} />
      </Routes>
    </div>
  );
}
