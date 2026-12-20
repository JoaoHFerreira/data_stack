//! Error type and the mapping to the exit codes of the bronze job spec.
//!
//! | exit code | variant            | meaning                                           |
//! |-----------|--------------------|---------------------------------------------------|
//! | 0         | -                  | success                                           |
//! | 1         | [`Error::Runtime`] | connection, query, write or commit failure        |
//! | 2         | [`Error::InvalidJob`] | invalid job, detected before any source/target I/O |

use std::process::ExitCode;

/// Every failure of the processor is one of these two kinds.
#[derive(Debug, thiserror::Error)]
pub enum Error {
    /// The job file (or the environment it refers to) is invalid. Exit code 2.
    #[error("invalid job: {0}")]
    InvalidJob(String),

    /// Something failed while talking to the source database or the target storage. Exit code 1.
    #[error("{0:#}")]
    Runtime(#[from] anyhow::Error),
}

impl Error {
    /// Shorthand for [`Error::InvalidJob`].
    pub fn invalid(message: impl Into<String>) -> Self {
        Error::InvalidJob(message.into())
    }

    /// The process exit code for this error.
    pub fn exit_code(&self) -> u8 {
        match self {
            Error::InvalidJob(_) => 2,
            Error::Runtime(_) => 1,
        }
    }

    pub fn to_exit_code(&self) -> ExitCode {
        ExitCode::from(self.exit_code())
    }
}

pub type Result<T, E = Error> = std::result::Result<T, E>;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exit_codes_follow_the_spec() {
        assert_eq!(Error::invalid("x").exit_code(), 2);
        assert_eq!(Error::from(anyhow::anyhow!("boom")).exit_code(), 1);
    }

    #[test]
    fn runtime_errors_print_their_whole_context_chain() {
        let err =
            Error::from(anyhow::anyhow!("connection refused").context("connecting to postgres"));
        assert_eq!(
            err.to_string(),
            "connecting to postgres: connection refused"
        );
    }
}
