import { useQuery } from "@tanstack/react-query";
import { api, PremiseAuditPayload } from "../lib/api-client";

const SEVERITY_CLASS: Record<string, string> = { high: "bad", medium: "warn", low: "ok" };
const STATUS_LABEL: Record<string, string> = {
  supports_proceeding: "可有条件推进",
  needs_evidence: "需要补充证据",
  reject_in_scope: "当前范围内不建议推进",
  cannot_determine: "无法判定",
};

/** PremiseAuditPanel: 问题、反例、风险、改判条件 (§12.3, §9.1). */
export default function PremiseAuditPanel({ workflowId }: { workflowId: string }) {
  const { data } = useQuery({
    queryKey: ["premise-audit", workflowId],
    queryFn: () => api.get<any>(`/workflows/${workflowId}/audit`),
    retry: false,
  });
  if (!data) return <div className="muted">审查内容加载中…</div>;
  const audits: Array<{ phase: string; audit: PremiseAuditPayload }> = data.audits ?? [];
  if (!audits.length) return <div className="muted">无审查记录</div>;
  return (
    <div>
      {audits.map(({ phase, audit }) => (
        <div key={phase} style={{ marginTop: 8 }}>
          <div>
            <strong>{phase === "pre_design" ? "独立预审（未看到拟议方法）" : "方案后审"}</strong>{" "}
            <span className={`tag ${audit.premise_status === "supports_proceeding" ? "ok" : "warn"}`}>
              {STATUS_LABEL[audit.premise_status] ?? audit.premise_status}
            </span>
          </div>
          {audit.checks
            .filter((c) => c.severity !== "low")
            .map((c, i) => (
              <div className="audit-check" key={i}>
                <span className={`sev tag ${SEVERITY_CLASS[c.severity] ?? "dim"}`}>
                  {c.severity}
                </span>
                <div>
                  <div>{c.finding}</div>
                  {c.follow_up_action && (
                    <div className="muted" style={{ fontSize: 12 }}>建议：{c.follow_up_action}</div>
                  )}
                  {!!c.evidence_refs.length && (
                    <div className="muted mono" style={{ fontSize: 11 }}>
                      证据：{c.evidence_refs.slice(0, 3).join(", ")}
                    </div>
                  )}
                </div>
              </div>
            ))}
          {!!audit.what_would_change_the_assessment.length && (
            <div className="muted" style={{ marginTop: 6 }}>
              改变判断的条件：{audit.what_would_change_the_assessment.join("；")}
            </div>
          )}
        </div>
      ))}
    </div>
  );
}
