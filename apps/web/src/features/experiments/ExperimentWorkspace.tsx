import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useParams } from "react-router-dom";
import { api, Protocol, Run } from "../../lib/api-client";
import IntegrityReportPanel from "../../components/IntegrityReportPanel";

/** Experiment Workspace (§12.2 page 5): 协议、运行、指标、完整性. */
export default function ExperimentWorkspace() {
  const { projectId } = useParams<{ projectId: string }>();
  const qc = useQueryClient();
  const [selectedRun, setSelectedRun] = useState<string | null>(null);

  const { data: protocols } = useQuery({
    queryKey: ["protocols", projectId],
    queryFn: () => api.get<Protocol[]>(`/protocols?project_id=${projectId}`),
  });
  const { data: runs } = useQuery({
    queryKey: ["runs", projectId],
    queryFn: () => api.get<Run[]>(`/runs?project_id=${projectId}`),
    refetchInterval: (query) =>
      query.state.data?.some((r) => r.state === "running" || r.state === "queued")
        ? 3000
        : false,
  });

  const submitApproval = useMutation({
    mutationFn: (id: string) => api.post(`/protocols/${id}/submit-approval`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["protocols", projectId] }),
  });
  const approve = useMutation({
    mutationFn: (id: string) => api.post(`/protocols/${id}/approve`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["protocols", projectId] }),
  });
  const cancelRun = useMutation({
    mutationFn: (id: string) => api.post(`/runs/${id}/cancel`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["runs", projectId] }),
  });

  return (
    <div>
      <div className="panel">
        <h2 style={{ marginTop: 0 }}>实验协议</h2>
        {protocols?.length === 0 && (
          <div className="empty">
            尚无实验协议。在科研讨论中完成 Idea 审查后，可生成协议草案；
            或调用 POST /research/experiment-designs。
          </div>
        )}
        {protocols?.map((p) => (
          <div key={p.id} className="panel" style={{ background: "var(--bg)" }}>
            <div className="row" style={{ alignItems: "center" }}>
              <div>
                <strong>{p.protocol_key} v{p.version}</strong>{" "}
                <span className={`tag ${p.status === "approved" ? "ok" : "warn"}`}>{p.status}</span>{" "}
                <span className="tag dim">{p.experiment_mode}</span>
                <div className="muted">{p.research_purpose}</div>
                <div className="muted" style={{ fontSize: 12 }}>
                  主指标：{(p.body.metrics?.primary ?? []).map((m: any) => m.id).join(", ") || "未定义"} ·
                  种子：{(p.body.reproducibility?.seeds ?? []).join(", ") || "未预注册"}
                </div>
              </div>
              <div style={{ flex: "0 0 auto", display: "flex", gap: 6 }}>
                {p.status === "draft" && (
                  <button onClick={() => submitApproval.mutate(p.id)}>提交审批</button>
                )}
                {["draft", "pending_approval"].includes(p.status) && (
                  <button className="primary" onClick={() => approve.mutate(p.id)}>批准</button>
                )}
              </div>
            </div>
          </div>
        ))}
      </div>

      <div className="panel">
        <h2 style={{ marginTop: 0 }}>运行队列</h2>
        {runs?.length === 0 && <p className="muted">尚无运行。批准协议后通过执行工作流启动。</p>}
        {!!runs?.length && (
          <table>
            <thead>
              <tr><th>run</th><th>协议</th><th>seed</th><th>后端</th><th>状态</th><th>exit</th><th /></tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id}>
                  <td className="mono">{r.id.slice(0, 8)}</td>
                  <td className="mono">v{r.protocol_version}</td>
                  <td>{r.seed ?? "-"}</td>
                  <td>{r.backend}</td>
                  <td>
                    <span className={`tag ${r.state === "succeeded" ? "ok" : r.state === "failed" ? "bad" : "warn"}`}>
                      {r.state}
                    </span>
                  </td>
                  <td>{r.exit_code ?? "-"}</td>
                  <td>
                    <button onClick={() => setSelectedRun(selectedRun === r.id ? null : r.id)}>
                      {selectedRun === r.id ? "收起" : "详情"}
                    </button>{" "}
                    {["queued", "running"].includes(r.state) && (
                      <button onClick={() => cancelRun.mutate(r.id)}>取消</button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {selectedRun && <RunDetail runId={selectedRun} />}
      </div>
    </div>
  );
}

function RunDetail({ runId }: { runId: string }) {
  const { data: metrics } = useQuery({
    queryKey: ["run-metrics", runId],
    queryFn: () => api.get<any[]>(`/runs/${runId}/metrics`),
  });
  const { data: artifacts } = useQuery({
    queryKey: ["run-artifacts", runId],
    queryFn: () => api.get<any[]>(`/runs/${runId}/artifacts`),
  });
  const { data: logs } = useQuery({
    queryKey: ["run-logs", runId],
    queryFn: () => api.get<{ lines: string[] }>(`/runs/${runId}/logs`),
  });
  return (
    <div style={{ marginTop: 12 }}>
      <h2>指标（保留全部 seed 与 split）</h2>
      {metrics?.length === 0 && <p className="muted">无指标记录</p>}
      {metrics?.map((m: any) => (
        <div key={m.metric_name} style={{ marginBottom: 4 }}>
          <strong>{m.metric_name}</strong>
          {m.points.map((p: any, i: number) => (
            <span className={`tag ${p.is_primary ? "ok" : "dim"}`} key={i}>
              {p.split}: {Number(p.value).toFixed(4)}
            </span>
          ))}
        </div>
      ))}
      <h2>产物</h2>
      {artifacts?.map((a: any) => (
        <div className="mono muted" key={a.id}>
          {a.metadata?.original_name ?? a.uri} · {a.size_bytes}B · sha256:
          {a.content_hash.slice(0, 12)}
        </div>
      ))}
      <h2>日志（末尾 500 行）</h2>
      <pre className="mono" style={{ maxHeight: 240, overflow: "auto", background: "var(--bg)", padding: 10 }}>
        {(logs?.lines ?? []).join("\n") || "（无日志）"}
      </pre>
      <IntegrityReportPanel runId={runId} />
    </div>
  );
}
