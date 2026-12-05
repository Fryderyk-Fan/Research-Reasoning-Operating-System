/** Typed API client (§13). All data comes from the real backend; errors carry
 * the standard error envelope. Token is kept in localStorage (dev auth, ADR-05).
 */

const TOKEN_KEY = "researchos_token";

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}
export function setToken(token: string | null) {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

export interface ApiError {
  code: string;
  message: string;
  details: Record<string, unknown>;
  recoverable: boolean;
  suggested_action?: string | null;
}

export class RequestError extends Error {
  constructor(public apiError: ApiError, public status: number) {
    super(apiError.message);
  }
}

async function request<T>(
  path: string,
  options: RequestInit = {},
): Promise<T> {
  const headers: Record<string, string> = {
    ...(options.headers as Record<string, string> | undefined),
  };
  const token = getToken();
  if (token) headers["Authorization"] = `Bearer ${token}`;
  if (options.body && typeof options.body === "string")
    headers["Content-Type"] = "application/json";
  const resp = await fetch(`/api/v1${path}`, { ...options, headers });
  if (!resp.ok) {
    let apiError: ApiError = {
      code: "UNKNOWN",
      message: resp.statusText,
      details: {},
      recoverable: false,
    };
    try {
      const body = await resp.json();
      if (body.error) apiError = body.error;
    } catch {
      /* keep default */
    }
    throw new RequestError(apiError, resp.status);
  }
  return (await resp.json()) as T;
}

export const api = {
  get: <T>(path: string) => request<T>(path),
  post: <T>(path: string, body?: unknown, extraHeaders?: Record<string, string>) =>
    request<T>(path, {
      method: "POST",
      body: body === undefined ? undefined : JSON.stringify(body),
      headers: extraHeaders,
    }),
  upload: async <T>(path: string, form: FormData): Promise<T> => {
    const headers: Record<string, string> = {};
    const token = getToken();
    if (token) headers["Authorization"] = `Bearer ${token}`;
    const resp = await fetch(`/api/v1${path}`, { method: "POST", body: form, headers });
    if (!resp.ok) {
      const body = await resp.json().catch(() => ({}));
      throw new RequestError(
        body.error ?? { code: "UPLOAD_FAILED", message: resp.statusText, details: {}, recoverable: true },
        resp.status,
      );
    }
    return (await resp.json()) as T;
  },
};

// ------------------------------------------------------------ types (mirror backend)
export interface Project {
  id: string;
  title: string;
  description: string;
  status: string;
  research_types: string[];
  created_at: string;
}

export interface WorkflowRef {
  workflow_id: string;
  state: string;
  events_url: string;
  status_url: string;
}

export interface WorkflowSnapshot {
  workflow_id: string;
  workflow_type: string;
  state: string;
  research_state: string;
  current_node: string | null;
  error: Record<string, unknown> | null;
  waiting_approval_id: string | null;
}

export interface WorkflowEvent {
  event_id: string;
  workflow_id: string;
  sequence: number;
  timestamp: string;
  type: string;
  payload: Record<string, unknown>;
}

export interface EvidenceItem {
  claim_id: string | null;
  evidence_id: string;
  source: { type?: string; page?: number; section?: string; span_id?: string; document_id?: string; parse_quality?: string };
  statement: string;
  relation: string;
  relevance_explanation: string;
  limitations: string[];
  origin_type: string;
  review_status: string;
  score: number;
}

export interface EvidenceBundle {
  bundle_id: string;
  query: string;
  supporting: EvidenceItem[];
  challenging: EvidenceItem[];
  historical_failures: Array<Record<string, unknown>>;
  alternative_explanations: string[];
  unknowns: string[];
  coverage: Record<string, unknown>;
  retrieval_notes: string[];
  retrieved_at: string;
}

export interface PremiseAuditPayload {
  proposal_id: string;
  phase: string;
  premise_status: string;
  checks: Array<{
    check: string;
    finding: string;
    severity: string;
    evidence_refs: string[];
    uncertainty: string;
    follow_up_action: string;
  }>;
  inferred_risks: string[];
  alternative_hypotheses: string[];
  recommendation: string;
  what_would_change_the_assessment: string[];
}

export interface ApprovalRequest {
  id: string;
  action_type: string;
  risk_level: string;
  decision: string;
  reason: string;
  context: Record<string, unknown>;
  cost_estimate: Record<string, unknown>;
  created_at: string;
  workflow_id: string | null;
}

export interface Protocol {
  id: string;
  protocol_key: string;
  version: number;
  status: string;
  experiment_mode: string;
  research_purpose: string;
  hypothesis_ids: string[];
  body: Record<string, any>;
}

export interface Run {
  id: string;
  protocol_id: string;
  protocol_version: number;
  state: string;
  backend: string;
  seed: number | null;
  exit_code: number | null;
}

export interface GraphNode {
  id: string;
  kind: string;
  label: string;
  status: string;
  epistemic_status?: string;
  locator?: Record<string, unknown>;
}

export interface GraphEdge {
  from: string;
  to: string;
  relation: string;
}

// ------------------------------------------------------------ SSE hook helper
/** SSE stream with sequence-based dedup + reconnect (§12.4, §13.3). */
export function streamWorkflowEvents(
  workflowId: string,
  afterSequence: number,
  onEvent: (event: WorkflowEvent) => void,
  onEnd: () => void,
): () => void {
  let lastSeen = afterSequence;
  let stopped = false;
  let source: EventSource | null = null;

  const connect = () => {
    if (stopped) return;
    const token = getToken();
    // EventSource cannot set headers; pass token via query for dev auth.
    const url = `/api/v1/workflows/${workflowId}/stream?after_sequence=${lastSeen}${token ? `&access_token=${encodeURIComponent(token)}` : ""}`;
    source = new EventSource(url);
    const handler = (e: MessageEvent) => {
      try {
        const data = JSON.parse(e.data) as WorkflowEvent;
        if (data.sequence && data.sequence <= lastSeen) return; // dedup (§13.3)
        if (data.sequence) lastSeen = data.sequence;
        onEvent(data);
      } catch {
        /* ignore malformed */
      }
    };
    source.onmessage = handler;
    source.addEventListener("stream_end", () => {
      stopped = true;
      source?.close();
      onEnd();
    });
    source.onerror = () => {
      source?.close();
      if (!stopped) setTimeout(connect, 1500); // auto-reconnect with dedup
    };
  };
  connect();
  return () => {
    stopped = true;
    source?.close();
  };
}
