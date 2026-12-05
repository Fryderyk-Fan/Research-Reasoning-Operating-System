import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../lib/api-client";

/** IntegrityReportPanel: 审查项、证据、阻断状态 (§12.3, §10.6). */
export default function IntegrityReportPanel({ runId }: { runId: string }) {
  const qc = useQueryClient();
  const check = useMutation({
    mutationFn: () => api.post<any>(`/runs/${runId}/integrity-check`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["integrity", runId] }),
  });
  const { data } = useQuery({
    queryKey: ["integrity", runId],
    queryFn: () => api.post<any>(`/runs/${runId}/integrity-check`),
    enabled: false,
  });
  const report = check.data ?? data;
  const verdictClass: Record<string, string> = {
    passed: "ok",
    passed_with_warnings: "warn",
    requires_review: "warn",
    blocked: "bad",
  };
  return (
    <div style={{ marginTop: 10 }}>
      <h2>结果完整性审查</h2>
      <button onClick={() => check.mutate()} disabled={check.isPending}>
        {check.isPending ? "审查中…" : "运行完整性检查"}
      </button>
      {report && (
        <div style={{ marginTop: 8 }}>
          <span className={`tag ${verdictClass[report.verdict] ?? "dim"}`}>
            {report.verdict}
          </span>
          {report.checks.map((c: any) => (
            <div className="audit-check" key={c.check}>
              <span className={`sev tag ${c.status === "pass" ? "ok" : c.status === "warn" ? "warn" : "bad"}`}>
                {c.status}
              </span>
              <div>
                <strong>{c.check}</strong>
                <div className="muted">{c.detail}</div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
