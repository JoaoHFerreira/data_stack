//! Target storage (`object_store)`: the local filesystem or S3, both seen as a flat store of
//! objects whose paths are relative to `target.path`.
//!
//! Every file of a run is first written below `_staging-<run uuid>/` inside the target (a
//! prefix starting with `_`, which readers ignore) and only moved to its final name by
//! [`Storage::commit`] once every file is complete. See the README ("Write modes and
//! safety") for the full protocol.

use std::collections::HashSet;
use std::sync::Arc;

use anyhow::{Context, anyhow};
use futures::{StreamExt, TryStreamExt, stream};
use object_store::aws::{AmazonS3Builder, AmazonS3ConfigKey};
use object_store::buffered::BufWriter;
use object_store::local::LocalFileSystem;
use object_store::path::Path;
use object_store::prefix::PrefixStore;
use object_store::{ObjectStore, ObjectStoreExt, PutPayload};
use tracing::{debug, info, warn};

use crate::job::WriteMode;
use crate::plan::{Location, S3Plan, TargetPlan};

/// Buffer size for local files (written as one multipart upload of large chunks).
const LOCAL_BUFFER: usize = 8 * 1024 * 1024;
/// Concurrent object operations while committing (moves, deletes).
const COMMIT_CONCURRENCY: usize = 8;

pub struct Storage {
    store: Arc<dyn ObjectStore>,
    location: Location,
    part_size: usize,
    concurrency: usize,
}

/// A file written below the staging prefix, and where it goes on commit.
#[derive(Debug, Clone)]
pub struct StagedFile {
    pub index: usize,
    pub staged: Path,
    /// Final path relative to the target (`part-00000-<uuid>.parquet`, `dt=x/part-...`).
    pub relative: String,
    pub rows: u64,
    pub bytes: u64,
}

impl Storage {
    pub fn open(target: &TargetPlan) -> anyhow::Result<Self> {
        Self::at(&target.location, &target.s3)
    }

    /// A folder that is not the dataset itself, such as `run_log.path`.
    pub fn at(location: &Location, s3: &S3Plan) -> anyhow::Result<Self> {
        let (store, part_size): (Arc<dyn ObjectStore>, usize) = match location {
            Location::Local(dir) => {
                std::fs::create_dir_all(dir)
                    .with_context(|| format!("creating the directory {}", dir.display()))?;
                let fs = LocalFileSystem::new_with_prefix(dir)
                    .with_context(|| format!("opening the directory {}", dir.display()))?
                    .with_automatic_cleanup(true);
                (Arc::new(fs), LOCAL_BUFFER)
            }
            Location::S3 { bucket, prefix } => {
                // Environment first (AWS_* variables, web identity / IRSA, container and
                // instance credentials), then the job's explicit settings win.
                let mut builder = AmazonS3Builder::from_env()
                    .with_bucket_name(bucket)
                    .with_virtual_hosted_style_request(s3.virtual_hosted_style);
                if let Some(region) = &s3.region {
                    builder = builder.with_region(region);
                }
                if let Some(endpoint) = &s3.endpoint_url {
                    builder = builder
                        .with_endpoint(endpoint)
                        .with_config(AmazonS3ConfigKey::S3Endpoint, endpoint);
                }
                if let Some(allow_http) = s3.allow_http {
                    builder = builder.with_allow_http(allow_http);
                }
                let store = builder.build().context("configuring the S3 client")?;
                (
                    Arc::new(PrefixStore::new(store, Path::parse(prefix)?)),
                    s3.part_size,
                )
            }
        };
        Ok(Storage {
            store,
            location: location.clone(),
            part_size,
            concurrency: s3.concurrency,
        })
    }

    pub fn describe(&self) -> String {
        match &self.location {
            Location::Local(dir) => dir.display().to_string(),
            Location::S3 { bucket, prefix } => format!("s3://{bucket}/{prefix}"),
        }
    }

    /// Every object below the target (recursively).
    pub async fn list(&self) -> anyhow::Result<Vec<Path>> {
        self.store
            .list(None)
            .map_ok(|meta| meta.location)
            .try_collect()
            .await
            .with_context(|| format!("listing {}", self.describe()))
    }

    /// True if the target holds at least one object (one LIST request).
    pub async fn has_objects(&self) -> anyhow::Result<bool> {
        let mut listing = self.store.list(None);
        match listing.next().await {
            None => Ok(false),
            Some(Ok(_)) => Ok(true),
            Some(Err(err)) => {
                Err(anyhow!(err)).with_context(|| format!("listing {}", self.describe()))
            }
        }
    }

