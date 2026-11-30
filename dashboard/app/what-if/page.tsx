/**
 * PM Page 6 - What if (CPVIEW-01 stage D).
 *
 * The one place the app computes figures (the dashboard's computing rule, D-4): the PM switches mitigations
 * on risk by risk, and the browser re-runs the critical path on the period's own sandbox sample,
 * after a parity check shows its re-run equals the engine's on every sample iteration. Every
 * what-if figure sits beside the sample's own baseline and, faint, the certified figure. The
 * banner stays on screen; the Ask box is not on this page (D-2).
 *
 * Redraws (D-3): P80 finish and delay, the event-risk contingency, the finish curve and the
 * removal table. The late-path lanes stay certified on page 2.
 */

"use client";

import { useEffect, useMemo, useRef, useState } from "react";

import { Card } from "@/components/Card";
import { FinishCurve } from "@/components/charts/FinishCurve";
import { PeriodGate } from "@/components/PeriodGate";
import { RemovalTable } from "@/components/RemovalTable";
import {
  EMPTY_INPUT,
  SandboxLevers,
  toLevers,
  type LeverInput,
  type LeverInputs,
} from "@/components/SandboxLevers";
import { formatAudMillions, formatLongDate, formatPercent } from "@/lib/formatters";
import { projectDataPath } from "@/lib/loadPeriod";
import { usePeriodContext } from "@/lib/PeriodContext";
import { useSandbox } from "@/lib/sandbox/useSandbox";

const BANNER = "What-if, not the certified figure";

export default function WhatIfPage() {
  return (
    <PeriodGate>
      <WhatIfContent />
    </PeriodGate>
  );
}

function Banner() {
  // Only the label stays on screen while scrolling: on a phone the full sentence would cover the
  // results it labels. The explanation sits under it, in the page.
  return (
    <>
      <div
        className="sticky top-0 z-20 rounded-md border px-4 py-2 text-sm font-semibold"
        style={{ background: "#fff4e0", borderColor: "#e0b45a", color: "#6b4a00" }}
        role="note"
        data-testid="whatif-banner"
      >
        {BANNER}
      </div>
      <p className="text-xs -mt-3" style={{ color: "#6b4a00" }}>
        Figures on this page are re-run in your browser on a sample of the period run, for
        exploring mitigations. Quote the certified figures on pages 1 and 2.
      </p>
    </>
  );
}

