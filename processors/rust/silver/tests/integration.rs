//! S3 integration tests (moto, `MinIO` or real S3). Ignored by `cargo test`; run with
//! `make test-integration`, which starts moto unless `TEST_S3_ENDPOINT` is set and creates
//! `TEST_S3_BUCKET`. The binary runs as a separate process, as in a pod.

mod common;

use std::process::Command;

use arrow::array::{Int64Array, RecordBatch, StringArray, TimestampMicrosecondArray};
use bytes::Bytes;
use common::*;
use futures::TryStreamExt;
use object_store::aws::{AmazonS3, AmazonS3Builder};
use object_store::path::Path;
use object_store::{ObjectStore, ObjectStoreExt, PutPayload};
use parquet::arrow::ArrowWriter;
use parquet::arrow::arrow_reader::ParquetRecordBatchReaderBuilder;
use serde_json::{Value, json};

fn endpoint() -> String {
    std::env::var("TEST_S3_ENDPOINT").expect("TEST_S3_ENDPOINT (make test-integration sets it)")
}

fn bucket() -> String {
    std::env::var("TEST_S3_BUCKET").unwrap_or_else(|_| "rust-silver-test".into())
}

fn store() -> AmazonS3 {
    AmazonS3Builder::from_env()
        .with_bucket_name(bucket())
        .with_endpoint(endpoint())
        .with_allow_http(true)
        .with_region("us-east-1")
        .build()
        .unwrap()
}

fn s3_options() -> Value {
    json!({"endpoint_url": endpoint(), "allow_http": endpoint().starts_with("http://")})
}

/// A unique prefix per test.
fn prefix(name: &str) -> String {
    format!("it-{name}-{}", uuid::Uuid::new_v4().simple())
}

async fn put_bronze(key: &str, columns: Vec<(String, arrow::array::ArrayRef)>, ingested: i64) {
    let n = columns[0].1.len();
    let mut columns = columns;
    columns.push(col(
        "_ingested_at",
        TimestampMicrosecondArray::from(vec![ingested; n]).with_timezone("UTC"),
    ));
    columns.push(col(
        "_source",
        StringArray::from(vec!["mysql://db:3306/shop/orders"; n]),
    ));
    let batch = RecordBatch::try_from_iter(columns).unwrap();
    let mut writer = ArrowWriter::try_new(Vec::new(), batch.schema(), None).unwrap();
    writer.write(&batch).unwrap();
    let data = writer.into_inner().unwrap();
    store()
        .put(&Path::parse(key).unwrap(), PutPayload::from(data))
        .await
        .unwrap();
}

/// Data files below `prefix/` (relative keys) and their rows.
async fn read_s3(prefix: &str) -> Vec<(String, RecordBatch)> {
    let s = store();
    let base = Path::from(prefix);
    let metas: Vec<_> = s.list(Some(&base)).try_collect().await.unwrap();
    let mut out = Vec::new();
    for meta in metas {
        let key = meta.location.to_string();
        let name = key.rsplit('/').next().unwrap().to_string();
        if !name.ends_with(".parquet") || name.starts_with(['_', '.']) {
            continue;
        }
        let data: Bytes = s.get(&meta.location).await.unwrap().bytes().await.unwrap();
        let reader = ParquetRecordBatchReaderBuilder::try_new(data)
            .unwrap()
            .build()
            .unwrap();
        let batches: Vec<RecordBatch> = reader.map(|b| b.unwrap()).collect();
        let schema = batches[0].schema();
        let batch = arrow::compute::concat_batches(&schema, &batches).unwrap();
        out.push((key[prefix.len() + 1..].to_string(), batch));
    }
    out.sort_by(|a, b| a.0.cmp(&b.0));
    out
}

fn run_cli(job: &Value) -> (i32, Value, String) {
    let out = Command::new(env!("CARGO_BIN_EXE_rust-silver"))
        .args(["--job-json", &job.to_string()])
        .env("AWS_EC2_METADATA_DISABLED", "true")
        .output()
        .unwrap();
    let stdout = String::from_utf8_lossy(&out.stdout);
    let last = stdout.trim().lines().last().unwrap_or("{}").to_string();
    (
        out.status.code().unwrap_or(-1),
        serde_json::from_str(&last).unwrap(),
        String::from_utf8_lossy(&out.stderr).into_owned(),
    )
}

