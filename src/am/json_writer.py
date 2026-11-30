"""Write the period JSON per Doc 3 v2.2.

Public entry point::

    write_period_json(...)  -> Path

Composes the ten top-level blocks (``schema_version``, ``meta``,
``headline``, ``trend``, ``risks``, ``mitigations``, ``activities``,
``distribution``, ``delta``, ``audit``) from the conditional-run
result + AM metrics + workbook data, validates the 11 contract
rules in Doc 3 v2.2 §"Validation requirements", and writes the
file to ``data/period_YYYYMMDD.json``.

Working-day -> calendar-date conversion uses a simple 5-working-days
= 7-calendar-days ratio (no holiday calendar; sufficient for v1
dashboard render). The project start anchor is supplied by the
caller (typically derived from the .xer's earliest task start in
:mod:`src.am.run_period`).

Period-over-period delta: scans ``data/period_*.json`` for the most
recent period older than the current period_end_date; if found,
populates ``delta``; otherwise emits ``{"period_0": true}`` to
signal first-period state.

Trend strip: scans up to 5 prior period_*.json files (newest 5).
First period emits a single point.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import math
import re
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Iterable

import numpy as np


from src.rng_streams import require_seed  # noqa: E402
from src.sra.cpm.risk_driver_schema import RiskDriver  # noqa: E402

from src.am.conditional_runner import (
    ConditionalRunResult,
    PinnedRiskState,
)
from src.am.metrics import (
    AMMetrics,
    ActivityPBand,
)
from src.am.workbook_reader import WorkbookData


logger = logging.getLogger(__name__)


# AM10 (WIND-01 A4, 2026-07-09): bumped 1.0 -> 1.1 on the removal of the
# risks[].divergence_flag field (Doc 3 contract v2.4 -> v2.5). A field
# removal must move the version so a consumer can detect it; zod accepts
# the new value. Structural-major stays 1; this is a contract-minor bump.
SCHEMA_VERSION = "1.8"  # CPVIEW-01 stage A: the critical path views
# 1.3 = PROVCRLF01 (input_sha256 values became {method, value} records).
# 1.4 = stage 7 part B / SPEC §5.2 decision C2, ruled 05/09/2026: the integrated
# cost-plus-schedule result reaches the cycle, in a NEW top-level block rather than inside
# `headline`. `headline` is dates and `trend` reads it back across periods; folding dollars
# into it would make one block mean different things in different periods. The block is
# OPTIONAL, so every 1.3 artefact stays valid and a register that cannot dollarise days
# still produces a period. Part C adds `meta.project_key` WITHIN 1.4 - additive, no second
# bump, sound because §5.2 ruled the key optional too.
# 1.5 = INTSCURVE-01 Part C (Director, 28/10/2026): the app follows the report. The optional
# `integrated` block gains `curve_points` (21 quantiles of the integrated dollars, the shape of
# `distribution.s_curve_points`) and `jcl` (the joint confidence level at the D-3 target pair).
# Additive inside an optional block, but bumped because the app checks equality and a 1.4 app
# would draw nothing from fields it does not know.
# 1.6 = INTVIEW-01 stage 2 (Director, 29/10/2026): every dollar the app shows comes from here.
# `integrated.jcl` moves to the report's basis (base drawn, `stage3_jcl` itself); `integrated`
# gains `build_up`, `day_rate_derivation`, `total_cost` and `leave_one_out`; each `risks[]` row
# its masked leave-one-out dollars; each `mitigations[]` row its dollars saved and noise flag;
# `delta` and `trend` the contingency movement; and a top-level `contingency` block, phase 1
# ("recommended") only, its shape fixed so stage 2b fills it without a second bump.
# 1.7 = RISKDRV-01 stage 3 (Director, 03/11/2026): `integrated` gains `owner_view` (the
# drivers-on finish the total and the JCL read) and `shared_drivers` (each driver with its masked
# leave-one-out). Both null when the register declares no driver; nothing else moves.
# 1.8 = CPVIEW-01 stage A (Director, 10/11/2026; decision 1 gives 1.8 to CPVIEW-01 and 1.9 to
# the stage split): a top-level `critical_path` block, event-risk basis (decision 2). The finish
# against the status date, the driving-path groups and the sequential-removal waterfall at P80,
# all on the period run's own draws and replayed only after the replay reproduces the run.
# Optional, like `integrated`; nothing that was in 1.7 moves.
HOURS_PER_DAY = 8.0

# AM08 / AIA-01: presentation threshold for period-over-period per-risk
# attribution. A per-risk days_at_risk_p80 move is surfaced in delta.worse /
# delta.better only when it exceeds this many working days. Grounded in the
# 10k days-at-risk precision floor: per-risk cross-seed sigma ~0.3-0.45 d
# (max observed single-seed range 1.1 d), so a period-over-period difference
# has sigma ~0.64 d; T = 1.5 d sits ~2.3 sigma above that noise floor. This is
# a disclosed presentation threshold (see _DELTA_ATTRIBUTION_NOTE), not a
# statistical significance test. Tunable.
DELTA_ATTRIBUTION_THRESHOLD_DAYS: float = 1.5

_DELTA_ATTRIBUTION_NOTE: dict[str, Any] = {
    "topic": "delta_attribution_threshold",
    "method": "presentation_threshold",
    "text": (
        "Period-over-period per-risk attribution (the What changed page) lists a "
        "risk under worse / better only when its days-at-risk P80 moved by more "
        f"than {DELTA_ATTRIBUTION_THRESHOLD_DAYS:g} working days versus the prior "
        "period. This is a disclosed presentation threshold, not a statistical "
        "significance test: it is set roughly 2x the empirical Monte Carlo "
        "standard error of a period-over-period days-at-risk difference at the "
        "10,000-iteration days-at-risk precision floor (per-risk sigma about 0.3 "
        "to 0.45 working days). Risks that closed this period are always listed, "
        "attributed to their full prior days-at-risk."
    ),
}
CALENDAR_DAYS_PER_WORKING_DAY = 7.0 / 5.0  # weekends, no holidays


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class JsonWriterError(ValueError):
    """Raised on any contract-validation failure."""


# ---------------------------------------------------------------------------
# Calendar arithmetic
# ---------------------------------------------------------------------------

def _working_days_to_calendar_date(
    project_start: _dt.date, working_days: float
) -> _dt.date:
    """Add ``working_days`` working days to ``project_start``.

    Simple 5/7 conversion: 5 working days correspond to 7 calendar
    days. Doesn't model holidays. Sufficient for v1 dashboard.
    """
    calendar_days = working_days * CALENDAR_DAYS_PER_WORKING_DAY
    return project_start + _dt.timedelta(days=float(calendar_days))


def _isoformat_date(d: _dt.date) -> str:
    return d.isoformat()


def _is_open_status(row: dict[str, Any]) -> bool:
    """Treat None/blank ``status_this_period`` as Open.

    Per AM02.1 §3.A.1: an unfilled status_this_period means the PM
    hasn't moved the risk; the risk is still open. Both this helper
    and ``_build_risks``' ``(ws.get("status_this_period") or "Open")``
    default share the same convention so the headline open count and
    the per-risk status field agree.
    """
    status = row.get("status_this_period")
    if status is None or status == "":
        return True
    return status in ("Open", "Actioned", "Monitor")


# ---------------------------------------------------------------------------
# Block builders
# ---------------------------------------------------------------------------

def _build_meta(
    *,
    workbook_data: WorkbookData,
    workbook_filename: str,
    xer_filename: str,
    register_version: str,
    iterations: int,
    seed: int,
    seed_source: str | None = None,
    period_end_date: _dt.date,
    project_key: str | None = None,
    previous_period_end_date: _dt.date | None,
    engine_run_date: _dt.datetime,
    project_display_name: str | None = None,
    engine_provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "period_end_date": _isoformat_date(period_end_date),
        "previous_period_end_date": (
            _isoformat_date(previous_period_end_date)
            if previous_period_end_date is not None else None
        ),
        "engine_run_date": engine_run_date.replace(microsecond=0).isoformat() + "Z",
        "engine_run_hash": str(uuid.uuid4()),
        "register_version": register_version,
        "workbook_filename": workbook_filename,
        "xer_filename": xer_filename,
        "iterations": iterations,
        "seed": seed,
    }
    # SEEDZERO-01 P3: where the period's seed came from - the binding's declaration or --seed.
    if seed_source is not None:
        meta["seed_source"] = seed_source
    # Stage 7 part C (B-2), contract 1.4: the project this period belongs to.
    #
    # OPTIONAL by ruling (§5.2, key optional), which decides how a consumer must treat it:
    # the PATH is authoritative for which project a period belongs to and this field is
    # CORROBORATING. An unkeyed period in a project directory is valid and belongs to that
    # directory. `project_display_name` beside it cannot do this job - it is a label, it is
    # optional, and two projects can share one.
    if project_key:
        meta["project_key"] = project_key
    # showcase-P5 WS5-C: optional project display name for the dashboard
    # chrome. Emitted when resolved (always, from project_binding); kept
    # OPTIONAL in the contract so the pre-P5 field-less archived artefact
    # still validates. Carries no figure; the WS4-A repro gate neutralises it.
    if project_display_name is not None:
        meta["project_display_name"] = project_display_name
    # AM09: engine-provenance stamp. Additive (Doc 3 v2.6): engine SHA (this
    # repository's HEAD; no pin, RS-A2 P-3), dirty-tree flag, and per-file input digests, so
    # a published figure is traceable to the exact code and inputs. Emitted
    # when run_period supplies it; absent on pre-AM09 (1.1) callers, which the
    # contract keeps OPTIONAL for additive-compat.
    if engine_provenance is not None:
        for key in (
            "engine_sha",
            "engine_tree_dirty",
            "input_sha256",
        ):
            if key in engine_provenance:
                meta[key] = engine_provenance[key]
    return meta


def _build_headline(
    *,
    project_finish_hours: np.ndarray,
    project_start: _dt.date,
    deterministic_finish_hours: float,
    workbook_data: WorkbookData,
) -> dict[str, Any]:
    def _percentile_date(p: int) -> _dt.date:
        return _working_days_to_calendar_date(
            project_start, float(np.percentile(project_finish_hours, p)) / HOURS_PER_DAY
        )

    p10 = _percentile_date(10)
    p50 = _percentile_date(50)
    mean = _working_days_to_calendar_date(
        project_start, float(np.mean(project_finish_hours)) / HOURS_PER_DAY
    )
    p80 = _percentile_date(80)
    p90 = _percentile_date(90)
    p95 = _percentile_date(95)
    det = _working_days_to_calendar_date(
        project_start, float(deterministic_finish_hours) / HOURS_PER_DAY
    )

    def _delta_days(target_finish: _dt.date) -> int:
        return int((target_finish - det).days)

    risk_status = workbook_data.risk_status
    # Per AM02.1 §3.A.1: an unfilled status_this_period (None or "")
    # means the risk is still open (PM hasn't moved it). Same default
    # _build_risks already applies. Fired and Closed remain
    # literal-match (a risk hasn't fired or closed unless explicitly
    # recorded by the PM).
    open_count = sum(1 for r in risk_status if _is_open_status(r))
    fired_count = sum(1 for r in risk_status if r.get("status_this_period") == "Fired")
    closed_count = sum(1 for r in risk_status if r.get("status_this_period") == "Closed")

    return {
        "p10_finish": _isoformat_date(p10),
        "p50_finish": _isoformat_date(p50),
        "mean_finish": _isoformat_date(mean),
        "p80_finish": _isoformat_date(p80),
        "p90_finish": _isoformat_date(p90),
        "p95_finish": _isoformat_date(p95),
        "deterministic_finish": _isoformat_date(det),
        "p80_days_behind_plan": _delta_days(p80),
        "p50_days_behind_plan": _delta_days(p50),
        "p90_days_behind_plan": _delta_days(p90),
        "open_risks_count": open_count,
        "fired_this_period_count": fired_count,
        "closed_this_period_count": closed_count,
        "near_critical_milestones_30d": [],
    }


def _build_risks(
    *,
    pinned_states: tuple[PinnedRiskState, ...],
    risk_drivers: dict[str, RiskDriver],
    workbook_data: WorkbookData,
    am_metrics: AMMetrics,
    project_finish_p80_days: float,
    leave_one_out: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Per-risk dashboard rows. Sorted by days_at_risk_p80 descending.

    1.6: each row carries its masked leave-one-out dollars when the integrated arm ran, null
    when it did not. A risk the period removed from the cost arm contributes nothing, so zero.
    """
    loo_rows = (leave_one_out or {}).get("rows") if leave_one_out else None
    by_id = {ps.risk_id: ps for ps in pinned_states}
    ws_by_id = {r["risk_id"]: r for r in workbook_data.risk_status}

    rows: list[dict[str, Any]] = []
    for rid in risk_drivers:
        driver = risk_drivers[rid]
        ws = ws_by_id.get(rid, {})
        ps = by_id.get(rid)

        # AM08 Part B: floor at 0 so a resolved risk's residual leave-one-out
        # noise (e.g. -0.4 d) does not surface as a negative on the risk table
        # or leak into the delta attribution arithmetic. Display-only clamp.
        days_at_risk = max(
            0.0, float(am_metrics.days_at_risk_p80_per_risk.get(rid, 0.0))
        )
        cruciality_proxy = (
            days_at_risk / project_finish_p80_days
            if project_finish_p80_days > 0 else 0.0
        )

        # AM08 Part B / AIA-01b: surface the EFFECTIVE period probability
        # (workbook Probability_override where set, else register baseline).
        # PinnedRiskState.new_probability is the pinned value the MC actually
        # sampled with; None only when the risk was removed from the run. The
        # register baseline stays recoverable via ps.original_probability. See
        # Doc 3 v2.4 "probability semantics (AM08 clarification)".
        effective_probability = (
            float(ps.new_probability)
            if ps is not None and ps.new_probability is not None
            else float(driver.probability)
        )
        # impact_days_emv = effective probability * ml_pert (days; v8 register units)
        impact_days_emv = effective_probability * float(driver.ml_pert)

        # AM02.1 §3.A.3: per-risk Mode-conditioned + Mode-independent CI
        # populated from compute_per_risk_criticality. AM10 (WIND-01 A4):
        # the divergence_flag field is DROPPED from the contract - under the
        # pure-MC AM basis (apply_mode_multipliers=False, WIND-01) the two
        # CIs coincide, so the flag was structurally constant "consistent"
        # and is the same vacuous-field defect the Mode-pie removal targeted.
        # metrics.divergence_flag() is retained dormant for WIND-01b.
        per_risk_crit = am_metrics.per_risk_criticality.get(rid, {})
        cond_ci = per_risk_crit.get("criticality_conditioned")
        indep_ci = per_risk_crit.get("criticality_independent")

        # AM04: sample-based per-risk tornado sigma (working days). null for
        # any risk outside the evaluated set (not in the dict) and for a
        # risk whose leave-one-out re-run was skipped (NaN); the dashboard
        # falls back to the PERT proxy tornado_sigma_days for those rows.
        sample_sigma_raw = am_metrics.tornado_sample_sigma_days_per_risk.get(rid)
        if sample_sigma_raw is None or math.isnan(float(sample_sigma_raw)):
            tornado_sample_sigma_days: float | None = None
        else:
            tornado_sample_sigma_days = round(float(sample_sigma_raw), 2)

        rows.append({
            "risk_id": rid,
            "title": ws.get("risk_title") or rid,
            "context": ws.get("notes_this_period") or "",
            "days_at_risk_p80": round(days_at_risk, 1),
            "owner": ws.get("owner") or "Unassigned",
            "status": (ws.get("status_this_period") or "Open").lower(),
            "probability": round(effective_probability, 4),
            "impact_days_emv": round(impact_days_emv, 1),
            "criticality_conditioned": cond_ci,
            "criticality_independent": indep_ci,
            # AM10: divergence_flag removed from the contract (see above).
            "ssi": round(float(am_metrics.ssi_per_risk.get(rid, 0.0)), 4),
            "cruciality_proxy_p80": round(cruciality_proxy, 4),
            "mode": (ps.new_mode if ps and ps.new_mode else str(driver.mode)),
            "cg_code": None,
            "tornado_sigma_days": round(
                float(am_metrics.tornado_sigma_days_per_risk.get(rid, 0.0)), 2
            ),
            "tornado_sample_sigma_days": tornado_sample_sigma_days,
            **_risk_dollars(loo_rows, rid),
        })

    rows.sort(key=lambda r: r["days_at_risk_p80"], reverse=True)
    return rows


