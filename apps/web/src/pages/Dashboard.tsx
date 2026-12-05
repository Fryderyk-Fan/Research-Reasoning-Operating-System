import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api, Project } from "../lib/api-client";

export default function Dashboard() {
  const qc = useQueryClient();
  const [title, setTitle] = useState("");
  const { data, isLoading, error } = useQuery({
    queryKey: ["projects"],
    queryFn: () => api.get<{ items: Project[] }>("/projects"),
  });

  const create = async () => {
    if (!title.trim()) return;
    await api.post("/projects", { title });
    setTitle("");
    qc.invalidateQueries({ queryKey: ["projects"] });
  };

  return (
    <div>
      <h1>研究项目</h1>
      <p className="sub">问题优先 · 证据驱动 · 独立批判 · 理解优先</p>
      <div className="panel">
        <div className="row" style={{ alignItems: "flex-end" }}>
          <div>
            <label>新项目名称</label>
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="例如：跨尺度生成结构失配研究"
            />
          </div>
          <div style={{ flex: "0 0 auto" }}>
            <button className="primary" onClick={create}>创建项目</button>
          </div>
        </div>
      </div>
      {isLoading && <p className="muted">加载中…</p>}
      {error && <div className="error-box">{(error as Error).message}</div>}
      {data?.items.length === 0 && (
        <div className="empty">
          还没有研究项目。创建项目后，从导入论文或提出研究问题开始。
        </div>
      )}
      {data?.items.map((p) => (
        <div className="panel" key={p.id}>
          <Link to={`/projects/${p.id}`} style={{ fontSize: 16, fontWeight: 600 }}>
            {p.title}
          </Link>
          <div className="muted">{p.description || "（无描述）"}</div>
          <div style={{ marginTop: 6 }}>
            <span className={`tag ${p.status === "active" ? "ok" : "dim"}`}>{p.status}</span>
            {p.research_types.map((t) => (
              <span className="tag dim" key={t}>{t}</span>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}
