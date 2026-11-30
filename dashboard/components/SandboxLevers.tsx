/**
 * The what-if levers, risk by risk (CPVIEW-01 stage D, D-1).
 *
 * Three per risk: a new probability (typed, or halved), a percentage cut to the delay and cost
 * the run drew for it (typed, or halved), and avoid. All three act on the run's own draws: a
 * risk fires where its kept uniform is below the new probability, and a cut scales what it drew.
 * A typed new impact range is not offered; the sample does not carry what that needs.
 */

"use client";

import type { Levers } from "@/lib/sandbox/cpm";
import type { SandboxMeta } from "@/lib/sandbox/protocol";

export interface LeverInput {
  /** New probability as typed, in percent. Empty means as registered. */
  prob: string;
  /** Impact cut as typed, in percent. Empty means none. */
  cut: string;
  avoid: boolean;
}
export type LeverInputs = Record<string, LeverInput>;

export const EMPTY_INPUT: LeverInput = { prob: "", cut: "", avoid: false };

/** Percent to 2 places, so a typed probability is exact against the kept uniforms. */
function pct(s: string): number | null {
  if (s.trim() === "") return null;
  if (!/^\d{1,3}(\.\d{1,2})?$/.test(s.trim())) return NaN;
  const v = Number(s);
  return v >= 0 && v <= 100 ? v / 100 : NaN;
}

/** The levers the inputs describe, or the risks whose inputs are not a percentage. */
export function toLevers(inputs: LeverInputs): { levers: Levers; invalid: string[] } {
  const levers: Levers = {};
  const invalid: string[] = [];
  for (const [id, x] of Object.entries(inputs)) {
    if (x.avoid) {
      levers[id] = { avoid: true };
      continue;
    }
    const p = pct(x.prob);
    const c = pct(x.cut);
    if (Number.isNaN(p) || Number.isNaN(c)) {
      invalid.push(id);
      continue;
    }
    if (p !== null || (c !== null && c > 0)) {
      levers[id] = {
        ...(p !== null ? { probability: p } : {}),
        ...(c !== null && c > 0 ? { impactCut: c } : {}),
      };
    }
  }
  return { levers, invalid };
}

function halfOf(p: number): string {
  return (Math.round(p * 5000) / 100).toString(); // p/2 in percent, to 2 places
}

export function SandboxLevers({
  meta,
  order,
  title,
  inputs,
  onChange,
}: {
  meta: SandboxMeta;
  /** Risk ids in display order (the certified removal order first). */
  order: string[];
  title: (id: string) => string;
  inputs: LeverInputs;
  onChange: (id: string, next: LeverInput) => void;
}) {
  const byId = new Map(meta.risks.map((r) => [r.risk_id, r]));
  const { invalid } = toLevers(inputs);
  const inputCls =
    "w-16 rounded border px-1.5 py-0.5 text-right tabular-nums disabled:opacity-40 focus:outline-none focus:ring-2 focus:ring-[var(--color-accent)]/40";
  const btnCls =
    "text-xs rounded border px-2 py-0.5 disabled:opacity-40 whitespace-nowrap";

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm" data-testid="sandbox-levers">
        <thead>
          <tr className="text-left text-xs" style={{ color: "var(--color-muted)" }}>
            <th className="py-1 pr-2 font-medium">Risk</th>
            <th className="py-1 pr-2 font-medium">Title</th>
            <th className="py-1 pr-2 font-medium">Probability (%)</th>
            <th className="py-1 pr-2 font-medium">Impact cut (%)</th>
            <th className="py-1 font-medium">Avoid</th>
          </tr>
        </thead>
        <tbody>
          {order.map((id) => {
            const r = byId.get(id);
            if (!r) return null;
            const x = inputs[id] ?? EMPTY_INPUT;
            const set = (patch: Partial<LeverInput>) => onChange(id, { ...x, ...patch });
            const registered = (r.probability * 100).toFixed(2).replace(/\.?0+$/, "");
            const changed = x.avoid || x.prob !== "" || (x.cut !== "" && Number(x.cut) > 0);
            const bad = invalid.includes(id);
            return (
              <tr
                key={id}
                className="border-t align-middle"
                style={{
                  borderColor: "var(--color-card-border)",
                  background: changed ? "rgba(44,77,122,0.06)" : undefined,
                }}
                data-testid={`lever-${id}`}
              >
                <td className="py-1 pr-2 font-medium whitespace-nowrap">{id}</td>
                <td className="py-1 pr-2">
                  {title(id)}
                  {!r.schedule && (
                    <span className="ml-1 text-xs" style={{ color: "var(--color-muted)" }}>
                      (cost only)
                    </span>
                  )}
                </td>
                <td className="py-1 pr-2">
                  <div className="flex items-center gap-1">
                    <input
                      aria-label={`${id} probability, percent`}
                      inputMode="decimal"
                      className={inputCls}
                      style={{ borderColor: bad ? "var(--color-behind)" : "var(--color-card-border)" }}
                      placeholder={registered}
                      value={x.prob}
                      disabled={x.avoid}
                      onChange={(e) => set({ prob: e.target.value })}
                    />
                    <button
                      type="button"
                      className={btnCls}
                      style={{ borderColor: "var(--color-card-border)" }}
                      disabled={x.avoid}
                      onClick={() => set({ prob: halfOf(r.probability) })}
                    >
                      Halve
                    </button>
                  </div>
                </td>
                <td className="py-1 pr-2">
                  <div className="flex items-center gap-1">
                    <input
                      aria-label={`${id} impact cut, percent`}
                      inputMode="decimal"
                      className={inputCls}
                      style={{ borderColor: bad ? "var(--color-behind)" : "var(--color-card-border)" }}
                      placeholder="0"
                      value={x.cut}
                      disabled={x.avoid}
                      onChange={(e) => set({ cut: e.target.value })}
                    />
                    <button
                      type="button"
                      className={btnCls}
                      style={{ borderColor: "var(--color-card-border)" }}
                      disabled={x.avoid}
                      onClick={() => set({ cut: "50" })}
                    >
                      Halve
                    </button>
                  </div>
                </td>
                <td className="py-1">
                  <input
                    type="checkbox"
                    aria-label={`Avoid ${id}`}
                    checked={x.avoid}
                    onChange={(e) => set({ avoid: e.target.checked })}
                  />
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {invalid.length > 0 && (
        <p className="text-xs mt-2" style={{ color: "var(--color-behind)" }} data-testid="lever-invalid">
          Enter a percentage from 0 to 100, to two decimal places, for {invalid.join(", ")}. Those
          changes are not applied until then.
        </p>
      )}
    </div>
  );
}
