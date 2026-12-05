import { useMemo, useState } from "react";
import { useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import ReactFlow, {
  Background,
  Controls,
  Edge,
  Node,
  NodeProps,
  Handle,
  Position,
} from "reactflow";
import { api, GraphEdge, GraphNode } from "../../lib/api-client";

const KIND_COLORS: Record<string, string> = {
  question: "#7a5c9e",
  observation: "#4a7a96",
  hypothesis: "#8a4b2f",
  claim: "#3d7a4a",
  evidence: "#6b6b66",
  protocol: "#a3722a",
  run: "#38618c",
  failure: "#a33b3b",
  decision: "#555",
};

const RELATION_LABEL: Record<string, string> = {
  supports: "支持",
  challenges: "挑战",
  qualifies: "限定",
  mentions: "提及",
  requires: "依赖",
  asks: "提问",
  tested_by: "检验",
  executed_as: "执行为",
  failed_as: "失败为",
};

function ResearchNode({ data }: NodeProps) {
  return (
    <div
      style={{
        border: `2px solid ${KIND_COLORS[data.kind] ?? "#888"}`,
        borderRadius: 8,
        padding: "6px 10px",
        background: "var(--panel)",
        maxWidth: 240,
        fontSize: 12,
      }}
      aria-label={`${data.kind}: ${data.label}`}
    >
      <Handle type="target" position={Position.Top} />
      <div style={{ fontWeight: 600, color: KIND_COLORS[data.kind] }}>
        {data.kind}
        {data.epistemic_status && (
          <span style={{ fontWeight: 400 }}> · {data.epistemic_status}</span>
        )}
      </div>
      <div>{data.label}</div>
      <Handle type="source" position={Position.Bottom} />
    </div>
  );
}

const nodeTypes = { research: ResearchNode };

/** Hypothesis & Evidence Graph (§12.2 page 3): typed nodes/edges + filters. */
export default function HypothesisGraphPage() {
  const { projectId } = useParams<{ projectId: string }>();
  const [kindFilter, setKindFilter] = useState<string>("");
  const [selected, setSelected] = useState<GraphNode | null>(null);
  const { data } = useQuery({
    queryKey: ["graph", projectId, kindFilter],
    queryFn: () =>
      api.get<{ nodes: GraphNode[]; edges: GraphEdge[]; truncated: boolean }>(
        `/projects/${projectId}/graph${kindFilter ? `?kinds=${kindFilter}` : ""}`,
      ),
  });

  const { nodes, edges } = useMemo(() => {
    if (!data) return { nodes: [] as Node[], edges: [] as Edge[] };
    // simple layered layout by kind (deterministic, no physics needed)
    const order = ["question", "observation", "hypothesis", "claim", "evidence",
                   "protocol", "run", "failure", "decision"];
    const byKind = new Map<string, GraphNode[]>();
    data.nodes.forEach((n) => {
      byKind.set(n.kind, [...(byKind.get(n.kind) ?? []), n]);
    });
    const nodes: Node[] = [];
    [...byKind.entries()].forEach(([kind, items], layer) => {
      items.forEach((n, i) => {
        nodes.push({
          id: n.id,
          type: "research",
          position: { x: layer * 250, y: i * 90 },
          data: { ...n },
        });
      });
    });
    const edges: Edge[] = data.edges.map((e, i) => ({
      id: `e${i}`,
      source: e.from,
      target: e.to,
      label: RELATION_LABEL[e.relation] ?? e.relation,
      animated: e.relation === "challenges",
      style: e.relation === "challenges" ? { stroke: "#a33b3b" } : undefined,
    }));
    return { nodes, edges };
  }, [data]);

  return (
    <div>
      <div style={{ marginBottom: 10, display: "flex", gap: 6, flexWrap: "wrap" }}>
        <button onClick={() => setKindFilter("")}>全部</button>
        {Object.keys(KIND_COLORS).map((k) => (
          <button key={k} onClick={() => setKindFilter(k)}
            className={kindFilter === k ? "primary" : ""}>
            {k}
          </button>
        ))}
        {data?.truncated && <span className="tag warn">图已截断（数量超限）</span>}
      </div>
      {data?.nodes.length === 0 && (
        <div className="empty">尚无图谱数据。发起科研讨论或导入证据后，节点会出现在这里。</div>
      )}
      <div className="graph-wrap">
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          onNodeClick={(_, node) => setSelected(node.data as GraphNode)}
          fitView
          proOptions={{ hideAttribution: true }}
        >
          <Background />
          <Controls />
        </ReactFlow>
      </div>
      {selected && (
        <div className="panel" style={{ marginTop: 10 }}>
          <strong>{selected.kind}</strong> · {selected.label}
          <div className="muted">状态：{selected.status}
            {selected.epistemic_status && ` · 认识状态：${selected.epistemic_status}`}</div>
          {selected.locator && (
            <div className="mono muted">
              出处：page {(selected.locator as any).page ?? "?"} ·{" "}
              {(selected.locator as any).section ?? ""}
            </div>
          )}
          <button style={{ marginTop: 6 }} onClick={() => setSelected(null)}>关闭</button>
        </div>
      )}
    </div>
  );
}
