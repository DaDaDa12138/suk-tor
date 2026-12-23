//! Pure typed contract for the v2026-12-23a external API candidate.
//!
//! This module is deliberately metadata-only: it never represents a URL,
//! credential, cookie, authorization header, resource link, or download. The
//! health report parser accepts exactly the non-content `metadata_health_v1`
//! response shape and distinguishes unknown fields/values from invalid types.

use std::fmt;
use std::str::FromStr;

use serde::{Deserialize, Serialize};

use crate::UnknownContractCode;
use serde_json::Value;

/// Role of an external API connection. A candidate never participates in
/// collection; `authorized_metadata` still permits metadata only.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CandidateRole {
    CandidateOnly,
    AuthorizedMetadata,
}

impl_contract_enum!(CandidateRole, "CandidateRole", {
    CandidateOnly => "candidate_only",
    AuthorizedMetadata => "authorized_metadata",
});

impl CandidateRole {
    pub const ALL: [Self; 2] = [Self::CandidateOnly, Self::AuthorizedMetadata];
}

/// Whether an operator has supplied evidence for the candidate's authorization
/// scope. Unknown is the safe default.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AuthorizationStatus {
    Unknown,
    Verified,
    Revoked,
}

impl_contract_enum!(AuthorizationStatus, "AuthorizationStatus", {
    Unknown => "unknown",
    Verified => "verified",
    Revoked => "revoked",
});

impl AuthorizationStatus {
    pub const ALL: [Self; 3] = [Self::Unknown, Self::Verified, Self::Revoked];
}

/// Non-content health contract versions. `None` means no protected health
/// endpoint is declared, so no check may be attempted.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum HealthContract {
    None,
    MetadataHealthV1,
    JavbusApiV1,
}

impl_contract_enum!(HealthContract, "HealthContract", {
    None => "none",
    MetadataHealthV1 => "metadata_health_v1",
    JavbusApiV1 => "javbus_api_v1",
});

impl HealthContract {
    pub const ALL: [Self; 3] = [Self::None, Self::MetadataHealthV1, Self::JavbusApiV1];

    /// Only fixed non-content contracts can be checked.
    pub const fn allows_manual_check(self) -> bool {
        matches!(self, Self::MetadataHealthV1 | Self::JavbusApiV1)
    }
}

/// Transport-level state of the last manual check.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TransportStatus {
    Unknown,
    Offline,
    Available,
}

impl_contract_enum!(TransportStatus, "TransportStatus", {
    Unknown => "unknown",
    Offline => "offline",
    Available => "available",
});

impl TransportStatus {
    pub const ALL: [Self; 3] = [Self::Unknown, Self::Offline, Self::Available];
}

/// Authentication verdict supplied by the health contract.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AuthStatus {
    Unknown,
    Denied,
    Verified,
}

impl_contract_enum!(AuthStatus, "AuthStatus", {
    Unknown => "unknown",
    Denied => "denied",
    Verified => "verified",
});

impl AuthStatus {
    pub const ALL: [Self; 3] = [Self::Unknown, Self::Denied, Self::Verified];
}

/// Authorization-scope verdict supplied by the health contract.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ScopeStatus {
    Unknown,
    Verified,
    Revoked,
}

impl_contract_enum!(ScopeStatus, "ScopeStatus", {
    Unknown => "unknown",
    Verified => "verified",
    Revoked => "revoked",
});

impl ScopeStatus {
    pub const ALL: [Self; 3] = [Self::Unknown, Self::Verified, Self::Revoked];
}

/// Sanitized result code persisted for a manual health check.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CheckResult {
    NotChecked,
    Ok,
    AuthDenied,
    RateLimited,
    ServiceUnavailable,
    Timeout,
    Unreachable,
    ResponseInvalid,
    Blocked,
}

impl_contract_enum!(CheckResult, "CheckResult", {
    NotChecked => "not_checked",
    Ok => "ok",
    AuthDenied => "auth_denied",
    RateLimited => "rate_limited",
    ServiceUnavailable => "service_unavailable",
    Timeout => "timeout",
    Unreachable => "unreachable",
    ResponseInvalid => "response_invalid",
    Blocked => "blocked",
});

