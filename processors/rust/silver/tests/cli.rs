//! The binary as a process: the example job file (local disk), exit codes, result line.

mod common;

use std::process::Command;

use common::*;
use serde_json::Value;

fn exe() -> Command {
    Command::new(env!("CARGO_BIN_EXE_rust-silver"))
}

fn last_line(stdout: &[u8]) -> Value {
    let text = String::from_utf8_lossy(stdout);
    serde_json::from_str(text.trim().lines().last().unwrap()).unwrap()
}

fn write_orders_bronze(lake_dir: &std::path::Path) {
    bronze(
        &lake_dir.join("bronze/erp/orders"),
        vec![
            col(
                "NumPedido",
                strs(&[Some("1"), Some("2"), Some("2"), Some("x")]),
            ),
            col(
                "Cliente",
                strs(&[Some(" Ana "), Some("Bob"), Some("Bob "), Some("Eve")]),
            ),
            col(
                "VlrTotal",
                strs(&[Some("1.234,50"), Some("10,00"), Some("12,00"), Some("1,00")]),
            ),
            col(
                "DtPedido",
                strs(&[
                    Some("19/12/2026 08:30:00"),
                    Some("18/12/2026 10:00:00"),
                    Some("19/12/2026 10:00:00"),
                    Some("01/01/2026 00:00:00"),
                ]),
            ),
            col("Pago", strs(&[Some("S"), Some("N"), Some("S"), Some("N")])),
        ],
        "part-00000-a.parquet",
        Lineage::Default,
    );
}

#[test]
fn example_job_file() {
    let dir = tempfile::tempdir().unwrap();
    let lake_dir = dir.path().join("lake");
    write_orders_bronze(&lake_dir);
    let example =
        std::fs::read_to_string(concat!(env!("CARGO_MANIFEST_DIR"), "/examples/orders.yaml"))
            .unwrap();
    let job = dir.path().join("job.yaml");
    std::fs::write(
        &job,
        example.replace("/lake/", &format!("{}/", lake_dir.display())),
    )
    .unwrap();
    let out = exe().arg("--job").arg(&job).output().unwrap();
    let stderr = String::from_utf8_lossy(&out.stderr);
    assert_eq!(out.status.code(), Some(0), "{stderr}");
    let result = last_line(&out.stdout);
    assert_eq!(result["status"], "ok");
    assert_eq!(result["rows_quarantined"], 1);
    let rows = rows(&lake_dir.join("silver/erp/orders"), &["order_id"]);
    let got: Vec<_> = rows
        .iter()
        .map(|r| {
            (
                get(r, "order_id").unwrap(),
                get(r, "amount").unwrap(),
                get(r, "is_paid").unwrap(),
            )
        })
        .collect();
    assert_eq!(
        got,
        [
            ("1".into(), "1234.50".into(), "true".into()),
            ("2".into(), "12.00".into(), "true".to_string())
        ]
    );
    assert!(stderr.contains("INFO"), "{stderr}");
    assert_eq!(
        String::from_utf8_lossy(&out.stdout).matches('\n').count(),
        1
    );
}

#[test]
fn invalid_job_exit_codes() {
    let out = exe()
        .args(["--job-json", r#"{"version": 1, "source": {}}"#])
        .output()
        .unwrap();
    assert_eq!(out.status.code(), Some(2));
    assert_eq!(last_line(&out.stdout)["status"], "invalid");
    let out = exe().output().unwrap();
    assert_eq!(out.status.code(), Some(2));
    assert_eq!(last_line(&out.stdout)["status"], "invalid");
    let out = exe()
        .args(["--job-json", "{}", "--job", "x.yaml"])
        .output()
        .unwrap();
    assert_eq!(out.status.code(), Some(2));
    let out = exe()
        .args(["--job", "/nonexistent/job.yaml"])
        .output()
        .unwrap();
    assert_eq!(out.status.code(), Some(2));
    let out = exe().args(["--job-json", "not json"]).output().unwrap();
    assert_eq!(out.status.code(), Some(2));
    let out = exe().arg("--version").output().unwrap();
    assert_eq!(out.status.code(), Some(0));
    assert!(String::from_utf8_lossy(&out.stdout).contains("rust-silver"));
}
