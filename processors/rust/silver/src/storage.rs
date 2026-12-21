//! Lake I/O for one dataset root: a local directory or an S3 prefix.
//!
//! Local paths use `std::fs` directly (names on disk are exactly the hive segments, e.g.
//! a literal `city=a%2Fb`); S3 uses `object_store` (AWS default credential chain, rustls).
//! Both expose the same small API: list the files below the root (relative paths with
//! `/`), get, put and delete a file.

use std::path::{Path as FsPath, PathBuf};
use std::sync::Arc;

use bytes::Bytes;
use futures::TryStreamExt;
use object_store::aws::{AmazonS3Builder, AmazonS3ConfigKey};
use object_store::path::Path;
use object_store::{ObjectStore, ObjectStoreExt, PutPayload, WriteMultipart};
use tracing::debug;

use crate::error::{Error, Result};
use crate::job::{Location, S3Options};

/// Files larger than this are uploaded in parts.
const MULTIPART_THRESHOLD: usize = 16 * 1024 * 1024;
const PART_SIZE: usize = 16 * 1024 * 1024;

pub struct Storage {
    pub location: Location,
    backend: Backend,
}

enum Backend {
    Local(PathBuf),
    S3 {
        store: Arc<dyn ObjectStore>,
        prefix: String,
    },
}

/// The region of the spec: `s3.region`, else `AWS_REGION` / `AWS_DEFAULT_REGION`, else
/// `us-east-1`.
pub fn resolved_region(s3: &S3Options) -> String {
    s3.region
        .clone()
        .or_else(|| std::env::var("AWS_REGION").ok().filter(|v| !v.is_empty()))
        .or_else(|| {
            std::env::var("AWS_DEFAULT_REGION")
                .ok()
                .filter(|v| !v.is_empty())
        })
        .unwrap_or_else(|| "us-east-1".into())
}

impl Storage {
    pub fn open(location: &Location, s3: &S3Options) -> Result<Storage> {
        let backend = match location {
            Location::Local(dir) => Backend::Local(dir.clone()),
            Location::S3 { bucket, prefix } => {
                // AWS_* env vars, web identity (IRSA), container/instance credentials.
                let mut builder = AmazonS3Builder::from_env()
                    .with_bucket_name(bucket)
                    .with_region(resolved_region(s3))
                    .with_allow_http(s3.allow_http);
                if let Some(endpoint) = &s3.endpoint_url {
                    builder = builder
                        .with_endpoint(endpoint)
                        .with_config(AmazonS3ConfigKey::S3Endpoint, endpoint)
                        .with_virtual_hosted_style_request(false);
                }
                let store = builder.build().map_err(|e| {
                    Error::runtime(format!("configuring S3 for {}: {e}", location.uri()))
                })?;
                Backend::S3 {
                    store: Arc::new(store),
                    prefix: prefix.clone(),
                }
            }
        };
        Ok(Storage {
            location: location.clone(),
            backend,
        })
    }

    pub fn uri(&self) -> String {
        self.location.uri()
    }

    fn key(prefix: &str, relative: &str) -> Result<Path> {
        let full = if prefix.is_empty() {
            relative.to_string()
        } else {
            format!("{prefix}/{relative}")
        };
        Path::parse(&full).map_err(|e| Error::runtime(format!("invalid object key {full}: {e}")))
    }

    /// Every file below the root (relative paths), sorted. Entries whose name (any
    /// component) starts with `_` or `.` are skipped.
    pub async fn list_files(&self) -> Result<Vec<String>> {
        let mut out = match &self.backend {
            Backend::Local(root) => {
                let mut out = Vec::new();
                if root.is_dir() {
                    walk(root, "", &mut out)
                        .map_err(|e| Error::runtime(format!("cannot list {}: {e}", self.uri())))?;
                }
                out
            }
            Backend::S3 { store, prefix } => {
                let base = if prefix.is_empty() {
                    None
                } else {
                    Some(Path::from(prefix.as_str()))
                };
                let metas: Vec<_> = store
                    .list(base.as_ref())
                    .try_collect()
                    .await
                    .map_err(|e| Error::runtime(format!("cannot list {}: {e}", self.uri())))?;
                let strip = if prefix.is_empty() {
                    String::new()
                } else {
                    format!("{prefix}/")
                };
                metas
                    .into_iter()
                    .filter_map(|m| {
                        let key = m.location.to_string();
                        key.strip_prefix(&strip).map(str::to_string)
                    })
                    .filter(|rel| {
                        !rel.split('/')
                            .any(|part| part.starts_with('_') || part.starts_with('.'))
                    })
                    .collect()
            }
        };
        out.sort();
        Ok(out)
    }