impl CheckResult {
    pub const ALL: [Self; 9] = [
        Self::NotChecked,
        Self::Ok,
        Self::AuthDenied,
        Self::RateLimited,
        Self::ServiceUnavailable,
        Self::Timeout,
        Self::Unreachable,
        Self::ResponseInvalid,
        Self::Blocked,
    ];
}

/// Authorization evidence in the metadata-only health response. Missing
/// fields default to `unknown`; invalid values are rejected.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct HealthAuthorization {
    pub auth_status: AuthStatus,
    pub scope_status: ScopeStatus,
}

impl Default for HealthAuthorization {
    fn default() -> Self {
        Self {
            auth_status: AuthStatus::Unknown,
            scope_status: ScopeStatus::Unknown,
        }
    }
}

/// Strict, metadata-only `metadata_health_v1` response.
///
/// Unknown fields and unknown enum values are rejected. The type carries no
/// URL, credential, token, cookie, resource link, or download field.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct HealthReport {
    pub ok: bool,
    pub service: String,
    pub version: Option<String>,
    pub authorization: HealthAuthorization,
}

impl HealthReport {
    /// Map a valid health response to the sanitized result vocabulary.
    pub const fn result(&self) -> CheckResult {
        if matches!(self.authorization.auth_status, AuthStatus::Denied) {
            CheckResult::AuthDenied
        } else if !self.ok {
            CheckResult::ServiceUnavailable
        } else {
            CheckResult::Ok
        }
    }

    /// A candidate connection is never production-enabled by this contract.
    pub const fn production_enabled(&self) -> bool {
        false
    }
}

/// Sanitized candidate metadata. Deliberately excludes origin, token, cookie,
/// headers, and arbitrary operator text so `Debug`/`Serialize` cannot leak a
/// credential.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct CandidateMetadata {
    pub role: CandidateRole,
    pub authorization_status: AuthorizationStatus,
    pub health_contract: HealthContract,
    pub credential_set: bool,
    pub evidence_version: u64,
    pub last_result: CheckResult,
    pub production_enabled: bool,
}

impl CandidateMetadata {
    /// Safe default: candidate only, authorization pending, no credential,
    /// never production-enabled.
    pub const fn unconfigured() -> Self {
        Self {
            role: CandidateRole::CandidateOnly,
            authorization_status: AuthorizationStatus::Unknown,
            health_contract: HealthContract::None,
            credential_set: false,
            evidence_version: 0,
            last_result: CheckResult::NotChecked,
            production_enabled: false,
        }
    }
}

/// Lifecycle of an explicitly activated formal external API source.
///
/// Connection success only moves a source to `Disabled`; enabling is a
/// separate operator action. Revoking authorization always makes the source
/// unusable, regardless of the last connection result.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum FormalSourceState {
    Unverified,
    CheckRequired,
    Disabled,
    Enabled,
}

impl_contract_enum!(FormalSourceState, "FormalSourceState", {
    Unverified => "unverified",
    CheckRequired => "check_required",
    Disabled => "disabled",
    Enabled => "enabled",
});

impl FormalSourceState {
    pub const ALL: [Self; 4] = [
        Self::Unverified,
        Self::CheckRequired,
        Self::Disabled,
        Self::Enabled,
    ];
}

/// Explicit formal-source lifecycle actions.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum FormalAction {
    Activate,
    CheckPassed,
    Enable,
    Disable,
    Revoke,
    CredentialChanged,
}

/// Why a lifecycle transition is not allowed.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum FormalTransitionError {
    AuthorizationNotVerified,
    ConnectionNotPassed,
    InvalidState,
}

impl fmt::Display for FormalTransitionError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::AuthorizationNotVerified => {
                f.write_str("formal source authorization is not verified")
            }
            Self::ConnectionNotPassed => {
                f.write_str("formal source connection has not passed for this credential")
            }
            Self::InvalidState => {
                f.write_str("formal source is not in a valid state for this action")
            }
        }
    }
}

