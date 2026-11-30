/**
 * Runtime check of the sandbox side file (`sandbox_<YYYYMMDD>.json`, CPVIEW-01 stage A), as
 * `lib/loadPeriod.ts` checks the period JSON: a malformed file is refused at the door with a
 * reason, never half-read deep inside the forward pass.
 */
import { z } from "zod";

import type { Sandbox } from "@/lib/sandbox/cpm";

const activity = z.object({
  id: z.string(),
  name: z.string(),
  section: z.string().nullable(),
  duration_hours: z.number(),
  predecessors: z.array(z.string()),
});

const risk = z.object({
  risk_id: z.string(),
  probability: z.number().min(0).max(1),
  fire_u_millionths: z.array(z.number().int()),
  fired: z.string().regex(/^[01]*$/),
  severity_u_millionths: z.array(z.number().int()),
  cost_when_fired: z.array(z.number()),
  schedule: z
    .object({ activity_ids: z.array(z.string()), hours_when_fired: z.array(z.array(z.number())) })
    .optional(),
});

export const SandboxSchema = z
  .object({
    kind: z.string(),
    not_certified: z.literal(true),
    basis: z.string(),
    period: z.object({
      period_end_date: z.string(),
      project_key: z.string(),
      period_file: z.string().nullable(),
    }),
    iterations: z.number().int().positive(),
    of_iterations: z.number().int().positive(),
    network: z.object({
      hours_per_day: z.number().positive(),
      project_start_hours: z.number(),
      deterministic_finish_working_days: z.number(),
      link_types: z.array(z.string()),
      lags_hours: z.array(z.number()),
      activities: z.array(activity).min(1),
    }),
    risks: z.array(risk),
    engine_delay_working_days: z.array(z.number()),
    engine_event_cost_dollars: z.array(z.number()).optional(),
    day_rate: z.number().nullable(),
    cost_unavailable: z.string().optional(),
  })
  .passthrough()
  .superRefine((sb, ctx) => {
    // Every per-iteration array must be the sample's length, or the re-run reads past its end.
    const n = sb.iterations;
    const bad = (path: string) => ctx.addIssue({ code: "custom", message: `${path} is not ${n} long` });
    if (sb.engine_delay_working_days.length !== n) bad("engine_delay_working_days");
    if (sb.engine_event_cost_dollars && sb.engine_event_cost_dollars.length !== n) bad("engine_event_cost_dollars");
    for (const r of sb.risks) {
      if (r.fire_u_millionths.length !== n || r.fired.length !== n || r.cost_when_fired.length !== n) bad(r.risk_id);
      if (r.schedule) {
        if (r.schedule.hours_when_fired.length !== r.schedule.activity_ids.length) bad(`${r.risk_id} schedule`);
        if (r.schedule.hours_when_fired.some((h) => h.length !== n)) bad(`${r.risk_id} schedule`);
      }
    }
  });

/** The parsed sandbox, or the reason it cannot be used. */
export function parseSandbox(raw: unknown): { ok: true; sandbox: Sandbox } | { ok: false; reason: string } {
  const r = SandboxSchema.safeParse(raw);
  if (!r.success) return { ok: false, reason: `the what-if sample is malformed (${r.error.issues[0]?.message ?? "unknown"})` };
  return { ok: true, sandbox: r.data as unknown as Sandbox };
}
