//! R0 contract types shared by the suk Python backend and future Rust components.
//!
//! This crate is deliberately pure: no I/O, no network, no database, no
//! qBittorrent calls, and no `unsafe` code. It pins the shared vocabulary for
//! identity verdicts, collector failure reasons, and the reserved submit
//! disposition so Python and Rust cannot drift silently.
//!
//! All contract enums serialize to canonical `snake_case` strings and reject
//! unknown values during deserialization.

#![forbid(unsafe_code)]

use std::fmt;
use std::str::FromStr;

use serde::{Deserialize, Serialize};

/// Error returned when a wire code does not name a known contract variant.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct UnknownContractCode {
    type_name: &'static str,
    code: String,
}

impl UnknownContractCode {
    fn new(type_name: &'static str, code: &str) -> Self {
        Self {
            type_name,
            code: code.to_owned(),
        }
    }

    /// Contract type that rejected the code.
    pub const fn type_name(&self) -> &'static str {
        self.type_name
    }

    /// Rejected wire code.
    pub fn code(&self) -> &str {
        &self.code
    }
}

impl fmt::Display for UnknownContractCode {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "unknown {} code: {:?}", self.type_name, self.code)
    }
}

impl std::error::Error for UnknownContractCode {}

macro_rules! impl_contract_enum {
    ($ty:ident, $type_name:literal, { $($variant:ident => $code:literal),+ $(,)? }) => {
        impl $ty {
            /// Canonical `snake_case` wire code.
            pub const fn as_str(self) -> &'static str {
                match self {
                    $(Self::$variant => $code),+
                }
            }

            /// Parse a canonical wire code; unknown or non-canonical values return `None`.
            pub fn from_code(code: &str) -> Option<Self> {
                match code {
                    $($code => Some(Self::$variant),)+
                    _ => None,
                }
            }
        }

        impl fmt::Display for $ty {
            fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str(self.as_str())
            }
        }

        impl FromStr for $ty {
            type Err = UnknownContractCode;

            fn from_str(s: &str) -> Result<Self, Self::Err> {
                Self::from_code(s).ok_or_else(|| UnknownContractCode::new($type_name, s))
            }
        }
    };
}

/// Verdict for comparing a detail page's identity with the claimed work code.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum IdentityStatus {
    /// Identity evidence proves the page is the claimed work.
    Matched,
    /// Identity evidence is readable and proves the page is a different work.
    Mismatched,
    /// The page exists, but no usable identity evidence can be read.
    Unreadable,
}

impl_contract_enum!(IdentityStatus, "IdentityStatus", {
    Matched => "matched",
    Mismatched => "mismatched",
    Unreadable => "unreadable",
});

impl IdentityStatus {
    /// Every status in canonical order.
    pub const ALL: [Self; 3] = [Self::Matched, Self::Mismatched, Self::Unreadable];

    /// Whether `evidence` satisfies this status's evidence invariant.
    ///
    /// `Matched` and `Mismatched` require concrete (non-`none`) evidence;
    /// `Unreadable` requires `none`.
    pub const fn accepts_evidence(self, evidence: IdentityEvidence) -> bool {
        match self {
            Self::Matched | Self::Mismatched => !evidence.is_none(),
            Self::Unreadable => evidence.is_none(),
        }
    }
}

/// Source of identity evidence read from a detail page.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum IdentityEvidence {
    /// Explicit identity field in the page's detail panel (`番號` / `番号` label).
    PanelLabel,
    /// Work code at the very start of the detail title.
    TitlePrefix,
    /// Canonical identifier supplied by a canonical/structured source.
    Canonical,
    /// Structured attribute (for example a machine-readable data field).
    StructuredAttribute,
    /// No usable identity evidence.
    None,
}

impl_contract_enum!(IdentityEvidence, "IdentityEvidence", {
    PanelLabel => "panel_label",
    TitlePrefix => "title_prefix",
    Canonical => "canonical",
    StructuredAttribute => "structured_attribute",
    None => "none",
});

impl IdentityEvidence {
    /// Every evidence kind in canonical order.
    pub const ALL: [Self; 5] = [
        Self::PanelLabel,
        Self::TitlePrefix,
        Self::Canonical,
        Self::StructuredAttribute,
        Self::None,
    ];

    /// Whether this is the absence of evidence.
    pub const fn is_none(self) -> bool {
        matches!(self, Self::None)
    }
}

/// A `(status, evidence)` pair that violates the identity contract.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct IdentityInvariantViolation {
    /// Status being validated.
    pub status: IdentityStatus,
    /// Evidence paired with the status.
    pub evidence: IdentityEvidence,
}

