//! Integration tests against real services. Ignored by default; run them with
//! `make test-integration` (which starts moto when `TEST_S3_ENDPOINT` is unset), or:
//!
//! ```text
//! TEST_S3_ENDPOINT=http://127.0.0.1:9103 cargo test --test integration -- --ignored --test-threads 2
//! ```
//!
//! Services come from `TEST_PG`_* / `TEST_MYSQL`_* / `TEST_S3_ENDPOINT` (+ `TEST_S3_BUCKET`, default
//! `rust-bronze-test`, created beforehand). Each test creates its own `rust_bronze_*`
//! database and drops it at the end. With `TEST_PYTHON` pointing to a Python with pyarrow,
//! the Parquet output is also checked by `tests/verify_pyarrow.py` (an independent reader).

mod common;

use std::path::Path;
use std::sync::atomic::{AtomicUsize, Ordering};

use arrow_array::cast::AsArray;
use arrow_array::types::*;
use arrow_array::{Array, RecordBatch};
use arrow_schema::{DataType, TimeUnit};
use common::*;
use futures::TryStreamExt;
use mysql_async::prelude::Queryable;
use object_store::ObjectStore;
use serde_json::{Value, json};

static COUNTER: AtomicUsize = AtomicUsize::new(0);

fn unique(prefix: &str) -> String {
    format!(
        "rust_bronze_{prefix}_{}_{}",
        std::process::id(),
        COUNTER.fetch_add(1, Ordering::SeqCst)
    )
}

// ------------------------------------------------------------------ services

struct Pg {
    host: String,
    port: u16,
    user: String,
    password: String,
}

fn pg() -> Pg {
    Pg {
        host: env_or("TEST_PG_HOST", "localhost"),
        port: env_or("TEST_PG_PORT", "5432").parse().unwrap(),
        user: env_or("TEST_PG_USER", "test"),
        password: env_or("TEST_PG_PASSWORD", "test"),
    }
}

impl Pg {
    async fn client(&self, db: &str) -> tokio_postgres::Client {
        let (client, conn) = tokio_postgres::Config::new()
            .host(&self.host)
            .port(self.port)
            .user(&self.user)
            .password(&self.password)
            .dbname(db)
            .connect(tokio_postgres::NoTls)
            .await
            .expect("connect to test postgres");
        tokio::spawn(conn);
        client
    }

    /// Create a fresh database, run `setup` in it; dropped when the guard goes away.
    async fn database(&self, setup: &str) -> PgDb {
        let name = unique("pg");
        self.client("postgres")
            .await
            .batch_execute(&format!("CREATE DATABASE {name}"))
            .await
            .unwrap();
        self.client(&name).await.batch_execute(setup).await.unwrap();
        PgDb { name }
    }

    fn source(&self, db: &str) -> Value {
        json!({"type": "postgres", "host": self.host, "port": self.port, "database": db,
               "user": self.user, "password_env": PASSWORD_ENV})
    }
}

struct PgDb {
    name: String,
}

