//! Work metadata observation contract (v2026-12-23aa).
//!
//! Mirrors the *pure* merge decisions of `backend/app/workmeta.py`
//! (`_choose`, `merge_work` list/property handling, metadata status).  No
//! network, no database, no authorization, no sending: Rust stays a contract
//! layer while Python keeps the production write path.
//!
//! The shared fixture `contracts/javbus-fixtures/workmeta-cases.json` is
//! asserted by both `backend/tests/test_workmeta_contract.py` and
//! `rust/suk-core/tests/workmeta_contract.rs`; any divergence fails CI.

use std::fmt;
use std::str::FromStr;

use serde::{Deserialize, Serialize};

use crate::UnknownContractCode;

/// Per-field observation status.  Order matches Python `FIELD_STATUSES`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum FieldStatus {
    /// A usable value observed in this response.
    Valid,
    /// The response omitted the field (not the same as an empty list).
    Missing,
    /// The response had the field but the value was unusable.
    Invalid,
    /// Two upstream values disagreed; neither is preferred automatically.
    Conflict,
    /// Not observed yet / unknown (for example an unauthorized attempt).
    Unknown,
    /// Deliberately excluded by policy (for example internal gid/uc).
    Excluded,
    /// Upstream does not support the field for this route.
    NotSupported,
    /// An explicit authoritative empty list (for example `similarMovies: []`).
    Empty,
}

impl_contract_enum!(FieldStatus, "FieldStatus", {
    Valid => "valid",
    Missing => "missing",
    Invalid => "invalid",
    Conflict => "conflict",
    Unknown => "unknown",
    Excluded => "excluded",
    NotSupported => "not_supported",
    Empty => "empty",
});

impl FieldStatus {
    /// Every status in canonical order (same as Python `FIELD_STATUSES`).
    pub const ALL: [Self; 8] = [
        Self::Valid,
        Self::Missing,
        Self::Invalid,
        Self::Conflict,
        Self::Unknown,
        Self::Excluded,
        Self::NotSupported,
        Self::Empty,
    ];

    /// Whether an observation of this status may replace a stored value.
    ///
    /// `missing`/`invalid`/`unknown`/`conflict`/`not_supported` are attempts
    /// only and must never erase a previously trusted value.
    pub const fn is_authoritative(self) -> bool {
        matches!(self, Self::Valid | Self::Empty | Self::Excluded)
    }
}

/// Which side of a merge supplies the stored value.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MergeWinner {
    /// The new observation wins.
    New,
    /// The previously stored value is kept; the new one is an attempt only.
    Old,
}

/// Result of merging one field observation.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct FieldMerge {
    /// Which side supplies the stored value.
    pub winner: MergeWinner,
    /// Status of the stored value after the merge.
    pub status: FieldStatus,
    /// For truncated `valid` lists the stored set is unioned with the old set.
    pub union: bool,
    /// Status of this attempt (always the new observation).
    pub attempt_status: FieldStatus,
}

/// Pure field merge decision, identical to Python `_choose` + `merge_work`.
///
/// - An authoritative new status (`valid`/`empty`/`excluded`) wins.
/// - Otherwise an authoritative stored status is kept.
/// - Otherwise (no trusted value on either side) the new observation is stored.
/// - Truncated `valid` lists are unioned with the old set so relations or
///   properties are never silently dropped.
pub const fn decide(
    new_status: FieldStatus,
    old_status: FieldStatus,
    truncated: bool,
) -> FieldMerge {
    let new_wins = new_status.is_authoritative() || !old_status.is_authoritative();
    let (winner, status) = if new_wins {
        (MergeWinner::New, new_status)
    } else {
        (MergeWinner::Old, old_status)
    };
    let union = new_wins && truncated && matches!(status, FieldStatus::Valid);
    FieldMerge {
        winner,
        status,
        union,
        attempt_status: new_status,
    }
}

/// Work-level metadata status vocabulary.  Order matches Python
/// `WORK_STATUS_LABELS` keys (plus `unknown` last).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MetadataStatus {
    Detail,
    Partial,
    ListOnly,
    BackfillPartial,
    Unknown,
}

impl_contract_enum!(MetadataStatus, "MetadataStatus", {
    Detail => "detail",
    Partial => "partial",
    ListOnly => "list_only",
    BackfillPartial => "backfill_partial",
    Unknown => "unknown",
});

impl MetadataStatus {
    /// Every status in canonical order.
    pub const ALL: [Self; 5] = [
        Self::Detail,
        Self::Partial,
        Self::ListOnly,
        Self::BackfillPartial,
        Self::Unknown,
    ];

    /// Parse a wire code; empty/unknown strings fall back to `Unknown`.
    pub fn from_code_or_unknown(code: &str) -> Self {
        Self::from_code(code).unwrap_or(Self::Unknown)
    }
}

/// Work-level status after a merge, identical to Python `merge_work`.
///
/// `date` and `duration` are the *merged* field statuses.
pub fn merged_metadata_status(
    date: FieldStatus,
    duration: FieldStatus,
    new_ms: MetadataStatus,
    old_ms: Option<MetadataStatus>,
) -> MetadataStatus {
    if matches!(date, FieldStatus::Valid) && matches!(duration, FieldStatus::Valid) {
        return MetadataStatus::Detail;
    }
    let is_detail_like =
        |s: MetadataStatus| matches!(s, MetadataStatus::Detail | MetadataStatus::Partial);
    if is_detail_like(new_ms) || old_ms.is_some_and(is_detail_like) {
        return MetadataStatus::Partial;
    }
    if let Some(old) = old_ms {
        if matches!(new_ms, MetadataStatus::ListOnly | MetadataStatus::Unknown) {
            return old;
        }
    }
    new_ms
}

/// Property identity rule: a non-empty stable id wins; otherwise the entry is
/// legacy and identified by the case-folded name (`name_key`, max 120 chars).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum PropertyIdentity {
    /// Stable upstream property id.
    Stable { property_id: String },
    /// Legacy name-only entry; no invented id.
    Legacy { name_key: String },
}

/// Mirrors `repo.py`: `legacy` flag or empty id means no stable identity.
///
/// The fixture uses ASCII names only; Python's `casefold` and Rust's
/// `to_lowercase` agree on ASCII (for non-ASCII the Python side stays the
/// authority and the fixture must not be extended blindly).
pub fn property_identity(property_id: Option<&str>, name: &str, legacy: bool) -> PropertyIdentity {
    let pid: String = property_id.unwrap_or("").trim().chars().take(80).collect();
    if legacy || pid.is_empty() {
        let name_trim: String = name.trim().chars().take(120).collect();
        let name_key: String = name_trim.to_lowercase().chars().take(120).collect();
        PropertyIdentity::Legacy { name_key }
    } else {
        PropertyIdentity::Stable { property_id: pid }
    }
}
