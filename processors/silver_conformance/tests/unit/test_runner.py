import copy

from silver_conformance import canon, runner
from silver_conformance.cases import Case, ValueAllowance, job


def _noop(bdir: str, i: int) -> None:
    pass


def _doc(rows, schema=(("id", "int32"), ("f", "decimal128(5, 2)"))):
    hashed = [{**r, "_record_hash": canon.record_hash([r.get("id"), r.get("f")])} for r in rows]
    return {
        "case": "c",
        "runs": [{"exit_code": 0, "result": {"status": "ok", "rows_out": len(rows)}}],
        "silver": {
            "schema": [[n, t, True] for n, t in schema] + [["_record_hash", "string", True]],
            "partition_by": [],
            "rows": sorted(hashed, key=canon.row_key),
        },
        "quarantine": None,
    }


CASE = Case(
    "c",
    "d",
    _noop,
    (job(audit={"record_hash": True}),),
    allowances=(ValueAllowance("spark", "silver", "f", "1.00", "1.01", (("id", "1"),)),),
)


def test_identical_documents_pass() -> None:
    d = _doc([{"id": "1", "f": "1.00"}, {"id": "2", "f": None}])
    assert runner.check(CASE, "duckdb", d, copy.deepcopy(d)) == ([], [])


def test_row_difference_reported() -> None:
    g = _doc([{"id": "1", "f": "1.00"}, {"id": "2", "f": "2.00"}])
    a = _doc([{"id": "1", "f": "1.00"}, {"id": "2", "f": "2.01"}])
    problems, _ = runner.check(CASE, "duckdb", a, g)
    assert any("missing row" in p and "2.00" in p for p in problems)
    assert any("unexpected row" in p and "2.01" in p for p in problems)


def test_multiplicity_matters() -> None:
    g = _doc([{"id": "1", "f": "1.00"}, {"id": "1", "f": "1.00"}])
    a = _doc([{"id": "1", "f": "1.00"}])
    a["runs"] = g["runs"]
    assert runner.check(CASE, "duckdb", a, g)[0]


def test_allowance_is_narrow() -> None:
    g = _doc([{"id": "1", "f": "1.00"}, {"id": "2", "f": "1.00"}])
    spark = _doc([{"id": "1", "f": "1.01"}, {"id": "2", "f": "1.00"}])
    problems, notes = runner.check(CASE, "spark", spark, g)
    assert problems == [] and len(notes) == 1
    assert runner.check(CASE, "rust", spark, g)[0], "same value on another engine"
    other_row = _doc([{"id": "1", "f": "1.00"}, {"id": "2", "f": "1.01"}])
    assert runner.check(CASE, "spark", other_row, g)[0], "same engine, row outside `where`"
    other_value = _doc([{"id": "1", "f": "1.02"}, {"id": "2", "f": "1.00"}])
    assert runner.check(CASE, "spark", other_value, g)[0], "a value the allowance does not name"


def test_allowance_still_requires_a_correct_hash() -> None:
    g = _doc([{"id": "1", "f": "1.00"}])
    spark = _doc([{"id": "1", "f": "1.01"}])
    hash_of_golden_value = g["silver"]["rows"][0]["_record_hash"]
    spark["silver"]["rows"][0]["_record_hash"] = hash_of_golden_value
    problems, _ = runner.check(CASE, "spark", spark, g)
    assert any("is not the hash" in p for p in problems)


def test_hash_columns() -> None:
    ds = {
        "schema": [["a", "x", True], ["_source", "s", True], ["_record_hash", "s", True]],
        "partition_by": [],
    }
    assert runner.hash_columns(CASE, ds, "silver") == ["a"]
    q = {"schema": [*ds["schema"], ["_rejection_reason", "s", True]], "partition_by": []}
    assert runner.hash_columns(CASE, q, "quarantine") == ["a"]
    part = {**ds, "partition_by": ["p"]}
    assert runner.hash_columns(CASE, part, "silver") is None
    explicit = Case("e", "d", _noop, (job(audit={"record_hash": True, "record_hash_columns": ["b", "a"]}),))
    assert runner.hash_columns(explicit, part, "silver") == ["b", "a"]
    nohash = Case("n", "d", _noop, (job(),))
    assert runner.hash_columns(nohash, ds, "silver") is None


def test_spec_hashes_rewrites_wrong_hashes() -> None:
    d = _doc([{"id": "1", "f": "1.00"}])
    want = d["silver"]["rows"][0]["_record_hash"]
    d["silver"]["rows"][0]["_record_hash"] = "bad"
    assert runner.check_hashes(CASE, d)
    rehashed = runner.spec_hashes(CASE, d)
    assert rehashed["silver"]["rows"][0]["_record_hash"] == want


def test_substitute_and_prepare_job() -> None:
    paths = {"bronze": "/b", "silver": "/s", "quarantine": "/q"}
    j = runner.prepare_job(
        {
            "source": {"path": "@B"},
            "quality": {"quarantine": {"path": "@Q"}},
            "transform": {"null_values": ["@B x"]},
        },
        paths,
    )
    assert j["source"]["path"] == "/b" and j["quality"]["quarantine"]["path"] == "/q"
    assert j["transform"]["null_values"] == ["@B x"]  # only whole strings are placeholders
    assert "spark" in j["engine_options"]


def test_diff_lists_and_keys() -> None:
    assert runner.diff({"a": [1, 2]}, {"a": [1, 3]}) == [".a[1]: golden 2 != actual 3"]
    assert runner.diff({"a": 1}, {"b": 1}) == [".a: missing (golden 1)", ".b: unexpected 1"]
    assert runner.diff([1], [1, 2]) == [": golden [1] != actual [1, 2]"]
