import { useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api-client";

/** Knowledge Collections (§12.1): 文献导入与管理（非复习产品）. */
export default function Knowledge() {
  const qc = useQueryClient();
  const fileInput = useRef<HTMLInputElement>(null);
  const [doi, setDoi] = useState("");
  const [message, setMessage] = useState("");
  const [jobs, setJobs] = useState<any[]>([]);

  const { data: papers } = useQuery({
    queryKey: ["papers"],
    queryFn: () => api.get<any[]>("/papers"),
  });

  const upload = async (file: File) => {
    setMessage("上传并解析中…");
    const form = new FormData();
    form.append("file", file);
    try {
      const result = await api.upload<any>("/documents/import", form);
      setMessage(
        result.status === "completed"
          ? `导入完成：${file.name}`
          : `导入状态：${result.status}（阶段 ${result.stage}）`,
      );
      qc.invalidateQueries({ queryKey: ["papers"] });
    } catch (e: any) {
      setMessage(`导入失败：${e.apiError?.message ?? e.message}`);
    }
  };

  const resolveDoi = async () => {
    if (!doi.trim()) return;
    setMessage("解析标识符中…");
    try {
      const result = await api.post<any>("/sources/resolve", { doi });
      setMessage(`已入库元数据：${result.title}（全文需另行导入 PDF）`);
      setDoi("");
      qc.invalidateQueries({ queryKey: ["papers"] });
    } catch (e: any) {
      setMessage(`解析失败：${e.apiError?.message ?? e.message}`);
    }
  };

  const syncZotero = async () => {
    setMessage("Zotero 同步中…");
    try {
      const result = await api.post<any>("/sources/zotero/sync");
      setMessage(`Zotero 同步完成：导入 ${result.imported} 条元数据`);
      qc.invalidateQueries({ queryKey: ["papers"] });
    } catch (e: any) {
      setMessage(`Zotero 同步失败：${e.apiError?.message ?? e.message}（需配置 ZOTERO_API_KEY）`);
    }
  };

  return (
    <div>
      <h1>知识集合</h1>
      <p className="sub">管理论文与证据资料。历史文献的回忆由科研 Agent 在任务中自动检索完成。</p>
      <div className="panel">
        <div className="row" style={{ alignItems: "flex-end" }}>
          <div>
            <label>上传 PDF（真实解析 + span 级证据定位）</label>
            <input
              ref={fileInput}
              type="file"
              accept="application/pdf"
              onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])}
            />
          </div>
          <div>
            <label>DOI / arXiv ID（元数据解析）</label>
            <input value={doi} onChange={(e) => setDoi(e.target.value)}
              placeholder="10.48550/arXiv.1706.03762" />
          </div>
          <div style={{ flex: "0 0 auto", display: "flex", gap: 6 }}>
            <button onClick={resolveDoi}>解析</button>
            <button onClick={syncZotero}>同步 Zotero</button>
          </div>
        </div>
        {message && <div className="tag dim" style={{ marginTop: 8 }}>{message}</div>}
      </div>
      <div className="panel">
        <h2 style={{ marginTop: 0 }}>论文（{papers?.length ?? 0}）</h2>
        {papers?.length === 0 && (
          <div className="empty">尚无文献。上传 PDF 或解析 DOI 开始构建证据库。</div>
        )}
        {papers?.map((p: any) => (
          <div key={p.id} style={{ padding: "8px 0", borderBottom: "1px solid var(--line)" }}>
            <strong>{p.title}</strong>
            {!p.full_text_available && <span className="tag warn">仅元数据/摘要</span>}
            <span className="tag dim">{p.extraction_status}</span>
            <div className="muted">
              {(p.authors ?? []).slice(0, 4).join(", ")}
              {p.year ? ` · ${p.year}` : ""}{p.venue ? ` · ${p.venue}` : ""}
              {p.doi ? ` · DOI:${p.doi}` : ""}{p.arxiv_id ? ` · arXiv:${p.arxiv_id}` : ""}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
