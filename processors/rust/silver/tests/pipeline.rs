//! End-to-end behaviour of each step on small local datasets (no services). Port of the
//! DuckDB/Spark engines' `tests/unit/test_pipeline.py`, with the same expectations.

mod common;

use std::collections::BTreeMap;
use std::fmt::Write as _;

use arrow::array::{BooleanArray, Decimal128Array, Float64Array, Int64Array, UInt8Array};
use arrow::datatypes::{DataType, TimeUnit};
use common::*;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

const T1: i64 = T0 + HOUR;

#[test]
fn select_rename_snake_case_and_column_order() {
    let l = lake();
    bronze(
        &l.src,
        vec![
            col("OrderID", strs(&[Some("1")])),
            col("customerName", strs(&[Some("a")])),
            col("Junk", strs(&[Some("x")])),
        ],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    let (code, result) = run(&job(
        &l.src,
        &l.dst,
        json!({"transform": {"exclude": ["Junk"], "rename": {"OrderID": "id"}, "snake_case": true}}),
    ));
    assert_eq!(code, 0, "{result}");
    let (names, _) = read(&l.dst);
    assert_eq!(
        names,
        [
            "id",
            "customer_name",
            "_ingested_at",
            "_source",
            "_silver_processed_at"
        ]
    );
    let file = &parquet_files(&l.dst)[0];
    let utc = DataType::Timestamp(TimeUnit::Microsecond, Some("UTC".into()));
    assert_eq!(dtype(file, "_ingested_at"), utc);
    assert_eq!(dtype(file, "_silver_processed_at"), utc);
    invariant(&result);
}

#[test]
fn cleaning_steps() {
    let l = lake();
    bronze(
        &l.src,
        vec![
            col(
                "a",
                strs(&[Some("  x  "), Some(""), Some("N/A"), Some("\tMiXed\u{a0}")]),
            ),
            col(
                "b",
                strs(&[Some(" keep "), Some(""), Some("N/A"), Some("Up")]),
            ),
        ],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    let spec = json!({"trim": ["a"], "empty_to_null": true, "null_values": ["N/A"], "lowercase": ["a"], "uppercase": ["b"]});
    let (code, result) = run(&job(&l.src, &l.dst, json!({"transform": spec})));
    assert_eq!(code, 0, "{result}");
    let (_, rows) = read(&l.dst);
    let got: Vec<_> = rows.iter().map(|r| (get(r, "a"), get(r, "b"))).collect();
    assert_eq!(
        got,
        [
            (s("x"), s(" KEEP ")),
            (None, None),
            (None, None),
            (s("mixed"), s("UP"))
        ]
    );
}

#[test]
fn cast_failures_quarantined_and_bypass_filters() {
    let l = lake();
    bronze(
        &l.src,
        vec![
            col("id", strs(&[Some("1"), Some("2"), Some("x"), Some("4")])),
            col(
                "status",
                strs(&[Some("ok"), Some("test"), Some("test"), Some("ok")]),
            ),
        ],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    let (code, result) = run(&job(
        &l.src,
        &l.dst,
        json!({
            "transform": {"cast": {"id": "int"}, "filters": ["status <> 'test'"]},
            "quality": {"on_cast_error": "quarantine", "quarantine": {"path": l.qdir.display().to_string()}},
        }),
    ));
    assert_eq!(code, 0, "{result}");
    assert_eq!(column(&rows(&l.dst, &["id"]), "id"), [s("1"), s("4")]);
    assert_eq!(result["rows_filtered"], 1);
    assert_eq!(result["rows_quarantined"], 1);
    let quarantined = rows(&l.qdir, &[]);
    assert_eq!(get(&quarantined[0], "id"), None);
    assert_eq!(
        get(&quarantined[0], "_rejection_reason"),
        s("cast_failed:id")
    );
    assert_eq!(
        result["quality"],
        json!([{"rule": "cast_failed:id", "action": "quarantine", "violations": 1}])
    );
    assert_eq!(dtype(&parquet_files(&l.dst)[0], "id"), DataType::Int32);
    invariant(&result);
}

#[test]
fn cast_failure_default_policy_fails() {
    let l = lake();
    bronze(
        &l.src,
        vec![col("id", strs(&[Some("1"), Some("x")]))],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    let (code, result) = run(&job(
        &l.src,
        &l.dst,
        json!({"transform": {"cast": {"id": "int"}}}),
    ));
    assert_eq!(code, 1);
    assert_eq!(result["status"], "failed");
    assert!(result["error"].as_str().unwrap().contains("cast_failed:id"));
    assert!(!l.dst.exists());
}

#[test]
fn null_policy_and_defaults() {
    let l = lake();
    bronze(
        &l.src,
        vec![col("n", strs(&[Some("5"), Some("x"), None]))],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    let (code, result) = run(&job(
        &l.src,
        &l.dst,
        json!({"transform": {"cast": {"n": "int"}, "defaults": {"n": 0}}, "quality": {"on_cast_error": "null"}}),
    ));
    assert_eq!(code, 0, "{result}");
    let mut got = column(&rows(&l.dst, &[]), "n");
    got.sort();
    assert_eq!(got, [s("0"), s("0"), s("5")]);
    assert_eq!(
        result["quality"][0],
        json!({"rule": "cast_failed:n", "action": "null", "violations": 1})
    );
}

#[test]
fn defaults_do_not_hide_cast_failures() {
    let l = lake();
    bronze(
        &l.src,
        vec![col("n", strs(&[Some("x")]))],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    let (code, _) = run(&job(
        &l.src,
        &l.dst,
        json!({
            "transform": {"cast": {"n": "int"}, "defaults": {"n": 0}},
            "quality": {"on_cast_error": "quarantine", "quarantine": {"path": l.qdir.display().to_string()}},
        }),
    ));
    assert_eq!(code, 0);
    assert_eq!(get(&rows(&l.qdir, &[])[0], "n"), None);
}

fn write_rules_bronze(l: &Lake) {
    bronze(
        &l.src,
        vec![
            col("id", Int64Array::from(vec![1, 2, 3, 4, 5, 6])),
            col(
                "status",
                strs(&[
                    Some("new"),
                    Some("bad"),
                    Some("new"),
                    Some("new"),
                    Some("new"),
                    Some("new"),
                ]),
            ),
            col("amount", Int64Array::from(vec![10, 10, -1, 100, 10, 10])),
            col(
                "email",
                strs(&[
                    Some("a@x.com"),
                    Some("b@x.com"),
                    Some("c@x.com"),
                    Some("nope"),
                    None,
                    Some("f@x.com"),
                ]),
            ),
        ],
        "part-00000-a.parquet",
        Lineage::Default,
    );
}

#[test]
fn rules_actions_and_reasons() {
    let l = lake();
    write_rules_bronze(&l);
    let rules = json!([
        {"type": "accepted_values", "column": "status", "values": ["new", "paid"], "action": "drop"},
        {"type": "range", "column": "amount", "min": 0, "max": 100, "inclusive": false, "action": "quarantine"},
        {"type": "regex", "column": "email", "pattern": "^[^@]+@[a-z]+[.]com$", "action": "quarantine"},
        {"type": "expression", "name": "big", "expression": "amount < 50", "action": "warn"},
    ]);
    let (code, result) = run(&job(
        &l.src,
        &l.dst,
        json!({"quality": {"rules": rules, "quarantine": {"path": l.qdir.display().to_string()}}}),
    ));
    assert_eq!(code, 0, "{result}");
    assert_eq!(
        column(&rows(&l.dst, &["id"]), "id"),
        [s("1"), s("5"), s("6")]
    );
    let reasons: Vec<_> = rows(&l.qdir, &["id"])
        .iter()
        .map(|r| (get(r, "id").unwrap(), get(r, "_rejection_reason").unwrap()))
        .collect();
    assert_eq!(
        reasons,
        [
            ("3".to_string(), "range:amount".to_string()),
            (
                "4".to_string(),
                "range:amount; regex:email; big".to_string()
            )
        ]
    );
    let counts: Vec<u64> = result["quality"]
        .as_array()
        .unwrap()
        .iter()
        .map(|e| e["violations"].as_u64().unwrap())
        .collect();
    assert_eq!(counts, [1, 2, 1, 1]);
    assert_eq!(result["rows_rejected"], 3);
    assert_eq!(result["rows_quarantined"], 2);
    invariant(&result);
}

#[test]
fn fail_rule_reports_every_rule() {
    let l = lake();
    bronze(
        &l.src,
        vec![col(
            "id",
            Int64Array::from(vec![Some(1), None, Some(3), Some(3)]),
        )],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    let rules = json!([{"type": "not_null", "columns": ["id"]}, {"type": "unique", "columns": ["id"], "action": "warn"}]);
    let (code, result) = run(&job(&l.src, &l.dst, json!({"quality": {"rules": rules}})));
    assert_eq!(code, 1);
    assert_eq!(result["status"], "failed");
    assert_eq!(
        result["quality"],
        json!([
            {"rule": "not_null:id", "action": "fail", "violations": 1},
            {"rule": "unique:id", "action": "warn", "violations": 2},
        ])
    );
}

#[test]
fn unique_drop_removes_whole_group() {
    let l = lake();
    bronze(
        &l.src,
        vec![
            col("id", Int64Array::from(vec![1, 2, 3])),
            col("email", strs(&[Some("a"), Some("a"), None])),
        ],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    let (code, result) = run(&job(
        &l.src,
        &l.dst,
        json!({"quality": {"rules": [{"type": "unique", "columns": ["email"], "action": "drop"}]}}),
    ));
    assert_eq!(code, 0);
    assert_eq!(column(&rows(&l.dst, &[]), "id"), [s("3")]);
    invariant(&result);
}

#[test]
fn thresholds() {
    let l = lake();
    bronze(
        &l.src,
        vec![col(
            "id",
            Int64Array::from(vec![Some(1), None, None, Some(4)]),
        )],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    let rules = json!([{"type": "not_null", "columns": ["id"], "action": "drop"}]);
    let (code, result) = run(&job(
        &l.src,
        &l.dst,
        json!({"quality": {"rules": rules, "max_rejected_ratio": 0.25}}),
    ));
    assert_eq!(code, 1);
    assert!(
        result["error"]
            .as_str()
            .unwrap()
            .contains("max_rejected_ratio")
    );
    let (code, _) = run(&job(
        &l.src,
        &l.dst,
        json!({"quality": {"rules": rules, "max_rejected_rows": 2}}),
    ));
    assert_eq!(code, 0);
}

#[test]
fn dedup_latest_earliest_and_ties() {
    let l = lake();
    bronze(
        &l.src,
        vec![
            col("k", Int64Array::from(vec![1, 1, 1, 2, 2])),
            col(
                "v",
                strs(&[
                    Some("old"),
                    Some("new"),
                    Some("nullts"),
                    Some("b"),
                    Some("a"),
                ]),
            ),
            col(
                "updated",
                Int64Array::from(vec![Some(1), Some(2), None, Some(5), Some(5)]),
            ),
        ],
        "part-00000-a.parquet",
        Lineage::At(vec![T0, T0, T1, T0, T0]),
    );
    let kv = |dir| -> Vec<(String, String)> {
        rows(dir, &["k"])
            .iter()
            .map(|r| (get(r, "k").unwrap(), get(r, "v").unwrap()))
            .collect()
    };
    let pair = |k: &str, v: &str| (k.to_string(), v.to_string());
    let (code, result) = run(&job(
        &l.src,
        &l.dst,
        json!({"deduplicate": {"keys": ["k"], "order_by": ["updated"]}}),
    ));
    assert_eq!(code, 0);
    assert_eq!(result["rows_deduplicated"], 3);
    assert_eq!(kv(&l.dst), [pair("1", "new"), pair("2", "b")]);
    run(&job(
        &l.src,
        &l.dst,
        json!({"deduplicate": {"keys": ["k"], "order_by": ["updated"], "keep": "earliest"}}),
    ));
    assert_eq!(kv(&l.dst), [pair("1", "nullts"), pair("2", "a")]);
    run(&job(
        &l.src,
        &l.dst,
        json!({"deduplicate": {"keys": ["k"]}}),
    ));
    assert_eq!(kv(&l.dst), [pair("1", "nullts"), pair("2", "b")]);
}

#[test]
fn dedup_keeps_latest_valid_row() {
    let l = lake();
    bronze(
        &l.src,
        vec![
            col("k", Int64Array::from(vec![1, 1])),
            col("n", strs(&[Some("5"), Some("bad")])),
        ],
        "part-00000-a.parquet",
        Lineage::At(vec![T0, T1]),
    );
    let (code, _) = run(&job(
        &l.src,
        &l.dst,
        json!({"transform": {"cast": {"n": "int"}}, "deduplicate": {"keys": ["k"]}, "quality": {"on_cast_error": "drop"}}),
    ));
    assert_eq!(code, 0);
    assert_eq!(get(&rows(&l.dst, &[])[0], "n"), s("5"));
}

#[test]
fn source_where_and_hive_partitions_are_strings() {
    let l = lake();
    bronze(
        &l.src,
        vec![col("id", Int64Array::from(vec![1]))],
        "day=01/part-0.parquet",
        Lineage::Default,
    );
    bronze(
        &l.src,
        vec![col("id", Int64Array::from(vec![2]))],
        "day=02/part-0.parquet",
        Lineage::Default,
    );
    bronze(
        &l.src,
        vec![col("id", Int64Array::from(vec![3]))],
        "day=__HIVE_DEFAULT_PARTITION__/part-0.parquet",
        Lineage::Default,
    );
    let (code, result) = run(&job(
        &l.src,
        &l.dst,
        json!({"source": {"where": "day = '02' OR day IS NULL"}}),
    ));
    assert_eq!(code, 0, "{result}");
    assert_eq!(result["rows_in"], 2);
    assert_eq!(dtype(&parquet_files(&l.dst)[0], "day"), DataType::Utf8);
    let mut ids = column(&rows(&l.dst, &[]), "id");
    ids.sort();
    assert_eq!(ids, [s("2"), s("3")]);
}

#[test]
fn schema_union_across_files() {
    let l = lake();
    bronze(
        &l.src,
        vec![
            col("b", Int64Array::from(vec![1])),
            col("a", Int64Array::from(vec![1])),
        ],
        "part-0.parquet",
        Lineage::Default,
    );
    bronze(
        &l.src,
        vec![
            col("b", Int64Array::from(vec![2])),
            col("z", strs(&[Some("z")])),
            col("c", strs(&[Some("c")])),
            col("a", Int64Array::from(vec![2])),
        ],
        "part-1.parquet",
        Lineage::Default,
    );
    let (code, _) = run(&job(&l.src, &l.dst, json!({})));
    assert_eq!(code, 0);
    let (names, _) = read(&l.dst);
    assert_eq!(names[..4], ["b", "a", "c", "z"]);
    assert_eq!(column(&rows(&l.dst, &["b"]), "c"), [None, s("c")]);
}

#[test]
fn schema_type_conflict_is_an_error() {
    let l = lake();
    bronze(
        &l.src,
        vec![col("a", Int64Array::from(vec![1]))],
        "part-0.parquet",
        Lineage::Default,
    );
    bronze(
        &l.src,
        vec![col("a", strs(&[Some("x")]))],
        "part-1.parquet",
        Lineage::Default,
    );
    let (code, result) = run(&job(&l.src, &l.dst, json!({})));
    assert_eq!(code, 1);
    assert!(
        result["error"].as_str().unwrap().contains("in one file"),
        "{result}"
    );
}

#[test]
fn partitioned_output_and_escaping() {
    let l = lake();
    bronze(
        &l.src,
        vec![
            col("id", Int64Array::from(vec![1, 2, 3, 4])),
            col(
                "city",
                strs(&[Some("São Paulo"), Some("a/b"), None, Some("")]),
            ),
            col("d", strs(&[Some("2026-01-01"); 4])),
        ],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    let (code, result) = run(&job(
        &l.src,
        &l.dst,
        json!({"transform": {"cast": {"d": "date"}}, "target": {"partition_by": ["d", "city"]}}),
    ));
    assert_eq!(code, 0, "{result}");
    let mut dirs: Vec<String> = result["files"]
        .as_array()
        .unwrap()
        .iter()
        .map(|f| f.as_str().unwrap().rsplit_once('/').unwrap().0.to_string())
        .collect();
    dirs.sort();
    dirs.dedup();
    let mut expected = vec![
        "d=2026-01-01/city=__HIVE_DEFAULT_PARTITION__",
        "d=2026-01-01/city=S\u{e3}o Paulo",
        "d=2026-01-01/city=a%2Fb",
    ];
    expected.sort_unstable();
    assert_eq!(dirs, expected);
    assert!(result["files"].as_array().unwrap().iter().all(|f| {
        f.as_str()
            .unwrap()
            .rsplit('/')
            .next()
            .unwrap()
            .starts_with("part-")
    }));
    assert!(l.dst.join("d=2026-01-01/city=a%2Fb").is_dir());
}

#[test]
fn modes_overwrite_append_error_if_exists() {
    let l = lake();
    bronze(
        &l.src,
        vec![col("id", Int64Array::from(vec![1, 2]))],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    assert_eq!(run(&job(&l.src, &l.dst, json!({}))).0, 0);
    let first = parquet_files(&l.dst);
    assert_eq!(run(&job(&l.src, &l.dst, json!({}))).0, 0);
    let second = parquet_files(&l.dst);
    assert_eq!(second.len(), 1);
    assert_ne!(second, first);
    assert_eq!(
        run(&job(&l.src, &l.dst, json!({"target": {"mode": "append"}}))).0,
        0
    );
    assert_eq!(read(&l.dst).1.len(), 4);
    let (code, result) = run(&job(
        &l.src,
        &l.dst,
        json!({"target": {"mode": "error_if_exists"}}),
    ));
    assert_eq!(code, 1);
    assert!(result["error"].as_str().unwrap().contains("already holds"));
}

#[test]
fn overwrite_partitions() {
    let l = lake();
    bronze(
        &l.src,
        vec![
            col("id", Int64Array::from(vec![1, 2])),
            col("p", strs(&[Some("a"), Some("b")])),
        ],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    run(&job(
        &l.src,
        &l.dst,
        json!({"target": {"partition_by": ["p"]}}),
    ));
    bronze(
        &l.src,
        vec![
            col("id", Int64Array::from(vec![3])),
            col("p", strs(&[Some("b")])),
        ],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    let (code, _) = run(&job(
        &l.src,
        &l.dst,
        json!({"target": {"partition_by": ["p"], "mode": "overwrite_partitions"}}),
    ));
    assert_eq!(code, 0);
    let got: Vec<_> = rows(&l.dst, &["p"])
        .iter()
        .map(|r| (get(r, "p").unwrap(), get(r, "id").unwrap()))
        .collect();
    assert_eq!(
        got,
        [
            ("a".to_string(), "1".to_string()),
            ("b".to_string(), "3".to_string())
        ]
    );
}

#[test]
fn merge_upsert() {
    let l = lake();
    bronze(
        &l.src,
        vec![
            col("k", Int64Array::from(vec![1, 2])),
            col("v", strs(&[Some("a"), Some("b")])),
        ],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    let spec =
        json!({"deduplicate": {"keys": ["k"]}, "target": {"mode": "merge", "partition_by": ["k"]}});
    let (code, result) = run(&job(&l.src, &l.dst, spec.clone()));
    assert_eq!(code, 0, "{result}");
    assert_eq!(result["rows_total"], 2);
    let (_, before) = read(&l.dst);
    let processed = |rows: &[Row], k: &str| {
        rows.iter()
            .find(|r| get(r, "k").as_deref() == Some(k))
            .and_then(|r| get(r, "_silver_processed_at"))
    };
    let old_processed = processed(&before, "1");
    std::thread::sleep(std::time::Duration::from_millis(5));
    bronze(
        &l.src,
        vec![
            col("k", Int64Array::from(vec![2, 3])),
            col("v", strs(&[Some("B"), Some("c")])),
        ],
        "part-00000-a.parquet",
        Lineage::At(vec![T1, T1]),
    );
    let (code, result) = run(&job(&l.src, &l.dst, spec));
    assert_eq!(code, 0, "{result}");
    assert_eq!(result["rows_total"], 3);
    assert_eq!(result["rows_out"], 2);
    let merged = rows(&l.dst, &["k"]);
    let kv: Vec<_> = merged
        .iter()
        .map(|r| (get(r, "k").unwrap(), get(r, "v").unwrap()))
        .collect();
    assert_eq!(
        kv,
        [
            ("1".into(), "a".into()),
            ("2".into(), "B".into()),
            ("3".into(), "c".to_string())
        ]
    );
    let (_, after) = read(&l.dst);
    assert_eq!(processed(&after, "1"), old_processed);
    assert_ne!(processed(&after, "3"), old_processed);
    assert_eq!(parquet_files(&l.dst).len(), 3);
}

#[test]
fn merge_older_batch_does_not_win() {
    let l = lake();
    bronze(
        &l.src,
        vec![
            col("k", Int64Array::from(vec![1])),
            col("v", strs(&[Some("new")])),
        ],
        "part-00000-a.parquet",
        Lineage::At(vec![T1]),
    );
    let spec = json!({"deduplicate": {"keys": ["k"]}, "target": {"mode": "merge"}});
    run(&job(&l.src, &l.dst, spec.clone()));
    bronze(
        &l.src,
        vec![
            col("k", Int64Array::from(vec![1])),
            col("v", strs(&[Some("old")])),
        ],
        "part-00000-a.parquet",
        Lineage::At(vec![T0]),
    );
    run(&job(&l.src, &l.dst, spec));
    assert_eq!(get(&rows(&l.dst, &[])[0], "v"), s("new"));
}

#[test]
fn merge_equal_order_incoming_wins() {
    let l = lake();
    bronze(
        &l.src,
        vec![
            col("k", Int64Array::from(vec![1])),
            col("v", strs(&[Some("first")])),
        ],
        "part-00000-a.parquet",
        Lineage::At(vec![T0]),
    );
    let spec = json!({"deduplicate": {"keys": ["k"]}, "target": {"mode": "merge"}});
    run(&job(&l.src, &l.dst, spec.clone()));
    bronze(
        &l.src,
        vec![
            col("k", Int64Array::from(vec![1])),
            col("v", strs(&[Some("again")])),
        ],
        "part-00000-a.parquet",
        Lineage::At(vec![T0]),
    );
    run(&job(&l.src, &l.dst, spec));
    assert_eq!(get(&rows(&l.dst, &[])[0], "v"), s("again"));
}

#[test]
fn merge_schema_mismatch() {
    let l = lake();
    bronze(
        &l.src,
        vec![col("k", Int64Array::from(vec![1]))],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    run(&job(
        &l.src,
        &l.dst,
        json!({"deduplicate": {"keys": ["k"]}, "target": {"mode": "merge"}}),
    ));
    bronze(
        &l.src,
        vec![
            col("k", Int64Array::from(vec![2])),
            col("extra", strs(&[Some("x")])),
        ],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    let (code, result) = run(&job(
        &l.src,
        &l.dst,
        json!({"deduplicate": {"keys": ["k"]}, "target": {"mode": "merge"}}),
    ));
    assert_eq!(code, 1);
    assert!(result["error"].as_str().unwrap().contains("differ"));
}

#[test]
fn record_hash_matches_reference() {
    let l = lake();
    bronze(
        &l.src,
        vec![
            col("s", strs(&[Some("a"), None])),
            col("i", Int64Array::from(vec![1, 2])),
            col(
                "d",
                Decimal128Array::from(vec![Some(150), None])
                    .with_precision_and_scale(5, 2)
                    .unwrap(),
            ),
            col("f", Float64Array::from(vec![0.1, 150.0])),
            col("b", BooleanArray::from(vec![true, false])),
        ],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    let (code, _) = run(&job(
        &l.src,
        &l.dst,
        json!({"audit": {"record_hash": true}}),
    ));
    assert_eq!(code, 0);
    let got: Vec<_> = rows(&l.dst, &["i"])
        .iter()
        .map(|r| get(r, "_record_hash").unwrap())
        .collect();
    let hash = |parts: &[&str]| -> String {
        Sha256::digest(parts.join("\u{1f}").as_bytes())
            .iter()
            .fold(String::new(), |mut hex, b| {
                let _ = write!(hex, "{b:02x}");
                hex
            })
    };
    assert_eq!(
        got,
        [
            hash(&["a", "1", "1.50", "1e-1", "true"]),
            hash(&["\u{1e}", "2", "\u{1e}", "1.5e2", "false"])
        ]
    );
}

#[test]
fn empty_result_writes_empty_file() {
    let l = lake();
    bronze(
        &l.src,
        vec![col("id", Int64Array::from(vec![1]))],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    let (code, result) = run(&job(
        &l.src,
        &l.dst,
        json!({"transform": {"filters": ["id > 5"]}}),
    ));
    assert_eq!(code, 0);
    assert_eq!(result["rows_out"], 0);
    assert_eq!(result["files"].as_array().unwrap().len(), 1);
    let file = l.dst.join(result["files"][0].as_str().unwrap());
    assert!(file.exists());
    assert_eq!(read(&l.dst).1.len(), 0);
    assert_eq!(dtype(&file, "id"), DataType::Int64);
}

#[test]
fn quarantine_overwrite_clears_previous() {
    let l = lake();
    bronze(
        &l.src,
        vec![col("id", Int64Array::from(vec![None::<i64>]))],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    let quality = json!({
        "rules": [{"type": "not_null", "columns": ["id"], "action": "quarantine"}],
        "quarantine": {"path": l.qdir.display().to_string(), "mode": "overwrite"},
    });
    run(&job(&l.src, &l.dst, json!({"quality": quality.clone()})));
    assert_eq!(parquet_files(&l.qdir).len(), 1);
    bronze(
        &l.src,
        vec![col("id", Int64Array::from(vec![1]))],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    run(&job(&l.src, &l.dst, json!({"quality": quality})));
    assert_eq!(parquet_files(&l.qdir).len(), 0);
}

#[test]
fn runtime_errors() {
    let cases = [
        (json!({"transform": {"select": ["nope"]}}), "not found"),
        (
            json!({"transform": {"cast": {"f": "string"}}}),
            "cannot cast",
        ),
        (json!({"transform": {"trim": ["i"]}}), "not strings"),
        (
            json!({"transform": {"filters": ["no_such_col > 1"]}}),
            "SQL error",
        ),
        (json!({"target": {"partition_by": ["f"]}}), "partition by"),
        (
            json!({"deduplicate": {"keys": ["i"], "order_by": ["zz"]}}),
            "not found",
        ),
        (
            json!({"transform": {"defaults": {"i": "x"}}}),
            "not an integer",
        ),
    ];
    for (spec, message) in cases {
        let l = lake();
        bronze(
            &l.src,
            vec![
                col("i", Int64Array::from(vec![1])),
                col("f", Float64Array::from(vec![1.5])),
            ],
            "part-00000-a.parquet",
            Lineage::Default,
        );
        let (code, result) = run(&job(&l.src, &l.dst, spec.clone()));
        assert_eq!(code, 1, "{spec} {result}");
        assert_eq!(result["status"], "error", "{result}");
        assert!(
            result["error"].as_str().unwrap().contains(message),
            "{spec}: {result}"
        );
    }
}

#[test]
fn missing_source_and_invalid_job() {
    let l = lake();
    let (code, result) = run(&job(&l.src, &l.dst, json!({})));
    assert_eq!(code, 1);
    assert!(
        result["error"]
            .as_str()
            .unwrap()
            .contains("no parquet files")
    );
    let (code, result) = run(&json!({"version": 1}));
    assert_eq!(code, 2);
    assert_eq!(result["status"], "invalid");
}

#[test]
fn ignores_hidden_files_and_lineage_values() {
    let l = lake();
    bronze(
        &l.src,
        vec![col("id", Int64Array::from(vec![1]))],
        "part-00000-a.parquet",
        Lineage::Default,
    );
    std::fs::write(l.src.join("_SUCCESS"), "").unwrap();
    bronze(
        &l.src,
        vec![col("id", Int64Array::from(vec![99]))],
        ".tmp/part-x.parquet",
        Lineage::Default,
    );
    let (code, result) = run(&job(&l.src, &l.dst, json!({})));
    assert_eq!(code, 0);
    assert_eq!(result["rows_in"], 1);
    assert_eq!(get(&rows(&l.dst, &[])[0], "_source"), s(SOURCE));
}

#[test]
fn default_widens_like_coalesce_and_result_line_shape() {
    let l = lake();
    bronze(
        &l.src,
        vec![
            col("n", arrow::array::Int32Array::from(vec![Some(1), None])),
            col("x", arrow::array::Int32Array::from(vec![1, 2])),
        ],
        "part-00000-a.parquet",
        Lineage::None,
    );
    let (code, result) = run(&job(
        &l.src,
        &l.dst,
        json!({"transform": {"defaults": {"n": 7}}}),
    ));
    assert_eq!(code, 0, "{result}");
    let file = &parquet_files(&l.dst)[0];
    assert_eq!(dtype(file, "n"), DataType::Int64);
    assert_eq!(dtype(file, "x"), DataType::Int32);
    let keys: Vec<&str> = result
        .as_object()
        .unwrap()
        .keys()
        .map(std::string::String::as_str)
        .collect();
    assert_eq!(
        keys,
        [
            "status",
            "engine",
            "layer",
            "mode",
            "run_id",
            "rows_in",
            "rows_filtered",
            "rows_deduplicated",
            "rows_rejected",
            "rows_quarantined",
            "rows_out",
            "quality",
            "rows_total",
            "source",
            "target",
            "files",
            "quarantine",
            "processed_at",
            "columns",
            "started_at",
            "finished_at"
        ]
    );
    assert_eq!(result["engine"], "rust");
    assert_eq!(result["quarantine"], serde_json::Value::Null);
}

// ------------------------------------------------------------- quality.results

/// 4 rows: one NULL id (quarantined), two codes outside `[A-Z]+` (warn).
fn write_results_bronze(l: &Lake) {
    bronze(
        &l.src,
        vec![
            col(
                "id",
                Int64Array::from(vec![Some(1), Some(2), None, Some(4)]),
            ),
            col("code", strs(&[Some("A"), Some("b"), Some("C"), Some("d")])),
        ],
        "part-00000-a.parquet",
        Lineage::Default,
    );
}

fn results_job(l: &Lake, results: &Value, quality: Value) -> Value {
    let mut block = json!({
        "rules": [
            {"type": "not_null", "columns": ["id"], "action": "quarantine"},
            {"type": "regex", "column": "code", "pattern": "^[A-Z]+$", "action": "warn"}],
        "quarantine": {"path": l.qdir.display().to_string()},
        "results": results});
    let Value::Object(extra) = quality else {
        panic!("quality must be an object");
    };
    block.as_object_mut().unwrap().extend(extra);
    job(&l.src, &l.dst, json!({"quality": block}))
}

fn results_dir(l: &Lake) -> std::path::PathBuf {
    l.dst.with_file_name("results")
}

#[test]
fn results_keep_a_row_per_rule_and_a_retry_replaces_them() {
    let l = lake();
    write_results_bronze(&l);
    let dir = results_dir(&l);
    let results = |run_id: &str| json!({"path": dir.display().to_string(), "run_id": run_id});

    let (code, result) = run(&results_job(&l, &results("day-1"), json!({})));
    assert_eq!(code, 0, "{result}");
    let stored = rows(&dir, &["rule"]);
    assert_eq!(column(&stored, "rule"), [s("not_null:id"), s("regex:code")]);
    assert_eq!(column(&stored, "action"), [s("quarantine"), s("warn")]);
    assert_eq!(column(&stored, "violations"), [s("1"), s("2")]);
    for (key, value) in [
        ("run_id", "day-1"),
        ("engine", "rust"),
        ("status", "ok"),
        ("rows_in", "4"),
        ("rows_rejected", "1"),
        ("rows_quarantined", "1"),
        ("rows_out", "3"),
        ("target", l.dst.to_str().unwrap()),
    ] {
        assert_eq!(column(&stored, key), [s(value), s(value)], "{key}");
    }
    assert_eq!(column(&stored, "error"), [None, None]);
    // the file name of the spec: SHA-256 of target U+001F run_id, first 32 digits
    let mut name = String::from("result-");
    for byte in &Sha256::digest(format!("{}\u{1f}day-1", l.dst.display()))[..16] {
        write!(name, "{byte:02x}").unwrap();
    }
    assert!(dir.join(format!("{name}.parquet")).is_file());

    // the first attempt of day-2 fails its gate, the retry passes: one result for the run
    let failing = results_job(&l, &results("day-2"), json!({"max_rejected_rows": 0}));
    let (code, result) = run(&failing);
    assert_eq!((code, &result["status"]), (1, &json!("failed")));
    let day_2 = |rows: &[Row]| -> Vec<Row> {
        rows.iter()
            .filter(|r| get(r, "run_id") == s("day-2"))
            .cloned()
            .collect()
    };
    let failed = day_2(&rows(&dir, &["rule"]));
    assert_eq!(column(&failed, "status"), [s("failed"), s("failed")]);
    assert_eq!(
        get(&failed[0], "error"),
        result["error"].as_str().and_then(s)
    );
    assert_eq!(run(&results_job(&l, &results("day-2"), json!({}))).0, 0);
    let all = rows(&dir, &["rule"]);
    assert_eq!(all.len(), 4);
    assert_eq!(column(&day_2(&all), "status"), [s("ok"), s("ok")]);
    assert_eq!(parquet_files(&dir).len(), 2);
}

#[test]
fn results_without_run_id_or_without_rules() {
    let l = lake();
    write_results_bronze(&l);
    let dir = results_dir(&l);
    let results = json!({"path": dir.display().to_string()});
    // every process is its own run
    for _ in 0..2 {
        assert_eq!(run(&results_job(&l, &results, json!({}))).0, 0);
    }
    assert_eq!(parquet_files(&dir).len(), 2);
    // an error (not a gate) and a job that checks nothing store nothing
    let error = json!({"rules": [{"type": "not_null", "columns": ["nope"]}]});
    assert_eq!(run(&results_job(&l, &results, error)).0, 1);
    let nothing = job(&l.src, &l.dst, json!({"quality": {"results": results}}));
    assert_eq!(run(&nothing).0, 0);
    assert_eq!(parquet_files(&dir).len(), 2);
}

#[test]
fn results_that_cannot_be_stored() {
    let l = lake();
    write_results_bronze(&l);
    assert_eq!(run(&results_job(&l, &Value::Null, json!({}))).0, 0);
    let (silver, quarantine) = (parquet_files(&l.dst), parquet_files(&l.qdir));

    // the results directory is a file: the job fails and leaves the lake as it was
    std::fs::write(results_dir(&l), "in the way").unwrap();
    let results = json!({"path": results_dir(&l).display().to_string()});
    let (code, result) = run(&results_job(&l, &results, json!({})));
    assert_eq!((code, &result["status"]), (1, &json!("error")), "{result}");
    assert_eq!(parquet_files(&l.dst), silver);
    assert_eq!(parquet_files(&l.qdir), quarantine);

    // a failed gate stays a failed gate, and says that its result is lost
    let (code, result) = run(&results_job(&l, &results, json!({"max_rejected_rows": 0})));
    assert_eq!((code, &result["status"]), (1, &json!("failed")));
    let error = result["error"].as_str().unwrap();
    assert!(error.starts_with("quality gate failed: 1 rejected row(s)"));
    assert!(error.contains("its result could not be stored"));
    assert_eq!(result["quality"].as_array().unwrap().len(), 2);
}

// -------------------------------------------------------- the run and its columns

#[test]
fn result_names_the_run_and_its_columns() {
    let l = lake();
    bronze(
        &l.src,
        vec![
            col("NumPedido", strs(&[Some("1"), Some("2")])),
            col("raw", UInt8Array::from(vec![1, 2])),
            col("Junk", strs(&[Some("x"), Some("x")])),
        ],
        "region=N/part-00000-a.parquet",
        Lineage::Default,
    );
    let transform = json!({"exclude": ["Junk"], "rename": {"NumPedido": "id"},
        "cast": {"id": "decimal(9,2)"}});
    let (code, result) = run(&job(
        &l.src,
        &l.dst,
        json!({"transform": transform, "audit": {"record_hash": true},
            "target": {"partition_by": ["region"]}}),
    ));
    assert_eq!(code, 0, "{result}");
    let columns: Vec<String> = result["columns"]
        .as_array()
        .unwrap()
        .iter()
        .map(|c| {
            let text = |key: &str| c[key].as_str().unwrap_or("-").to_string();
            format!("{} {} {}", text("name"), text("type"), text("source"))
        })
        .collect();
    assert_eq!(
        columns,
        [
            "id decimal(9,2) NumPedido",
            "raw utinyint raw",
            "region string region",
            "_ingested_at timestamp _ingested_at",
            "_source string _source",
            "_silver_processed_at timestamp -",
            "_record_hash string -",
        ]
    );
    let run_id = result["run_id"].as_str().unwrap();
    assert_eq!(
        result["files"],
        json!([format!("region=N/part-00000-{run_id}.parquet")])
    );
    let stamp = result["processed_at"].as_str().unwrap();
    assert_eq!((stamp.len(), &stamp[26..]), (27, "Z"));

    let (_, result) = run(&job(
        &l.src,
        &l.dst,
        json!({"audit": {"processed_at": false}}),
    ));
    assert_eq!(result["processed_at"], Value::Null);
    let error = job(&l.src, &l.dst, json!({"transform": {"select": ["nope"]}}));
    let (_, result) = run(&error);
    assert_eq!(result["status"], "error");
    assert_eq!(result["run_id"].as_str().unwrap().len(), 36);
    assert!(result.get("columns").is_none());
}

fn records(dir: &std::path::Path) -> BTreeMap<String, Value> {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return BTreeMap::new();
    };
    entries
        .map(|entry| {
            let path = entry.unwrap().path();
            let text = std::fs::read_to_string(&path).unwrap();
            let id = path.file_stem().unwrap().to_str().unwrap().to_string();
            (id, serde_json::from_str(&text).unwrap())
        })
        .collect()
}

#[test]
fn run_log_keeps_a_record_of_each_good_or_failed_run() {
    let l = lake();
    write_results_bronze(&l);
    let dir = l.dst.with_file_name("runs");
    let logged = |quality: Value| -> Value {
        let mut job = results_job(&l, &Value::Null, quality);
        job["run_log"] = json!({"path": dir.display().to_string()});
        job["target"]["partition_by"] = json!(["code"]);
        job
    };
    let given = logged(json!({}));
    let (code, mut good) = run(&given);
    assert_eq!(code, 0, "{good}");
    // a partition folder holds a value of a row
    good.as_object_mut().unwrap().remove("files");
    good["quarantine"].as_object_mut().unwrap().remove("files");
    let gated = logged(json!({"max_rejected_rows": 0}));
    let (code, failed) = run(&gated);
    assert_eq!((code, &failed["status"]), (1, &json!("failed")));
    let id = |line: &Value| line["run_id"].as_str().unwrap().to_string();
    let expected = BTreeMap::from([
        (id(&good), json!({"job": given, "result": good})),
        (id(&failed), json!({"job": gated, "result": failed})),
    ]);
    assert_eq!(records(&dir), expected);

    // the text of any other error can quote a row
    let mut error = given.clone();
    error["transform"] = json!({"select": ["nope"]});
    assert_eq!(run(&error).1["status"], "error");
    assert_eq!(records(&dir), expected);
}

#[test]
fn run_log_that_cannot_be_written_is_only_a_warning() {
    let l = lake();
    write_results_bronze(&l);
    let path = l.dst.with_file_name("runs");
    std::fs::write(&path, "in the way").unwrap();
    let mut logged = results_job(&l, &Value::Null, json!({}));
    logged["run_log"] = json!({"path": path.display().to_string()});
    let (code, result) = run(&logged);
    assert_eq!((code, &result["status"]), (0, &json!("ok")));
}
