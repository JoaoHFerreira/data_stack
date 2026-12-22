"""Every case on every selected engine (ENGINES=duckdb,spark,rust), compared with golden/."""

from __future__ import annotations

import pytest

from silver_conformance import engines
from silver_conformance.cases import CASES, Case
from silver_conformance.runner import check, load_golden, run_case

pytestmark = pytest.mark.integration

_RESOLVED: dict[str, tuple[engines.Engine | None, str]] = {}


def _engine(name: str) -> engines.Engine:
    if name not in _RESOLVED:
        _RESOLVED[name] = engines.resolve(name)
    eng, why = _RESOLVED[name]
    if eng is None:
        if engines.required():
            pytest.fail(f"engine {name} was requested but is missing: {why}", pytrace=False)
        pytest.skip(f"engine {name} skipped: {why}")
    return eng


def _params() -> list[object]:
    out: list[object] = []
    for name in engines.selected():
        for case in CASES:
            marks = []
            if name in case.xfail:
                marks.append(pytest.mark.xfail(reason=case.xfail[name], strict=True))
            out.append(pytest.param(name, case, id=f"{name}-{case.name}", marks=marks))
    return out


@pytest.mark.parametrize(("engine", "case"), _params())
def test_case(engine: str, case: Case) -> None:
    eng = _engine(engine)
    golden = load_golden(case, engine)
    assert golden is not None, f"no golden file for {case.name} ({engine}): make golden CASES={case.name}"
    doc = run_case(case, eng)
    problems, _notes = check(case, engine, doc, golden)
    tail = "".join(
        f"\n--- stderr of run {i}:\n{r['stderr_tail']}"
        for i, r in enumerate(doc["runs"])
        if "stderr_tail" in r
    )
    assert not problems, f"{engine} differs from golden/{case.name}:\n  " + "\n  ".join(problems) + tail