def _risk_dollars(loo_rows: dict[str, Any] | None, rid: str) -> dict[str, Any]:
    """1.6 property 3: a risk's masked leave-one-out dollars, split, and its delay days saved."""
    keys = ("cost_p80_contribution_dollars", "cost_part_dollars", "delay_part_dollars",
            "delay_days_saved_p80")
    if loo_rows is None:
        return dict.fromkeys(keys)
    r = loo_rows.get(rid)
    if r is None:
        return dict.fromkeys(keys, 0.0)
    return {
        "cost_p80_contribution_dollars": round(float(r["saved_dollars"]), 2),
        "cost_part_dollars": round(float(r["cost_part_dollars"]), 2),
        "delay_part_dollars": round(float(r["delay_part_dollars"]), 2),
        "delay_days_saved_p80": round(float(r["delay_days_saved"]), 2),
    }


def _mitigation_dollars(
    loo_rows: dict[str, Any] | None, risk_id: Any, status: Any,
) -> dict[str, Any]:
    """1.6 property 4: a mitigation's saving on the integrated total, and the noise flag.

    A mitigation's counterfactual removes its linked risk (``_apply_counterfactual_mitigation``),
    so its saving at P80 is that risk's masked leave-one-out. Carried for the rows that have a
    counterfactual at all - ``Proposed``, as ``days_saved_p80`` is - so no row reads "0 days
    saved" beside a dollar saving; the others are null. ``within_noise`` is judged on both
    arms, the dollars and the delay days, each against twice the batch standard error of the
    same replay (``integrated_views.NOISE_BATCHES``).
    """
    from src.am.integrated_views import within_noise

    r = (loo_rows or {}).get(str(risk_id)) if risk_id is not None else None
    if r is None or status != "Proposed":
        return {"dollars_saved_p80": None, "within_noise": None}
    return {
        "dollars_saved_p80": round(float(r["saved_dollars"]), 2),
        "within_noise": {
            "dollars": within_noise(r["saved_dollars"], r["noise_dollars"]),
            "days": within_noise(r["delay_days_saved"], r["noise_days"]),
            "noise_dollars": _round_or_none(r["noise_dollars"], 2),
            "noise_days": _round_or_none(r["noise_days"], 2),
        },
    }