impl fmt::Display for IdentityInvariantViolation {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let required = if self.status == IdentityStatus::Unreadable {
            "none"
        } else {
            "non-none"
        };
        write!(
            f,
            "identity invariant violated: status {} requires {} evidence, got {}",
            self.status, required, self.evidence
        )
    }
}

impl std::error::Error for IdentityInvariantViolation {}

/// Validate the shared status/evidence invariant.
///
/// - `matched` must carry non-`none` evidence.
/// - `mismatched` must carry non-`none` evidence.
/// - `unreadable` must carry `none`.
pub const fn validate_identity(
    status: IdentityStatus,
    evidence: IdentityEvidence,
) -> Result<(), IdentityInvariantViolation> {
    if status.accepts_evidence(evidence) {
        Ok(())
    } else {
        Err(IdentityInvariantViolation { status, evidence })
    }
}

/// Structured collector failure reasons.
///
/// Must stay identical (codes and order) to `REASONS` in
/// `backend/app/collect_reasons.py`; `contracts/collector-reasons.json` and
/// the contract tests pin the three representations together.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CollectorReason {
    /// Upstream rate limit / HTTP 429.
    RateLimited,
    /// Login state rejected / HTTP 401, 403 or 451.
    AuthFail,
    /// Detail page requires login or elevated permission.
    DetailPermissionDenied,
    /// Request timed out.
    Timeout,
    /// Network or connection failure.
    NetworkError,
    /// List layout could not be parsed.
    ListLayout,
    /// Detail page code does not match the claimed code.
    IdentityMismatch,
    /// Page parsing failed.
    ParseError,
    /// Detail page structure is unknown.
    DetailStructureUnknown,
    /// Response exceeded the size limit.
    ResponseTooLarge,
    /// Response contained too many rows.
    ResponseTooMany,
    /// Detail page result is incomplete.
    DetailPartial,
    /// Persisting to the database failed.
    PersistFailed,
    /// The source authorization was revoked.
    AuthorizationRevoked,
    /// The address was rejected by the safety policy.
    AddressRejected,
    /// The upstream contract did not match.
    ContractMismatch,
    /// Failure reason could not be classified.
    UnknownResult,
}

impl_contract_enum!(CollectorReason, "CollectorReason", {
    RateLimited => "rate_limited",
    AuthFail => "auth_fail",
    DetailPermissionDenied => "detail_permission_denied",
    Timeout => "timeout",
    NetworkError => "network_error",
    ListLayout => "list_layout",
    IdentityMismatch => "identity_mismatch",
    ParseError => "parse_error",
    DetailStructureUnknown => "detail_structure_unknown",
    ResponseTooLarge => "response_too_large",
    ResponseTooMany => "response_too_many",
    DetailPartial => "detail_partial",
    PersistFailed => "persist_failed",
    AuthorizationRevoked => "authorization_revoked",
    AddressRejected => "address_rejected",
    ContractMismatch => "contract_mismatch",
    UnknownResult => "unknown_result",
});

impl CollectorReason {
    /// Every collector reason in the same order as Python's `REASONS`.
    pub const ALL: [Self; 17] = [
        Self::RateLimited,
        Self::AuthFail,
        Self::DetailPermissionDenied,
        Self::Timeout,
        Self::NetworkError,
        Self::ListLayout,
        Self::IdentityMismatch,
        Self::ParseError,
        Self::DetailStructureUnknown,
        Self::ResponseTooLarge,
        Self::ResponseTooMany,
        Self::DetailPartial,
        Self::PersistFailed,
        Self::AuthorizationRevoked,
        Self::AddressRejected,
        Self::ContractMismatch,
        Self::UnknownResult,
    ];
}

/// Reserved three-state submit disposition for later Rust stages (R3+).
///
/// R0 pins the vocabulary only; nothing in this crate submits or schedules
/// anything.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SubmitDisposition {
    /// May be submitted once the caller's remaining gates pass.
    Eligible,
    /// Do not submit now; revisit later.
    Deferred,
    /// Must not be submitted.
    Blocked,
}

impl_contract_enum!(SubmitDisposition, "SubmitDisposition", {
    Eligible => "eligible",
    Deferred => "deferred",
    Blocked => "blocked",
});

impl SubmitDisposition {
    /// Every disposition in canonical order.
    pub const ALL: [Self; 3] = [Self::Eligible, Self::Deferred, Self::Blocked];
}

mod external_api;
mod history;
mod identity;
mod javbus;
mod workmeta;
pub use external_api::*;
pub use history::*;
pub use identity::*;
pub use javbus::*;
pub use workmeta::*;
