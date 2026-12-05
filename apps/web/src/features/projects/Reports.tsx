import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useParams } from "react-router-dom";
import { api } from "../../lib/api-client";

/** Reports (§12.2 page 7 / FR-031): 基于证据的研究总结导出. */
export default function Reports() {
  const { projectId } = useParams<{ projectId: string }>();
  const [report, setReport] = useState<string>("");

  const { data: claims } = useQuery({
    queryKey: ["claims", projectId],
    queryFn: () => api.get<any[]>(`/claims?project_id=${projectId}`),
  });
  const { data: interps } = useQuery({
    queryKey: ["interps", projectId],
    queryFn: () => api.get<any[]>(`/interpretations?project_id=${projectId}`),
  });
  const { data: decisions } = useQuery({
    queryKey: ["decisions", projectId],
    queryFn: () => api.get<any[]>(`/projects/${projectId}/decisions`),
  });

  const generate = () => {
    const verified = (claims ?? []).filter((c) => c.review_status === "human_verified");
    const unverified = (claims ?? []).filter((c) => c.review_status !== "human_verified");
    const lines: string[] = [
      "# 研究总结（基于可追溯证据）",
      "",
      `生成时间：${new Date().toISOString()}`,
      "",
      "## 已核验结论",
      ...(verified.length
        ? verified.map((c) => `- ${c.statement}（状态：${c.epistemic_status}；来源：${(c.source_refs ?? []).length} 条）`)
        : ["- （无已核验结论）"]),
      "",
      "## 未决/待审主张（明确标记，不作为结论）",
      ...(unverified.length
        ? unverified.map((c) => `- [${c.review_status}] ${c.statement}`)
        : ["- （无）"]),
      "",
      "## 实验解释记录",
      ...(interps ?? []).map(
        (i: any) =>
          `- ${i.protocol_ref}：${(i.supported_conclusions ?? []).map((s: any) => s.text).join("；") || "（无支持结论）"}`,
      ),
      "",
      "## 不能支持的结论（防过度推断）",
      ...(interps ?? []).flatMap((i: any) =>
        (i.unsupported_conclusions ?? []).map((s: string) => `- ${s}`),
      ),
      "",
      "## 研究决策",
      ...(decisions ?? []).map((d: any) => `- ${d.subject} → ${d.choice}（${d.status}）`),
    ];
    setReport(lines.join("\n"));
  };

  const download = () => {
    const blob = new Blob([report], { type: "text/markdown" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `research-report-${projectId?.slice(0, 8)}.md`;
    a.click();
    URL.revokeObjectURL(url);
  };

  return (
    <div>
      <div className="panel">
        <h2 style={{ marginTop: 0 }}>研究总结导出</h2>
        <p className="muted">
          导出只包含已入库的结构化对象：已核验结论、待审主张（明确标记）、
          实验解释与决策。系统不会捏造"创新点"或无来源引用（§17-F）。
        </p>
        <button className="primary" onClick={generate}>生成报告预览</button>{" "}
        {report && <button onClick={download}>下载 Markdown</button>}
      </div>
      {report && (
        <div className="panel">
          <pre style={{ whiteSpace: "pre-wrap", fontFamily: "inherit" }}>{report}</pre>
        </div>
      )}
    </div>
  );
}