def _round_or_none(v: Any, nd: int) -> float | None:
    f = float(v)
    return round(f, nd) if math.isfinite(f) else None


def _build_mitigations(
    *,
    workbook_data: WorkbookData,
    am_metrics: AMMetrics,
    project_start: _dt.date,
    baseline_p80_hours: float,
    leave_one_out: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    loo_rows = (leave_one_out or {}).get("rows") if leave_one_out else None
    rows: list[dict[str, Any]] = []
    for m in workbook_data.mitigations:
        mit_id = m.get("mitigation_id")
        if mit_id is None:
            continue
        days_saved = float(
            am_metrics.counterfactual_days_saved_p80_per_mitigation.get(str(mit_id), 0.0)
        )
        p80_with_mit_hours = max(0.0, baseline_p80_hours - days_saved * HOURS_PER_DAY)
        p80_with_mit_date = _working_days_to_calendar_date(
            project_start, p80_with_mit_hours / HOURS_PER_DAY,
        )
        rows.append({
            "mitigation_id": mit_id,
            "risk_id": m.get("risk_id"),
            "description": m.get("description"),
            "cost_aud": m.get("cost_aud"),
            "lead_time_weeks": m.get("lead_time_weeks"),
            "owner": m.get("owner"),
            "status": (m.get("status") or "").lower(),
            "days_saved_p80": round(days_saved, 1),
            "p80_finish_with_mitigation": _isoformat_date(p80_with_mit_date),
            **_mitigation_dollars(loo_rows, m.get("risk_id"), m.get("status")),
        })
    rows.sort(key=lambda r: r["days_saved_p80"], reverse=True)
    return rows


def _build_activities(
    *,
    am_metrics: AMMetrics,
    p_band_method: str,
    top_n: int,
    ci_threshold: float,
    schedule_result: Any,
    risk_drivers: dict[str, RiskDriver],
) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for ab in am_metrics.per_activity_p_bands:
        items.append({
            "activity_id": ab.activity_id,
            "name": ab.name,
            "p10_start_days": ab.p10_start_days,
            "p50_start_days": ab.p50_start_days,
            "p90_start_days": ab.p90_start_days,
            "p10_finish_days": ab.p10_finish_days,
            "p50_finish_days": ab.p50_finish_days,
            "p90_finish_days": ab.p90_finish_days,
            "det_es_days": ab.det_es_days,
            "det_ef_days": ab.det_ef_days,
            "criticality_index": ab.criticality_index,
            # AM02.1 §4.B.1: removed per-activity "mode" (category
            # error - Mode is a per-risk attribute, see Doc 3 v2.3).
        })
    items.sort(key=lambda r: r["criticality_index"], reverse=True)

    # mode_summary: count drivers by mode
    mode_summary: dict[str, int] = {"series": 0, "hybrid": 0, "parallel": 0}
    for d in risk_drivers.values():
        m = str(d.mode).lower()
        if m in mode_summary:
            mode_summary[m] += 1
    mode_summary["total"] = schedule_result.n_act

    # cp_stats: per-activity criticality counts
    n_act = schedule_result.n_act
    ci = schedule_result.criticality_index
    ci_gt_50 = sum(1 for v in ci.values() if v > 0.5)
    ci_gt_80 = sum(1 for v in ci.values() if v > 0.8)
    activities_on_det_cp = len(schedule_result.deterministic_critical_path)
    tf_mean = float(np.mean(schedule_result.total_float_mean_hours))
    tf_std = float(np.std(schedule_result.total_float_mean_hours))

    # AM02.1 §3.A.2: stochastic_cp_additions is a set-difference, not
    # arithmetic. It counts activities the stochastic analysis surfaces
    # as critical (CI > 0.8) which are NOT on the deterministic CP.
    # Pre-fix used (ci_gt_80 - activities_on_det_cp) which produced
    # negative values when the deterministic CP was longer than the
    # CI>0.8 cohort (real Stage 3 case for the engagement V8: 91 det CP
    # activities vs 16 with CI > 80%, so the old formula gave -75).
    det_cp_set = set(schedule_result.deterministic_critical_path)
    high_ci_set = {act_id for act_id, ci_val in ci.items() if ci_val > 0.8}
    stochastic_cp_additions = len(high_ci_set - det_cp_set)

    return {
        "top_n_by_ci": top_n,
        "ci_threshold": ci_threshold,
        "p_band_derivation_method": p_band_method,
        "items": items,
        "mode_summary": mode_summary,
        "cp_stats": {
            "activities_on_det_cp": activities_on_det_cp,
            "activities_ci_gt_50": ci_gt_50,
            "activities_ci_gt_80": ci_gt_80,
            "stochastic_cp_additions": stochastic_cp_additions,
            "longest_path_p80_days": round(
                float(np.percentile(schedule_result.project_finish_hours, 80))
                / HOURS_PER_DAY, 1
            ),
            "zero_float_activities": sum(
                1 for v in schedule_result.total_float_mean_hours if v == 0.0
            ),
            "mean_activity_float_days": round(tf_mean / HOURS_PER_DAY, 1),
            "float_sigma_days": round(tf_std / HOURS_PER_DAY, 1),
        },
    }


def _build_distribution(
    *,
    project_finish_hours: np.ndarray,
    project_start: _dt.date,
    deterministic_finish_hours: float,
) -> dict[str, Any]:
    pf_days = project_finish_hours / HOURS_PER_DAY
    det_days = float(deterministic_finish_hours) / HOURS_PER_DAY

    # S-curve: 21 points from 0% to 100%
    probs = np.linspace(0.0, 1.0, 21)
    s_curve_points = [
        {
            "date": _isoformat_date(_working_days_to_calendar_date(
                project_start, float(np.quantile(pf_days, p))
            )),
            "cumulative_prob": round(float(p), 2),
        }
        for p in probs
    ]

    # Histogram bins: 20 bins between min and max
    hist, edges = np.histogram(pf_days, bins=20)
    histogram_bins = [
        {
            "date_range_start": _isoformat_date(
                _working_days_to_calendar_date(project_start, float(edges[i]))
            ),
            "date_range_end": _isoformat_date(
                _working_days_to_calendar_date(project_start, float(edges[i + 1]))
            ),
            "count": int(hist[i]),
        }
        for i in range(len(hist))
    ]

    # Percentile table
    #
    # delta_vs_det is CALENDAR days, matching _build_headline's
    # p*_days_behind_plan and the ``date`` column beside it. Before AM11 it
    # subtracted working days (``d - det_days``) while the date column was
    # calendar-converted, so a single row mixed two clocks and the analyst
    # view read 1.4x lower than the PM headline for the same finish date.
    # Doc 3's worked example is authoritative: delta_vs_det equals
    # p*_days_behind_plan at every shared percentile.
    det_cal = _working_days_to_calendar_date(project_start, det_days)
    percentile_table = []
    for p in (10, 25, 50, 75, 80, 90, 95):
        d = float(np.percentile(pf_days, p))
        cal = _working_days_to_calendar_date(project_start, d)
        delta_vs_det = int((cal - det_cal).days)
        percentile_table.append({
            "percentile": p,
            "days_from_start": round(d, 1),
            "date": _isoformat_date(cal),
            "delta_vs_det": delta_vs_det,
        })

    return {
        "s_curve_points": s_curve_points,
        "histogram_bins": histogram_bins,
        "percentile_table": percentile_table,
    }


def _delta_change_meta(prev_r: dict[str, Any], curr_r: dict[str, Any]) -> str:
    """Deterministic change annotation from status / probability / days-at-risk.

    Probability clause appears only when the effective period probability
    actually moved (AM08 Part B surfaces the effective value); status clause
    only on a transition. Days-at-risk clause is always present.
    """
    parts: list[str] = []
    prev_status = str(prev_r.get("status", "") or "").lower()
    curr_status = str(curr_r.get("status", "") or "").lower()
    if prev_status and curr_status and prev_status != curr_status:
        parts.append(f"Status {prev_status} -> {curr_status}")
    prev_p = prev_r.get("probability")
    curr_p = curr_r.get("probability")
    if (prev_p is not None and curr_p is not None
            and abs(float(prev_p) - float(curr_p)) >= 0.005):
        parts.append(f"probability {float(prev_p):.2f} -> {float(curr_p):.2f}")
    prev_d = max(0.0, float(prev_r.get("days_at_risk_p80", 0.0) or 0.0))
    curr_d = max(0.0, float(curr_r.get("days_at_risk_p80", 0.0) or 0.0))
    parts.append(f"{prev_d:.1f} -> {curr_d:.1f} days at risk")
    return "; ".join(parts)


def _delta_net_summary(
    delta_days: int,
    worse: list[dict[str, Any]],
    better: list[dict[str, Any]],
) -> str:
    """Base movement sentence plus deterministic driver attribution.

    Reads like the Doc 3 example ("Increase led by X, partially offset by Y")
    while preserving risk-id casing. Names up to the top-3 drivers each side.
    """
    direction = (
        "later" if delta_days > 0 else "earlier" if delta_days < 0 else "unchanged"
    )
    sentence = f"P80 forecast moved {delta_days} days {direction}."
    worse_ids = ", ".join(e["risk_id"] for e in worse[:3])
    better_ids = ", ".join(e["risk_id"] for e in better[:3])
    if delta_days > 0:
        primary = f"Increase led by {worse_ids}" if worse_ids else ""
        secondary = f"partially offset by {better_ids}" if better_ids else ""
    elif delta_days < 0:
        primary = f"Improvement led by {better_ids}" if better_ids else ""
        secondary = f"partially offset by {worse_ids}" if worse_ids else ""
    else:
        primary = (
            f"Offsetting moves: {worse_ids} worse, {better_ids} better"
            if (worse_ids or better_ids) else ""
        )
        secondary = ""
    tail = ", ".join(p for p in (primary, secondary) if p)
    if tail:
        sentence += " " + tail + "."
    return sentence


def _contribution(r: dict[str, Any] | None) -> float | None:
    v = (r or {}).get("cost_p80_contribution_dollars")
    return float(v) if isinstance(v, (int, float)) else None


def _dollar_move(curr: float | None, prev: float | None) -> float | None:
    """1.6: a dollar movement, null unless both periods carry the figure (a 1.5 prior does not)."""
    return None if curr is None or prev is None else round(curr - prev, 2)


def _build_delta(
    *,
    headline: dict[str, Any],
    current_risks: list[dict[str, Any]],
    previous_period_path: Path | None,
    current_p80_dollars: float | None = None,
) -> dict[str, Any]:
    if previous_period_path is None:
        return {"period_0": True, "note": "First period; no prior data for delta",
                "p80_delta_dollars": None}
    try:
        with previous_period_path.open("r", encoding="utf-8") as fh:
            prev = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(
            "Could not load previous-period JSON at %s: %s; delta skipped",
            previous_period_path, exc,
        )
        return {"period_0": False, "note": "Previous JSON unreadable; delta skipped",
                "p80_delta_dollars": None}
    prev_p80 = prev.get("headline", {}).get("p80_finish")
    if prev_p80 is None:
        return {"period_0": False, "note": "Previous JSON missing p80_finish",
                "p80_delta_dollars": None}
    prev_p80_date = _dt.date.fromisoformat(prev_p80)
    curr_p80_date = _dt.date.fromisoformat(headline["p80_finish"])
    delta_days = int((curr_p80_date - prev_p80_date).days)

    # Per-risk attribution from days_at_risk_p80 movement (AM08 / AIA-01).
    # days_at_risk_p80 tracks the effective period probability, so it is the
    # override-aware signal even for a risk whose displayed probability did not
    # move. Threshold T suppresses moves within the 10k days-at-risk precision
    # floor (see DELTA_ATTRIBUTION_THRESHOLD_DAYS). Values are floored at 0 to
    # match the risk-table clamp (Part B) so a closed risk's residual noise does
    # not leak into the attribution arithmetic.
    prev_by_id = {r["risk_id"]: r for r in prev.get("risks", [])}
    curr_ids = {r["risk_id"] for r in current_risks}
    t = DELTA_ATTRIBUTION_THRESHOLD_DAYS
    worse: list[dict[str, Any]] = []
    better: list[dict[str, Any]] = []
    new: list[dict[str, Any]] = []

    for curr_r in current_risks:
        rid = curr_r["risk_id"]
        curr_d = max(0.0, float(curr_r.get("days_at_risk_p80", 0.0) or 0.0))
        title = curr_r.get("title") or rid
        prev_r = prev_by_id.get(rid)
        if prev_r is None:
            new.append({
                "risk_id": rid, "description": title,
                "change_meta": f"New this period; {curr_d:.1f} days at risk",
                "delta_days": round(curr_d, 1),
                "delta_dollars": _dollar_move(_contribution(curr_r), 0.0),
            })
            continue
        prev_d = max(0.0, float(prev_r.get("days_at_risk_p80", 0.0) or 0.0))
        curr_status = str(curr_r.get("status", "") or "").lower()
        prev_status = str(prev_r.get("status", "") or "").lower()
        if curr_status == "closed" and prev_status != "closed":
            better.append({
                "risk_id": rid, "description": title,
                "change_meta": f"Closed this period; was {prev_d:.1f} days at risk",
                "delta_days": round(-prev_d, 1),
                "delta_dollars": _dollar_move(0.0, _contribution(prev_r)),
            })
            continue
        move = curr_d - prev_d
        if move >= t:
            worse.append({
                "risk_id": rid, "description": title,
                "change_meta": _delta_change_meta(prev_r, curr_r),
                "delta_days": round(move, 1),
                "delta_dollars": _dollar_move(_contribution(curr_r), _contribution(prev_r)),
            })
        elif move <= -t:
            better.append({
                "risk_id": rid, "description": title,
                "change_meta": _delta_change_meta(prev_r, curr_r),
                "delta_days": round(move, 1),
                "delta_dollars": _dollar_move(_contribution(curr_r), _contribution(prev_r)),
            })

    # Risks present last period but absent this period (removed from the run).
    for rid, prev_r in prev_by_id.items():
        if rid in curr_ids:
            continue
        prev_d = max(0.0, float(prev_r.get("days_at_risk_p80", 0.0) or 0.0))
        if prev_d >= t:
            better.append({
                "risk_id": rid, "description": prev_r.get("title") or rid,
                "change_meta": f"Removed this period; was {prev_d:.1f} days at risk",
                "delta_days": round(-prev_d, 1),
                "delta_dollars": _dollar_move(0.0, _contribution(prev_r)),
            })

    # Sort by magnitude, cap 3 each side, degrade to actual count (D3).
    worse.sort(key=lambda e: e["delta_days"], reverse=True)
    better.sort(key=lambda e: e["delta_days"])
    worse = worse[:3]
    better = better[:3]

    prev_dollars = (prev.get("integrated") or {}).get("p80_dollars")
    return {
        "p80_delta_days": delta_days,
        # 1.6 property 5: the contingency P80 against the prior period's JSON.
        "p80_delta_dollars": _dollar_move(
            current_p80_dollars,
            float(prev_dollars) if isinstance(prev_dollars, (int, float)) else None),
        "p80_previous": prev_p80,
        "p80_current": headline["p80_finish"],
        "worse": worse,
        "better": better,
        "new": new,
        "net_movement_summary": _delta_net_summary(delta_days, worse, better),
    }


def _build_trend(
    *, data_dir: Path, current_p80: str, current_period_end: str,
    current_p80_dollars: float | None = None,
) -> dict[str, Any]:
    """Last 5 prior periods + current. 1.6: each with its contingency P80, null when absent."""
    periods: list[dict[str, str]] = []
    if data_dir.is_dir():
        prior = sorted(
            p for p in data_dir.glob("period_*.json")
            if not p.name.endswith(f"_{current_period_end.replace('-', '')}.json")
        )
        for p in prior[-4:]:
            try:
                with p.open("r", encoding="utf-8") as fh:
                    d = json.load(fh)
                dollars = (d.get("integrated") or {}).get("p80_dollars")
                periods.append({
                    "period_end": d["meta"]["period_end_date"],
                    "p80_finish": d["headline"]["p80_finish"],
                    "contingency_p80_dollars": (
                        float(dollars) if isinstance(dollars, (int, float)) else None),
                })
            except (OSError, json.JSONDecodeError, KeyError):
                continue
    periods.append({"period_end": current_period_end, "p80_finish": current_p80,
                    "contingency_p80_dollars": current_p80_dollars})
    return {"periods": periods}


def _build_integrated(result: Any, project_start: _dt.date) -> dict[str, Any]:
    """Stage 7 part B: the `integrated` block (contract 1.4, decision C2; 1.5 INTSCURVE-01 C).

    Percentiles of the integrated dollars distribution, plus the two marginals it was built
    from and the pinning that conditioned them. The day rate and the deterministic baseline are
    carried so a reader can reproduce the arithmetic rather than take the total on trust: the
    integrated array IS ``cost + delay_days * day_rate``, and every input to that is here.
    """
    def _pct(arr, p: int) -> float:
        return round(float(np.percentile(arr, p)), 2)

    from src.integrated.run_config_contract import require_day_rate

    from src.am.integrated_views import (
        WHAT_COUNTS_WHERE, build_up, day_rate_derivation, period_total_cost, total_cost_block,
    )

    integrated = result.integrated_dollars_array
    probs = np.linspace(0.0, 1.0, 21)
    total_cost = period_total_cost(result)
    return {
        "basis": "cost + dollarised schedule delay, with risk states pinned from the status workbook on both arms",
        # Re-asserted at the point of PUBLICATION, not merely at the point of calculation. The
        # rate has already been through require_day_rate upstream, so this cannot fire in
        # practice - but DAYRATE-02's contract is that every day-rate read in src/ goes through
        # that call, and the read which writes the number into a client-facing artefact is the
        # last place to make an exception.
        "day_rate": round(require_day_rate(
            result.day_rate, caller="json_writer._build_integrated"), 2),
        "deterministic_baseline_days": round(float(result.deterministic_baseline_days), 3),
        "iterations": int(result.iterations),
        "p50_dollars": _pct(integrated, 50),
        "mean_dollars": round(float(np.mean(integrated)), 2),
        "p80_dollars": _pct(integrated, 80),
        "p90_dollars": _pct(integrated, 90),
        "p95_dollars": _pct(integrated, 95),
        "cost_marginal": {
            "mean_dollars": round(float(np.mean(result.cost_dollars_array)), 2),
            "p80_dollars": _pct(result.cost_dollars_array, 80),
        },
        "schedule_marginal": {
            "mean_delay_days": round(float(np.mean(result.schedule_days_array)), 3),
            "p80_delay_days": _pct(result.schedule_days_array, 80),
        },
        "pinning": {
            "risks_priced": int(result.pinning.n_priced),
            "risks_removed": int(result.pinning.n_removed),
            "risks_closed": int(result.pinning.n_closed),
            "risks_reprobabilised": int(result.pinning.n_reprobabilised),
            "removed_risk_ids": list(result.pinning.removed_risk_ids),
            "closed_risk_ids": list(result.pinning.closed_risk_ids),
            "reprobabilised_risk_ids": list(result.pinning.reprobabilised_risk_ids),
            # 1.6 (stage 2b): what each priced risk ran at, so the next period's bridge can
            # rebuild this one. Unrounded: the bridge replays fires against it.
            "priced_probabilities": (
                None if getattr(result, "priced_probabilities", None) is None
                else dict(result.priced_probabilities)),
        },
        # 1.5: the integrated S-curve, as `distribution.s_curve_points` is the finish one.
        "curve_points": [
            {"dollars": round(float(np.quantile(integrated, p)), 2),
             "cumulative_prob": round(float(p), 2)}
            for p in probs
        ],
        "jcl": _build_jcl(result, project_start, total_cost),
        # 1.6 property 2: each part at its own P-level, and what joining them saves.
        "build_up": build_up(
            result.cost_dollars_array, result.schedule_days_array,
            require_day_rate(result.day_rate, caller="json_writer._build_integrated.build_up")),
        "what_counts_where": WHAT_COUNTS_WHERE,
        "day_rate_derivation": day_rate_derivation(
            result.run_config,
            day_rate=require_day_rate(result.day_rate, caller="json_writer.day_rate_derivation"),
            programme_working_days=result.deterministic_baseline_days),
        # 1.6 property 6: analyst only (D-2).
        "total_cost": total_cost_block(total_cost),
        "leave_one_out": None if result.leave_one_out is None else {
            "p_level": result.leave_one_out["p_level"],
            "iterations": result.leave_one_out["iterations"],
            "replays": result.leave_one_out["replays"],
            "method": result.leave_one_out["method"],
        },
        # 1.7 (RISKDRV-01 stage 3): null unless the register declares shared drivers.
        "owner_view": _build_owner_view(result, project_start),
        "shared_drivers": _build_shared_drivers(total_cost),
    }


def _build_owner_view(result: Any, project_start: _dt.date) -> dict[str, Any] | None:
    """1.7: the owner-view finish (drivers on), on the headline's own date arithmetic.

    The headline, `distribution` and `trend` stay the event-only pass (Director S1, 03/11/2026);
    this is the finish the total cost and the JCL read, so the app can label both.
    """
    owner = (getattr(result, "base_layer", None) or {}).get("owner_view")
    if owner is None:
        return None
    from src.final.sections.integrated_total import DRIVER_LOO_P
    from src.integrated.driver_pass import DRIVER_LEAVE_ONE_OUT_METHOD

    finish_hours = np.asarray(owner["finish_days"], dtype=float) * HOURS_PER_DAY
    det_hours = float(owner["deterministic_finish_days"]) * HOURS_PER_DAY
    dist = _build_distribution(project_finish_hours=finish_hours, project_start=project_start,
                               deterministic_finish_hours=det_hours)
    det = _working_days_to_calendar_date(project_start, det_hours / HOURS_PER_DAY)

    def _date(p: int) -> _dt.date:
        return _working_days_to_calendar_date(
            project_start, float(np.percentile(finish_hours, p)) / HOURS_PER_DAY)

    return {
        "label": "Finish with shared drivers (uncertainty on the estimate) as well as the event "
                 "risks. The finish the total cost and the JCL read; the headline is event "
                 "risks only.",
        "driver_ids": list(owner["driver_ids"]),
        "p50_finish": _isoformat_date(_date(50)),
        "p80_finish": _isoformat_date(_date(80)),
        "p90_finish": _isoformat_date(_date(90)),
        "p80_days_behind_plan": int((_date(80) - det).days),
        "s_curve_points": dist["s_curve_points"],
        "percentile_table": dist["percentile_table"],
        "driver_method": DRIVER_LEAVE_ONE_OUT_METHOD.format(p=DRIVER_LOO_P),
    }


def _build_shared_drivers(total_cost: dict[str, Any] | None) -> list[dict[str, Any]] | None:
    """1.7: one row per shared driver, its leave-one-out as the report's driver table has it."""
    rows = (total_cost or {}).get("shared_drivers")
    if not rows:
        return None

    def _r(v: Any, n: int) -> float | None:
        return None if v is None else round(float(v), n)

    return [{
        "driver_id": r["driver_id"],
        "name": r["name"],
        "kind": r["kind"],
        "wbs_codes": list(r["wbs_codes"]),
        "range": r["range"],
        "acts_on": r["source"],
        "basis": r["basis"],
        "mean_duration_change": _r(r["mean_delta"], 4),
        "p80_duration_change": _r(r["p80_delta"], 4),
        "p_level": r.get("loo_p_level"),
        "adds_to_total_dollars": _r(r.get("loo_total_dollars"), 2),
        "adds_to_finish_days": _r(r.get("loo_finish_days"), 1),
    } for r in rows]


def _build_contingency(
    result: Any, p80_dollars: float, *, workbook_data: WorkbookData, period_end_date: _dt.date,
) -> dict[str, Any]:
    """1.6 properties 7, 10 and 11: recommended or held against required, and the P80 bridge.

    Same P80 as the integrated block, by construction. The JCL against held uses the base the
    headline JCL uses, so the two differ only in the budget line.
    """
    from src.am.integrated_views import (
        contingency_block, jcl_against_held, period_total_cost,
    )

    bridge = getattr(result, "bridge", None)
    block = contingency_block(p80_dollars, workbook_data.contingency,
                              period_end=period_end_date, bridge=bridge)
    if block["held_dollars"] is None:
        return block
    total_cost = period_total_cost(result) if result.base_layer is not None else None
    held_jcl = jcl_against_held(result, total_cost, block["held_dollars"])
    return contingency_block(p80_dollars, workbook_data.contingency, period_end=period_end_date,
                             held_jcl=held_jcl, bridge=bridge)


def _build_jcl(
    result: Any, project_start: _dt.date, total_cost: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """1.6 property 1: the JCL on the report's basis, by the report's own function.

    ``stage3_jcl`` on the period's arrays: cost axis = base drawn + event-risk cost (delay cost
    excluded, it is on the finish axis), cost target = declared base + the P80 contingency,
    finish target = the P80 finish (D-3). With Layer 1 off no base is drawn, the cost axis is
    event cost alone, and ``base_drawn`` and the basis say so. In 1.5 the period drew no base
    and so published 79% against the report's 52%; the gap was the base alone.
    """
    from src.am.integrated_views import jcl_basis_sentence, period_jcl
    from src.integrated.jcl import JCL_FRONTIER_LEVEL

    out = period_jcl(result, total_cost)
    if out is None:
        return None
    return {
        "basis": jcl_basis_sentence(out),
        "jcl": round(out["jcl"], 4),
        "cost_target_dollars": round(out["cost_target"], 2),
        "declared_base_dollars": round(out["declared_base_dollars"], 2),
        "base_drawn": bool(out["base_drawn"]),
        "cost_confidence": round(out["cost_confidence"], 4),
        "finish_target_date": _isoformat_date(
            _working_days_to_calendar_date(project_start, out["finish_target"])),
        "finish_confidence": round(out["finish_confidence"], 4),
        "p_level": int(out["p_level"]),
        "frontier_level": float(JCL_FRONTIER_LEVEL),
    }


def _build_critical_path(
    views: dict[str, Any],
    *,
    project_finish_hours: np.ndarray,
    project_start: _dt.date,
    deterministic_finish_hours: float,
    period_end_date: _dt.date,
    sandbox_file: str | None,
) -> dict[str, Any]:
    """1.8 (CPVIEW-01 A2, A3): the critical path views as dates and working days.

    The finish dates are the headline's own (same percentile of the same finish hours, same
    calendar arithmetic), so this block and `headline` cannot disagree. Working days from the
    status date use the same 5-in-7 conversion the dates do.
    """
    det_wd = float(deterministic_finish_hours) / HOURS_PER_DAY

    def _date(wd: float) -> str:
        return _isoformat_date(_working_days_to_calendar_date(project_start, wd))

    status_wd = (period_end_date - project_start).days / CALENDAR_DAYS_PER_WORKING_DAY

    def _from_status(p: int) -> int:
        return int(round(float(np.percentile(project_finish_hours, p)) / HOURS_PER_DAY
                         - status_wd))

    groups = []
    for g in views["groups"]:
        groups.append({
            **{k: v for k, v in g.items() if k not in ("sections", "risks")},
            "p50_finish": _date(det_wd + g["p50_delay_working_days"]),
            "p90_finish": _date(det_wd + g["p90_delay_working_days"]),
            "sections": [{**s, "start_date": _date(s["start_working_days"]),
                          "finish_date": _date(s["finish_working_days"])}
                         for s in g["sections"]],
            "risks": [{**r, "bites_date": (_date(r["bites_at_working_days"])
                                           if r["bites_at_working_days"] is not None else None)}
                      for r in g["risks"]],
        })
    return {
        "basis": views["basis"],
        "iterations": views["iterations"],
        "reproduced": views["reproduced"],
        "status_date": _isoformat_date(period_end_date),
        "planned_finish": _date(det_wd),
        "chance_on_plan": views["chance_on_plan"],
        "p50_finish": _date(float(np.percentile(project_finish_hours, 50)) / HOURS_PER_DAY),
        "p80_finish": _date(float(np.percentile(project_finish_hours, 80)) / HOURS_PER_DAY),
        "p50_working_days_from_status": _from_status(50),
        "p80_working_days_from_status": _from_status(80),
        "p50_delay_working_days": views["p50_delay_working_days"],
        "p80_delay_working_days": views["p80_delay_working_days"],
        "deterministic_path_sections": list(views["deterministic_path_sections"]),
        "groups": groups,
        "other_share": views["other_share"],
        "other_count": views["other_count"],
        "top_n": views["top_n"],
        "share_floor": views["share_floor"],
        "path_section_share_floor": views["path_section_share_floor"],
        "waterfall": views["waterfall"],
        "sandbox_file": sandbox_file,
    }


def _validate_critical_path(cp: dict[str, Any]) -> None:
    """1.8 rules: shares are fractions, groups ranked, the waterfall telescopes."""
    shares = [g["share"] for g in cp["groups"]]
    if shares != sorted(shares, reverse=True):
        raise JsonWriterError("critical_path.groups not sorted by share desc")
    if not all(0.0 <= v <= 1.0 for v in [*shares, cp["other_share"], cp["chance_on_plan"]]):
        raise JsonWriterError("critical_path: a share outside [0, 1]")
    if sum(shares) + cp["other_share"] > 1.0 + 1e-3:
        raise JsonWriterError("critical_path: group shares sum past 1")
    wf = cp["waterfall"]
    total = wf[f"p{wf['p_level']}_delay_working_days"]
    steps = sum(s["working_days"] for s in wf["steps"])
    # Each step is rounded to 0.01 d, so the sum may drift by half a hundredth per step.
    if abs(steps - total) > 0.005 * max(1, len(wf["steps"])) + 1e-9:
        raise JsonWriterError(
            f"critical_path.waterfall steps sum to {steps:.2f}, not the P{wf['p_level']} "
            f"delay {total:.2f}")


def _build_audit(
    *,
    config: dict[str, Any],
    methodology_notes: list[dict[str, Any]],
    stage_brief: str,
) -> dict[str, Any]:
    return {
        "config": config,
        "calibration_gates": [],  # Populated by future briefs; v1 emits empty
        # AM08: append the disclosed delta-attribution presentation threshold.
        "methodology_notes": list(methodology_notes) + [_DELTA_ATTRIBUTION_NOTE],
        "stage_brief": stage_brief,
        "reviewer": None,
        "reviewer_approved_date": None,
    }


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

# Date-only ISO format (YYYY-MM-DD) for all date fields in the contract.
# Datetime fields like engine_run_date are validated separately via a
# slightly looser ISO 8601 regex that allows the T...Z suffix.
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ISO_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z?$")

# Field names whose value is an ISO 8601 datetime (not a date).
_DATETIME_FIELD_NAMES = frozenset({"engine_run_date"})


def _walk_assert_dates(obj: Any, path: str = "") -> None:
    """Walk the JSON; assert any date-like string is well-formed ISO.

    Date-only fields must match YYYY-MM-DD. Datetime fields named in
    ``_DATETIME_FIELD_NAMES`` must match ISO 8601 with a T separator
    and optional Z suffix.
    """
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str) and any(
                k.endswith(suffix) for suffix in ("_finish", "_date", "_start", "_end")
            ) and "behind" not in k and "delta" not in k:
                if k in _DATETIME_FIELD_NAMES:
                    if not _ISO_DATETIME_RE.match(v):
                        raise JsonWriterError(
                            f"Validation rule 1: {path}.{k} = {v!r} is not "
                            f"ISO 8601 datetime"
                        )
                elif not _ISO_DATE_RE.match(v):
                    raise JsonWriterError(
                        f"Validation rule 1: {path}.{k} = {v!r} is not "
                        f"YYYY-MM-DD ISO format"
                    )
            _walk_assert_dates(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _walk_assert_dates(v, f"{path}[{i}]")


def _validate(doc: dict[str, Any]) -> None:
    """Apply Doc 3 v2.2 §"Validation requirements" rules 1-11."""
    # Rule 1: ISO dates
    _walk_assert_dates(doc)

    # Rule 2: probabilities 0-1
    for r in doc.get("risks", []):
        p = r.get("probability")
        if p is not None and not (0.0 <= p <= 1.0):
            raise JsonWriterError(
                f"Validation rule 2: risk {r.get('risk_id')} probability "
                f"{p} not in [0, 1]"
            )

    # Rule 4: risks sorted by days_at_risk_p80 desc
    risks = doc.get("risks", [])
    if risks:
        days = [r["days_at_risk_p80"] for r in risks]
        if days != sorted(days, reverse=True):
            raise JsonWriterError(
                "Validation rule 4: risks not sorted by days_at_risk_p80 desc"
            )

    # Rule 5: mitigations sorted by days_saved_p80 desc
    mits = doc.get("mitigations", [])
    if mits:
        ds = [m["days_saved_p80"] for m in mits]
        if ds != sorted(ds, reverse=True):
            raise JsonWriterError(
                "Validation rule 5: mitigations not sorted by days_saved_p80 desc"
            )

    # Rule 6: activities.items sorted by criticality_index desc
    items = doc.get("activities", {}).get("items", [])
    if items:
        cs = [i["criticality_index"] for i in items]
        if cs != sorted(cs, reverse=True):
            raise JsonWriterError(
                "Validation rule 6: activities.items not sorted by "
                "criticality_index desc"
            )

    # Rule 7: engine_run_hash uuid-like
    h = doc.get("meta", {}).get("engine_run_hash", "")
    try:
        uuid.UUID(h)
    except (ValueError, AttributeError):
        raise JsonWriterError(
            f"Validation rule 7: engine_run_hash {h!r} is not a UUID"
        ) from None

    # Rule 8: p_band_derivation_method
    method = doc.get("activities", {}).get("p_band_derivation_method")
    if method not in ("A", "B", "C"):
        raise JsonWriterError(
            f"Validation rule 8: p_band_derivation_method = {method!r} not in "
            f"{{A, B, C}}"
        )

    # Rule 9: methodology_notes present when method in B/C
    if method in ("B", "C"):
        notes = doc.get("audit", {}).get("methodology_notes", [])
        if not any(
            n.get("topic") == "per_activity_p_bands" and n.get("method") == method
            for n in notes
        ):
            raise JsonWriterError(
                f"Validation rule 9: methodology_notes missing required entry "
                f"for topic='per_activity_p_bands' method={method!r}"
            )

    # Rules 10 & 11: per-item monotonicity + non-negativity
    for it in items:
        for prefix in ("start", "finish"):
            p10 = it[f"p10_{prefix}_days"]
            p50 = it[f"p50_{prefix}_days"]
            p90 = it[f"p90_{prefix}_days"]
            if not (p10 <= p50 <= p90):
                raise JsonWriterError(
                    f"Validation rule 10: activity {it['activity_id']} "
                    f"{prefix} P-band not monotonic: P10={p10} P50={p50} P90={p90}"
                )
            for v in (p10, p50, p90):
                if v < 0:
                    raise JsonWriterError(
                        f"Validation rule 11: activity {it['activity_id']} "
                        f"{prefix} {v} is negative"
                    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def period_json_filename(period_end_date: _dt.date) -> str:
    return f"period_{period_end_date.strftime('%Y%m%d')}.json"


def sandbox_json_filename(period_end_date: _dt.date) -> str:
    """CPVIEW-01 A4: the what-if sandbox's side file. Never a ``period_*`` name, so no reader of
    the certified record (trend, delta, bridge, publish) can pick it up."""
    return f"sandbox_{period_end_date.strftime('%Y%m%d')}.json"


def write_sandbox_json(sandbox: dict[str, Any], output_dir: Path,
                       period_end_date: _dt.date) -> Path:
    """Write the sandbox sample compactly, LF-only like the period JSON (JSONEOL-01)."""
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / sandbox_json_filename(period_end_date)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(sandbox, fh, separators=(",", ":"), ensure_ascii=False)
    return path


def previous_period_json(output_dir: Path, period_end_date: _dt.date) -> Path | None:
    """The latest period file in ``output_dir`` dated before this one: the delta's and the
    bridge's "last period", found the same way for both."""
    this = period_json_filename(period_end_date)
    prior = sorted(p for p in Path(output_dir).glob("period_*.json") if p.name < this)
    return prior[-1] if prior else None


def write_period_json(
    *,
    conditional_result: ConditionalRunResult,
    am_metrics: AMMetrics,
    workbook_data: WorkbookData,
    risk_drivers: dict[str, RiskDriver],
    project_start: _dt.date,
    deterministic_finish_hours: float,
    workbook_filename: str,
    xer_filename: str,
    output_dir: Path,
    period_end_date: _dt.date,
    previous_period_end_date: _dt.date | None,
    engine_run_date: _dt.datetime,
    register_version: str = "register",
    project_key: str | None = None,
    project_display_name: str | None = None,
    iterations: int | None = None,
    seed: int | None = None,
    seed_source: str | None = None,
    p_band_method: str = "B",
    top_n: int = 10,
    ci_threshold: float = 0.05,
    stage_brief: str = "Period status run",
    engine_provenance: dict[str, Any] | None = None,
    integrated_result: Any | None = None,
    integrated_unavailable_reason: str | None = None,
    critical_path_views: dict[str, Any] | None = None,
    sandbox_file: str | None = None,
) -> Path:
    """Compose, validate, and write the period JSON.

    Returns the path of the written file (``data/period_YYYYMMDD.json``).
    """
    schedule_result = conditional_result.schedule_result
    iters = iterations or schedule_result.n_iter
    sd = require_seed(seed if seed is not None else schedule_result.seed_used,
                      where="src.am.json_writer.write_period_json")

    meta = _build_meta(
        workbook_data=workbook_data,
        workbook_filename=workbook_filename,
        xer_filename=xer_filename,
        register_version=register_version,
        iterations=iters,
        seed=sd,
        seed_source=seed_source,
        period_end_date=period_end_date,
        previous_period_end_date=previous_period_end_date,
        project_key=project_key,
        engine_run_date=engine_run_date,
        project_display_name=project_display_name,
        engine_provenance=engine_provenance,
    )
    headline = _build_headline(
        project_finish_hours=schedule_result.project_finish_hours,
        project_start=project_start,
        deterministic_finish_hours=deterministic_finish_hours,
        workbook_data=workbook_data,
    )

    baseline_p80_hours = float(
        np.percentile(schedule_result.project_finish_hours, 80)
    )
    baseline_p80_days = baseline_p80_hours / HOURS_PER_DAY

    loo = getattr(integrated_result, "leave_one_out", None) if integrated_result else None
    p80_dollars = (round(float(np.percentile(integrated_result.integrated_dollars_array, 80)), 2)
                   if integrated_result is not None else None)
    risks = _build_risks(
        pinned_states=conditional_result.pinned_states,
        risk_drivers=risk_drivers,
        workbook_data=workbook_data,
        am_metrics=am_metrics,
        project_finish_p80_days=baseline_p80_days,
        leave_one_out=loo,
    )
    mitigations = _build_mitigations(
        workbook_data=workbook_data,
        am_metrics=am_metrics,
        project_start=project_start,
        baseline_p80_hours=baseline_p80_hours,
        leave_one_out=loo,
    )
    activities = _build_activities(
        am_metrics=am_metrics,
        p_band_method=p_band_method,
        top_n=top_n,
        ci_threshold=ci_threshold,
        schedule_result=schedule_result,
        risk_drivers=risk_drivers,
    )
    distribution = _build_distribution(
        project_finish_hours=schedule_result.project_finish_hours,
        project_start=project_start,
        deterministic_finish_hours=deterministic_finish_hours,
    )

    # Find previous-period JSON for delta.
    output_dir.mkdir(parents=True, exist_ok=True)
    period_path = output_dir / period_json_filename(period_end_date)
    previous_period_path = previous_period_json(output_dir, period_end_date)

    delta = _build_delta(
        headline=headline,
        current_risks=risks,
        previous_period_path=previous_period_path,
        current_p80_dollars=p80_dollars,
    )
    trend = _build_trend(
        data_dir=output_dir,
        current_p80=headline["p80_finish"],
        current_period_end=meta["period_end_date"],
        current_p80_dollars=p80_dollars,
    )

    audit = _build_audit(
        config={
            "engine": "SRA Stage 3 CPM-replay",
            "iterations": iters,
            "sampling_method": "Joint severity uniforms (cost + schedule)",
            # True of BOTH arms since stage 7 part B: the integrated cost arm consumes
            # the schedule run's own severity uniforms. Before the part B review it was
            # stamped beside a cost arm that drew independently, which made this line an
            # attestation to something the artefact did not do.
            "seed": sd,
            "cp_rule": "Option Z Hybrid",
            "p_level_reporting": 80,
            "cl_mode": "Mode-conditioned" if conditional_result.config_summary.get(
                "criticality_measurement_mode") in ("mode_conditioned", "both")
                else "Mode-independent",
        },
        methodology_notes=am_metrics.methodology_notes,
        stage_brief=stage_brief,
    )

    doc = {
        "schema_version": SCHEMA_VERSION,
        "meta": meta,
        "headline": headline,
        "trend": trend,
        "risks": risks,
        "mitigations": mitigations,
        "activities": activities,
        "distribution": distribution,
        "delta": delta,
        "audit": audit,
    }

    # Contract 1.4, decision C2: OPTIONAL, so absence is valid rather than malformed. When
    # the arm could not run, the reason is recorded in `audit` rather than the block being
    # silently missing - absent-and-unexplained is the state this repository keeps finding
    # and calling a defect.
    if integrated_result is not None:
        doc["integrated"] = _build_integrated(integrated_result, project_start)
        doc["contingency"] = _build_contingency(
            integrated_result, doc["integrated"]["p80_dollars"],
            workbook_data=workbook_data, period_end_date=period_end_date)
        if doc["contingency"]["illustrative"]:
            meta["contingency_illustrative"] = True
    elif integrated_unavailable_reason:
        audit["integrated_unavailable"] = integrated_unavailable_reason

    # Contract 1.8 (CPVIEW-01): optional, like `integrated`.
    if critical_path_views is not None:
        doc["critical_path"] = _build_critical_path(
            critical_path_views,
            project_finish_hours=schedule_result.project_finish_hours,
            project_start=project_start,
            deterministic_finish_hours=deterministic_finish_hours,
            period_end_date=period_end_date,
            sandbox_file=sandbox_file,
        )
        _validate_critical_path(doc["critical_path"])

    _validate(doc)

    # JSONEOL-01: pin the served bytes to LF. Without an explicit newline
    # Python translates to os.linesep, so the same document is CRLF on the XPS
    # and LF on the Mac - the machine-dependence PROVCRLF01 removed from the
    # input digests, left standing on the output.
    with period_path.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
    logger.info("Wrote %s (%d bytes)", period_path, period_path.stat().st_size)
    return period_path