fn strings(batch: &RecordBatch, name: &str) -> Vec<Option<String>> {
    let column = batch.column(batch.schema().index_of(name).unwrap());
    let options = arrow::util::display::FormatOptions::default().with_null("\u{0}");
    let f = arrow::util::display::ArrayFormatter::try_new(column.as_ref(), &options).unwrap();
    (0..batch.num_rows())
        .map(|i| {
            let t = f.value(i).to_string();
            (t != "\u{0}").then_some(t)
        })
        .collect()
}

fn sorted_pairs(batch: &RecordBatch, key: &str, value: &str) -> Vec<(String, String)> {
    let mut pairs: Vec<(String, String)> = strings(batch, key)
        .into_iter()
        .zip(strings(batch, value))
        .map(|(k, v)| (k.unwrap(), v.unwrap()))
        .collect();
    pairs.sort();
    pairs
}

/// The two runs share their `run_id`: the last one replaced the result of the first.
async fn assert_one_result(prefix: &str) {
    let results = read_s3(&format!("{prefix}/quality/silver")).await;
    assert_eq!(results.len(), 1);
    assert_eq!(
        strings(&results[0].1, "rule"),
        [s("cast_failed:order_id"), s("cast_failed:amount")]
    );
    assert_eq!(strings(&results[0].1, "violations"), [s("0"), s("0")]);
}

/// `run_log`: one record per run, the last one with the line that was printed.
async fn assert_a_record_of_the_run(prefix: &str, result: &Value) {
    let s = store();
    let folder = Path::from(format!("{prefix}/_runs/silver/orders"));
    let records: Vec<_> = s.list(Some(&folder)).try_collect().await.unwrap();
    assert_eq!(records.len(), 2);
    let run_id = result["run_id"].as_str().unwrap();
    let key = Path::from(format!("{folder}/{run_id}.json"));
    let text = s.get(&key).await.unwrap().bytes().await.unwrap();
    let record: Value = serde_json::from_slice(&text).unwrap();
    assert_eq!(record["result"]["columns"], result["columns"]);
}

/// Every location that a job can write to, on S3.
fn orders_job(p: &str) -> Value {
    let b = bucket();
    json!({
        "version": 1,
        "source": {"path": format!("s3://{b}/{p}/bronze/orders"), "s3": s3_options()},
        "transform": {"snake_case": true, "cast": {"order_id": "bigint", "amount": "decimal(10,2)"}},
        "deduplicate": {"keys": ["order_id"]},
        "quality": {"on_cast_error": "quarantine", "quarantine": {"path": format!("s3://{b}/{p}/quarantine/orders")},
                    "results": {"path": format!("s3://{b}/{p}/quality/silver"), "run_id": "day-1"}},
        "run_log": {"path": format!("s3://{b}/{p}/_runs/silver/orders")},
        "target": {"path": format!("s3://{b}/{p}/silver/orders"), "mode": "merge", "s3": s3_options()},
    })
}

#[tokio::test]
#[ignore = "needs S3: make test-integration"]
async fn s3_overwrite_merge_quarantine() {
    let p = prefix("merge");
    put_bronze(
        &format!("{p}/bronze/orders/part-00000-a.parquet"),
        vec![
            col("OrderID", strs(&[Some("1"), Some("2"), Some("x")])),
            col("Amount", strs(&[Some("10.5"), Some("20"), Some("3")])),
        ],
        T0,
    )
    .await;
    let job = orders_job(&p);
    let (code, result, stderr) = run_cli(&job);
    assert_eq!(code, 0, "{result} {stderr}");
    assert_eq!(result["rows_out"], 2);
    assert_eq!(result["rows_quarantined"], 1);
    let silver = read_s3(&format!("{p}/silver/orders")).await;
    assert_eq!(silver.len(), 1);
    assert_eq!(silver[0].1.num_rows(), 2);

    put_bronze(
        &format!("{p}/bronze/orders/part-00000-a.parquet"),
        vec![
            col("OrderID", strs(&[Some("2"), Some("3")])),
            col("Amount", strs(&[Some("21"), Some("30")])),
        ],
        T0 + HOUR,
    )
    .await;
    let (code, result, stderr) = run_cli(&job);
    assert_eq!(code, 0, "{result} {stderr}");
    assert_eq!(result["rows_total"], 3);
    let silver = read_s3(&format!("{p}/silver/orders")).await;
    assert_eq!(
        silver.len(),
        1,
        "old files are removed after the merge rewrite"
    );
    assert_eq!(
        sorted_pairs(&silver[0].1, "order_id", "amount"),
        [
            ("1".into(), "10.50".into()),
            ("2".into(), "21.00".into()),
            ("3".into(), "30.00".to_string())
        ]
    );
    let quarantine = read_s3(&format!("{p}/quarantine/orders")).await;
    assert_eq!(quarantine.len(), 1);
    assert_eq!(
        strings(&quarantine[0].1, "_rejection_reason"),
        [s("cast_failed:order_id")]
    );
    assert_one_result(&p).await;
    assert_a_record_of_the_run(&p, &result).await;
}

