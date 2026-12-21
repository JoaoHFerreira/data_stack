//! CLI contract tests that need no service: validation errors exit with 2 before any I/O,
//! usage errors exit 2, an unreachable database exits 1. Part of `make test-unit`.

mod common;

use common::{run_args, run_job};
use serde_json::json;

fn job() -> serde_json::Value {
    json!({
        "version": 1,
        "source": {"type": "postgres", "host": "127.0.0.1", "port": 1, "database": "d", "user": "u", "table": "t"},
        "target": {"path": std::env::temp_dir().join("rust-bronze-cli-never-written").to_string_lossy()}
    })
}

#[test]
fn unknown_key_exits_2_and_says_where() {
    let mut j = job();
    j["source"]["tabel"] = json!("x");
    let run = run_job(&j, &[]);
    assert_eq!(run.code, 2, "{}", run.stderr);
    assert!(run.stderr.contains("tabel"), "{}", run.stderr);
    assert!(run.stdout.is_empty(), "nothing on stdout on failure");
}

#[test]
fn invalid_values_exit_2() {
    for (pointer, value) in [
        ("/version", json!(2)),
        ("/source/type", json!("oracle")),
        ("/target/mode", json!("upsert")),
        ("/target/path", json!("gs://bucket/x")),
        ("/source/fetch_size", json!(0)),
        (
            "/source/password_env",
            json!("RUST_BRONZE_SURELY_UNSET_VAR"),
        ),
    ] {
        let mut j = job();
        *j.pointer_mut(pointer.rsplit_once('/').unwrap().0)
            .unwrap()
            .as_object_mut()
            .unwrap()
            .entry(pointer.rsplit_once('/').unwrap().1)
            .or_insert(json!(null)) = value.clone();
        let run = run_job(&j, &[]);
        assert_eq!(run.code, 2, "{pointer}={value}: {}", run.stderr);
    }
    let mut j = job();
    j["source"]["query"] = json!("SELECT 1");
    assert_eq!(run_job(&j, &[]).code, 2, "table and query together");
}

#[test]
fn engine_options_of_other_engines_are_ignored() {
    let mut j = job();
    j["engine_options"] =
        json!({"spark": {"num_partitions": 8}, "duckdb": {}, "rust": {"batch_sise": 1}});
    let run = run_job(&j, &[]);
    assert_eq!(run.code, 2);
    assert!(run.stderr.contains("engine_options.rust"), "{}", run.stderr);
}

#[test]
fn usage_errors_exit_2() {
    assert_eq!(run_args(&[], &[]).code, 2);
    assert_eq!(
        run_args(&["--job", "a.yaml", "--job-json", "{}"], &[]).code,
        2
    );
    assert_eq!(run_args(&["--job-json", "{not json"], &[]).code, 2);
    assert_eq!(run_args(&["--job", "/nonexistent/job.yaml"], &[]).code, 2);
    let help = run_args(&["--help"], &[]);
    assert_eq!(help.code, 0);
    assert!(help.stdout.contains("--job-json"));
}

#[test]
fn yaml_job_file_is_accepted() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("job.yaml");
    std::fs::write(
        &path,
        format!(
            "version: 1\nsource:\n  type: mysql\n  host: 127.0.0.1\n  port: 1\n  database: d\n  user: u\n  query: SELECT 1\ntarget:\n  path: {}\n",
            dir.path().join("out").display()
        ),
    )
    .unwrap();
    // valid job, unreachable database: runtime failure (exit 1), not a validation error
    let run = run_args(&["--job", path.to_str().unwrap()], &[]);
    assert_eq!(run.code, 1, "{}", run.stderr);
    assert!(run.stderr.contains("connecting to mysql"), "{}", run.stderr);
}

#[test]
fn unreachable_database_exits_1_and_leaves_no_files() {
    let dir = tempfile::tempdir().unwrap();
    let mut j = job();
    j["target"]["path"] = json!(dir.path().join("out").to_string_lossy());
    j["engine_options"] = json!({"rust": {"connect_timeout_secs": 5}});
    let run = run_job(&j, &[]);
    assert_eq!(run.code, 1, "{}", run.stderr);
    assert!(
        run.stderr.contains("connecting to postgres"),
        "{}",
        run.stderr
    );
    assert!(
        common::all_paths(&dir.path().join("out")).is_empty(),
        "staging cleaned up"
    );
}