    /// An async Parquet sink for `path` (multipart upload with `s3_concurrency` parts in
    /// flight on S3).
    pub fn parquet_sink(&self, path: &Path) -> BufWriter {
        BufWriter::with_capacity(self.store.clone(), path.clone(), self.part_size)
            .with_max_concurrency(self.concurrency)
    }

    /// Write one small file.
    pub async fn put_text(&self, name: &str, text: String) -> anyhow::Result<()> {
        self.store
            .put(&Path::parse(name)?, PutPayload::from(text))
            .await
            .with_context(|| format!("writing {name} to {}", self.describe()))?;
        Ok(())
    }

    /// Delete every object below `prefix` (best effort cleanup of a staging prefix).
    pub async fn remove_prefix(&self, prefix: &Path) -> anyhow::Result<()> {
        let objects: Vec<Path> = self
            .store
            .list(Some(prefix))
            .map_ok(|meta| meta.location)
            .try_collect()
            .await?;
        self.delete(objects).await?;
        if let Location::Local(dir) = &self.location {
            let local = dir.join(prefix.as_ref());
            if local.exists() {
                std::fs::remove_dir_all(&local)
                    .with_context(|| format!("removing {}", local.display()))?;
            }
        }
        Ok(())
    }

    async fn delete(&self, paths: Vec<Path>) -> anyhow::Result<()> {
        if paths.is_empty() {
            return Ok(());
        }
        let count = paths.len();
        let locations = stream::iter(paths.into_iter().map(Ok)).boxed();
        self.store
            .delete_stream(locations)
            .try_collect::<Vec<_>>()
            .await
            .with_context(|| format!("deleting {count} objects in {}", self.describe()))?;
        Ok(())
    }

    /// Move the staged files into place, then apply the write mode.
    ///
    /// * The move is all or nothing as far as it can be: if one move fails, the files that
    ///   were already moved are deleted again and the previous dataset is untouched.
    /// * `overwrite`: once every new file is in place, every other object below the target
    ///   (the previous run's files, stale staging prefixes) is deleted.
    pub async fn commit(
        &self,
        staging: &Path,
        files: &[StagedFile],
        mode: WriteMode,
    ) -> anyhow::Result<()> {
        let finals: Vec<Path> = files
            .iter()
            .map(|f| Path::parse(&f.relative))
            .collect::<Result<_, _>>()?;

        if mode == WriteMode::ErrorIfExists && self.has_objects_outside(staging).await? {
            return Err(anyhow!(
                "{} already holds files (mode: error_if_exists); another writer added them during the run",
                self.describe()
            ));
        }

        let renames = files.iter().zip(&finals).map(|(file, to)| async move {
            self.store
                .rename(&file.staged, to)
                .await
                .with_context(|| format!("moving {} to {to}", file.staged))
                .map(|()| to.clone())
        });
        let results: Vec<anyhow::Result<Path>> = stream::iter(renames)
            .buffer_unordered(COMMIT_CONCURRENCY)
            .collect()
            .await;
        let mut moved = Vec::new();
        let mut first_error = None;
        for result in results {
            match result {
                Ok(path) => moved.push(path),
                Err(err) => first_error = first_error.or(Some(err)),
            }
        }
        if let Some(err) = first_error {
            warn!(
                moved = moved.len(),
                "commit failed; removing the files already moved"
            );
            if let Err(rollback) = self.delete(moved).await {
                warn!(error = %format!("{rollback:#}"), "rollback failed: some new files remain in the target");
            }
            return Err(err.context("committing the staged files"));
        }
        debug!(files = moved.len(), "staged files moved into place");

        if mode == WriteMode::Overwrite {
            let keep: HashSet<&Path> = finals.iter().collect();
            let old: Vec<Path> = self
                .list()
                .await?
                .into_iter()
                .filter(|path| !keep.contains(path))
                .collect();
            if !old.is_empty() {
                info!(files = old.len(), "overwrite: deleting the previous files");
            }
            self.delete(old).await.context(
                "overwrite: the new files are in place but some previous files could not be deleted; rerun the job to finish the overwrite",
            )?;
        }
        self.remove_prefix(staging).await
    }

