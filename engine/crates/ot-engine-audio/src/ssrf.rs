//! The server-side request forgery fence for presigned URLs.
//!
//! The Python side hands the engine a URL; the engine fetches it. A forged URL must not reach the
//! cloud metadata endpoint or an internal service, so a request passes three checks:
//!
//! 1. the URL is `http(s)`, carries no credentials, and its host (or `host:port`) is on the
//!    operator's allow-list (`decode.allowed_hosts`; an empty list refuses every URL);
//! 2. every address the name resolves to is acceptable, checked inside the resolver the HTTP
//!    client connects with, so the checked address is the connected address (no second lookup);
//! 3. redirects are never followed (the HTTP client is built with `redirect::Policy::none()`).
//!
//! Loopback, private (RFC 1918, unique-local, shared 100.64/10) addresses are refused unless the
//! operator sets `allow_private_networks`, which an in-network MinIO needs. Link-local (the
//! `169.254.169.254` metadata address), unspecified, multicast and broadcast addresses are
//! refused always.

use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::sync::Arc;

use reqwest::dns::{Addrs, Name, Resolve, Resolving};
use url::{Host, Url};

/// A refused URL or address.
#[derive(Debug, Clone, PartialEq, Eq, thiserror::Error)]
pub enum SsrfError {
    /// Only `http` and `https` are fetched.
    #[error("scheme `{0}` is not allowed")]
    Scheme(String),
    /// A URL with `user:password@` is refused.
    #[error("credentials in the URL are not allowed")]
    Credentials,
    /// The URL has no host.
    #[error("the URL has no host")]
    NoHost,
    /// The host is not on the allow-list.
    #[error("host `{0}` is not allowed")]
    HostNotAllowed(String),
    /// The name resolved to an address the policy refuses.
    #[error("address {0} is not allowed")]
    AddressNotAllowed(IpAddr),
}

/// The allow-list and the address rules.
#[derive(Debug, Clone, Default)]
pub struct SsrfPolicy {
    allowed_hosts: Vec<String>,
    allow_private_networks: bool,
}

impl SsrfPolicy {
    /// A policy over `allowed_hosts` (`host` or `host:port`, case-insensitive).
    pub fn new(
        allowed_hosts: impl IntoIterator<Item = String>,
        allow_private_networks: bool,
    ) -> Self {
        Self {
            allowed_hosts: allowed_hosts
                .into_iter()
                .map(|h| h.to_ascii_lowercase())
                .collect(),
            allow_private_networks,
        }
    }

    /// Checks the URL itself. An IP-literal host is also checked as an address, because the
    /// resolver is never asked about it.
    ///
    /// # Errors
    /// [`SsrfError`] naming the first rule the URL breaks.
    pub(crate) fn check_url(&self, url: &Url) -> Result<(), SsrfError> {
        if !matches!(url.scheme(), "http" | "https") {
            return Err(SsrfError::Scheme(url.scheme().to_owned()));
        }
        if !url.username().is_empty() || url.password().is_some() {
            return Err(SsrfError::Credentials);
        }
        let host = url.host().ok_or(SsrfError::NoHost)?;
        let name = match &host {
            Host::Domain(d) => d.to_ascii_lowercase(),
            Host::Ipv4(ip) => ip.to_string(),
            Host::Ipv6(ip) => format!("[{ip}]"),
        };
        let with_port = url.port().map(|p| format!("{name}:{p}"));
        let listed = self
            .allowed_hosts
            .iter()
            .any(|entry| *entry == name || Some(entry) == with_port.as_ref());
        if !listed {
            return Err(SsrfError::HostNotAllowed(name));
        }
        match host {
            Host::Ipv4(ip) => self.check_addr(IpAddr::V4(ip)),
            Host::Ipv6(ip) => self.check_addr(IpAddr::V6(ip)),
            Host::Domain(_) => Ok(()),
        }
    }

    /// Checks one resolved address.
    ///
    /// # Errors
    /// [`SsrfError::AddressNotAllowed`] when the address is in a refused range.
    pub fn check_addr(&self, addr: IpAddr) -> Result<(), SsrfError> {
        let ip = match addr {
            IpAddr::V6(v6) => v6.to_ipv4_mapped().map_or(IpAddr::V6(v6), IpAddr::V4),
            v4 => v4,
        };
        if always_refused(ip) || (!self.allow_private_networks && is_private(ip)) {
            return Err(SsrfError::AddressNotAllowed(addr));
        }
        Ok(())
    }
}

fn always_refused(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => {
            v4.is_unspecified()
                || v4.is_multicast()
                || v4.is_broadcast()
                || v4.is_link_local()
                || v4.octets()[0] == 0
        }
        IpAddr::V6(v6) => v6.is_unspecified() || v6.is_multicast() || v6.is_unicast_link_local(),
    }
}

fn is_private(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => v4.is_loopback() || v4.is_private() || is_shared(v4),
        IpAddr::V6(v6) => v6.is_loopback() || v6.is_unique_local(),
    }
}