impl Drop for PgDb {
    fn drop(&mut self) {
        let name = self.name.clone();
        std::thread::spawn(move || {
            tokio::runtime::Runtime::new().unwrap().block_on(async {
                let _ = pg()
                    .client("postgres")
                    .await
                    .batch_execute(&format!("DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
                    .await;
            });
        })
        .join()
        .unwrap();
    }
}

struct My {
    host: String,
    port: u16,
    user: String,
    password: String,
}

fn my() -> My {
    My {
        host: env_or("TEST_MYSQL_HOST", "127.0.0.1"),
        port: env_or("TEST_MYSQL_PORT", "3306").parse().unwrap(),
        user: env_or("TEST_MYSQL_USER", "test"),
        password: env_or("TEST_MYSQL_PASSWORD", "test"),
    }
}

impl My {
    async fn conn(&self, db: Option<&str>) -> mysql_async::Conn {
        let opts = mysql_async::OptsBuilder::default()
            .ip_or_hostname(self.host.clone())
            .tcp_port(self.port)
            .user(Some(self.user.clone()))
            .pass(Some(self.password.clone()))
            .db_name(db.map(str::to_string))
            .prefer_socket(false);
        mysql_async::Conn::new(opts)
            .await
            .expect("connect to test mysql")
    }

    async fn database(&self, setup: &[&str]) -> MyDb {
        let name = unique("my");
        let mut conn = self.conn(None).await;
        conn.query_drop(format!("CREATE DATABASE {name}"))
            .await
            .unwrap();
        drop(conn);
        let mut conn = self.conn(Some(&name)).await;
        for statement in setup {
            conn.query_drop(*statement).await.unwrap();
        }
        let _ = conn.disconnect().await;
        MyDb { name }
    }

    fn source(&self, db: &str) -> Value {
        json!({"type": "mysql", "host": self.host, "port": self.port, "database": db,
               "user": self.user, "password_env": PASSWORD_ENV})
    }
}

struct MyDb {
    name: String,
}

impl Drop for MyDb {
    fn drop(&mut self) {
        let name = self.name.clone();
        std::thread::spawn(move || {
            tokio::runtime::Runtime::new().unwrap().block_on(async {
                let mut conn = my().conn(None).await;
                let _ = conn
                    .query_drop(format!("DROP DATABASE IF EXISTS {name}"))
                    .await;
                let _ = conn.disconnect().await;
            });
        })
        .join()
        .unwrap();
    }
}

fn pg_env() -> Vec<(&'static str, String)> {
    vec![(PASSWORD_ENV, pg().password)]
}

fn my_env() -> Vec<(&'static str, String)> {
    vec![(PASSWORD_ENV, my().password)]
}

fn s3_endpoint() -> String {
    std::env::var("TEST_S3_ENDPOINT").expect(
        "TEST_S3_ENDPOINT is not set: run `make test-integration` (it starts moto) or point it to an S3 endpoint",
    )
}

fn s3_bucket() -> String {
    env_or("TEST_S3_BUCKET", "rust-bronze-test")
}

fn s3_env(mut base: Vec<(&'static str, String)>) -> Vec<(&'static str, String)> {
    base.push(("AWS_ACCESS_KEY_ID", env_or("AWS_ACCESS_KEY_ID", "test")));
    base.push((
        "AWS_SECRET_ACCESS_KEY",
        env_or("AWS_SECRET_ACCESS_KEY", "test"),
    ));
    base.push(("AWS_REGION", env_or("AWS_REGION", "us-east-1")));
    base
}

fn s3_target(prefix: &str, mode: &str) -> Value {
    json!({"path": format!("s3://{}/{prefix}", s3_bucket()), "mode": mode,
           "s3": {"endpoint_url": s3_endpoint(), "allow_http": s3_endpoint().starts_with("http://")}})
}

/// Download every object of an S3 prefix into a local directory (for reading).
async fn download_s3(prefix: &str, into: &Path) -> Vec<String> {
    let store = object_store::aws::AmazonS3Builder::new()
        .with_bucket_name(s3_bucket())
        .with_endpoint(s3_endpoint())
        .with_allow_http(true)
        .with_region(env_or("AWS_REGION", "us-east-1"))
        .with_access_key_id(env_or("AWS_ACCESS_KEY_ID", "test"))
        .with_secret_access_key(env_or("AWS_SECRET_ACCESS_KEY", "test"))
        .build()
        .unwrap();
    let base = object_store::path::Path::parse(prefix).unwrap();
    let objects: Vec<_> = store.list(Some(&base)).try_collect().await.unwrap();
    let mut names = Vec::new();
    for meta in objects {
        let relative: Vec<String> = meta
            .location
            .prefix_match(&base)
            .unwrap()
            .map(|p| p.as_ref().to_string())
            .collect();
        let relative = relative.join("/");
        let bytes = object_store::ObjectStoreExt::get(&store, &meta.location)
            .await
            .unwrap()
            .bytes()
            .await
            .unwrap();
        let local = into.join(&relative);
        std::fs::create_dir_all(local.parent().unwrap()).unwrap();
        std::fs::write(local, bytes).unwrap();
        names.push(relative);
    }
    names.sort();
    names
}

fn pyarrow_verify(dir: &Path, case: &str) {
    let Ok(python) = std::env::var("TEST_PYTHON") else {
        eprintln!("TEST_PYTHON not set: skipping the pyarrow check of {case}");
        return;
    };
    let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/verify_pyarrow.py");
    let out = std::process::Command::new(python)
        .arg("-I")
        .arg(script)
        .arg(dir)
        .arg(case)
        .output()
        .expect("run python");
    assert!(
        out.status.success(),
        "pyarrow verification of {case} failed:\n{}\n{}",
        String::from_utf8_lossy(&out.stdout),
        String::from_utf8_lossy(&out.stderr)
    );
}

// ------------------------------------------------------------------ helpers

fn concat(batches: &[RecordBatch]) -> RecordBatch {
    arrow_select::concat::concat_batches(&batches[0].schema(), batches).unwrap()
}

fn col<'a>(batch: &'a RecordBatch, name: &str) -> &'a dyn Array {
    batch
        .column_by_name(name)
        .unwrap_or_else(|| panic!("no column {name}"))
        .as_ref()
}

fn sorted_by_id(batch: &RecordBatch) -> RecordBatch {
    let ids = batch.column_by_name("id").unwrap();
    let indices = arrow_ord_sort(ids);
    arrow_select::take::take_record_batch(batch, &indices).unwrap()
}

fn arrow_ord_sort(ids: &dyn Array) -> arrow_array::UInt32Array {
    let values: Vec<i64> = match ids.data_type() {
        DataType::Int32 => ids
            .as_primitive::<Int32Type>()
            .values()
            .iter()
            .map(|v| i64::from(*v))
            .collect(),
        DataType::Int64 => ids
            .as_primitive::<Int64Type>()
            .values()
            .iter()
            .copied()
            .collect(),
        other => panic!("id type {other}"),
    };
    let mut order: Vec<u32> = (0..u32::try_from(values.len()).unwrap()).collect();
    order.sort_by_key(|i| values[usize::try_from(*i).unwrap()]);
    arrow_array::UInt32Array::from(order)
}

fn decimal128_at(batch: &RecordBatch, name: &str, row: usize) -> i128 {
    col(batch, name).as_primitive::<Decimal128Type>().value(row)
}

fn timestamp_at(batch: &RecordBatch, name: &str, row: usize) -> i64 {
    col(batch, name)
        .as_primitive::<TimestampMicrosecondType>()
        .value(row)
}

fn text_at<'a>(batch: &'a RecordBatch, name: &str, row: usize) -> &'a str {
    col(batch, name).as_string::<i32>().value(row)
}

