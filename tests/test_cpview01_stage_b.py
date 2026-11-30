"""CPVIEW-01 stage B: the report's Hulett table is a replay of the report's own Stage 3 run.

The report has no period run, so its sequential-removal table and late-path groups are computed on
the deliverable's Stage 3 run. They must reproduce it, telescope to its own P80 finish delay, and
be withheld (not raised) when the replay does not reproduce. Engine run at small n: ``slow``.
"""
from __future__ import annotations

import dataclasses

import numpy as np
import pytest

pytestmark = pytest.mark.slow

N = "1500"


@pytest.fixture(scope="module")
def engines():
    from src.final.deliverable import resolve_inputs, run_engines

    env = {
        "QRA_PROJECT": "synthetic_wind", "SR9_ITERATIONS": N, "SR9_SEED": "42",
        "REGISTER_FILE": "tests/fixtures/synthetic_wind/wind_register.xlsx",
        "STRAWMAN_FILE": "tests/fixtures/synthetic_wind/wind_register.xlsx",
        "P6_FILE": "tests/fixtures/synthetic_wind/wind_schedule.xer",
    }
    return run_engines(resolve_inputs(env))


def test_the_report_waterfall_telescopes_to_the_runs_own_p80_delay(engines):
    cp = engines.stage3_beta_result["critical_path"]
    assert cp["reproduced"] is True and cp["basis"] == "event_only"
    r = engines.stage3_result
    baseline = float(r.config_summary["deterministic_baseline_days"])
    finish = np.asarray(r.schedule_result.project_finish_days, dtype=float)
    p80 = float(np.percentile(np.maximum(finish - baseline, 0.0), 80))
    wf = cp["waterfall"]
    assert wf["p80_delay_working_days"] == round(p80, 2)
    assert abs(sum(s["working_days"] for s in wf["steps"]) - p80) < 0.01 * len(wf["steps"])
    named = [s["risk_id"] for s in wf["steps"]] + wf["absorbed"]
    assert sorted(named) == sorted(r.risk_drivers)


def test_the_report_groups_are_named_by_the_schedule(engines):
    from src.am.critical_path_views import ON_DETERMINISTIC_PATH, wbs_sections

    cp = engines.stage3_beta_result["critical_path"]
    names = set(wbs_sections(engines.stage3_result.xer_tables).values())
    for g in cp["groups"]:
        assert g["path"] == ON_DETERMINISTIC_PATH or g["path"] in names


def test_a_replay_of_another_run_is_withheld_not_raised(engines):
    from src.am.critical_path_views import build_report_critical_path_views

    r = engines.stage3_result
    finish = np.asarray(r.schedule_result.project_finish_days).copy()
    finish[len(finish) // 2] += 1.0
    other = dataclasses.replace(
        r, schedule_result=dataclasses.replace(r.schedule_result, project_finish_days=finish))
    out = build_report_critical_path_views(other, engines.stage3_config.schedule_mc_config)
    assert out["reproduced"] is False and "does not reproduce" in out["withheld"]