impl std::error::Error for FormalTransitionError {}

/// Sanitized formal-source metadata. Contains no origin, token, cookie,
/// headers, resource link, or operator free text.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct FormalSourceMetadata {
    pub state: FormalSourceState,
    pub authorization_status: AuthorizationStatus,
    pub credential_revision: u64,
    pub connection_credential_revision: u64,
    pub connection_result: CheckResult,
    pub resource_count: u64,
}

impl FormalSourceMetadata {
    pub const fn unconfigured() -> Self {
        Self {
            state: FormalSourceState::Unverified,
            authorization_status: AuthorizationStatus::Unknown,
            credential_revision: 0,
            connection_credential_revision: 0,
            connection_result: CheckResult::NotChecked,
            resource_count: 0,
        }
    }

    /// A connection only counts when it succeeded for the current credential.
    pub const fn connection_current(&self) -> bool {
        matches!(self.connection_result, CheckResult::Ok)
            && self.connection_credential_revision == self.credential_revision
    }

    /// Collection requires verified authorization, an explicit enable, and a
    /// successful connection for the current credential.
    pub const fn can_collect(&self) -> bool {
        matches!(self.state, FormalSourceState::Enabled)
            && matches!(self.authorization_status, AuthorizationStatus::Verified)
            && self.connection_current()
    }

    /// Legal resources are a separate gate: even a collecting source with zero
    /// usable resources must not fabricate or ingest anything.
    pub const fn can_use_resources(&self) -> bool {
        self.can_collect() && self.resource_count > 0
    }

    /// Apply an explicit operator transition. Credential changes invalidate
    /// the connection; revocation invalidates authorization and all resources.
    pub fn apply(&mut self, action: FormalAction) -> Result<(), FormalTransitionError> {
        match action {
            FormalAction::Activate => {
                if !matches!(self.authorization_status, AuthorizationStatus::Verified) {
                    return Err(FormalTransitionError::AuthorizationNotVerified);
                }
                if !self.connection_current() {
                    return Err(FormalTransitionError::ConnectionNotPassed);
                }
                match self.state {
                    FormalSourceState::Enabled => Err(FormalTransitionError::InvalidState),
                    _ => {
                        self.state = FormalSourceState::Disabled;
                        Ok(())
                    }
                }
            }
            FormalAction::CheckPassed => {
                if !matches!(self.authorization_status, AuthorizationStatus::Verified) {
                    return Err(FormalTransitionError::AuthorizationNotVerified);
                }
                if !self.connection_current() {
                    return Err(FormalTransitionError::ConnectionNotPassed);
                }
                if !matches!(self.state, FormalSourceState::Enabled) {
                    self.state = FormalSourceState::Disabled;
                }
                Ok(())
            }
            FormalAction::Enable => {
                if !matches!(self.authorization_status, AuthorizationStatus::Verified) {
                    return Err(FormalTransitionError::AuthorizationNotVerified);
                }
                if !self.connection_current() {
                    return Err(FormalTransitionError::ConnectionNotPassed);
                }
                if !matches!(self.state, FormalSourceState::Disabled) {
                    return Err(FormalTransitionError::InvalidState);
                }
                self.state = FormalSourceState::Enabled;
                Ok(())
            }
            FormalAction::Disable => match self.state {
                FormalSourceState::Enabled | FormalSourceState::Disabled => {
                    self.state = FormalSourceState::Disabled;
                    Ok(())
                }
                _ => Err(FormalTransitionError::InvalidState),
            },
            FormalAction::Revoke => {
                self.authorization_status = AuthorizationStatus::Revoked;
                self.state = FormalSourceState::Unverified;
                self.connection_result = CheckResult::NotChecked;
                self.resource_count = 0;
                Ok(())
            }
            FormalAction::CredentialChanged => {
                self.credential_revision = self.credential_revision.saturating_add(1);
                self.connection_result = CheckResult::NotChecked;
                self.resource_count = 0;
                if !matches!(self.authorization_status, AuthorizationStatus::Revoked) {
                    self.state = FormalSourceState::CheckRequired;
                }
                Ok(())
            }
        }
    }
}

