"""CPVIEW-01 stage D: regenerate the what-if page's sandbox test fixture. Never hand-edit it.

Re-runs the wind period at the period golden's own settings (`tests/test_7a_period_json_golden.py`
GOLDEN_RUN), so the sample is drawn from the same run the app's golden period describes, then keeps
every ``--every``-th sample iteration so the committed file stays small. A row-subsample of a
sandbox is still a sandbox: each kept iteration keeps all of its own draws and its own engine delay,
so the browser parity test (forward pass == engine delay, iteration by iteration) means the same.

    python scripts/make_sandbox_fixture.py            # writes tests/fixtures/cpview01/sandbox_wind.json
    python scripts/make_sandbox_fixture.py --reformat # rewrites the committed sample's layout only

The file is written with a space after every comma. Written compactly, two neighbouring numbers
read as one comma-grouped figure ("...512,345..." holds "12,345"), and the client gate's VALUE limb
matches every grouped form of a confidential figure, so a random draw pair could turn the gate red.

Record the byte change in the commit message when it moves.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "tests" / "fixtures" / "cpview01" / "sandbox_wind.json"
GOLDEN_TEST = REPO / "tests" / "test_7a_period_json_golden.py"


def _golden_run() -> dict:
    spec = importlib.util.spec_from_file_location("golden7a", GOLDEN_TEST)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return dict(mod.GOLDEN_RUN), mod.WORKBOOK


def subsample(sandbox: dict, every: int, offset: int = 0) -> dict:
    """Keep iterations offset, offset+every, ... of every per-iteration array in the sandbox."""
    n = int(sandbox["iterations"])
    keep = list(range(offset, n, every))

    def pick(seq):
        return [seq[i] for i in keep]

    out = dict(sandbox)
    out["iterations"] = len(keep)
    out["engine_delay_working_days"] = pick(sandbox["engine_delay_working_days"])
    if "engine_event_cost_dollars" in sandbox:
        out["engine_event_cost_dollars"] = pick(sandbox["engine_event_cost_dollars"])
    out.pop("engine_p80_delay_working_days", None)  # a figure of the full sample, not this one
    risks = []
    for r in sandbox["risks"]:
        e = dict(r)
        e["fire_u_millionths"] = pick(r["fire_u_millionths"])
        e["fired"] = "".join(r["fired"][i] for i in keep)
        e["severity_u_millionths"] = pick(r["severity_u_millionths"])
        e["cost_when_fired"] = pick(r["cost_when_fired"])
        if "schedule" in r:
            e["schedule"] = dict(r["schedule"])
            e["schedule"]["hours_when_fired"] = [pick(h) for h in r["schedule"]["hours_when_fired"]]
        risks.append(e)
    out["risks"] = risks
    out["fixture"] = (f"every {every}th iteration from iteration {offset} of the period golden's "
                      "sandbox sample")
    return out


def _write(sample: dict) -> None:
    # ", " not ",": see the module docstring (a compact layout fuses neighbouring numbers).
    OUT.write_text(json.dumps(sample, separators=(", ", ":")) + "\n", encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--every", type=int, default=25)
    # 25 and 0: about 11,000 whole-dollar costs (every 5th iteration) always held some
    # confidential five-digit figure's digits by chance, three draws out of three, and the client
    # gate's VALUE limb is right to refuse a coincidence it cannot tell from a leak. The public
    # snapshot carries no allowlist, so the fix is a smaller sample, checked by CI's gate.
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--reformat", action="store_true",
                    help="rewrite the committed sample in this layout without re-running the period")
    args = ap.parse_args(argv)
    if args.reformat:
        before = OUT.stat().st_size
        _write(json.loads(OUT.read_text(encoding="utf-8")))
        print(f"reformatted {OUT.relative_to(REPO).as_posix()}: {before} -> {OUT.stat().st_size} bytes")
        return 0
    sys.path.insert(0, str(REPO))
    from src.am.run_period import run_period

    run, workbook = _golden_run()
    with tempfile.TemporaryDirectory() as tmp:
        period = Path(run_period(workbook_path=workbook, output_dir=Path(tmp), allow_dirty=True,
                                 **run))
        sandbox_path = period.with_name(period.name.replace("period_", "sandbox_"))
        sandbox = json.loads(sandbox_path.read_text(encoding="utf-8"))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    before = OUT.stat().st_size if OUT.exists() else 0
    _write(subsample(sandbox, args.every, args.offset))
    print(f"wrote {OUT.relative_to(REPO).as_posix()}: {before} -> {OUT.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