fn assert_pg_all_types_schema(batch: &RecordBatch) {
    let schema = batch.schema();
    let ty = |name: &str| schema.field_with_name(name).unwrap().data_type().clone();
    assert_eq!(ty("id"), DataType::Int32);
    assert_eq!(ty("small"), DataType::Int16);
    assert_eq!(ty("big"), DataType::Int64);
    assert_eq!(ty("amount"), DataType::Decimal128(12, 2));
    assert_eq!(ty("wide"), DataType::Decimal256(40, 5));
    assert_eq!(ty("free"), DataType::Utf8);
    assert_eq!(ty("r"), DataType::Float32);
    assert_eq!(ty("d"), DataType::Float64);
    assert_eq!(ty("flag"), DataType::Boolean);
    assert_eq!(ty("born"), DataType::Date32);
    assert_eq!(ty("seen"), DataType::Timestamp(TimeUnit::Microsecond, None));
    assert_eq!(
        ty("seen_tz"),
        DataType::Timestamp(TimeUnit::Microsecond, Some("UTC".into()))
    );
    assert_eq!(ty("at_time"), DataType::Time64(TimeUnit::Microsecond));
    assert_eq!(ty("raw"), DataType::Binary);
    for s in [
        "name", "code", "fixed", "doc", "docb", "uid", "dur", "tags", "ip", "feeling",
    ] {
        assert_eq!(ty(s), DataType::Utf8, "{s}");
    }
    assert_eq!(
        ty("_ingested_at"),
        DataType::Timestamp(TimeUnit::Microsecond, Some("UTC".into()))
    );
    assert_eq!(ty("_source"), DataType::Utf8);
    assert_eq!(
        schema.field_with_name("docb").unwrap().metadata()["source_type"],
        "jsonb"
    );
}

fn assert_pg_all_types_values(batch: &RecordBatch) {
    assert_eq!(decimal128_at(batch, "amount", 0), 123_456);
    assert_eq!(decimal128_at(batch, "amount", 2), -1);
    assert!(col(batch, "amount").is_null(1));
    assert_eq!(
        col(batch, "big").as_primitive::<Int64Type>().value(0),
        9_000_000_000
    );
    assert_eq!(text_at(batch, "free", 0), "3.14159265358979323846");
    assert_eq!(text_at(batch, "name", 0), "héllo");
    assert_eq!(text_at(batch, "fixed", 0), "ab ");
    assert_eq!(
        col(batch, "born").as_primitive::<Date32Type>().value(0),
        19_782
    );
    assert!(col(batch, "born").is_null(2), "infinity -> NULL");
    assert_eq!(timestamp_at(batch, "seen", 0), 1_704_164_645_123_456);
    assert_eq!(timestamp_at(batch, "seen_tz", 0), 1_704_157_445_000_000);
    assert_eq!(
        col(batch, "at_time")
            .as_primitive::<Time64MicrosecondType>()
            .value(0),
        45_296_500_000
    );
    assert_eq!(text_at(batch, "docb", 0), "{\"b\": 2}");
    assert_eq!(
        text_at(batch, "uid", 0),
        "a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11"
    );
    assert_eq!(
        col(batch, "raw").as_binary::<i32>().value(0),
        [0xde, 0xad, 0xbe, 0xef]
    );
    assert_eq!(text_at(batch, "dur", 0), "P1DT2H");
    assert_eq!(text_at(batch, "tags", 0), "{1,2}");
    assert_eq!(text_at(batch, "ip", 2), "::1");
    assert_eq!(text_at(batch, "feeling", 0), "happy");
    assert!(!col(batch, "flag").as_boolean().value(2));
}