    pub async fn get(&self, relative: &str) -> Result<Bytes> {
        match &self.backend {
            Backend::Local(root) => std::fs::read(root.join(relative))
                .map(Bytes::from)
                .map_err(|e| Error::runtime(format!("cannot read {relative}: {e}"))),
            Backend::S3 { store, prefix } => {
                let key = Self::key(prefix, relative)?;
                let result = store
                    .get(&key)
                    .await
                    .map_err(|e| Error::runtime(format!("cannot read {relative}: {e}")))?;
                result
                    .bytes()
                    .await
                    .map_err(|e| Error::runtime(format!("cannot read {relative}: {e}")))
            }
        }
    }

    pub async fn put(&self, relative: &str, data: Vec<u8>) -> Result<()> {
        debug!(file = relative, bytes = data.len(), "write");
        match &self.backend {
            Backend::Local(root) => {
                let path = root.join(relative);
                if let Some(parent) = path.parent() {
                    std::fs::create_dir_all(parent).map_err(|e| {
                        Error::runtime(format!("cannot create {}: {e}", parent.display()))
                    })?;
                }
                // write to a hidden temporary name, then rename: never a partial file
                let tmp = path.with_file_name(format!(
                    ".{}.tmp",
                    path.file_name().unwrap_or_default().to_string_lossy()
                ));
                std::fs::write(&tmp, &data)
                    .and_then(|()| std::fs::rename(&tmp, &path))
                    .map_err(|e| {
                        let _ = std::fs::remove_file(&tmp);
                        Error::runtime(format!("cannot write {}: {e}", path.display()))
                    })
            }
            Backend::S3 { store, prefix } => {
                let key = Self::key(prefix, relative)?;
                let fail = |e: object_store::Error| {
                    Error::runtime(format!("cannot write {}/{relative}: {e}", self.uri()))
                };
                if data.len() <= MULTIPART_THRESHOLD {
                    store
                        .put(&key, PutPayload::from(data))
                        .await
                        .map_err(fail)?;
                } else {
                    let upload = store.put_multipart(&key).await.map_err(fail)?;
                    let mut writer = WriteMultipart::new_with_chunk_size(upload, PART_SIZE);
                    writer.write(&data);
                    writer.finish().await.map_err(fail)?;
                }
                Ok(())
            }
        }
    }

    /// Delete files (missing files are fine). Local: empty directories are removed.
    pub async fn delete(&self, relatives: &[String]) -> Result<usize> {
        let mut count = 0;
        match &self.backend {
            Backend::Local(root) => {
                for relative in relatives {
                    match std::fs::remove_file(root.join(relative)) {
                        Ok(()) => count += 1,
                        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
                        Err(e) => bail!("cannot delete {relative}: {e}"),
                    }
                }
                remove_empty_dirs(root, true);
            }
            Backend::S3 { store, prefix } => {
                for relative in relatives {
                    let key = Self::key(prefix, relative)?;
                    match store.delete(&key).await {
                        Ok(()) => count += 1,
                        Err(object_store::Error::NotFound { .. }) => {}
                        Err(e) => bail!("cannot delete {relative}: {e}"),
                    }
                }
            }
        }
        Ok(count)
    }
}

fn walk(dir: &FsPath, prefix: &str, out: &mut Vec<String>) -> std::io::Result<()> {
    for entry in std::fs::read_dir(dir)? {
        let entry = entry?;
        let name = entry.file_name().to_string_lossy().into_owned();
        if name.starts_with('_') || name.starts_with('.') {
            continue;
        }
        let relative = if prefix.is_empty() {
            name.clone()
        } else {
            format!("{prefix}/{name}")
        };
        let kind = entry.file_type()?;
        if kind.is_dir() {
            walk(&entry.path(), &relative, out)?;
        } else if kind.is_file() || kind.is_symlink() {
            out.push(relative);
        }
    }
    Ok(())
}

/// Remove empty sub-directories (never the root). Returns true when `dir` is empty.
fn remove_empty_dirs(dir: &FsPath, is_root: bool) -> bool {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return false;
    };
    let mut empty = true;
    for entry in entries.flatten() {
        let path = entry.path();
        if entry.file_type().is_ok_and(|t| t.is_dir()) && remove_empty_dirs(&path, false) {
            continue;
        }
        empty = false;
    }
    if empty && !is_root {
        return std::fs::remove_dir(dir).is_ok();
    }
    empty
}
