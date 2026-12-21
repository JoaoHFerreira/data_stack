//! Error kinds. Each maps to one exit code and one `status` of the result line
//! (`SILVER_JOB_SPEC.md`, "CLI" and "Result").

use serde_json::{Map, Value};

#[derive(Debug, thiserror::Error)]
pub enum Error {
    /// The job is invalid; detected before any I/O. Exit 2, status `invalid`.
    #[error("{0}")]
    Invalid(String),
    /// The job is valid but cannot run (I/O, missing column, unsupported cast, SQL error).
    /// Exit 1, status `error`.
    #[error("{0}")]
    Runtime(String),
    /// A quality gate stopped the job. Exit 1, status `failed`; `report` carries the row
    /// counts known so far and the `quality` entries.
    #[error("{message}")]
    Gate {
        message: String,
        report: Map<String, Value>,
    },
}

pub type Result<T> = std::result::Result<T, Error>;

impl Error {
    pub fn invalid(message: impl Into<String>) -> Self {
        Error::Invalid(message.into())
    }

    pub fn runtime(message: impl Into<String>) -> Self {
        Error::Runtime(message.into())
    }

    pub fn exit_code(&self) -> u8 {
        match self {
            Error::Invalid(_) => 2,
            Error::Runtime(_) | Error::Gate { .. } => 1,
        }
    }

    pub fn status(&self) -> &'static str {
        match self {
            Error::Invalid(_) => "invalid",
            Error::Runtime(_) => "error",
            Error::Gate { .. } => "failed",
        }
    }
}

impl From<anyhow::Error> for Error {
    fn from(err: anyhow::Error) -> Self {
        Error::Runtime(format!("{err:#}"))
    }
}

impl From<arrow::error::ArrowError> for Error {
    fn from(err: arrow::error::ArrowError) -> Self {
        Error::Runtime(format!("arrow: {err}"))
    }
}

impl From<parquet::errors::ParquetError> for Error {
    fn from(err: parquet::errors::ParquetError) -> Self {
        Error::Runtime(format!("parquet: {err}"))
    }
}

impl From<object_store::Error> for Error {
    fn from(err: object_store::Error) -> Self {
        Error::Runtime(format!("storage: {err}"))
    }
}

/// `return Err(Error::Runtime(format!(...)))`.
#[macro_export]
macro_rules! bail {
    ($($arg:tt)*) => {
        return Err($crate::error::Error::Runtime(format!($($arg)*)))
    };
}

/// `return Err(Error::Invalid(format!(...)))`.
#[macro_export]
macro_rules! invalid {
    ($($arg:tt)*) => {
        return Err($crate::error::Error::Invalid(format!($($arg)*)))
    };
}
