import { WorkflowEvent } from "../lib/api-client";

const NODE_LABELS: Record<string, string> = {
  parse_problem: "解析问题",
  evidence_gather: "证据检索",
  pre_design_critic: "独立预审（盲）",
  theory_check: "理论检查",
  post_design_critic: "方案后审",
  design_options: "候选假设",
  human_review: "人工审阅",
  record: "记录决策",
  verify: "协议核验",
  implementation: "沙箱检查",
  submit_runs: "提交执行",
  poll_runs: "轮询运行",
  integrity: "完整性审查",
  interpretation: "结果解释",
  review: "人工审核",
  belief_update: "证据更新",
};

/** AgentActivityStream: 节点状态、等待原因、失败信息 (§12.3). */
export default function AgentActivityStream({ events }: { events: WorkflowEvent[] }) {
  const nodeEvents = events.filter((e) =>
    ["node_started", "node_completed", "node_failed", "approval_requested",
     "workflow_state_changed", "checkpoint_saved"].includes(e.type));
  if (!nodeEvents.length) return <div className="muted">等待事件…</div>;
  const nodes = new Map<string, string>();
  for (const e of nodeEvents) {
    const node = (e.payload as any).node as string | undefined;
    if (!node) continue;
    if (e.type === "node_started") nodes.set(node, "running");
    if (e.type === "node_completed") nodes.set(node, "done");
    if (e.type === "node_failed") nodes.set(node, "failed");
  }
  return (
    <div style={{ marginTop: 6 }}>
      {[...nodes.entries()].map(([node, state]) => (
        <span key={node}
          className={`tag ${state === "done" ? "ok" : state === "failed" ? "bad" : "warn"}`}>
          {NODE_LABELS[node] ?? node}
          {state === "running" ? "…" : state === "failed" ? " ✗" : " ✓"}
        </span>
      ))}
    </div>
  );
}