fn assert_mysql_all_types_schema(batch: &RecordBatch) {
    let schema = batch.schema();
    let ty = |name: &str| schema.field_with_name(name).unwrap().data_type().clone();
    assert_eq!(ty("flag"), DataType::Boolean);
    assert_eq!(ty("tiny"), DataType::Int8);
    assert_eq!(ty("usmall"), DataType::UInt16);
    assert_eq!(ty("med"), DataType::Int32);
    assert_eq!(ty("ubig"), DataType::UInt64);
    assert_eq!(ty("amount"), DataType::Decimal128(12, 2));
    assert_eq!(ty("wide"), DataType::Decimal256(65, 30));
    assert_eq!(ty("f"), DataType::Float32);
    assert_eq!(ty("d"), DataType::Float64);
    assert_eq!(ty("born"), DataType::Date32);
    assert_eq!(ty("seen"), DataType::Timestamp(TimeUnit::Microsecond, None));
    assert_eq!(
        ty("seen_ts"),
        DataType::Timestamp(TimeUnit::Microsecond, Some("UTC".into()))
    );
    assert_eq!(ty("yr"), DataType::Int16);
    assert_eq!(ty("bit1"), DataType::Boolean);
    assert_eq!(ty("bits"), DataType::UInt64);
    assert_eq!(ty("raw"), DataType::Binary);
    assert_eq!(ty("vb"), DataType::Binary);
    for s in ["name", "body", "doc", "at_time", "mood"] {
        assert_eq!(ty(s), DataType::Utf8, "{s}");
    }
    assert_eq!(
        schema.field_with_name("doc").unwrap().metadata()["source_type"],
        "json"
    );
}

fn assert_mysql_all_types_values(batch: &RecordBatch) {
    assert!(col(batch, "flag").as_boolean().value(0));
    assert_eq!(
        col(batch, "ubig").as_primitive::<UInt64Type>().value(0),
        u64::MAX
    );
    assert_eq!(decimal128_at(batch, "amount", 0), 123_456);
    assert_eq!(decimal128_at(batch, "amount", 2), -1);
    assert_eq!(
        col(batch, "wide")
            .as_primitive::<Decimal256Type>()
            .value_as_string(0),
        "12345678901234567890123456789012345.123456789012345678901234567890"
    );
    assert_eq!(text_at(batch, "name", 0), "héllo");
    assert_eq!(
        col(batch, "born").as_primitive::<Date32Type>().value(0),
        19_782
    );
    assert_eq!(
        col(batch, "born").as_primitive::<Date32Type>().value(2),
        -354_285
    );
    assert_eq!(timestamp_at(batch, "seen", 0), 1_704_164_645_123_456);
    assert_eq!(timestamp_at(batch, "seen_ts", 0), 1_704_164_645_123_000);
    assert_eq!(timestamp_at(batch, "seen_ts", 2), 1_000_000);
    assert_eq!(text_at(batch, "at_time", 0), "-26:03:04.500");
    assert_eq!(col(batch, "yr").as_primitive::<Int16Type>().value(0), 2024);
    assert_eq!(
        col(batch, "bits").as_primitive::<UInt64Type>().value(0),
        0b0001_0000_0010
    );
    assert_eq!(
        col(batch, "raw").as_binary::<i32>().value(0),
        [0xde, 0xad, 0xbe, 0xef]
    );
    assert_eq!(text_at(batch, "mood", 2), "sad");
    assert!(
        col(batch, "amount").is_null(1)
            && col(batch, "seen").is_null(1)
            && col(batch, "flag").is_null(1)
    );
}

