/**
 * Sequential-removal table at P80 for the PM schedule page (CPVIEW-01 stage C).
 *
 * The same table the technical report carries: each step removes the risk that cuts the P80
 * finish delay most once the earlier ones are out, so the steps add up to the whole delay.
 * Every number is `critical_path.waterfall`'s own; titles come from the period's risk list.
 */

import { formatPercent } from "@/lib/formatters";
import type { CriticalPath } from "@/types/period";

export function RemovalTable({
  waterfall,
  title,
}: {
  waterfall: CriticalPath["waterfall"];
  title: (id: string) => string;
}) {
  return (
    <div>
      <div className="overflow-x-auto">
        <table className="w-full text-sm" data-testid="removal-table">
          <thead>
            <tr className="text-left text-xs" style={{ color: "var(--color-muted)" }}>
              <th className="py-1 pr-2 font-medium">Step</th>
              <th className="py-1 pr-2 font-medium">Risk</th>
              <th className="py-1 pr-2 font-medium">Title</th>
              <th className="py-1 pr-2 font-medium text-right">P80 delay removed (working days)</th>
              <th className="py-1 pr-2 font-medium text-right">P80 delay left (working days)</th>
              <th className="py-1 font-medium text-right">Share of the delay</th>
            </tr>
          </thead>
          <tbody>
            {waterfall.steps.map((s) => (
              <tr
                key={s.risk_id}
                className="border-t"
                style={{ borderColor: "var(--color-card-border)" }}
              >
                <td className="py-1 pr-2">{s.step}</td>
                <td className="py-1 pr-2 font-medium whitespace-nowrap">{s.risk_id}</td>
                <td className="py-1 pr-2">{title(s.risk_id)}</td>
                <td className="py-1 pr-2 text-right tabular-nums">{s.working_days.toFixed(1)}</td>
                <td className="py-1 pr-2 text-right tabular-nums">
                  {s.p80_after_working_days.toFixed(1)}
                </td>
                <td className="py-1 text-right tabular-nums">{formatPercent(s.share_of_total, 0)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {waterfall.absorbed.length > 0 && (
        <p className="text-xs mt-2" style={{ color: "var(--color-muted)" }} data-testid="absorbed">
          Absorbed by float or a parallel path once the risks above are out:{" "}
          {waterfall.absorbed.join(", ")}.
        </p>
      )}
    </div>
  );
}
