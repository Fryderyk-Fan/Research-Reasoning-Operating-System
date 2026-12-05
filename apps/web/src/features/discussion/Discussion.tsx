import { useEffect, useRef, useState } from "react";
import { useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  api,
  streamWorkflowEvents,
  WorkflowEvent,
  WorkflowRef,
  WorkflowSnapshot,
} from "../../lib/api-client";
import PremiseAuditPanel from "../../components/PremiseAuditPanel";
import AgentActivityStream from "../../components/AgentActivityStream";

type Intent = "idea_audit" | "hypothesis" | "theory" | "decision_review";

interface Msg {
  who: "user" | "system";
  text: string;
  workflowId?: string;
}

/** Scientific Discussion: 意图选择 + 工作流进度 + 结构化卡片 (§12.2 page 2). */
export default function Discussion() {
  const { projectId } = useParams<{ projectId: string }>();
  const [problem, setProblem] = useState("");
  const [method, setMethod] = useState("");
  const [intent, setIntent] = useState<Intent>("idea_audit");
  const [messages, setMessages] = useState<Msg[]>([]);
  const [events, setEvents] = useState<Record<string, WorkflowEvent[]>>({});
  const [snapshots, setSnapshots] = useState<Record<string, WorkflowSnapshot>>({});
  const stops = useRef<Array<() => void>>([]);

  useEffect(() => () => stops.current.forEach((s) => s()), []);

  const refreshSnapshot = async (wfId: string) => {
    const snap = await api.get<WorkflowSnapshot>(`/workflows/${wfId}`);
    setSnapshots((prev) => ({ ...prev, [wfId]: snap }));
  };

  const watch = (wfId: string) => {
    const stop = streamWorkflowEvents(
      wfId,
      0,
      (event) => {
        setEvents((prev) => {
          const list = prev[wfId] ?? [];
          if (list.some((e) => e.sequence === event.sequence)) return prev; // dedup
          return { ...prev, [wfId]: [...list, event].sort((a, b) => a.sequence - b.sequence) };
        });
        if (["approval_requested", "workflow_state_changed", "node_failed"].includes(event.type)) {
          refreshSnapshot(wfId);
        }
      },
      () => refreshSnapshot(wfId),
    );
    stops.current.push(stop);
  };

  const submit = async () => {
    if (!problem.trim()) return;
    const text = method ? `${problem}（拟议方法：${method}）` : problem;
    setMessages((m) => [...m, { who: "user", text }]);
    let ref: WorkflowRef;
    if (intent === "idea_audit") {
      ref = await api.post<WorkflowRef>("/research/idea-audits", {
        project_id: projectId,
        observed_problem: problem,
        proposed_method: method || null,
        observation_measurement: {},
      });
    } else if (intent === "hypothesis") {
      ref = await api.post<WorkflowRef>("/research/hypothesis-proposals", {
        project_id: projectId,
        question: problem,
      });
    } else if (intent === "theory") {
      ref = await api.post<WorkflowRef>("/research/theory-investigations", {
        project_id: projectId,
        statement: problem,
      });
    } else {
      ref = await api.post<WorkflowRef>("/research/decision-reviews", {
        project_id: projectId,
        question: problem,
      });
    }
    setMessages((m) => [
      ...m,
      { who: "system", text: `工作流已启动（${ref.state}）`, workflowId: ref.workflow_id },
    ]);
    watch(ref.workflow_id);
    refreshSnapshot(ref.workflow_id);
    setProblem("");
    setMethod("");
  };

  return (
    <div>
      <div className="panel">
        <div className="row">
          <div style={{ flex: 2 }}>
            <label>观测到的问题 / 研究问题</label>
            <textarea rows={2} value={problem} onChange={(e) => setProblem(e.target.value)}
              placeholder="例如：生成模型难以复现跨尺度统计结构" />
          </div>
          <div>
            <label>拟议方法（可选；预审阶段对 Critic 盲视）</label>
            <input value={method} onChange={(e) => setMethod(e.target.value)}
              placeholder="例如：添加跨尺度注意力模块" />
            <label>意图</label>
            <select value={intent} onChange={(e) => setIntent(e.target.value as Intent)}>
              <option value="idea_audit">审查 Idea（独立前提审查）</option>
              <option value="hypothesis">研究一个现象 / 提出假设</option>
              <option value="theory">理论分析</option>
              <option value="decision_review">回顾研究决策</option>
            </select>
          </div>
        </div>
        <div style={{ marginTop: 10 }}>
          <button className="primary" onClick={submit}>发起科研工作流</button>
        </div>
      </div>

      {messages.map((m, i) => (
        <div className="chat-msg" key={i}>
          <div className="who">{m.who === "user" ? "研究者" : "ResearchOS"}</div>
          <div className="body">
            {m.text}
            {m.workflowId && (
              <WorkflowCard
                workflowId={m.workflowId}
                events={events[m.workflowId] ?? []}
                snapshot={snapshots[m.workflowId]}
                onChanged={() => refreshSnapshot(m.workflowId!)}
              />
            )}
          </div>
        </div>
      ))}
    </div>
  );
}

function WorkflowCard({
  workflowId,
  events,
  snapshot,
  onChanged,
}: {
  workflowId: string;
  events: WorkflowEvent[];
  snapshot?: WorkflowSnapshot;
  onChanged: () => void;
}) {
  const { data: detail } = useQuery({
    queryKey: ["workflow-audit", workflowId, snapshot?.state],
    queryFn: () => api.get<any>(`/workflows/${workflowId}`),
  });
  const decide = async (approvalId: string, decision: "approve" | "reject") => {
    await api.post(`/approvals/${approvalId}/decide`, { decision, note: "" });
    onChanged();
  };
  return (
    <div style={{ marginTop: 10 }}>
      <div className="muted mono">workflow {workflowId.slice(0, 8)} · {snapshot?.state ?? "…"}
        {snapshot?.research_state && ` · ${snapshot.research_state}`}</div>
      <AgentActivityStream events={events} />
      {snapshot?.waiting_approval_id && (
        <div className="panel" style={{ marginTop: 8 }}>
          <strong>需要人工审阅</strong>
          <PremiseAuditPanel workflowId={workflowId} />
          <div style={{ display: "flex", gap: 8, marginTop: 8 }}>
            <button className="primary"
              onClick={() => decide(snapshot.waiting_approval_id!, "approve")}>
              批准并继续
            </button>
            <button onClick={() => decide(snapshot.waiting_approval_id!, "reject")}>
              拒绝（补充证据）
            </button>
          </div>
        </div>
      )}
      {snapshot?.error && (
        <div className="error-box">{JSON.stringify(snapshot.error)}</div>
      )}
    </div>
  );
}