/// 100.64.0.0/10, the carrier-grade NAT range.
fn is_shared(ip: Ipv4Addr) -> bool {
    let [a, b, ..] = ip.octets();
    a == 100 && (64..128).contains(&b)
}

/// The DNS resolver the HTTP client connects with: it resolves, then applies the policy to every
/// address, so a name that resolves to one forbidden address is refused as a whole.
#[derive(Debug, Clone)]
pub(crate) struct PolicyResolver {
    policy: Arc<SsrfPolicy>,
}

impl PolicyResolver {
    /// A resolver enforcing `policy`.
    pub(crate) fn new(policy: Arc<SsrfPolicy>) -> Self {
        Self { policy }
    }
}

impl Resolve for PolicyResolver {
    fn resolve(&self, name: Name) -> Resolving {
        let policy = Arc::clone(&self.policy);
        Box::pin(async move {
            let host = name.as_str().to_owned();
            let addrs: Vec<SocketAddr> =
                tokio::net::lookup_host((host.as_str(), 0)).await?.collect();
            for addr in &addrs {
                policy.check_addr(addr.ip())?;
            }
            Ok(Box::new(addrs.into_iter()) as Addrs)
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn url(s: &str) -> Url {
        Url::parse(s).unwrap()
    }

    #[test]
    fn ssrf_refuses_unlisted_host() {
        let policy = SsrfPolicy::new(["minio".to_owned()], true);
        assert!(
            policy
                .check_url(&url("http://minio:9000/b/k?X-Amz=1"))
                .is_ok()
        );
        assert_eq!(
            policy.check_url(&url("http://evil.example/b/k")),
            Err(SsrfError::HostNotAllowed("evil.example".into()))
        );
        // an empty list refuses everything
        assert!(
            SsrfPolicy::default()
                .check_url(&url("http://minio/x"))
                .is_err()
        );
    }

    #[test]
    fn a_host_entry_with_a_port_matches_only_that_port() {
        let policy = SsrfPolicy::new(["minio:9000".to_owned()], true);
        assert!(policy.check_url(&url("http://MINIO:9000/x")).is_ok());
        assert!(policy.check_url(&url("http://minio:9001/x")).is_err());
    }

    #[test]
    fn schemes_and_credentials_are_refused() {
        let policy = SsrfPolicy::new(["minio".to_owned()], true);
        assert!(matches!(
            policy.check_url(&url("file://minio/etc/passwd")),
            Err(SsrfError::Scheme(_))
        ));
        assert_eq!(
            policy.check_url(&url("http://user:pw@minio/x")),
            Err(SsrfError::Credentials)
        );
    }

    #[test]
    fn ssrf_refuses_private_resolution() {
        let strict = SsrfPolicy::new([], false);
        let lax = SsrfPolicy::new([], true);
        for private in [
            "127.0.0.1",
            "10.1.2.3",
            "172.16.0.9",
            "192.168.1.1",
            "100.64.0.1",
            "::1",
            "fd00::1",
        ] {
            let ip: IpAddr = private.parse().unwrap();
            assert!(strict.check_addr(ip).is_err(), "{private} strict");
            assert!(lax.check_addr(ip).is_ok(), "{private} lax");
        }
        for never in [
            "169.254.169.254",
            "0.0.0.0",
            "224.0.0.1",
            "255.255.255.255",
            "fe80::1",
            "::",
            "ff02::1",
            "::ffff:169.254.169.254",
        ] {
            let ip: IpAddr = never.parse().unwrap();
            assert!(
                lax.check_addr(ip).is_err(),
                "{never} must be refused even when private is allowed"
            );
        }
        assert!(strict.check_addr("93.184.216.34".parse().unwrap()).is_ok());
        assert!(
            strict
                .check_addr("::ffff:10.0.0.1".parse().unwrap())
                .is_err()
        );
    }

    #[test]
    fn ip_literal_hosts_are_checked_as_addresses() {
        let policy = SsrfPolicy::new(["169.254.169.254".to_owned(), "[::1]".to_owned()], false);
        assert!(
            policy
                .check_url(&url("http://169.254.169.254/latest"))
                .is_err()
        );
        assert!(policy.check_url(&url("http://[::1]/x")).is_err());
    }

    #[tokio::test]
    async fn the_resolver_refuses_a_name_that_resolves_to_loopback() {
        let strict =
            PolicyResolver::new(Arc::new(SsrfPolicy::new(["localhost".to_owned()], false)));
        let name: Name = "localhost".parse().unwrap();
        assert!(strict.resolve(name).await.is_err());
        let lax = PolicyResolver::new(Arc::new(SsrfPolicy::new(["localhost".to_owned()], true)));
        let name: Name = "localhost".parse().unwrap();
        let addrs: Vec<_> = lax.resolve(name).await.unwrap().collect();
        assert!(!addrs.is_empty());
    }
}
