import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useParams } from "react-router-dom";
import { api, EvidenceBundle, EvidenceItem } from "../../lib/api-client";
import EvidenceCitation from "../../components/EvidenceCitation";

/** Evidence Explorer (§12.2 page 4): 检索 + 证据卡 + 原文定位. */
export default function EvidenceExplorer() {
  const { projectId } = useParams<{ projectId: string }>();
  const [query, setQuery] = useState("");
  const [bundle, setBundle] = useState<EvidenceBundle | null>(null);
  const [loading, setLoading] = useState(false);
  const [papers, setPapers] = useState<any[]>([]);

  const search = async () => {
    if (!query.trim()) return;
    setLoading(true);
    try {
      const result = await api.post<EvidenceBundle>("/evidence/search", {
        query,
        project_id: projectId,
        scope: { local: true, external: false, experiments: true },
      });
      setBundle(result);
    } finally {
      setLoading(false);
    }
  };

  const { data: paperList } = useQuery({
    queryKey: ["papers"],
    queryFn: () => api.get<any[]>("/papers"),
  });

  return (
    <div>
      <div className="panel">
        <div className="row" style={{ alignItems: "flex-end" }}>
          <div>
            <label>混合检索（关键词 + 向量 + 关系；本地索引）</label>
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && search()}
              placeholder="例如：multi-head attention 机制与局限"
            />
          </div>
          <div style={{ flex: "0 0 auto" }}>
            <button className="primary" onClick={search} disabled={loading}>
              {loading ? "检索中…" : "检索证据"}
            </button>
          </div>
        </div>
      </div>

      {bundle && (
        <div className="panel">
          <div className="muted">
            Evidence Bundle {bundle.bundle_id} · 覆盖：
            {JSON.stringify(bundle.coverage)}
          </div>
          {bundle.retrieval_notes.map((n, i) => (
            <div className="tag warn" key={i} style={{ marginTop: 4 }}>{n}</div>
          ))}
          <h2>支持证据（{bundle.supporting.length}）</h2>
          {bundle.supporting.map((item) => (
            <EvidenceCard key={item.evidence_id} item={item} />
          ))}
          <h2>挑战 / 限定证据（{bundle.challenging.length}）</h2>
          {bundle.challenging.length === 0 && (
            <p className="muted">未检索到反例 —— 可能是覆盖不足而非没有反例。</p>
          )}
          {bundle.challenging.map((item) => (
            <EvidenceCard key={item.evidence_id} item={item} />
          ))}
          {!!bundle.historical_failures.length && (
            <>
              <h2>历史失败案例</h2>
              {bundle.historical_failures.map((f: any) => (
                <div className="evidence-card challenges" key={f.failure_case_id}>
                  <div>{f.observed_behavior}</div>
                  <div className="muted">条件：{JSON.stringify(f.conditions)}</div>
                  <div className="muted">重试条件：{(f.retry_if ?? []).join("；")}</div>
                </div>
              ))}
            </>
          )}
          {!!bundle.unknowns.length && (
            <>
              <h2>未知事项</h2>
              <ul>{bundle.unknowns.map((u, i) => <li key={i}>{u}</li>)}</ul>
            </>
          )}
        </div>
      )}

      <div className="panel">
        <h2 style={{ marginTop: 0 }}>论文库（{paperList?.length ?? 0}）</h2>
        {paperList?.length === 0 && (
          <div className="empty">
            尚无导入的论文。通过「知识集合」页上传 PDF 或同步 Zotero。
          </div>
        )}
        {paperList?.map((p: any) => (
          <div key={p.id} style={{ padding: "6px 0", borderBottom: "1px solid var(--line)" }}>
            <strong>{p.title}</strong>{" "}
            {!p.full_text_available && <span className="tag warn">仅元数据</span>}
            <span className="tag dim">{p.extraction_status}</span>
            <div className="muted">
              {(p.authors ?? []).slice(0, 3).join(", ")} {p.year && `· ${p.year}`}
              {p.venue && ` · ${p.venue}`}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function EvidenceCard({ item }: { item: EvidenceItem }) {
  return (
    <div className={`evidence-card ${item.relation}`}>
      <div>{item.statement.slice(0, 300)}</div>
      <div style={{ marginTop: 4 }}>
        <EvidenceCitation source={item.source} />
        <span className="tag dim">{item.origin_type}</span>
        <span className="tag dim">{item.review_status}</span>
        {item.source.parse_quality === "low" && (
          <span className="tag warn">低解析质量</span>
        )}
      </div>
      {!!item.limitations.length && (
        <div className="muted">局限：{item.limitations.join("；")}</div>
      )}
    </div>
  );
}
