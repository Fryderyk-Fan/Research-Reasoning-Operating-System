import { useQuery } from "@tanstack/react-query";
import { useParams } from "react-router-dom";
import { api, WorkflowEvent } from "../../lib/api-client";

interface TimelineEvent extends WorkflowEvent {
  workflow_type: string;
  actor: string;
}

const TYPE_LABEL: Record<string, string> = {
  workflow_created: "工作流启动",
  workflow_state_changed: "状态转移",
  premise_audited: "前提审查",
  hypothesis_proposed: "假设提出",
  protocol_approved: "协议批准",
  run_started: "运行启动",
  run_completed: "运行完成",
  integrity_check_completed: "完整性审查",
  interpretation_reviewed: "解释审核",
  decision_recorded: "决策记录",
  approval_requested: "审批请求",
  approval_decided: "审批决定",
  branch_forked: "分支创建",
  node_completed: "节点完成",
  node_failed: "节点失败",
};

/** Research Timeline (§12.2 page 6). */
export default function TimelinePage() {
  const { projectId } = useParams<{ projectId: string }>();
  const { data } = useQuery({
    queryKey: ["timeline", projectId],
    queryFn: () => api.get<TimelineEvent[]>(`/projects/${projectId}/timeline?limit=200`),
  });
  const { data: decisions } = useQuery({
    queryKey: ["decisions", projectId],
    queryFn: () => api.get<any[]>(`/projects/${projectId}/decisions`),
  });
  return (
    <div>
      <div className="panel">
        <h2 style={{ marginTop: 0 }}>研究决策</h2>
        {decisions?.length === 0 && <p className="muted">尚无决策记录。</p>}
        {decisions?.map((d: any) => (
          <div className="evidence-card" key={d.id}>
            <strong>{d.subject}</strong> → {d.choice}
            <span className={`tag ${d.status === "active" ? "ok" : "dim"}`}>{d.status}</span>
            {d.rationale && <div className="muted">依据：{d.rationale}</div>}
            {!!d.conditions_to_revisit?.length && (
              <div className="muted">复议条件：{d.conditions_to_revisit.join("；")}</div>
            )}
          </div>
        ))}
      </div>
      <div className="panel">
        <h2 style={{ marginTop: 0 }}>事件时间线</h2>
        {data?.length === 0 && <p className="muted">尚无事件。</p>}
        {data?.map((e) => (
          <div key={e.event_id} style={{ padding: "5px 0", borderBottom: "1px solid var(--line)" }}>
            <span className="tag dim">{e.workflow_type}</span>
            <strong>{TYPE_LABEL[e.type] ?? e.type}</strong>{" "}
            <span className="muted mono" style={{ fontSize: 11 }}>
              {new Date(e.timestamp).toLocaleString()} · seq {e.sequence} · {e.actor.slice(0, 8)}
            </span>
            {e.payload && Object.keys(e.payload).length > 0 && (
              <div className="muted mono" style={{ fontSize: 11 }}>
                {JSON.stringify(e.payload).slice(0, 160)}
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