/// Contract parse errors. Values are never echoed, so an untrusted response
/// cannot smuggle a secret into logs through an error message.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum HealthContractError {
    InvalidJson,
    InvalidShape { expected: &'static str },
    MissingField { field: &'static str },
    UnknownField,
    UnknownValue { field: &'static str },
    InvalidField { field: &'static str },
}

impl fmt::Display for HealthContractError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidJson => f.write_str("health response is not valid JSON"),
            Self::InvalidShape { expected } => {
                write!(f, "health response must be a JSON {expected}")
            }
            Self::MissingField { field } => write!(f, "health response is missing field {field}"),
            Self::UnknownField => f.write_str("health response contains an unknown field"),
            Self::UnknownValue { field } => {
                write!(f, "health response field {field} has an unknown value")
            }
            Self::InvalidField { field } => {
                write!(
                    f,
                    "health response field {field} has an invalid type or length"
                )
            }
        }
    }
}

impl std::error::Error for HealthContractError {}

fn parse_enum<T>(value: &Value, field: &'static str) -> Result<T, HealthContractError>
where
    T: FromStr,
{
    let raw = value
        .as_str()
        .ok_or(HealthContractError::InvalidField { field })?;
    T::from_str(raw).map_err(|_| HealthContractError::UnknownValue { field })
}

/// Parse the strict non-content `metadata_health_v1` response.
///
/// Distinguishes unknown fields/values from invalid types and missing fields.
/// No raw response value is included in any error.
pub fn parse_health_response(raw: &str) -> Result<HealthReport, HealthContractError> {
    let value: Value = serde_json::from_str(raw).map_err(|_| HealthContractError::InvalidJson)?;
    let obj = value
        .as_object()
        .ok_or(HealthContractError::InvalidShape { expected: "object" })?;
    for key in obj.keys() {
        match key.as_str() {
            "ok" | "service" | "version" | "authorization" => {}
            _ => return Err(HealthContractError::UnknownField),
        }
    }

    let ok = obj
        .get("ok")
        .ok_or(HealthContractError::MissingField { field: "ok" })?
        .as_bool()
        .ok_or(HealthContractError::InvalidField { field: "ok" })?;

    let service_raw = obj
        .get("service")
        .ok_or(HealthContractError::MissingField { field: "service" })?
        .as_str()
        .ok_or(HealthContractError::InvalidField { field: "service" })?;
    let service = service_raw.trim();
    if service.is_empty() || service.chars().count() > 120 {
        return Err(HealthContractError::InvalidField { field: "service" });
    }

    let version = match obj.get("version") {
        None | Some(Value::Null) => None,
        Some(Value::String(text)) if text.chars().count() <= 80 => Some(text.clone()),
        Some(_) => return Err(HealthContractError::InvalidField { field: "version" }),
    };

    let authorization = match obj.get("authorization") {
        None | Some(Value::Null) => HealthAuthorization::default(),
        Some(Value::Object(auth)) => {
            for key in auth.keys() {
                match key.as_str() {
                    "auth_status" | "scope_status" => {}
                    _ => return Err(HealthContractError::UnknownField),
                }
            }
            let auth_status = match auth.get("auth_status") {
                None | Some(Value::Null) => AuthStatus::Unknown,
                Some(value) => parse_enum(value, "authorization.auth_status")?,
            };
            let scope_status = match auth.get("scope_status") {
                None | Some(Value::Null) => ScopeStatus::Unknown,
                Some(value) => parse_enum(value, "authorization.scope_status")?,
            };
            HealthAuthorization {
                auth_status,
                scope_status,
            }
        }
        Some(_) => {
            return Err(HealthContractError::InvalidField {
                field: "authorization",
            })
        }
    };

    Ok(HealthReport {
        ok,
        service: service.to_owned(),
        version,
        authorization,
    })
}
