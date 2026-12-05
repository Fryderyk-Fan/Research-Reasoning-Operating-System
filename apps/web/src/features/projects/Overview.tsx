import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useParams } from "react-router-dom";
import { api } from "../../lib/api-client";

interface ContractBody {
  problem_statement?: string;
  objectives?: string[];
  constraints?: Record<string, unknown>;
  primary_success_criteria?: string[];
  stop_or_pivot_conditions?: string[];
}

interface Contract {
  id: string;
  version: number;
  title: string;
  approval_status: string;
  body: ContractBody & Record<string, unknown>;
}

/** ResearchContractCard: 目标与版本对比、编辑草稿、提交审批 (§12.3). */
export default function Overview() {
  const { projectId } = useParams<{ projectId: string }>();
  const qc = useQueryClient();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState({ title: "", problem_statement: "", objectives: "" });

  const { data } = useQuery({
    queryKey: ["project", projectId],
    queryFn: () => api.get<any>(`/projects/${projectId}`),
  });
  const { data: contracts } = useQuery({
    queryKey: ["contracts", projectId],
    queryFn: () => api.get<Contract[]>(`/projects/${projectId}/contracts`),
  });

  const createDraft = useMutation({
    mutationFn: () =>
      api.post(`/projects/${projectId}/contracts`, {
        title: draft.title || data?.project.title,
        problem_statement: draft.problem_statement,
        objectives: draft.objectives.split("\n").filter(Boolean),
      }),
    onSuccess: () => {
      setEditing(false);
      qc.invalidateQueries({ queryKey: ["contracts", projectId] });
    },
  });

  const submitReview = useMutation({
    mutationFn: (id: string) => api.post(`/contracts/${id}/submit-review`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["contracts", projectId] }),
  });
  const approve = useMutation({
    mutationFn: (id: string) => api.post(`/contracts/${id}/approve`),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["contracts", projectId] });
      qc.invalidateQueries({ queryKey: ["project", projectId] });
    },
  });

  const current = contracts?.find((c) => c.approval_status === "approved");
  const drafts = contracts?.filter((c) => c.approval_status !== "approved") ?? [];

  return (
    <div>
      <div className="panel">
        <h2 style={{ marginTop: 0 }}>Research Contract</h2>
        {!current && !editing && (
          <div className="empty">
            尚无已批准的 Research Contract。Research Contract 锁定研究问题、目标、
            约束与停止条件，是后续审查与实验的基准。
            <div style={{ marginTop: 10 }}>
              <button className="primary" onClick={() => setEditing(true)}>
                起草 Contract
              </button>
            </div>
          </div>
        )}
        {current && (
          <div>
            <div>
              <strong>v{current.version}</strong> {current.title}{" "}
              <span className="tag ok">{current.approval_status}</span>
            </div>
            <p>{current.body.problem_statement}</p>
            {!!current.body.objectives?.length && (
              <div>
                <span className="muted">目标：</span>
                {current.body.objectives.map((o, i) => (
                  <span className="tag" key={i}>{o}</span>
                ))}
              </div>
            )}
            {!!current.body.stop_or_pivot_conditions?.length && (
              <div style={{ marginTop: 6 }}>
                <span className="muted">停止/转向条件：</span>
                {current.body.stop_or_pivot_conditions.join("；")}
              </div>
            )}
            <div style={{ marginTop: 8 }}>
              <button onClick={() => setEditing(true)}>编辑（产生新版本草稿）</button>
            </div>
          </div>
        )}
        {editing && (
          <div style={{ marginTop: 12 }}>
            <label>标题</label>
            <input value={draft.title} onChange={(e) => setDraft({ ...draft, title: e.target.value })} />
            <label>问题陈述</label>
            <textarea
              rows={3}
              value={draft.problem_statement}
              onChange={(e) => setDraft({ ...draft, problem_statement: e.target.value })}
            />
            <label>研究目标（每行一条）</label>
            <textarea
              rows={3}
              value={draft.objectives}
              onChange={(e) => setDraft({ ...draft, objectives: e.target.value })}
            />
            <div style={{ marginTop: 10, display: "flex", gap: 8 }}>
              <button className="primary" onClick={() => createDraft.mutate()}>
                保存草稿
              </button>
              <button onClick={() => setEditing(false)}>取消</button>
            </div>
          </div>
        )}
        {!!drafts.length && (
          <div style={{ marginTop: 14 }}>
            <h2>待处理版本</h2>
            {drafts.map((c) => (
              <div key={c.id} className="row" style={{ alignItems: "center", marginBottom: 6 }}>
                <div>
                  v{c.version} {c.title} <span className="tag warn">{c.approval_status}</span>
                </div>
                <div style={{ flex: "0 0 auto", display: "flex", gap: 6 }}>
                  {c.approval_status === "draft" && (
                    <button onClick={() => submitReview.mutate(c.id)}>提交审批</button>
                  )}
                  {(c.approval_status === "pending_review" || c.approval_status === "draft") && (
                    <button className="primary" onClick={() => approve.mutate(c.id)}>
                      批准
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      <div className="row">
        <div className="panel">
          <h2 style={{ marginTop: 0 }}>未解决问题</h2>
          {data?.open_questions?.length ? (
            data.open_questions.map((q: any) => (
              <div key={q.id}>
                {q.text} <span className="tag dim">{q.status}</span>
              </div>
            ))
          ) : (
            <p className="muted">尚无研究问题。在科研讨论中提出，或通过 API 创建。</p>
          )}
        </div>
        <div className="panel">
          <h2 style={{ marginTop: 0 }}>关键假设</h2>
          {data?.hypotheses?.length ? (
            data.hypotheses.map((h: any) => (
              <div key={h.id} style={{ marginBottom: 6 }}>
                {h.statement.slice(0, 90)}
                <span className={`tag ${h.status === "supported_in_scope" ? "ok" : "warn"}`}>
                  {h.status}
                </span>
              </div>
            ))
          ) : (
            <p className="muted">尚无假设。</p>
          )}
        </div>
        <div className="panel">
          <h2 style={{ marginTop: 0 }}>待办</h2>
          <div>待审批：{data?.pending_approvals?.length ?? 0}</div>
          <div>进行中运行：{data?.active_runs?.length ?? 0}</div>
        </div>
      </div>
    </div>
  );
}
