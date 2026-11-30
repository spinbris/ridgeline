"""CPVIEW-01 stage A: the critical path views are a replay of the run, or nothing.

A1: the fire uniforms are exposed without moving a draw. A2-A4: the driving-path groups, the
sequential-removal waterfall and the sandbox sample are computed on a replay that must equal the
run iteration by iteration. Engine runs at small n, so the module is ``slow`` (TESTLANE-00).
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from tests.input_skips import skip_missing

pytestmark = pytest.mark.slow

REPO = Path(__file__).resolve().parents[1]
WORKBOOK = REPO / "status_periods" / "wind_period_01.xlsx"
N = 1500


# --- A1: uniforms, pure addition ----------------------------------------------------------------

@pytest.mark.unit
def test_draw_fire_matrix_is_exactly_the_uniforms_below_probability():
    from types import SimpleNamespace

    from src.qra_core import draw_fire_matrix, draw_fire_uniforms

    risks = [SimpleNamespace(risk_id=f"R-{i}", probability=p, correlation_group="CG1")
             for i, p in enumerate((0.1, 0.35, 0.5, 0.9))]
    fired = draw_fire_matrix(4000, risks, {"CG1": 0.3}, np.random.default_rng(7))
    u = draw_fire_uniforms(4000, risks, {"CG1": 0.3}, np.random.default_rng(7))
    assert np.array_equal(fired, u < np.array([0.1, 0.35, 0.5, 0.9]))


@pytest.mark.unit
def test_the_sandbox_stream_is_none_of_the_runs_streams():
    from src.rng_streams import (LAYER1_STREAM, SANDBOX_STREAM, SEVERITY_STREAM,
                                 fire_generator, sandbox_generator, severity_generator)

    assert SANDBOX_STREAM not in (0, SEVERITY_STREAM, LAYER1_STREAM)
    a = sandbox_generator(42).random(8)
    assert not np.array_equal(a, fire_generator(42).random(8))
    assert not np.array_equal(a, severity_generator(42).random(8))


# --- the run the rest replays -------------------------------------------------------------------

@pytest.fixture(scope="module")
def wind():
    if not WORKBOOK.is_file():
        skip_missing(WORKBOOK, detail="run scripts/build_wind_am_periods.py")
    from src.am.conditional_runner import ConditionalRunInputs, run_conditional_mc
    from src.am.integrated_period import run_integrated_period
    from src.am.project_binding import resolve_project_inputs
    from src.am.run_period import _deterministic_ef_per_activity
    from src.am.workbook_reader import read_workbook
    from src.sra.cpm.xer_reader import parse_xer

    p = resolve_project_inputs("synthetic_wind")
    wb = read_workbook(WORKBOOK, register_path=p.register_path)
    cond = run_conditional_mc(ConditionalRunInputs(
        workbook_data=wb, register_path=p.register_path, xer_path=p.xer_path,
        strawman_path=p.strawman_path, n_iter=N, seed=42,
        criticality_measurement_mode="both", project="synthetic_wind"))
    hpd = float(cond.schedule_graph.project_default_calendar.working_hours_per_day)
    det_days = max(_deterministic_ef_per_activity(cond.schedule_graph).values()) / hpd
    integ = run_integrated_period(
        register_path=p.register_path, xer_path=p.xer_path, strawman_path=p.strawman_path,
        project_finish_days=np.asarray(cond.schedule_result.project_finish_days, dtype=float),
        deterministic_finish_days=det_days, pinned_states=cond.pinned_states,
        severity_uniforms_by_risk_id=cond.severity_uniforms_by_risk_id,
        iterations=N, seed=42, project="synthetic_wind")
    return dict(p=p, cond=cond, det_days=det_days, integ=integ, xer=parse_xer(p.xer_path))


@pytest.fixture(scope="module")
def views(wind):
    from src.am.critical_path_views import build_critical_path_views

    return build_critical_path_views(wind["cond"], deterministic_finish_days=wind["det_days"],
                                     xer_tables=wind["xer"])


def test_the_period_uniforms_reproduce_the_period_fire_mask(wind):
    from src.am.conditional_runner import period_fire_uniforms

    cond, p = wind["cond"], wind["p"]
    from src.v5_register_reader import read_risks_v5
    priced, u = period_fire_uniforms(risks=read_risks_v5(p.register_path),
                                     pinned_states=cond.pinned_states,
                                     register_path=p.register_path, n_iter=N, seed=42)
    ids = [str(r.risk_id) for r in priced]
    probs = np.array([float(r.probability or 0.0) for r in priced])
    cols = [ids.index(rid) for rid in cond.pinned_drivers]
    assert np.array_equal((u < probs)[:, cols], cond.fire_mask)


def test_the_replay_is_the_run(views, wind):
    _, replay = views
    run = np.asarray(wind["cond"].schedule_result.project_finish_days)
    assert np.array_equal(replay.finish_days(), run.astype(replay.finish_days().dtype))


def test_a_replay_of_another_run_is_refused(views, wind):
    from src.am.critical_path_views import ReplayMismatch

    _, replay = views
    shifted = np.asarray(wind["cond"].schedule_result.project_finish_days).copy()
    shifted[N // 2] += 1.0
    with pytest.raises(ReplayMismatch):
        replay.check_reproduces(shifted)


def test_the_replay_agrees_with_the_engines_own_masked_replay(views, wind):
    """A mask the run never ran: the fast forward-only replay against run_schedule_mc's."""
    from src.am.conditional_runner import replay_schedule_days

    _, replay = views
    mask = wind["cond"].fire_mask.copy()
    mask[:, 0] = False
    mask[:, 3] = False
    ours = replay.delay_days(mask)
    theirs = replay_schedule_days(wind["cond"], mask, wind["det_days"])
    assert np.array_equal(ours, theirs)