fn check_summary(summary: &Value, rows: u64, target: &str) {
    assert_eq!(summary["status"], "ok");
    assert_eq!(summary["engine"], "rust");
    assert_eq!(summary["layer"], "bronze");
    assert_eq!(summary["rows"], rows);
    assert_eq!(summary["target"], target);
    for key in ["started_at", "finished_at"] {
        let ts = summary[key].as_str().unwrap();
        assert!(ts.ends_with('Z') && ts.len() == 20, "{key}={ts}");
    }
    for file in summary["files"].as_array().unwrap() {
        let name = file.as_str().unwrap().rsplit('/').next().unwrap();
        assert!(file_name_ok(name), "file name {name}");
    }
}

/// `columns` in the result line against the schema of a file of the run (without partitions).
fn check_columns(summary: &Value, batch: &RecordBatch) {
    let written = rust_bronze::columns::of(&batch.schema());
    assert_eq!(summary["columns"], json!(written));
}

// ------------------------------------------------------------------ postgres

const PG_SETUP: &str = r#"
CREATE TYPE mood AS ENUM ('happy', 'sad');
CREATE TABLE public.all_types (
    id integer PRIMARY KEY, small smallint, big bigint,
    amount numeric(12,2), wide numeric(40,5), free numeric,
    r real, d double precision, name text, code varchar(10), fixed char(3), flag boolean,
    born date, seen timestamp, seen_tz timestamptz, at_time time,
    doc json, docb jsonb, uid uuid, raw bytea, dur interval, tags integer[], ip inet,
    feeling mood, country text
);
INSERT INTO public.all_types VALUES
 (1, 1, 9000000000, 1234.56, 12345678901234567890123456789012345.12345, 3.14159265358979323846,
  1.5, 2.25, 'héllo', 'A', 'ab', true, '2024-02-29', '2024-01-02 03:04:05.123456',
  '2024-01-02 03:04:05+02', '12:34:56.5', '{"a": 1}', '{"b": 2}',
  'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11', '\xdeadbeef', '1 day 02:00:00', '{1,2}', '10.0.0.1', 'happy', 'BR'),
 (2, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
  NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, 'US'),
 (3, -32768, -1, -0.01, 0, 0, -0.5, 1e300, '', 'B', 'xyz', false, 'infinity', '1999-12-31 23:59:59',
  '1970-01-01 00:00:00+00', '00:00:00', '[]', '[]', 'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a12', '',
  '-1 days', '{}', '::1', 'sad', 'BR');
CREATE TABLE public.empty_table (id bigint, label text, amount numeric(5,1));
CREATE TABLE public.events AS
  SELECT g AS id, (ARRAY['a','b','c'])[1 + g % 3] AS kind, DATE '2024-01-01' + (g % 2) AS day,
         md5(g::text) AS payload
  FROM generate_series(1, 2500) g;
"#;