    async fn has_objects_outside(&self, staging: &Path) -> anyhow::Result<bool> {
        Ok(self
            .list()
            .await?
            .iter()
            .any(|path| path.prefix_match(staging).is_none()))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::job::from_yaml;
    use crate::plan::build_with_env;

    fn local_target(dir: &std::path::Path, mode: &str) -> TargetPlan {
        let text = format!(
            "version: 1\nsource: {{type: postgres, host: h, database: d, user: u, table: t}}\ntarget: {{path: '{}', mode: {mode}}}\n",
            dir.display()
        );
        build_with_env(from_yaml(&text).unwrap(), |_| None)
            .unwrap()
            .target
    }

    async fn put(storage: &Storage, path: &str) {
        storage
            .store
            .put(&Path::parse(path).unwrap(), PutPayload::from_static(b"x"))
            .await
            .unwrap();
    }

    fn staged(index: usize, staging: &str, relative: &str) -> StagedFile {
        StagedFile {
            index,
            staged: Path::parse(format!("{staging}/{relative}")).unwrap(),
            relative: relative.into(),
            rows: 1,
            bytes: 1,
        }
    }

    async fn names(storage: &Storage) -> Vec<String> {
        let mut names: Vec<String> = storage
            .list()
            .await
            .unwrap()
            .iter()
            .map(std::string::ToString::to_string)
            .collect();
        names.sort();
        names
    }

    #[tokio::test]
    async fn overwrite_replaces_everything_and_cleans_staging() {
        let dir = tempfile::tempdir().unwrap();
        let storage = Storage::open(&local_target(dir.path(), "overwrite")).unwrap();
        put(&storage, "part-00000-old.parquet").await;
        put(&storage, "dt=2024-01-01/part-00001-old.parquet").await;
        put(&storage, "_staging-stale/part-00000-x.parquet").await;
        put(
            &storage,
            "_staging-run/dt=2024-01-02 10%3A00/part-00000-run.parquet",
        )
        .await;
        put(&storage, "_staging-run/part-00001-run.parquet").await;

        let files = [
            staged(
                0,
                "_staging-run",
                "dt=2024-01-02 10%3A00/part-00000-run.parquet",
            ),
            staged(1, "_staging-run", "part-00001-run.parquet"),
        ];
        storage
            .commit(
                &Path::parse("_staging-run").unwrap(),
                &files,
                WriteMode::Overwrite,
            )
            .await
            .unwrap();
        assert_eq!(
            names(&storage).await,
            [
                "dt=2024-01-02 10%3A00/part-00000-run.parquet",
                "part-00001-run.parquet"
            ]
        );
        // literal %3A on disk (hive escaping, like Spark), empty directories removed
        assert!(dir.path().join("dt=2024-01-02 10%3A00").is_dir());
        assert!(!dir.path().join("_staging-run").exists());
        assert!(!dir.path().join("dt=2024-01-01").exists());
    }

    #[tokio::test]
    async fn append_keeps_existing_files() {
        let dir = tempfile::tempdir().unwrap();
        let storage = Storage::open(&local_target(dir.path(), "append")).unwrap();
        put(&storage, "part-00000-old.parquet").await;
        put(&storage, "_staging-run/part-00000-run.parquet").await;
        let files = [staged(0, "_staging-run", "part-00000-run.parquet")];
        storage
            .commit(
                &Path::parse("_staging-run").unwrap(),
                &files,
                WriteMode::Append,
            )
            .await
            .unwrap();
        assert_eq!(
            names(&storage).await,
            ["part-00000-old.parquet", "part-00000-run.parquet"]
        );
    }

    #[tokio::test]
    async fn failed_commit_rolls_back() {
        let dir = tempfile::tempdir().unwrap();
        let storage = Storage::open(&local_target(dir.path(), "overwrite")).unwrap();
        put(&storage, "part-00000-old.parquet").await;
        put(&storage, "_staging-run/part-00000-run.parquet").await;
        let files = [
            staged(0, "_staging-run", "part-00000-run.parquet"),
            staged(1, "_staging-run", "part-00001-missing.parquet"),
        ];
        let err = storage
            .commit(
                &Path::parse("_staging-run").unwrap(),
                &files,
                WriteMode::Overwrite,
            )
            .await
            .unwrap_err();
        assert!(format!("{err:#}").contains("committing"));
        let left = names(&storage).await;
        assert!(
            left.contains(&"part-00000-old.parquet".to_string()),
            "old data untouched: {left:?}"
        );
        assert!(
            !left.contains(&"part-00000-run.parquet".to_string()),
            "moved file rolled back: {left:?}"
        );
    }

    #[tokio::test]
    async fn has_objects_and_remove_prefix() {
        let dir = tempfile::tempdir().unwrap();
        let storage = Storage::open(&local_target(dir.path(), "error_if_exists")).unwrap();
        assert!(!storage.has_objects().await.unwrap());
        put(&storage, "_staging-x/a/b.parquet").await;
        assert!(storage.has_objects().await.unwrap());
        storage
            .remove_prefix(&Path::parse("_staging-x").unwrap())
            .await
            .unwrap();
        assert!(!storage.has_objects().await.unwrap());
        assert!(!dir.path().join("_staging-x").exists());
    }
}
