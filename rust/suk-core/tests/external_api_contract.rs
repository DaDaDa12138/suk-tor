use std::path::PathBuf;

use serde_json::Value;
use suk_core::{
    parse_health_response, AuthStatus, AuthorizationStatus, CandidateMetadata, CandidateRole,
    CheckResult, HealthContract, HealthContractError, ScopeStatus, TransportStatus,
};

fn repo_file(relative: &str) -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../..")
        .join(relative)
}

fn read_fixture() -> Value {
    let path = repo_file("contracts/external-api-fixtures/health-cases.json");
    let text = std::fs::read_to_string(&path).expect("read external API fixture");
    serde_json::from_str(&text).expect("fixture must be valid JSON")
}

#[test]
fn neutral_fixture_cases_map_to_sanitized_results() {
    let fixture = read_fixture();
    assert_eq!(fixture["contract"], "metadata_health_v1");
    let cases = fixture["cases"].as_array().expect("fixture cases array");
    assert!(!cases.is_empty(), "fixture must have cases");
    for case in cases {
        let name = case["name"].as_str().expect("case name");
        let raw = case["raw"].as_str().expect("case raw JSON string");
        let expected = case["result"].as_str().expect("case expected result");
        let report = parse_health_response(raw)
            .unwrap_or_else(|err| panic!("fixture case {name} failed: {err}"));
        assert_eq!(report.result().as_str(), expected, "case {name}");
        assert!(
            !report.production_enabled(),
            "candidate is never production enabled"
        );
        let serialized = serde_json::to_string(&report).expect("serialize report");
        for forbidden in [
            "token",
            "cookie",
            "authorization_header",
            "origin",
            "magnet",
        ] {
            assert!(
                !serialized.contains(forbidden),
                "serialized report leaked {forbidden}"
            );
        }
    }
}

#[test]
fn strict_schema_distinguishes_unknown_from_invalid() {
    let report = parse_health_response(
        r#"{"ok":true,"service":"synthetic-api","authorization":{"auth_status":"unknown","scope_status":"revoked"}}"#,
    )
    .expect("valid report");
    assert_eq!(report.authorization.auth_status, AuthStatus::Unknown);
    assert_eq!(report.authorization.scope_status, ScopeStatus::Revoked);
    assert_eq!(report.result(), CheckResult::Ok);

    assert_eq!(
        parse_health_response(r#"{"ok":true,"service":"synthetic-api","extra":1}"#),
        Err(HealthContractError::UnknownField)
    );
    assert_eq!(
        parse_health_response(
            r#"{"ok":true,"service":"synthetic-api","authorization":{"auth_status":"maybe"}}"#
        ),
        Err(HealthContractError::UnknownValue {
            field: "authorization.auth_status"
        })
    );
    assert_eq!(
        parse_health_response(
            r#"{"ok":true,"service":"synthetic-api","authorization":{"auth_status":1}}"#
        ),
        Err(HealthContractError::InvalidField {
            field: "authorization.auth_status"
        })
    );
    assert_eq!(
        parse_health_response(r#"{"ok":"true","service":"synthetic-api"}"#),
        Err(HealthContractError::InvalidField { field: "ok" })
    );
    assert_eq!(
        parse_health_response(r#"{"ok":true}"#),
        Err(HealthContractError::MissingField { field: "service" })
    );
    assert_eq!(
        parse_health_response(r#"{"ok":true,"service":"synthetic-api","version":3}"#),
        Err(HealthContractError::InvalidField { field: "version" })
    );
    assert_eq!(
        parse_health_response("[]"),
        Err(HealthContractError::InvalidShape { expected: "object" })
    );
    assert_eq!(
        parse_health_response("not-json"),
        Err(HealthContractError::InvalidJson)
    );
}

#[test]
fn health_errors_do_not_echo_untrusted_values() {
    let secret = "synthetic-secret-value-that-must-not-leak";
    let raw = format!(
        r#"{{"ok":true,"service":"synthetic-api","authorization":{{"auth_status":"{secret}"}}}}"#
    );
    let err = parse_health_response(&raw).expect_err("unknown enum value must fail");
    let text = err.to_string();
    assert!(text.contains("unknown value"), "unexpected error: {text}");
    assert!(
        !text.contains(secret),
        "error echoed untrusted value: {text}"
    );
    assert!(
        !format!("{err:?}").contains(secret),
        "Debug echoed untrusted value"
    );
}

#[test]
fn candidate_metadata_defaults_are_safe_and_serialize_without_secrets() {
    let candidate = CandidateMetadata::unconfigured();
    assert_eq!(candidate.role, CandidateRole::CandidateOnly);
    assert_eq!(candidate.authorization_status, AuthorizationStatus::Unknown);
    assert_eq!(candidate.health_contract, HealthContract::None);
    assert!(!candidate.credential_set);
    assert_eq!(candidate.evidence_version, 0);
    assert_eq!(candidate.last_result, CheckResult::NotChecked);
    assert!(!candidate.production_enabled);
    let json = serde_json::to_string(&candidate).expect("serialize candidate metadata");
    for forbidden in ["origin", "token", "cookie", "url", "password", "secret"] {
        assert!(
            !json.contains(forbidden),
            "candidate metadata leaked {forbidden}: {json}"
        );
    }
    assert!(!format!("{candidate:?}").contains("token"));
}

#[test]
fn enum_wire_values_are_strict_and_complete() {
    for role in CandidateRole::ALL {
        let json = serde_json::to_string(&role).expect("serialize role");
        assert_eq!(
            serde_json::from_str::<CandidateRole>(&json).expect("round trip"),
            role
        );
        assert!(serde_json::from_str::<CandidateRole>(&format!("\"{json}\"")).is_err());
    }
    for status in AuthorizationStatus::ALL {
        let json = serde_json::to_string(&status).expect("serialize auth status");
        assert_eq!(
            serde_json::from_str::<AuthorizationStatus>(&json).expect("round trip"),
            status
        );
    }
    for status in TransportStatus::ALL {
        let json = serde_json::to_string(&status).expect("serialize transport status");
        assert_eq!(
            serde_json::from_str::<TransportStatus>(&json).expect("round trip"),
            status
        );
    }
    for result in CheckResult::ALL {
        let json = serde_json::to_string(&result).expect("serialize check result");
        assert_eq!(
            serde_json::from_str::<CheckResult>(&json).expect("round trip"),
            result
        );
    }
    assert!(HealthContract::MetadataHealthV1.allows_manual_check());
    assert!(HealthContract::JavbusApiV1.allows_manual_check());
    assert!(!HealthContract::None.allows_manual_check());
    assert!(serde_json::from_str::<AuthStatus>("\"maybe\"").is_err());
    assert!(serde_json::from_str::<ScopeStatus>("\"Verified\"").is_err());
}