#[tokio::test(flavor = "multi_thread")]
#[ignore = "needs PostgreSQL (TEST_PG_*)"]
async fn postgres_all_types_table_overwrite_local() {
    let pg = pg();
    let db = pg.database(PG_SETUP).await;
    let out = tempfile::tempdir().unwrap();
    let target = out.path().join("all_types");
    let target_s = target.to_string_lossy().to_string();
    let mut source = pg.source(&db.name);
    source["table"] = json!("public.all_types");
    let job = json!({"version": 1, "source": source, "target": {"path": target_s}});

    let first = run_job(&job, &pg_env()).ok();
    let summary = first.summary();
    check_summary(&summary, 3, &target_s);
    assert_eq!(summary["files"].as_array().unwrap().len(), 1);
    assert!(
        first.stderr.contains("written as NULL"),
        "infinity date warning"
    );

    let batch = sorted_by_id(&concat(&read_dir_batches(&target)));
    check_columns(&summary, &batch);
    assert_pg_all_types_schema(&batch);
    assert_pg_all_types_values(&batch);
    let src = col(&batch, "_source").as_string::<i32>();
    let expected_source = format!(
        "postgres://{}:{}/{}/public.all_types",
        pg.host, pg.port, db.name
    );
    assert!((0..3).all(|i| src.value(i) == expected_source));
    let ingested = col(&batch, "_ingested_at").as_primitive::<TimestampMicrosecondType>();
    assert!((0..3).all(|i| ingested.value(i) == ingested.value(0)));

    pyarrow_verify(&target, "pg_all_types");

    // overwrite: only the second run's file remains, no staging left behind
    let second = run_job(&job, &pg_env()).ok().summary();
    let files: Vec<String> = data_files(&target)
        .iter()
        .map(|p| {
            p.strip_prefix(&target)
                .unwrap()
                .to_string_lossy()
                .to_string()
        })
        .collect();
    assert_eq!(json!(files), second["files"]);
    assert_ne!(second["files"], summary["files"]);
    assert_eq!(all_paths(&target), files, "no staging or old files");
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "needs PostgreSQL (TEST_PG_*)"]
async fn postgres_query_cursor_append_and_error_if_exists() {
    let pg = pg();
    let db = pg.database(PG_SETUP).await;
    let out = tempfile::tempdir().unwrap();
    let target = out.path().join("events").to_string_lossy().to_string();
    let mut source = pg.source(&db.name);
    source["query"] = json!("SELECT id, kind FROM public.events WHERE id <= 1000 ORDER BY id;");
    source["fetch_size"] = json!(300);
    let job = json!({"version": 1, "source": source,
        "target": {"path": format!("file://{target}"), "mode": "append", "compression": "zstd"},
        "engine_options": {"rust": {"postgres_protocol": "cursor", "max_rows_per_file": 400},
                           "spark": {"num_partitions": 4}}});
    let first = run_job(&job, &pg_env()).ok().summary();
    assert_eq!(first["rows"], 1000);
    assert_eq!(
        first["files"].as_array().unwrap().len(),
        3,
        "400 + 400 + 200 rows"
    );
    let second = run_job(&job, &pg_env()).ok().summary();
    assert_eq!(second["files"].as_array().unwrap().len(), 3);

    let dir = Path::new(&target);
    let files = data_files(dir);
    assert_eq!(files.len(), 6, "append keeps the first run's files");
    let batch = concat(&read_dir_batches(dir));
    assert_eq!(batch.num_rows(), 2000);
    check_columns(&second, &batch);
    let src = col(&batch, "_source").as_string::<i32>();
    assert!(src.value(0).ends_with(&format!("/{}/query", db.name)));
    let per_file: Vec<usize> = data_files(dir)
        .iter()
        .map(|p| {
            read_parquet(p)
                .iter()
                .map(arrow_array::RecordBatch::num_rows)
                .sum()
        })
        .collect();
    assert!(per_file.iter().all(|n| *n <= 400), "{per_file:?}");

    let mut strict = job.clone();
    strict["target"]["mode"] = json!("error_if_exists");
    let run = run_job(&strict, &pg_env());
    assert_eq!(run.code, 1, "{}", run.stderr);
    assert!(run.stderr.contains("error_if_exists"));
    assert_eq!(data_files(dir).len(), 6, "nothing written");

    let mut fresh = strict.clone();
    fresh["target"]["path"] = json!(out.path().join("fresh").to_string_lossy());
    assert_eq!(run_job(&fresh, &pg_env()).ok().summary()["rows"], 1000);
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "needs PostgreSQL (TEST_PG_*)"]
async fn postgres_partition_by_and_empty_table() {
    let pg = pg();
    let db = pg.database(PG_SETUP).await;
    let out = tempfile::tempdir().unwrap();

    let target = out.path().join("events");
    let mut source = pg.source(&db.name);
    source["table"] = json!("events");
    let job = json!({"version": 1, "source": source,
        "target": {"path": target.to_string_lossy(), "partition_by": ["day", "kind"], "add_metadata_columns": false},
        "engine_options": {"rust": {"batch_size": 500, "max_open_files": 2}}});
    let summary = run_job(&job, &pg_env()).ok().summary();
    assert_eq!(summary["rows"], 2500);
    let files: Vec<&str> = summary["files"]
        .as_array()
        .unwrap()
        .iter()
        .map(|f| f.as_str().unwrap())
        .collect();
    for file in &files {
        assert!(file.starts_with("day=2024-01-0"), "{file}");
        assert!(file.contains("/kind="), "{file}");
    }
    let dirs: std::collections::BTreeSet<&str> = files
        .iter()
        .map(|f| f.rsplit_once('/').unwrap().0)
        .collect();
    assert_eq!(dirs.len(), 6, "2 days x 3 kinds: {dirs:?}");
    let batch = concat(&read_dir_batches(&target));
    assert_eq!(batch.num_rows(), 2500);
    assert!(batch.column_by_name("day").is_none() && batch.column_by_name("kind").is_none());
    assert!(
        batch.column_by_name("_source").is_none(),
        "metadata columns disabled"
    );
    pyarrow_verify(&target, "pg_events_partitioned");

    let empty = out.path().join("empty");
    let mut source = pg.source(&db.name);
    source["table"] = json!("public.empty_table");
    let job = json!({"version": 1, "source": source, "target": {"path": empty.to_string_lossy()}});
    let summary = run_job(&job, &pg_env()).ok().summary();
    assert_eq!(summary["rows"], 0);
    assert_eq!(summary["files"].as_array().unwrap().len(), 1);
    let files = data_files(&empty);
    let file = std::fs::File::open(&files[0]).unwrap();
    let reader =
        parquet::arrow::arrow_reader::ParquetRecordBatchReaderBuilder::try_new(file).unwrap();
    let schema = reader.schema().clone();
    assert_eq!(
        schema.field_with_name("amount").unwrap().data_type(),
        &DataType::Decimal128(5, 1)
    );
    assert_eq!(reader.metadata().file_metadata().num_rows(), 0);
    pyarrow_verify(&empty, "pg_empty");

    // a missing table is a runtime failure (exit 1)
    let mut source = pg.source(&db.name);
    source["table"] = json!("public.nope");
    let run = run_job(
        &json!({"version": 1, "source": source, "target": {"path": out.path().join("x").to_string_lossy()}}),
        &pg_env(),
    );
    assert_eq!(run.code, 1);
    assert!(run.stderr.contains("does not exist"), "{}", run.stderr);
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "needs PostgreSQL (TEST_PG_*) and S3 (TEST_S3_ENDPOINT)"]
async fn postgres_to_s3_overwrite() {
    let pg = pg();
    let db = pg.database(PG_SETUP).await;
    let prefix = format!("bronze/{}/events", db.name);
    let mut source = pg.source(&db.name);
    source["table"] = json!("public.events");
    let records = format!("_runs/{}/events", db.name);
    let job = json!({"version": 1, "source": source, "target": s3_target(&prefix, "overwrite"),
        "engine_options": {"rust": {"max_rows_per_file": 1000, "s3_part_size": 5_242_880}},
        "run_log": {"path": format!("s3://{}/{records}", s3_bucket())}});
    let first = run_job(&job, &s3_env(pg_env())).ok().summary();
    assert_eq!(first["rows"], 2500);
    assert_eq!(first["files"].as_array().unwrap().len(), 3);
    let second = run_job(&job, &s3_env(pg_env())).ok().summary();

    let local = tempfile::tempdir().unwrap();
    let names = download_s3(&prefix, local.path()).await;
    assert_eq!(
        json!(names),
        second["files"],
        "only the second run's files, no staging"
    );
    let batch = concat(&read_dir_batches(local.path()));
    assert_eq!(batch.num_rows(), 2500);
    pyarrow_verify(local.path(), "pg_events");

    let logged = tempfile::tempdir().unwrap();
    let names = download_s3(&records, logged.path()).await;
    assert_eq!(names.len(), 2, "one record per run");
    let last = format!("{}.json", second["run_id"].as_str().unwrap());
    let text = std::fs::read_to_string(logged.path().join(last)).unwrap();
    let record: Value = serde_json::from_str(&text).unwrap();
    assert_eq!(record["job"], job);
}

