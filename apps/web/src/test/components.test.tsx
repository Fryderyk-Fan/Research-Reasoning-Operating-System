import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import AgentActivityStream from "../components/AgentActivityStream";
import type { WorkflowEvent } from "../lib/api-client";

function ev(seq: number, type: string, payload: Record<string, unknown>): WorkflowEvent {
  return {
    event_id: `e${seq}`,
    workflow_id: "wf1",
    sequence: seq,
    timestamp: new Date().toISOString(),
    type,
    payload,
  };
}

describe("AgentActivityStream", () => {
  it("renders node states from real events", () => {
    const events = [
      ev(1, "node_started", { node: "evidence_gather" }),
      ev(2, "node_completed", { node: "evidence_gather" }),
      ev(3, "node_started", { node: "pre_design_critic" }),
      ev(4, "node_failed", { node: "post_design_critic" }),
    ];
    render(<AgentActivityStream events={events} />);
    expect(screen.getByText(/证据检索/)).toBeInTheDocument();
    expect(screen.getByText(/独立预审/)).toBeInTheDocument();
    expect(screen.getByText(/方案后审/)).toBeInTheDocument();
  });

  it("shows waiting state with no events", () => {
    render(<AgentActivityStream events={[]} />);
    expect(screen.getByText(/等待事件/)).toBeInTheDocument();
  });
});

describe("SSE dedup logic", () => {
  it("dedups events by sequence", async () => {
    // simulate the dedup reducer used in Discussion
    const seen: number[] = [];
    let lastSeen = 0;
    const incoming = [1, 2, 2, 3, 1, 4];
    for (const seq of incoming) {
      if (seq <= lastSeen) continue;
      lastSeen = seq;
      seen.push(seq);
    }
    expect(seen).toEqual([1, 2, 3, 4]);
  });
});