def test_the_waterfall_telescopes_to_the_p80_delay(views):
    v, replay = views
    wf = v["waterfall"]
    total = float(np.percentile(replay.delay_days(), 80))
    assert wf["p80_delay_working_days"] == round(total, 2)
    assert abs(sum(s["working_days"] for s in wf["steps"]) - total) < 0.01 * len(wf["steps"])
    assert wf["steps"][-1]["p80_after_working_days"] == 0.0
    named = [s["risk_id"] for s in wf["steps"]] + wf["absorbed"]
    assert sorted(named) == sorted(replay.risk_ids)


def test_the_groups_are_named_by_the_schedule_not_by_code(views):
    from src.am.critical_path_views import ON_DETERMINISTIC_PATH

    v, replay = views
    names = set(v["deterministic_path_sections"])
    assert names, "the planned path names no WBS section"
    for g in v["groups"]:
        assert g["path"] == ON_DETERMINISTIC_PATH or g["leaves_deterministic_path"]
        assert g["driving_risk_id"] is None or g["driving_risk_id"] in replay.risk_ids
        assert {s["section"] for s in g["sections"]} <= names | {g["path"]}
        assert any(r["drives_group"] for r in g["risks"]) == (g["driving_risk_id"] is not None)
    shares = [g["share"] for g in v["groups"]]
    assert shares == sorted(shares, reverse=True)
    assert abs(sum(shares) + v["other_share"] - 1.0) < 1e-3


def test_the_sandbox_sample_reproduces_the_runs_draws(views, wind):
    from src.am.critical_path_views import build_sandbox

    _, replay = views
    sb = build_sandbox(replay, wind["cond"], register_path=wind["p"].register_path, seed=42,
                       integrated_result=wind["integ"], xer_tables=wind["xer"],
                       period={"period_end_date": "2026-02-28"}, n=600)
    assert sb["not_certified"] is True and sb["iterations"] == 600
    assert "cost_unavailable" not in sb
    for r in sb["risks"]:
        u = np.asarray(r["fire_u_millionths"]) / 1e6
        assert "".join("1" if f else "0" for f in u < r["probability"]) == r["fired"]
    fired = np.array([[c == "1" for c in r["fired"]] for r in sb["risks"]])
    cost = np.array([r["cost_when_fired"] for r in sb["risks"]])
    # Whole dollars per risk: the sum may differ by at most half a dollar per risk.
    assert np.abs((cost * fired).sum(axis=0) - np.asarray(sb["engine_event_cost_dollars"])).max() \
        <= 0.5 * len(sb["risks"]) + 1
    # The browser's forward pass must equal this on the sample (stage D parity test).
    assert len(sb["engine_delay_working_days"]) == 600


def test_the_road_project_groups_without_a_second_path():
    """Plan "owed at build": the grouping is generic, so a schedule with one path still groups."""
    from types import SimpleNamespace

    from src.am.critical_path_views import build_critical_path_views
    from src.am.project_binding import (activate_project, build_drivers_for_project,
                                        resolve_float_threshold_hours, resolve_project_inputs)
    from src.integrated.stage3_inputs import Stage3BindingConfig
    from src.rng_streams import kernel_generator
    from src.sra.cpm.cpm_simulation import ScheduleMCConfig, run_schedule_mc
    from src.sra.cpm.graph_builder import build_schedule_graph
    from src.sra.cpm.xer_reader import parse_xer
    from src.sra.methodology_defaults_reader import read_mode_multipliers

    p = resolve_project_inputs("synthetic_road")
    activate_project("synthetic_road")
    xer = parse_xer(p.xer_path)
    graph = build_schedule_graph(xer)
    drivers = build_drivers_for_project(
        project="synthetic_road",
        binding_cfg=Stage3BindingConfig(
            register_path=p.register_path, xer_path=p.xer_path, strawman_path=p.strawman_path,
            float_threshold_hours=resolve_float_threshold_hours("synthetic_road")),
        schedule_graph=graph, xer_tables=xer, strawman_path=p.strawman_path)
    n = 800
    rng = np.random.default_rng(3)
    sev = {rid: rng.random(n) for rid in drivers}
    fire = np.stack([rng.random(n) < d.probability for d in drivers.values()], axis=1)
    cfg = ScheduleMCConfig(n_iter=n, seed=3, apply_mode_multipliers=False,
                           mode_multipliers=read_mode_multipliers(p.register_path))
    res = run_schedule_mc(graph=graph, risk_drivers=drivers, config=cfg,
                          severity_uniforms=np.stack([sev[k] for k in drivers], axis=1),
                          rng=kernel_generator(3), criticality_measurement_mode="both",
                          fire_mask=fire)
    hpd = float(graph.project_default_calendar.working_hours_per_day)
    from src.am.run_period import _deterministic_ef_per_activity

    det = max(_deterministic_ef_per_activity(graph).values()) / hpd
    cond = SimpleNamespace(
        schedule_graph=graph, schedule_mc_config=cfg, pinned_drivers=drivers,
        severity_uniforms_by_risk_id=sev, fire_mask=fire, schedule_result=res,
        config_summary={"criticality_measurement_mode": "both"})
    v, _ = build_critical_path_views(cond, deterministic_finish_days=det, xer_tables=xer)
    assert v["reproduced"] and v["groups"]
    assert abs(sum(g["share"] for g in v["groups"]) + v["other_share"] - 1.0) < 1e-3