// ------------------------------------------------------------------ mysql

const MY_SETUP: &[&str] = &[
    "CREATE TABLE all_types (
        id INT PRIMARY KEY, flag TINYINT(1), tiny TINYINT, usmall SMALLINT UNSIGNED, med MEDIUMINT,
        ubig BIGINT UNSIGNED, amount DECIMAL(12,2), wide DECIMAL(65,30), f FLOAT, d DOUBLE,
        name VARCHAR(50), body TEXT, doc JSON, born DATE, seen DATETIME(6), seen_ts TIMESTAMP(3) NULL,
        at_time TIME(3), yr YEAR, mood ENUM('happy','sad'), bit1 BIT(1), bits BIT(12), raw BLOB, vb VARBINARY(8),
        country VARCHAR(2)
    ) CHARSET utf8mb4",
    "INSERT INTO all_types VALUES
      (1, 1, -128, 65535, -8388608, 18446744073709551615, 1234.56, 12345678901234567890123456789012345.123456789012345678901234567890,
       1.5, 2.25, 'héllo', 'long text', '{\"a\": 1}', '2024-02-29', '2024-01-02 03:04:05.123456', '2024-01-02 03:04:05.123',
       '-26:03:04.500', 2024, 'happy', b'1', b'000100000010', x'DEADBEEF', x'0102', 'BR'),
      (2, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL,
       NULL, NULL, NULL, NULL, 'US'),
      (3, 0, 127, 0, 0, 0, -0.01, 0, -0.5, 1e300, '', '', '[]', '1000-01-01', '1999-12-31 23:59:59', '1970-01-01 00:00:01',
       '00:00:00', 1901, 'sad', b'0', b'0', '', '', 'BR')",
    "CREATE TABLE empty_table (id BIGINT, label VARCHAR(10), amount DECIMAL(5,1))",
];

