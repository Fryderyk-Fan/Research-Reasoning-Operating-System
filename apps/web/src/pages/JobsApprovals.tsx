import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApprovalRequest } from "../lib/api-client";

/** Jobs & Approvals (§12.2 page 7). */
export default function JobsApprovals() {
  const qc = useQueryClient();
  const { data: approvals } = useQuery({
    queryKey: ["approvals"],
    queryFn: () => api.get<ApprovalRequest[]>("/approvals?status=pending"),
    refetchInterval: 5000,
  });
  const { data: jobs } = useQuery({
    queryKey: ["jobs"],
    queryFn: () => api.get<any[]>("/jobs"),
  });

  const decide = useMutation({
    mutationFn: ({ id, decision }: { id: string; decision: string }) =>
      api.post(`/approvals/${id}/decide`, { decision, note: "" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["approvals"] }),
  });

  return (
    <div>
      <h1>任务与审批</h1>
      <p className="sub">所有高风险操作在此由研究者显式批准；服务端强制执行权限。</p>
      <div className="panel">
        <h2 style={{ marginTop: 0 }}>待审批（{approvals?.length ?? 0}）</h2>
        {approvals?.length === 0 && <p className="muted">没有等待审批的请求。</p>}
        {approvals?.map((a) => (
          <div className="panel" key={a.id} style={{ background: "var(--bg)" }}>
            <div className="row" style={{ alignItems: "center" }}>
              <div>
                <strong>{a.action_type}</strong>{" "}
                <span className={`tag ${a.risk_level >= "R3" ? "bad" : a.risk_level === "R2" ? "warn" : "dim"}`}>
                  {a.risk_level}
                </span>
                <div className="muted">{a.reason}</div>
                <div className="mono muted" style={{ fontSize: 11 }}>
                  {JSON.stringify(a.context).slice(0, 200)}
                </div>
                {Object.keys(a.cost_estimate ?? {}).length > 0 && (
                  <div className="muted">成本估计：{JSON.stringify(a.cost_estimate)}</div>
                )}
              </div>
              <div style={{ flex: "0 0 auto", display: "flex", gap: 6 }}>
                <button className="primary"
                  onClick={() => decide.mutate({ id: a.id, decision: "approve" })}>
                  批准
                </button>
                <button onClick={() => decide.mutate({ id: a.id, decision: "reject" })}>
                  拒绝
                </button>
              </div>
            </div>
          </div>
        ))}
      </div>
      <div className="panel">
        <h2 style={{ marginTop: 0 }}>导入任务</h2>
        {jobs?.length === 0 && <p className="muted">暂无任务。</p>}
        {jobs?.map((j: any) => (
          <div key={j.job_id} style={{ padding: "6px 0", borderBottom: "1px solid var(--line)" }}>
            <span className="tag dim">{j.source?.type ?? "job"}</span>
            <span className={`tag ${j.status === "completed" ? "ok" : j.status === "failed" ? "bad" : "warn"}`}>
              {j.status}
            </span>
            <span className="muted">{j.stage} · {Math.round((j.progress ?? 0) * 100)}%</span>
          </div>
        ))}
      </div>
    </div>
  );
}
