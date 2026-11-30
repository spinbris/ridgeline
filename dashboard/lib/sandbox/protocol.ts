/**
 * The what-if session's messages, and the one handler that answers them. The worker runs this
 * handler off the page's thread; where no worker exists (the test DOM), the page runs the same
 * handler in place, so both paths are one code path.
 *
 * Nothing is run unless the sample loads, validates and passes the parity check (D-4).
 */
import { evaluate, projectStart, refusal, type Levers, type Sandbox, type WhatIf } from "@/lib/sandbox/cpm";
import { parseSandbox } from "@/lib/sandbox/schema";

export type Request =
  | { type: "load"; url: string; plannedFinish: string }
  | { type: "run"; id: number; levers: Levers };

export interface SandboxMeta {
  iterations: number;
  ofIterations: number;
  risks: { risk_id: string; probability: number; schedule: boolean }[];
  hasCost: boolean;
}

export type Reply =
  | { type: "ready"; meta: SandboxMeta; baseline: WhatIf }
  | { type: "refused"; reason: string }
  | { type: "result"; id: number; whatIf: WhatIf };

function metaOf(sb: Sandbox): SandboxMeta {
  return {
    iterations: sb.iterations,
    ofIterations: sb.of_iterations,
    risks: sb.risks.map((r) => ({ risk_id: r.risk_id, probability: r.probability, schedule: !!r.schedule })),
    hasCost: !!sb.engine_event_cost_dollars && !sb.cost_unavailable && sb.day_rate !== null,
  };
}

/** A handler with its own loaded sample. */
export function createHandler(): (m: Request) => Promise<Reply | null> {
  let sandbox: Sandbox | null = null;
  let startTs = 0;
  return async (m) => {
    try {
      if (m.type === "load") {
        const res = await fetch(m.url, { cache: "no-store" });
        if (!res.ok) return { type: "refused", reason: `the what-if sample could not be loaded (HTTP ${res.status})` };
        const parsed = parseSandbox(await res.json());
        if (!parsed.ok) return { type: "refused", reason: parsed.reason };
        const why = refusal(parsed.sandbox);
        if (why) return { type: "refused", reason: why };
        sandbox = parsed.sandbox;
        startTs = projectStart(m.plannedFinish, sandbox.network.deterministic_finish_working_days);
        return { type: "ready", meta: metaOf(sandbox), baseline: evaluate(sandbox, {}, startTs) };
      }
      if (!sandbox) return null;
      return { type: "result", id: m.id, whatIf: evaluate(sandbox, m.levers, startTs) };
    } catch (err) {
      return { type: "refused", reason: `the what-if re-run failed (${(err as Error).message})` };
    }
  };
}