#[tokio::test]
#[ignore = "needs S3: make test-integration"]
async fn s3_partitioned_overwrite_and_escaping() {
    let p = prefix("parts");
    let b = bucket();
    put_bronze(
        &format!("{p}/bronze/c/country=BR/part-0.parquet"),
        vec![
            col("id", Int64Array::from(vec![1, 2])),
            col("city", strs(&[Some("São Paulo"), Some("a/b")])),
        ],
        T0,
    )
    .await;
    put_bronze(
        &format!("{p}/bronze/c/country=PT/part-0.parquet"),
        vec![
            col("id", Int64Array::from(vec![3])),
            col("city", strs(&[None])),
        ],
        T0,
    )
    .await;
    store()
        .put(
            &Path::parse(format!("{p}/bronze/c/_SUCCESS")).unwrap(),
            PutPayload::from_static(b""),
        )
        .await
        .unwrap();
    let job = json!({
        "version": 1,
        "source": {"path": format!("s3://{b}/{p}/bronze/c"), "s3": s3_options(), "where": "country IN ('BR', 'PT')"},
        "target": {"path": format!("s3://{b}/{p}/silver/c"), "partition_by": ["country", "city"], "compression": "zstd", "s3": s3_options()},
    });
    let (code, result, stderr) = run_cli(&job);
    assert_eq!(code, 0, "{result} {stderr}");
    assert_eq!(result["rows_in"], 3);
    let keys: Vec<String> = read_s3(&format!("{p}/silver/c"))
        .await
        .into_iter()
        .map(|(k, _)| k.rsplit_once('/').unwrap().0.to_string())
        .collect();
    assert_eq!(
        keys,
        [
            "country=BR/city=S\u{e3}o Paulo",
            "country=BR/city=a%2Fb",
            "country=PT/city=__HIVE_DEFAULT_PARTITION__"
        ]
    );
    // a second overwrite replaces every file
    let (code, result, _) = run_cli(&job);
    assert_eq!(code, 0, "{result}");
    assert_eq!(read_s3(&format!("{p}/silver/c")).await.len(), 3);
    // the silver table can be read back as bronze (escaped keys round-trip)
    let again = json!({
        "version": 1,
        "source": {"path": format!("s3://{b}/{p}/silver/c"), "s3": s3_options(), "where": "city = 'a/b'"},
        "transform": {"select": ["id", "country", "city"]},
        "target": {"path": format!("s3://{b}/{p}/silver2/c"), "s3": s3_options()},
    });
    let (code, result, stderr) = run_cli(&again);
    assert_eq!(code, 0, "{result} {stderr}");
    assert_eq!(result["rows_in"], 1);
}

#[tokio::test]
#[ignore = "needs S3: make test-integration"]
async fn s3_missing_bucket_is_runtime_error() {
    let job = json!({
        "version": 1,
        "source": {"path": "s3://no-such-bucket-rust-silver/x", "s3": s3_options()},
        "target": {"path": "s3://no-such-bucket-rust-silver/y", "s3": s3_options()},
    });
    let (code, result, _) = run_cli(&job);
    assert_eq!(code, 1, "{result}");
    assert_eq!(result["status"], "error");
}
