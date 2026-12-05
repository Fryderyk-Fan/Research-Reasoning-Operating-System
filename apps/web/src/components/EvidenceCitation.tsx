import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api-client";

/** EvidenceCitation: 页码/章节定位 + 原文弹层 (§12.3). */
export default function EvidenceCitation({
  source,
}: {
  source: { document_id?: string; page?: number; section?: string; span_id?: string };
}) {
  const [open, setOpen] = useState(false);
  const { data: span } = useQuery({
    queryKey: ["span", source.span_id],
    queryFn: () => api.get<any>(`/evidence/${source.span_id}`),
    enabled: open && !!source.span_id,
  });
  if (!source.page && !source.span_id) return null;
  return (
    <span style={{ marginRight: 8 }}>
      <span className="citation" onClick={() => setOpen(!open)}>
        📄 p.{source.page ?? "?"}{source.section ? ` · ${source.section.slice(0, 30)}` : ""}
      </span>
      {open && span && (
        <div className="panel mono" style={{ marginTop: 6, fontSize: 12 }}>
          <div className="muted">
            span {source.span_id?.slice(0, 8)} · {span.parse_quality ?? ""}
          </div>
          {span.text?.slice(0, 600) ?? JSON.stringify(span).slice(0, 400)}
        </div>
      )}
    </span>
  );
}