function WhatIfContent() {
  const { status } = usePeriodContext();
  const ready = status.kind === "ready" ? status : null;
  const cp = ready?.data.critical_path;
  const url = ready && cp?.sandbox_file ? `${projectDataPath(ready.project)}/${cp.sandbox_file}` : null;
  const { state, run } = useSandbox(url, cp?.planned_finish ?? "");
  const [inputs, setInputs] = useState<LeverInputs>({});
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Re-run shortly after the levers stop changing; the worker keeps only the newest answer.
  const { levers } = useMemo(() => toLevers(inputs), [inputs]);
  const key = JSON.stringify(levers);
  useEffect(() => {
    if (state.kind !== "ready") return;
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => run(JSON.parse(key)), 300);
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
    // Keyed on `state.kind`, not `state`: a new result must not trigger another run.
  }, [key, state.kind, run]);

  const header = (
    <header>
      <h2 className="text-xl font-semibold">What if</h2>
      <p className="text-sm mt-1" style={{ color: "var(--color-muted)" }}>
        Switch mitigations on, risk by risk, and see how the finish and the contingency move.
      </p>
    </header>
  );

  if (!ready) return null;
  const { integrated, risks } = ready.data;

  if (!cp || !cp.sandbox_file || state.kind === "refused") {
    const why =
      state.kind === "refused" ? state.reason : "this period has no what-if sample";
    return (
      <main className="px-4 sm:px-6 py-6 space-y-5 max-w-7xl mx-auto">
        <Banner />
        {header}
        <section
          className="bg-white rounded-md border p-6 text-sm"
          style={{ borderColor: "var(--color-card-border)", color: "var(--color-muted)" }}
          data-testid="whatif-not-available"
        >
          The what-if page is not available for this period: {why}.
        </section>
      </main>
    );
  }

  const titles = new Map(risks.map((r) => [r.risk_id, r.title]));
  const title = (id: string) => titles.get(id) ?? "";

  if (state.kind === "loading") {
    return (
      <main className="px-4 sm:px-6 py-6 space-y-5 max-w-7xl mx-auto">
        <Banner />
        {header}
        <p className="text-sm" style={{ color: "var(--color-muted)" }} data-testid="whatif-loading">
          Loading the period&apos;s what-if sample and checking it against the engine…
        </p>
      </main>
    );
  }

  const { meta, baseline, whatIf, running } = state;
  // Certified removal order first, then the other schedule risks, then cost-only risks.
  const certified = cp.waterfall.steps.map((s) => s.risk_id);
  const rest = meta.risks.filter((r) => !certified.includes(r.risk_id));
  const order = [
    ...certified,
    ...rest.filter((r) => r.schedule).map((r) => r.risk_id),
    ...rest.filter((r) => !r.schedule).map((r) => r.risk_id),
  ];
  const changed = Object.keys(levers).length > 0;

  const rows: { label: string; what: string; base: string; cert: string; testId: string }[] = [
    {
      label: "P80 finish",
      what: formatLongDate(whatIf.p80Finish),
      base: formatLongDate(baseline.p80Finish),
      cert: formatLongDate(cp.p80_finish),
      testId: "row-p80-finish",
    },
    {
      label: "P80 delay (working days)",
      what: whatIf.p80DelayDays.toFixed(1),
      base: baseline.p80DelayDays.toFixed(1),
      cert: cp.p80_delay_working_days.toFixed(1),
      testId: "row-p80-delay",
    },
    {
      label: "Chance of finishing by the plan date",
      what: formatPercent(whatIf.chanceOnPlan, 1),
      base: formatPercent(baseline.chanceOnPlan, 1),
      cert: formatPercent(cp.chance_on_plan, 1),
      testId: "row-chance",
    },
  ];
  if (meta.hasCost && whatIf.contingencyP80 !== null && baseline.contingencyP80 !== null) {
    rows.push({
      label: "P80 risk contingency",
      what: formatAudMillions(whatIf.contingencyP80),
      base: formatAudMillions(baseline.contingencyP80),
      cert: integrated ? formatAudMillions(integrated.p80_dollars) : "not in this period",
      testId: "row-contingency",
    });
  }

  const onChange = (id: string, next: LeverInput) =>
    setInputs((s) => ({ ...s, [id]: next }));

  return (
    <main className="px-4 sm:px-6 py-6 space-y-5 max-w-7xl mx-auto">
      <Banner />
      {header}

      <p className="text-xs" style={{ color: "var(--color-muted)" }} data-testid="sample-note">
        Re-run on {meta.iterations.toLocaleString("en-AU")} of the period run&apos;s{" "}
        {meta.ofIterations.toLocaleString("en-AU")} iterations, so the sample&apos;s own baseline
        differs slightly from the certified figures. Read each what-if against the baseline beside
        it. Event risks only, as on page 2; the contingency is event cost plus delay at the
        project&apos;s day rate.
      </p>

      <Card title={changed ? "With your mitigations" : "No mitigations yet"}>
        <div className="overflow-x-auto">
          <table className="w-full text-sm" data-testid="whatif-results" aria-busy={running}>
            <thead>
              <tr className="text-left text-xs" style={{ color: "var(--color-muted)" }}>
                <th className="py-1 pr-2 font-medium">Figure</th>
                <th className="py-1 pr-2 font-medium text-right">What-if</th>
                <th className="py-1 pr-2 font-medium text-right">Sample baseline</th>
                <th className="py-1 font-medium text-right">Certified</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr
                  key={r.label}
                  className="border-t"
                  style={{ borderColor: "var(--color-card-border)" }}
                  data-testid={r.testId}
                >
                  <td className="py-1 pr-2">{r.label}</td>
                  <td className="py-1 pr-2 text-right tabular-nums font-semibold">{r.what}</td>
                  <td className="py-1 pr-2 text-right tabular-nums">{r.base}</td>
                  <td className="py-1 text-right tabular-nums" style={{ color: "var(--color-muted)" }}>
                    {r.cert}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {running && (
          <p className="text-xs mt-2" style={{ color: "var(--color-muted)" }}>
            Re-running…
          </p>
        )}
      </Card>

      <Card title="Mitigations">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <p className="text-sm" style={{ color: "var(--color-muted)" }}>
            Type a new probability or halve it, cut a risk&apos;s delay and cost by a percentage,
            or avoid it. Each acts on the run&apos;s own draws. Risks are listed in the certified
            removal order.
          </p>
          <button
            type="button"
            onClick={() => setInputs({})}
            className="text-sm rounded border px-3 py-1"
            style={{ borderColor: "var(--color-card-border)" }}
            data-testid="whatif-reset"
          >
            Reset
          </button>
        </div>
        <SandboxLevers
          meta={meta}
          order={order}
          title={title}
          inputs={Object.fromEntries(order.map((id) => [id, inputs[id] ?? EMPTY_INPUT]))}
          onChange={onChange}
        />
      </Card>

      <Card title="When would we finish?">
        <FinishCurve
          points={whatIf.curve}
          ghost={ready.data.distribution.s_curve_points}
          ghostLabel="Certified"
          marks={{
            statusDate: cp.status_date,
            planFinish: cp.planned_finish,
            p50Finish: whatIf.p50Finish,
            p80Finish: whatIf.p80Finish,
          }}
        />
        <p className="text-xs mt-2" style={{ color: "var(--color-muted)" }}>
          Solid: the what-if. Dashed: the certified curve from page 2.
        </p>
      </Card>

      <Card title="What would the schedule contingency be made of?">
        <p className="text-sm mb-3" style={{ color: "var(--color-muted)" }}>
          The removal table re-run with your mitigations in place. The steps add up to the what-if
          P80 delay of {whatIf.waterfall.p80_delay_working_days.toFixed(1)} working days.
        </p>
        <RemovalTable waterfall={whatIf.waterfall} title={title} />
      </Card>
    </main>
  );
}
