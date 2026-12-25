//! R1 contract: unified download-history / source-evidence / confirmation-need vocabulary.
//!
//! Pure decision boundaries shared with Python (`backend/app/history.py`) and
//! the TypeScript DTO.  No I/O, no database, no qBittorrent: this module only
//! pins *how* the facts already present in the API payload map to the words the
//! UI and future Rust components use.
//!
//! Rules (must match `backend/app/history.py::history_verdict`,
//! `send_readiness`, `confirmation_need`):
//!
//! * `history_verdict`: ambiguous identity wins over everything; ledger-only or
//!   unknown-hash history is `unverified`; any other known history is `known`;
//!   otherwise `none`.
//! * `send_readiness`: a static pre-check that cannot send is `unavailable`;
//!   a confirmable oversize is `needs_confirmation`; a sendable candidate whose
//!   probe is not fresh still `needs_probe`; otherwise `static_candidate`.
//!   `static_candidate` is **not** a live seeder proof and never a submission.
//! * `confirmation_need`: size `>= 10 GiB` needs the token-bound second
//!   confirmation (`oversize`), smaller or unknown sizes do not.

use std::fmt;
use std::str::FromStr;

use serde::{Deserialize, Serialize};

use crate::UnknownContractCode;

/// Exact-hash download state, same enum as the list DTO's `download_state`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum HistoryState {
    /// This exact hash has never been seen in the local history.
    Never,
    /// The exact hash is in the queue / transferring.
    Active,
    /// The exact hash completed.
    Completed,
    /// The exact hash was added and later removed from qB.
    Removed,
    /// The exact hash was added (no completion evidence).
    Added,
    /// The exact hash's result is unconfirmed.
    Unknown,
}

impl_contract_enum!(HistoryState, "HistoryState", {
    Never => "never",
    Active => "active",
    Completed => "completed",
    Removed => "removed",
    Added => "added",
    Unknown => "unknown",
});

impl HistoryState {
    /// Every state in the same order as Python's `DOWNLOAD_STATES`.
    pub const ALL: [Self; 6] = [
        Self::Never,
        Self::Active,
        Self::Completed,
        Self::Removed,
        Self::Added,
        Self::Unknown,
    ];
}

/// One-word answer to "what do we know about this row's download history?".
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum HistoryVerdict {
    /// Known history (this hash or a verified alias sibling).
    Known,
    /// No known history at all.
    None,
    /// History exists only in the ledger or without a usable hash.
    Unverified,
    /// Identity is ambiguous; the group must not be merged.
    Ambiguous,
}

impl_contract_enum!(HistoryVerdict, "HistoryVerdict", {
    Known => "known",
    None => "none",
    Unverified => "unverified",
    Ambiguous => "ambiguous",
});

impl HistoryVerdict {
    /// Every verdict in canonical order.
    pub const ALL: [Self; 4] = [Self::Known, Self::None, Self::Unverified, Self::Ambiguous];
}

/// Stored evidence quality for one source relation (mirrors `evidence_status`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SourceEvidence {
    /// Size evidence is verified.
    Verified,
    /// Conflicting size evidence.
    Conflict,
    /// Source disabled / no magnet.
    Unavailable,
    /// No usable evidence yet.
    Unknown,
}

impl_contract_enum!(SourceEvidence, "SourceEvidence", {
    Verified => "verified",
    Conflict => "conflict",
    Unavailable => "unavailable",
    Unknown => "unknown",
});

impl SourceEvidence {
    /// Every evidence kind in canonical order.
    pub const ALL: [Self; 4] = [
        Self::Verified,
        Self::Conflict,
        Self::Unavailable,
        Self::Unknown,
    ];
}

/// Static readiness for sending one candidate (never a submission).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SendReadiness {
    /// Static pre-check passed; a live probe / final gate still decides.
    StaticCandidate,
    /// Statically sendable, but the probe is missing or stale.
    NeedsProbe,
    /// Sendable only after the token-bound >10 GiB confirmation.
    NeedsConfirmation,
    /// Cannot be sent from stored evidence.
    Unavailable,
}

impl_contract_enum!(SendReadiness, "SendReadiness", {
    StaticCandidate => "static_candidate",
    NeedsProbe => "needs_probe",
    NeedsConfirmation => "needs_confirmation",
    Unavailable => "unavailable",
});

impl SendReadiness {
    /// Every readiness in canonical order.
    pub const ALL: [Self; 4] = [
        Self::StaticCandidate,
        Self::NeedsProbe,
        Self::NeedsConfirmation,
        Self::Unavailable,
    ];
}

/// Whether an explicit second confirmation is required before sending.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ConfirmationNeed {
    /// No confirmation step.
    None,
    /// Size is at or above the 10 GiB threshold.
    Oversize,
}

impl_contract_enum!(ConfirmationNeed, "ConfirmationNeed", {
    None => "none",
    Oversize => "oversize",
});

impl ConfirmationNeed {
    /// Every need in canonical order.
    pub const ALL: [Self; 2] = [Self::None, Self::Oversize];
}

/// The history facts already carried by the feed / version DTO.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct HistoryFacts {
    pub current_hash_seen: bool,
    pub current_hash_confirmed: bool,
    pub work_history_exists: bool,
    pub known_other_hash_count: u32,
    pub ledger_only: bool,
    pub unknown_hash_history: bool,
    pub ambiguous: bool,
}

/// `ambiguous` wins; ledger-only / unknown-hash is `unverified`; any other
/// known history is `known`; otherwise `none`.
pub const fn history_verdict(facts: &HistoryFacts) -> HistoryVerdict {
    if facts.ambiguous {
        HistoryVerdict::Ambiguous
    } else if facts.ledger_only || facts.unknown_hash_history {
        HistoryVerdict::Unverified
    } else if facts.work_history_exists || facts.current_hash_seen {
        HistoryVerdict::Known
    } else {
        HistoryVerdict::None
    }
}

/// Static send readiness from stored evidence.
///
/// `probe_fresh` is the caller's probe state (a fresh measurement); this crate
/// does not probe anything.
pub const fn send_readiness(
    can_send: bool,
    needs_confirmation: bool,
    probe_fresh: bool,
) -> SendReadiness {
    if !can_send {
        SendReadiness::Unavailable
    } else if needs_confirmation {
        SendReadiness::NeedsConfirmation
    } else if !probe_fresh {
        SendReadiness::NeedsProbe
    } else {
        SendReadiness::StaticCandidate
    }
}

/// Threshold in bytes: `10 GiB` is inclusive (matches Python `MAX_BYTES`).
pub const OVERSIZE_THRESHOLD_BYTES: u64 = 10 * 1024 * 1024 * 1024;

/// `>= 10 GiB` needs the second confirmation; anything else does not.
pub const fn confirmation_need(size_bytes: u64) -> ConfirmationNeed {
    if size_bytes >= OVERSIZE_THRESHOLD_BYTES {
        ConfirmationNeed::Oversize
    } else {
        ConfirmationNeed::None
    }
}