#[tokio::test(flavor = "multi_thread")]
#[ignore = "needs MySQL (TEST_MYSQL_*)"]
async fn mysql_all_types_table_local() {
    let my = my();
    let db = my.database(MY_SETUP).await;
    let out = tempfile::tempdir().unwrap();
    let target = out.path().join("all_types");
    let mut source = my.source(&db.name);
    source["table"] = json!(format!("{}.all_types", db.name));
    let job = json!({"version": 1, "source": source, "target": {"path": target.to_string_lossy(), "compression": "gzip"}});
    let summary = run_job(&job, &my_env()).ok().summary();
    check_summary(&summary, 3, &target.to_string_lossy());

    let batch = sorted_by_id(&concat(&read_dir_batches(&target)));
    assert_mysql_all_types_schema(&batch);
    assert_mysql_all_types_values(&batch);
    let src = col(&batch, "_source").as_string::<i32>();
    assert_eq!(
        src.value(0),
        format!(
            "mysql://{}:{}/{}/{}.all_types",
            my.host, my.port, db.name, db.name
        )
    );
    pyarrow_verify(&target, "mysql_all_types");

    // tinyint(1) as int8 on request
    let mut job_int = job.clone();
    job_int["target"]["path"] = json!(out.path().join("as_int").to_string_lossy());
    job_int["engine_options"] = json!({"rust": {"tinyint1_as_boolean": false}});
    run_job(&job_int, &my_env()).ok();
    let batch = concat(&read_dir_batches(&out.path().join("as_int")));
    assert_eq!(
        batch.schema().field_with_name("flag").unwrap().data_type(),
        &DataType::Int8
    );
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "needs MySQL (TEST_MYSQL_*) and S3 (TEST_S3_ENDPOINT)"]
async fn mysql_query_partitioned_to_s3_and_empty() {
    let my = my();
    let db = my.database(MY_SETUP).await;
    let prefix = format!("bronze/{}/by_country", db.name);
    let mut source = my.source(&db.name);
    source["query"] = json!("SELECT id, name, amount, country FROM all_types");
    let job = json!({"version": 1, "source": source,
        "target": {"partition_by": ["country"], "mode": "error_if_exists", "compression": "none",
                   "path": format!("s3://{}/{prefix}", s3_bucket()),
                   "s3": {"endpoint_url": s3_endpoint(), "allow_http": true, "region": "us-east-1"}},
        "engine_options": {"rust": {"keep_partition_columns": true}}});
    let summary = run_job(&job, &s3_env(my_env())).ok().summary();
    assert_eq!(summary["rows"], 3);
    let local = tempfile::tempdir().unwrap();
    let names = download_s3(&prefix, local.path()).await;
    assert_eq!(json!(names), summary["files"]);
    assert!(names.iter().any(|n| n.starts_with("country=BR/")));
    assert!(names.iter().any(|n| n.starts_with("country=US/")));
    let batch = concat(&read_dir_batches(local.path()));
    assert_eq!(batch.num_rows(), 3);
    assert!(
        batch.column_by_name("country").is_some(),
        "keep_partition_columns"
    );
    assert!(
        col(&batch, "_source")
            .as_string::<i32>()
            .value(0)
            .ends_with("/query")
    );

    let run = run_job(&job, &s3_env(my_env()));
    assert_eq!(run.code, 1, "error_if_exists on a non-empty prefix");

    let out = tempfile::tempdir().unwrap();
    let mut source = my.source(&db.name);
    source["table"] = json!("empty_table");
    let empty = run_job(
        &json!({"version": 1, "source": source, "target": {"path": out.path().to_string_lossy()}}),
        &my_env(),
    )
    .ok()
    .summary();
    assert_eq!(empty["rows"], 0);
    assert_eq!(data_files(out.path()).len(), 1);
    let file = std::fs::File::open(&data_files(out.path())[0]).unwrap();
    let reader =
        parquet::arrow::arrow_reader::ParquetRecordBatchReaderBuilder::try_new(file).unwrap();
    assert_eq!(
        reader
            .schema()
            .field_with_name("amount")
            .unwrap()
            .data_type(),
        &DataType::Decimal128(5, 1)
    );
}
