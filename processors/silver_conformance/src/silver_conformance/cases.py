"""The conformance cases: bronze fixtures (built with pyarrow, so the input is byte-identical for
every engine), the job(s) run on them, and the narrow allowances for documented engine differences.

Job paths use placeholders: `@B` bronze, `@S` silver target, `@Q` quarantine, `@R` results, `@L` run log.
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

UTC = dt.UTC
T0 = dt.datetime(2026, 12, 19, 10, tzinfo=UTC)

Setup = Callable[[str, int], None]


@dataclass(frozen=True)
class ValueAllowance:
    """A documented engine difference, as narrow as possible: on `engine`, in `table` (silver or
    quarantine), column `column` may hold `allowed` where the golden file has `golden`, only in
    rows whose `where` columns have the given (golden) values. `_record_hash` of such a row must
    be the hash of the engine's own values (checked), and is then compared as if the value were
    the golden one. `spec` names the SILVER_JOB_SPEC.md section that documents the difference."""

    engine: str
    table: str
    column: str
    golden: str
    allowed: str
    where: tuple[tuple[str, str | None], ...] = ()
    spec: str = "Engine differences"

    def matches(self, row: dict[str, str | None]) -> bool:
        return row.get(self.column) == self.allowed and all(row.get(k) == v for k, v in self.where)

    def note(self) -> str:
        return (
            f"allowance ({self.spec}): {self.table}.{self.column} {self.allowed} "
            f"accepted for golden {self.golden}"
        )


@dataclass(frozen=True)
class Case:
    name: str
    description: str
    setup: Setup
    jobs: tuple[dict[str, Any], ...]  # one job per run, in order, on the same lake
    allowances: tuple[ValueAllowance, ...] = ()
    xfail: dict[str, str] = field(default_factory=dict)  # engine -> reason (a real divergence)
    # engine -> reason: a documented difference too wide for a value allowance (e.g. which rows a
    # regex keeps); that engine is compared with its own golden file `<case>.<engine>.json`.
    engine_golden: dict[str, str] = field(default_factory=dict)
    hash_columns: tuple[str, ...] | None = None  # for the hash self-check when partitioned
    run_log_is_writable: bool = True

    @property
    def keeps_results(self) -> bool:
        return any("results" in j.get("quality", {}) for j in self.jobs)


def write(bdir: str, table: pa.Table, name: str = "part-00000-a.parquet") -> None:
    path = os.path.join(bdir, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    pq.write_table(table, path)


def fresh(bdir: str) -> None:
    """Every run starts from a new bronze (the target and quarantine are kept between runs)."""
    shutil.rmtree(bdir, ignore_errors=True)
    os.makedirs(bdir)


def lineage(n: int, stamps: list[dt.datetime] | None = None) -> dict[str, pa.Array]:
    return {
        "_ingested_at": pa.array(stamps or [T0] * n, pa.timestamp("us", tz="UTC")),
        "_source": pa.array(["src"] * n, pa.string()),
    }


def decimals(texts: list[str | None], typ: pa.DataType) -> pa.Array:
    return pa.array([Decimal(t) if t else None for t in texts], typ)


def job(**parts: Any) -> dict[str, Any]:
    j: dict[str, Any] = {"version": 1, "source": {"path": "@B"}, "target": {"path": "@S"}}
    for k, v in parts.items():
        if k in ("source", "target"):
            j[k] = {**j[k], **v}
        else:
            j[k] = v
    return j


def types_fixture(bdir: str, i: int) -> None:
    """Every passthrough type, with edge values, in two hive partitions (one NULL)."""
    fresh(bdir)
    n = 8
    widest_decimal = Decimal("9" * 30 + ".12345678")
    t = pa.table(
        {
            "i8": pa.array([1, -2, None, 4, 5, 6, 7, -128], pa.int8()),
            "i16": pa.array([1, -2, None, 32767, 5, 6, 7, -32768], pa.int16()),
            "i32": pa.array([1, -2, None, 2147483647, 5, 6, 7, -2147483648], pa.int32()),
            "i64": pa.array([1, -2, None, 2**63 - 1, 5, 6, 7, -(2**63)], pa.int64()),
            "f": pa.array(
                [0.1, -0.0, float("nan"), float("inf"), 2.2250738585072014e-308, 1e300, None, 1.0 / 3],
                pa.float64(),
            ),
            "f32": pa.array([0.1, 1.5, None, -2.25, 3.4e38, 1e-45, 0.0, float("-inf")], pa.float32()),
            "dec": decimals(
                ["1.50", "-0.05", None, "123456.78", "0.00", "1.00", "-1.25", "9.99"], pa.decimal128(10, 2)
            ),
            "dec38": pa.array(
                [widest_decimal, None, Decimal("-1.00000000")] + [Decimal("0E-8")] * 5,
                pa.decimal128(38, 8),
            ),
            "d": pa.array(
                [
                    dt.date(2026, 1, 1),
                    dt.date(1969, 12, 31),
                    None,
                    dt.date(2000, 2, 29),
                    dt.date(1, 1, 1),
                    dt.date(9999, 12, 31),
                    dt.date(2026, 6, 1),
                    dt.date(2026, 6, 1),
                ],
                pa.date32(),
            ),
            "tsm": pa.array([0, 1766138400123, None, -5, 1, 2, 3, 4], pa.timestamp("ms")),
            "tss": pa.array([0, 1, None, -1, 2, 3, 4, 5], pa.timestamp("s", tz="+05:30")),
            "b": pa.array([True, False, None, True, False, True, True, False]),
            "bin": pa.array([b"\x00\xff", b"", None, b"abc", b"a", b"b", b"c", b"d"], pa.binary()),
            "s": pa.array(["a", "", None, "ção", "x\x1fy", "%/=", "Z", "z"], pa.large_string()),
            **lineage(n),
        }
    )
    write(bdir, t, "region=BR/part-0.parquet")
    write(bdir, t.slice(0, 3), f"region={'__HIVE_DEFAULT_PARTITION__'}/part-0.parquet")
    write(bdir, t.slice(3, 2), "region=A%2FB/part-0.parquet")


def nanos_fixture(bdir: str, i: int) -> None:
    """Nanosecond timestamps (pyarrow's default unit for pandas data), with and without zone."""
    fresh(bdir)
    ns = [0, -1000, None, 1766138400123456789, 1999]
    t = pa.table(
        {
            "id": pa.array(range(5), pa.int32()),
            "tsn": pa.array(ns, pa.timestamp("ns", tz="America/Sao_Paulo")),
            "tsn_naive": pa.array(ns, pa.timestamp("ns")),
            **lineage(5),
        }
    )
    write(bdir, t)


def unsigned_fixture(bdir: str, i: int) -> None:
    """Unsigned integers (Parquet UINT_8..UINT_64): not cast, so they keep their bronze type."""
    fresh(bdir)
    t = pa.table(
        {
            "id": pa.array(range(4), pa.int32()),
            "u8": pa.array([0, 255, None, 7], pa.uint8()),
            "u16": pa.array([0, 65535, None, 7], pa.uint16()),
            "u32": pa.array([0, 4294967295, None, 7], pa.uint32()),
            "u64": pa.array([0, 2**64 - 1, None, 7], pa.uint64()),
            **lineage(4),
        }
    )
    write(bdir, t)


def subnormal_fixture(bdir: str, i: int) -> None:
    """Subnormal doubles: canonical text is the first of 15/16/17 digits that round-trips
    (`4.94065645841247e-324`)."""
    fresh(bdir)
    t = pa.table(
        {
            "id": pa.array(range(4), pa.int32()),
            "f": pa.array([5e-324, 1e-310, -2.5e-320, 2.2250738585072014e-308]),
            **lineage(4),
        }
    )
    write(bdir, t)


def orders_fixture(bdir: str, i: int) -> None:
    fresh(bdir)
    if i == 0:
        t = pa.table(
            {
                "NumPedido": ["1", "2", "2", "x", "3", " 4 "],
                "Cliente": [" Ana ", "Bob", "Bob ", "Eve", "N/A", ""],
                "VlrTotal": ["1.234,50", "10,00", "12,00", "1,00", "-5,00", "7,125"],
                "DtPedido": [
                    "19/12/2026 08:30:00",
                    "18/12/2026 10:00:00",
                    "19/12/2026 10:00:00",
                    "01/01/2026 00:00:00",
                    "02/02/2026 00:00:00",
                    "31/02/2026 00:00:00",
                ],
                "Pago": ["S", "N", "S", "N", "s", "talvez"],
                **lineage(6),
            }
        )
    else:
        t = pa.table(
            {
                "NumPedido": ["2", "5", "1"],
                "Cliente": ["Bobby", "Zé", "Ana"],
                "VlrTotal": ["99,99", "1.000.000,004", "1.234,50"],
                "DtPedido": ["20/12/2026 10:00:00", "20/12/2026 11:00:00", "19/12/2026 08:30:00"],
                "Pago": ["S", "N", "S"],
                **lineage(3, [T0 + dt.timedelta(hours=1)] * 2 + [T0]),
            }
        )
    write(bdir, t)


def casts_fixture(bdir: str, i: int) -> None:
    fresh(bdir)
    timestamps = [
        dt.datetime(2026, 1, 1, 23, 59, tzinfo=UTC),
        dt.datetime(1969, 12, 31, 23, 59, 59, 999999, tzinfo=UTC),
    ]
    dates = [dt.date(2026, 1, 1)] * 7 + [None]
    t = pa.table(
        {
            "f": pa.array([42.0, 42.5, 2.675, 1.005, float("nan"), -0.5, 1e19, None]),
            "dec": decimals(
                ["42.00", "42.50", "-1.25", "999.99", "0.05", None, "1.00", "-0.50"], pa.decimal128(5, 2)
            ),
            "i": pa.array([1, 0, 2, -1, 123, 12345, None, 2147483648], pa.int64()),
            "b": pa.array([True, False, None, True, False, True, False, True]),
            "d": pa.array(dates),
            "ts": pa.array(timestamps + [None] * 6, pa.timestamp("us", tz="UTC")),
            "txt": pa.array(
                [
                    "2026-12-19T08:30:15.1234567+01:30",
                    " 2026-12-19 ",
                    "2026-12-19 24:00",
                    "1e3",
                    "+7",
                    " 0x1",
                    "1.",
                    None,
                ]
            ),
            **lineage(8),
        }
    )
    write(bdir, t)


def strings_fixture(bdir: str, i: int) -> None:
    """String sources for every target type: grammars, separators, formats, boolean lists."""
    fresh(bdir)
    vals = {
        "s_int": ["42", " -7 ", "+3", "2147483648", "1.234", "4 2", "42.0", "", "1e3", "-2147483648"],
        "s_big": [
            "9223372036854775807",
            "-9223372036854775808",
            "9223372036854775808",
            "1.000.000",
            "0",
            "x",
            "007",
            "-0",
            "  12  ",
            None,
        ],
        "s_dbl": ["1.5", ".5", "5.", "-1e-3", "1E+2", "NaN", "inf", "1e999", "1,5", "+0.0"],
        "s_dbl_br": ["1.234,5", "1,5", "1.5", "-0,001", "1.000.000", ",5", "12,", "1,2,3", "", "3"],
        "s_dec": ["1.005", "-1.005", "999.995", "1000.00", "0.004999", "1e2", "12", "-.5", "+.", "123.4"],
        "s_bool": ["true", "T", "yes", "Y", "1", "FALSE", "f", "No", " n ", "maybe"],
        "s_bool_custom": ["Sim", "não", "S", "N", "true", "SIM", " sim ", "x", None, "NÃO"],
        "s_date": [
            "2026-12-19",
            "2026-02-30",
            "2024-02-29",
            "26-12-19",
            "2026-1-19",
            " 2026-12-19 ",
            "2026-12-19T00:00",
            "0001-01-01",
            "9999-12-31",
            "2026/12/19",
        ],
        "s_date_fmt": [
            "19/12/2026",
            "1/2/2026",
            "31/02/2026",
            "2026-12-19",
            "19/12/26",
            "29/02/2024",
            "00/12/2026",
            "19/13/2026",
            " 5/5/2025 ",
            "19/12/2026x",
        ],
        "s_ts": [
            "2026-12-19",
            "2026-12-19 08:30",
            "2026-12-19T08:30:15.5Z",
            "2026-12-19T08:30:15-03:00",
            "2026-12-19 8:30",
            "2026-12-19T23:59:59.999999999+18:00",
            "2026-12-19T00:00+1900",
            "2026-12-19T00:00:60",
            "2026-12-19T12:00:00.123+0530",
            "2026-12-19 12:00:00 Z",
        ],
        "s_ts_fmt": [
            "19/12/2026 08:30:15.5 -0300",
            "1/1/2026 0:0:0.0 Z",
            "19/12/2026 8:30:15.123456789 +01",
            "31/02/2026 00:00:00.0 Z",
            "19/12/2026 24:00:00.0 Z",
            "19/12/2026 08:30:15 Z",
            "19/12/2026 08:30:15.1 +02:00",
            "19/12/2026 08:30:15.1 +1:00",
            None,
            "%",
        ],
    }
    n = 10
    t = pa.table(
        {
            "id": pa.array(range(n), pa.int32()),
            **{k: pa.array(v, pa.string()) for k, v in vals.items()},
            **lineage(n),
        }
    )
    write(bdir, t)


def rules_fixture(bdir: str, i: int) -> None:
    fresh(bdir)
    t = pa.table(
        {
            "id": pa.array([1, 2, 3, 4, 5, 6, 7, 8, 9, 9]),
            "x": pa.array([1.5, float("nan"), -1.0, 100.0, None, 2.0, 2.0, 0.0, 3.0, 3.0]),
            "day": pa.array(
                [
                    "2026-01-01",
                    "2025-12-31",
                    "2026-02-01",
                    None,
                    "2026-01-01",
                    "2026-01-01",
                    "2026-01-01",
                    "x",
                    "2026-01-02",
                    "2026-01-02",
                ]
            ),
            "email": pa.array(
                [
                    "a@b.co",
                    "bad",
                    None,
                    "c@d.com",
                    "e@f.org",
                    "g@h.io",
                    "g@h.io",
                    "z@z.zz",
                    "q@q.qq",
                    "q@q.qq",
                ]
            ),
            "grp": pa.array(["a", "a", "b", "b", "c", "c", "c", None, "d", "d"]),
            **lineage(10, [T0 + dt.timedelta(minutes=k % 3) for k in range(10)]),
        }
    )
    write(bdir, t)


def latest_fixture(bdir: str, i: int) -> None:
    """Dedup latest on _ingested_at with NULL order values and full ties broken by other columns."""
    fresh(bdir)
    m = dt.timedelta(minutes=1)
    t = pa.table(
        {
            "k": pa.array([1, 1, 1, 2, 2, 3, 3, None, None, 4, 4], pa.int64()),
            "v": pa.array(["a", "b", "c", "x", "y", "p", "q", "n1", "n2", "t2", "t1"]),
            "upd": pa.array(
                [None, T0, T0 - m, None, None, T0, T0, T0, T0 + m, T0, T0], pa.timestamp("us", tz="UTC")
            ),
            "amt": pa.array([1.0, 2.0, 3.0, 5.0, 4.0, -0.5, 0.5, 1.0, 1.0, 7.0, 7.0]),
            **lineage(11, [T0 + k * m for k in (0, 1, 2, 0, 0, 3, 3, 0, 0, 1, 1)]),
        }
    )
    write(bdir, t)


def snake_fixture(bdir: str, i: int) -> None:
    fresh(bdir)
    t = pa.table(
        {
            "OrderID": [1, 2, 3],
            "HTTPStatusCode": [200, 404, 200],
            "Preço Unitário (R$)": ["1", "2,5", "x"],
            "Address Line 2": ["a", "NULL", "-"],
            "customerName": ["  x ", "\u00a0y\t", "\x0b\x0cz\r\n"],
            "ÇÃO": ["MiXeD", "ÁÉ", "ção"],
            "already_snake": ["", " ", "NULL "],
            "_internal": ["keep", "Keep", "KEEP"],
            **lineage(3),
        }
    )
    write(bdir, t)


def origins_fixture(bdir: str, i: int) -> None:
    """Names that change on the way to silver, and a hive partition that is a column too."""
    fresh(bdir)
    for region, first in (("N", 1), ("S", 3)):
        t = pa.table(
            {
                "NumPedido": [str(first), str(first + 1)],
                "ValorTotal": ["1.50", "2.50"],
                "customerName": ["a", "b"],
                "Junk": ["x", "y"],
                **lineage(2),
            }
        )
        write(bdir, t, f"Region={region}/part-00000-a.parquet")


ORIGINS = job(
    transform={
        "exclude": ["Junk"],
        "rename": {"NumPedido": "order_id", "ValorTotal": "total"},
        "snake_case": True,
        "cast": {"order_id": "bigint", "total": "decimal(12,2)"},
    },
    audit={"record_hash": True},
    target={"partition_by": ["region"]},
)


def modes_fixture(bdir: str, i: int) -> None:
    """Run 0: days 01 and 02; run 1: days 02 and 03 (02 changed), so each mode shows its effect."""
    fresh(bdir)
    if i == 0:
        t = pa.table(
            {
                "id": [1, 2, 3],
                "day": ["2026-12-01", "2026-12-01", "2026-12-02"],
                "v": ["a", "b", "c"],
                **lineage(3),
            }
        )
    else:
        t = pa.table(
            {
                "id": [3, 4, 1],
                "day": ["2026-12-02", "2026-12-03", "2026-12-01"],
                "v": ["C", "d", "a"],
                **lineage(3, [T0 + dt.timedelta(hours=1), T0 + dt.timedelta(hours=1), T0]),
            }
        )
    write(bdir, t)


def empty_fixture(bdir: str, i: int) -> None:
    fresh(bdir)
    t = pa.table({"id": pa.array([], pa.int64()), "v": pa.array([], pa.string()), **lineage(0)})
    write(bdir, t)


def half_fixture(bdir: str, i: int) -> None:
    """Doubles that sit just below a rounding half in binary (spec: Engine differences)."""
    fresh(bdir)
    t = pa.table(
        {
            "id": pa.array([1, 2, 3, 4, 5], pa.int32()),
            "f": pa.array([1.005, 2.5, 0.125, 1.015, -1.005]),
            **lineage(5),
        }
    )
    write(bdir, t)


def regex_fixture(bdir: str, i: int) -> None:
    fresh(bdir)
    t = pa.table(
        {
            "id": pa.array(range(8), pa.int32()),
            "code": ["AB-12", "ab-12", "AB-1", "XAB-123", "AB-١٢", "", "A.B-99", None],
            "email": ["a@b.co", "a@@b.co", "a b@c.io", "A@B.COM", "x@y.z", "@b.co", "a@b.", "ü@ö.de"],
            **lineage(8),
        }
    )
    write(bdir, t)


ORDERS = job(
    transform={
        "rename": {
            "NumPedido": "order_id",
            "Cliente": "customer",
            "VlrTotal": "amount",
            "DtPedido": "ordered_at",
            "Pago": "is_paid",
        },
        "trim": True,
        "empty_to_null": True,
        "null_values": ["N/A", "NULL", "-"],
        "cast": {
            "order_id": "bigint",
            "amount": {"type": "decimal(12,2)", "decimal_separator": ",", "thousands_separator": "."},
            "ordered_at": {"type": "timestamp", "format": "%d/%m/%Y %H:%M:%S"},
            "is_paid": {"type": "boolean", "true_values": ["S"], "false_values": ["N"]},
        },
        "defaults": {"customer": "unknown"},
    },
    deduplicate={"keys": ["order_id"], "order_by": ["ordered_at", "_ingested_at"]},
    quality={
        "on_cast_error": "quarantine",
        "rules": [
            {"type": "not_null", "columns": ["order_id", "ordered_at"], "action": "quarantine"},
            {"type": "range", "column": "amount", "min": 0, "action": "quarantine"},
            {"type": "unique", "columns": ["order_id"], "action": "fail"},
        ],
        "max_rejected_ratio": 0.9,
        "quarantine": {"path": "@Q"},
    },
    audit={"record_hash": True},
    target={"mode": "merge", "compression": "zstd"},
)

CASTS = job(
    transform={
        "select": ["f", "dec", "i", "b", "d", "ts", "txt"],
        "rename": {"txt": "t_ts"},
        "cast": {
            "f": "decimal(5,2)",
            "dec": "int",
            "i": "decimal(4,1)",
            "b": "double",
            "d": "timestamp",
            "ts": "date",
            "t_ts": "timestamp",
        },
    },
    quality={"on_cast_error": "quarantine", "quarantine": {"path": "@Q"}},
    audit={"record_hash": True, "record_hash_columns": ["t_ts", "f", "dec"]},
    target={"compression": "gzip"},
)

CASTS_NULL = job(
    transform={
        "select": ["f", "dec", "i", "b", "txt"],
        "cast": {"f": "bigint", "dec": "string", "i": "boolean", "b": "int", "txt": "double"},
        "defaults": {"f": -1, "txt": 0.5},
    },
    quality={"on_cast_error": "null"},
    audit={"record_hash": True, "processed_at": False, "keep_lineage": False},
    target={"compression": "none"},
)

STRINGS = job(
    transform={
        "cast": {
            "s_int": "int",
            "s_big": {"type": "bigint", "thousands_separator": "."},
            "s_dbl": "double",
            "s_dbl_br": {"type": "double", "decimal_separator": ",", "thousands_separator": "."},
            "s_dec": "decimal(5,2)",
            "s_bool": "boolean",
            "s_bool_custom": {"type": "boolean", "true_values": ["sim", "s"], "false_values": ["NÃO", "n"]},
            "s_date": "date",
            "s_date_fmt": {"type": "date", "format": "%d/%m/%Y"},
            "s_ts": "timestamp",
            "s_ts_fmt": {"type": "timestamp", "format": "%d/%m/%Y %H:%M:%S.%f %z"},
        }
    },
    quality={"on_cast_error": "quarantine", "quarantine": {"path": "@Q"}},
    audit={"record_hash": True},
)

RULES = job(
    source={"where": "id <> 3 OR x IS NULL OR x < 0"},
    transform={
        "cast": {"day": "date"},
        "filters": ["coalesce(x, 0) < 50 OR id = 4", "CASE WHEN grp = 'b' THEN id > 3 ELSE TRUE END"],
        "defaults": {"grp": "none"},
    },
    deduplicate={"keys": ["grp"], "order_by": ["day"], "keep": "earliest"},
    quality={
        "on_cast_error": "drop",
        "rules": [
            {"type": "accepted_values", "column": "x", "values": [1.5, "2", 3, 0], "action": "warn"},
            {
                "type": "range",
                "column": "day",
                "min": "2026-01-01",
                "max": "2026-01-31",
                "action": "quarantine",
            },
            {
                "type": "range",
                "column": "_ingested_at",
                "max": "2026-12-19T10:01:00Z",
                "inclusive": False,
                "action": "warn",
            },
            {
                "type": "regex",
                "column": "email",
                "pattern": "^[a-z]+@[a-z]+[.](com|org|io)$",
                "action": "quarantine",
            },
            {"type": "expression", "name": "positive", "expression": "x >= 0", "action": "drop"},
            {"type": "unique", "columns": ["email"], "action": "quarantine"},
            {"type": "unique", "columns": ["day"], "action": "warn"},
        ],
        "max_rejected_rows": 10,
        "max_rejected_ratio": 1,
        "quarantine": {"path": "@Q", "mode": "overwrite"},
    },
    audit={"record_hash": True},
    target={"partition_by": ["grp"], "mode": "overwrite"},
)

LATEST = job(
    transform={
        "filters": ["v <> 'zzz'", "k IS NULL OR k BETWEEN 1 AND 10", "v LIKE '_%' AND length(v) <= 2"]
    },
    deduplicate={"keys": ["k"], "order_by": ["upd", "_ingested_at"]},
    audit={"record_hash": True},
)

LATEST_DEFAULT_ORDER = job(
    deduplicate={"keys": ["k"]}, audit={"record_hash": True, "record_hash_columns": ["v"]}
)

SNAKE = job(
    transform={
        "snake_case": True,
        "rename": {"ÇÃO": "Cao_Raw"},
        "trim": True,
        "null_values": ["NULL", "-"],
        "empty_to_null": ["already_snake"],
        "lowercase": ["Cao_Raw"],
        "uppercase": ["customer_name"],
        "cast": {
            "preco_unitario_r": {"type": "decimal(3,1)", "decimal_separator": ","},
            "http_status_code": "string",
        },
    },
    deduplicate={"keys": ["order_id"]},
    quality={"on_cast_error": "null"},
    audit={"record_hash": True},
    target={"partition_by": ["http_status_code"]},
)

GATE_RULE = job(
    transform={"cast": {"t_ts": "int"}, "rename": {"txt": "t_ts"}},
    quality={
        "on_cast_error": "null",
        "rules": [
            {"type": "not_null", "columns": ["f"], "action": "warn"},
            {"type": "unique", "columns": ["b"]},
        ],
    },
)
GATE_CAST = job(transform={"cast": {"txt": "date"}})  # on_cast_error defaults to fail
GATE_ROWS = job(
    transform={"cast": {"txt": "date"}},
    quality={
        "on_cast_error": "quarantine",
        "max_rejected_rows": 6,
        "quarantine": {"path": "@Q"},
        "rules": [{"type": "not_null", "columns": ["f"], "action": "drop"}],
    },
)
GATE_RATIO = job(
    quality={
        "rules": [{"type": "range", "column": "i", "max": 100, "action": "drop"}],
        "max_rejected_ratio": 0.2,
    },
)


def keeping_results(base: dict[str, Any], **quality: Any) -> dict[str, Any]:
    return {**base, "quality": {**base["quality"], "results": {"path": "@R"}, **quality}}


# Two days of the same job; the first attempt of the second day fails its gate, its retry passes.
RESULTS = (
    keeping_results(RULES, results={"path": "@R", "run_id": "scheduled__2026-12-18T02:17:00+00:00"}),
    keeping_results(
        RULES,
        results={"path": "@R", "run_id": "scheduled__2026-12-19T02:17:00+00:00"},
        max_rejected_rows=0,
    ),
    keeping_results(RULES, results={"path": "@R", "run_id": "scheduled__2026-12-19T02:17:00+00:00"}),
)


def results_in_the_way_fixture(bdir: str, i: int) -> None:
    """The results directory is a file, so nothing can be stored in it."""
    casts_fixture(bdir, i)
    with open(os.path.join(os.path.dirname(bdir), "results"), "w", encoding="utf-8") as handle:
        handle.write("in the way")


def run_log_in_the_way_fixture(bdir: str, i: int) -> None:
    casts_fixture(bdir, i)
    with open(os.path.join(os.path.dirname(bdir), "run_log"), "w", encoding="utf-8") as handle:
        handle.write("in the way")


def logging_run(base: dict[str, Any], **quality: Any) -> dict[str, Any]:
    return {**base, "run_log": {"path": "@L"}, "quality": {**base["quality"], **quality}}


INVALID = job(transform={"trimm": True})
NOT_NULL_ID = {"type": "not_null", "columns": ["id"], "action": "warn"}
SQL_ERROR = job(transform={"filters": ["no_such_column > 1"]})
MISSING_COLUMN = job(transform={"select": ["id", "nope"]})


def modes(mode: str, **target: Any) -> tuple[dict[str, Any], ...]:
    j = job(
        transform={"cast": {"day": "date"}},
        deduplicate={"keys": ["id"]},
        audit={"record_hash": True},
        target={"mode": mode, **target},
    )
    return (j, j)


EMPTY = job(audit={"record_hash": True})
EMPTY_PART = job(target={"partition_by": ["v"]})

HALF = job(transform={"cast": {"f": "decimal(5,2)"}}, audit={"record_hash": True})

REGEX = job(
    quality={
        "rules": [
            {"type": "regex", "column": "code", "pattern": "^[A-Z]{2}-[0-9]{2,3}$", "action": "quarantine"},
            {"type": "regex", "column": "email", "pattern": "^[^@ ]+@[^@ ]+[.][a-z]{2,}$", "action": "warn"},
            {
                "type": "regex",
                "name": "code_search",
                "column": "code",
                "pattern": "B-(1|9)",
                "action": "warn",
            },
        ],
        "quarantine": {"path": "@Q"},
    },
)
REGEX_D = job(
    quality={"rules": [{"type": "regex", "column": "code", "pattern": "^AB-\\d+$", "action": "drop"}]},
)


def _half_allowances() -> tuple[ValueAllowance, ...]:
    # Spark rounds the shortest decimal text of the double (1.005 -> 1.01); DuckDB/DataFusion
    # round the binary value (1.00499999... -> 1.00). Only rows id 1, 4 and 5 sit on such a half.
    return (
        ValueAllowance("spark", "silver", "f", "1.00", "1.01", (("id", "1"),)),
        ValueAllowance("spark", "silver", "f", "1.01", "1.02", (("id", "4"),)),
        ValueAllowance("spark", "silver", "f", "-1.00", "-1.01", (("id", "5"),)),
    )


CASES: tuple[Case, ...] = (
    Case(
        "types_passthrough",
        "every passthrough type, hash, hive partitions in and out (NULL, %2F)",
        types_fixture,
        (job(audit={"record_hash": True}, target={"partition_by": ["region", "b", "d"]}),),
        hash_columns=(
            "i8",
            "i16",
            "i32",
            "i64",
            "f",
            "f32",
            "dec",
            "dec38",
            "d",
            "tsm",
            "tss",
            "b",
            "bin",
            "s",
            "region",
        ),
    ),
    Case(
        "types_timestamp_nanos",
        "nanosecond timestamps (zoned and naive) are read as timestamp(us, UTC)",
        nanos_fixture,
        (job(audit={"record_hash": True}),),
    ),
    Case(
        "types_unsigned",
        "unsigned integer passthrough keeps uint8/16/32/64",
        unsigned_fixture,
        (job(audit={"record_hash": True}),),
    ),
    Case(
        "hash_subnormal_double",
        "_record_hash of subnormal doubles (first of 15/16/17 digits that round-trips)",
        subnormal_fixture,
        (job(audit={"record_hash": True}),),
    ),
    Case(
        "casts_quarantine",
        "numeric/date/timestamp casts from typed columns, on_cast_error quarantine",
        casts_fixture,
        (CASTS,),
        allowances=(ValueAllowance("spark", "quarantine", "f", "1.00", "1.01", (("i", "-1.0"),)),),
    ),
    Case(
        "casts_null",
        "on_cast_error null, defaults fill the NULLs of failed casts",
        casts_fixture,
        (CASTS_NULL,),
    ),
    Case(
        "casts_strings",
        "string -> every type: grammars, separators, formats, boolean lists",
        strings_fixture,
        (STRINGS,),
    ),
    Case(
        "rules_filters_dedup_earliest",
        "where, filters, defaults, every rule type and action, thresholds pass, "
        "dedup earliest, partitioned output, quarantine overwrite",
        rules_fixture,
        (RULES, RULES),
        hash_columns=("id", "x", "day", "email", "grp"),
    ),
    Case(
        "dedup_latest",
        "dedup latest with NULL order values and full ties; LIKE/BETWEEN/length filters",
        latest_fixture,
        (LATEST,),
    ),
    Case(
        "dedup_latest_default_order",
        "dedup latest on the default _ingested_at",
        latest_fixture,
        (LATEST_DEFAULT_ORDER,),
    ),
    Case(
        "snake_case_cleaning",
        "snake_case + rename, trim (all whitespace), null_values, empty_to_null list, lowercase/uppercase",
        snake_fixture,
        (SNAKE,),
        hash_columns=(
            "order_id",
            "http_status_code",
            "preco_unitario_r",
            "address_line_2",
            "customer_name",
            "Cao_Raw",
            "already_snake",
            "_internal",
        ),
    ),
    Case("gate_rule_fail", "quality gate: unique rule with action fail", casts_fixture, (GATE_RULE,)),
    Case("gate_cast_fail", "quality gate: default on_cast_error fail", casts_fixture, (GATE_CAST,)),
    Case("gate_max_rejected_rows", "quality gate: max_rejected_rows exceeded", casts_fixture, (GATE_ROWS,)),
    Case(
        "gate_max_rejected_ratio", "quality gate: max_rejected_ratio exceeded", casts_fixture, (GATE_RATIO,)
    ),
    Case(
        "results_warn_and_rejected",
        "quality.results: one file per run, warned and rejected rows; a retry replaces a failed attempt",
        rules_fixture,
        RESULTS,
        hash_columns=("id", "x", "day", "email", "grp"),
    ),
    Case(
        "results_gate_failed",
        "quality.results: a job that fails its gate keeps its result; no run_id",
        casts_fixture,
        (keeping_results(GATE_RULE), keeping_results(GATE_RATIO)),
    ),
    Case(
        "results_nothing_to_keep",
        "quality.results: an error and a job without casts and rules store nothing",
        modes_fixture,
        (
            keeping_results({**SQL_ERROR, "quality": {"rules": [NOT_NULL_ID]}}),
            job(quality={"results": {"path": "@R"}}),
        ),
    ),
    Case(
        "results_not_writable",
        "quality.results that cannot be stored: exit 1, nothing written; a failed gate stays failed",
        results_in_the_way_fixture,
        (
            keeping_results(GATE_RATIO, max_rejected_ratio=1),
            keeping_results(GATE_RATIO),
        ),
    ),
    Case(
        "columns_and_their_origin",
        "columns of the result line: rename, snake_case, exclude, a hive partition, audit columns",
        origins_fixture,
        (ORIGINS, {**ORIGINS, "audit": {"processed_at": False, "keep_lineage": False}}),
        hash_columns=("order_id", "total", "customer_name", "region"),
    ),
    Case(
        "run_log",
        "run_log: a good and a failed run leave a record each, a run with an error leaves none",
        casts_fixture,
        (
            logging_run(GATE_RATIO, max_rejected_ratio=1),
            logging_run(GATE_RATIO),
            {**SQL_ERROR, "run_log": {"path": "@L"}},
        ),
    ),
    Case(
        "run_log_not_writable",
        "run_log that cannot be written: only a warning, whatever the outcome of the run",
        run_log_in_the_way_fixture,
        (logging_run(GATE_RATIO, max_rejected_ratio=1), logging_run(GATE_RATIO)),
        run_log_is_writable=False,
    ),
    Case("error_invalid_job", "unknown key: exit 2, status invalid", casts_fixture, (INVALID,)),
    Case("error_sql", "filter on a column that does not exist: exit 1", modes_fixture, (SQL_ERROR,)),
    Case("error_missing_column", "select of a missing column: exit 1", modes_fixture, (MISSING_COLUMN,)),
    Case("mode_overwrite", "overwrite twice: only the second run remains", modes_fixture, modes("overwrite")),
    Case(
        "mode_overwrite_partitions",
        "overwrite_partitions twice: untouched partition kept",
        modes_fixture,
        modes("overwrite_partitions", partition_by=["day"]),
        hash_columns=("id", "day", "v"),
    ),
    Case("mode_append", "append twice", modes_fixture, modes("append")),
    Case(
        "mode_error_if_exists",
        "error_if_exists twice: second run fails, first output kept",
        modes_fixture,
        modes("error_if_exists"),
    ),
    Case(
        "mode_merge", "merge twice: upsert, unchanged rows keep processed_at", modes_fixture, modes("merge")
    ),
    Case(
        "mode_merge_partitioned",
        "merge twice into a partitioned table",
        modes_fixture,
        modes("merge", partition_by=["day"], compression="snappy"),
        hash_columns=("id", "day", "v"),
    ),
    Case(
        "orders_merge",
        "spec example: Brazilian ERP orders, quarantine append, merge twice",
        orders_fixture,
        (ORDERS, ORDERS),
    ),
    Case("empty_input", "0 rows, unpartitioned: one file with the schema", empty_fixture, (EMPTY,)),
    Case("empty_input_partitioned", "0 rows, partitioned: nothing written", empty_fixture, (EMPTY_PART,)),
    Case(
        "double_to_decimal_half",
        "double -> decimal on a binary rounding half (documented difference)",
        half_fixture,
        (HALF,),
        allowances=_half_allowances(),
    ),
    Case(
        "regex_subset",
        "regex rules inside the portable subset (search semantics, anchors, classes)",
        regex_fixture,
        (REGEX,),
    ),
    Case(
        "regex_unicode_digit",
        "\\d outside the subset: Unicode digits (documented difference)",
        regex_fixture,
        (REGEX_D,),
        engine_golden={
            "rust": "spec Rules/Engine differences: \\d is Unicode-aware in Rust regex, ASCII in RE2 "
            "and java.util.regex, so Rust keeps 'AB-\u0661\u0662'"
        },
    ),
)

BY_NAME = {c.name: c for c in CASES}
