//! TLS for the database connections (`engine_options.rust.tls`).
//!
//! * `disable` (default): plain TCP.
//! * `require`: encrypted, the server certificate is NOT verified (libpq `sslmode=require`).
//! * `verify-full`: the certificate must chain to `tls_ca_file` (PEM) or, without it, to the
//!   system roots (`PostgreSQL`) / the bundled Mozilla roots (`MySQL`), and match the host name.
//!
//! rustls with the aws-lc-rs provider is used everywhere (`object_store` uses it as well).

use std::path::Path;
use std::sync::Arc;

use anyhow::{Context, bail};
use rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use rustls::crypto::CryptoProvider;
use rustls::pki_types::pem::PemObject;
use rustls::pki_types::{CertificateDer, ServerName, UnixTime};
use rustls::{ClientConfig, DigitallySignedStruct, RootCertStore, SignatureScheme};

use crate::job::TlsMode;
use crate::plan::SourcePlan;

/// Install aws-lc-rs as the process-wide rustls provider (idempotent).
pub fn install_crypto_provider() {
    let _ = rustls::crypto::aws_lc_rs::default_provider().install_default();
}

fn provider() -> Arc<CryptoProvider> {
    install_crypto_provider();
    CryptoProvider::get_default()
        .cloned()
        .unwrap_or_else(|| Arc::new(rustls::crypto::aws_lc_rs::default_provider()))
}

/// rustls client configuration for `tls: require | verify-full`.
pub fn client_config(plan: &SourcePlan) -> anyhow::Result<ClientConfig> {
    let provider = provider();
    let builder = ClientConfig::builder_with_provider(provider.clone())
        .with_safe_default_protocol_versions()
        .context("configuring TLS")?;
    let config = match plan.tls {
        TlsMode::Disable => bail!("internal: TLS config requested with tls: disable"),
        TlsMode::Require => builder
            .dangerous()
            .with_custom_certificate_verifier(Arc::new(AcceptAnyCertificate(provider)))
            .with_no_client_auth(),
        TlsMode::VerifyFull => {
            let roots = match &plan.tls_ca_file {
                Some(path) => roots_from_pem(path)?,
                None => system_roots()?,
            };
            builder.with_root_certificates(roots).with_no_client_auth()
        }
    };
    Ok(config)
}

fn roots_from_pem(path: &Path) -> anyhow::Result<RootCertStore> {
    let mut roots = RootCertStore::empty();
    let certs = CertificateDer::pem_file_iter(path)
        .with_context(|| format!("reading tls_ca_file {}", path.display()))?;
    for cert in certs {
        let cert = cert.with_context(|| format!("parsing tls_ca_file {}", path.display()))?;
        roots
            .add(cert)
            .with_context(|| format!("adding a certificate of {}", path.display()))?;
    }
    if roots.is_empty() {
        bail!("tls_ca_file {} holds no certificate", path.display());
    }
    Ok(roots)
}

fn system_roots() -> anyhow::Result<RootCertStore> {
    let mut roots = RootCertStore::empty();
    let found = rustls_native_certs::load_native_certs();
    let (added, _ignored) = roots.add_parsable_certificates(found.certs);
    if added == 0 {
        bail!("no system CA certificates found; set engine_options.rust.tls_ca_file");
    }
    Ok(roots)
}

/// Encryption without authentication (`tls: require`). Signatures are still checked, so the
/// handshake is a real TLS handshake; only the certificate chain and name are not.
#[derive(Debug)]
struct AcceptAnyCertificate(Arc<CryptoProvider>);

impl ServerCertVerifier for AcceptAnyCertificate {
    fn verify_server_cert(
        &self,
        _end_entity: &CertificateDer<'_>,
        _intermediates: &[CertificateDer<'_>],
        _server_name: &ServerName<'_>,
        _ocsp_response: &[u8],
        _now: UnixTime,
    ) -> Result<ServerCertVerified, rustls::Error> {
        Ok(ServerCertVerified::assertion())
    }

    fn verify_tls12_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, rustls::Error> {
        rustls::crypto::verify_tls12_signature(
            message,
            cert,
            dss,
            &self.0.signature_verification_algorithms,
        )
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &CertificateDer<'_>,
        dss: &DigitallySignedStruct,
    ) -> Result<HandshakeSignatureValid, rustls::Error> {
        rustls::crypto::verify_tls13_signature(
            message,
            cert,
            dss,
            &self.0.signature_verification_algorithms,
        )
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        self.0.signature_verification_algorithms.supported_schemes()
    }
}

/// `mysql_async` TLS options for the plan (`None` = plain TCP).
pub fn mysql_ssl_opts(plan: &SourcePlan) -> Option<mysql_async::SslOpts> {
    match plan.tls {
        TlsMode::Disable => None,
        TlsMode::Require => Some(
            mysql_async::SslOpts::default()
                .with_danger_accept_invalid_certs(true)
                .with_danger_skip_domain_validation(true),
        ),
        TlsMode::VerifyFull => {
            let opts = mysql_async::SslOpts::default();
            Some(match &plan.tls_ca_file {
                Some(path) => opts
                    .with_root_certs(vec![path.clone().into()])
                    .with_disable_built_in_roots(true),
                None => opts,
            })
        }
    }
}
