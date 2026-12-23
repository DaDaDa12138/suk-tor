//! Contract tests for the R0 shared vocabulary and fixtures.

use std::collections::HashSet;
use std::fmt;
use std::fs;
use std::path::{Path, PathBuf};
use std::str::FromStr;

use serde::Deserialize;
use suk_core::{
    validate_identity, CollectorReason, IdentityEvidence, IdentityInvariantViolation,
    IdentityStatus, SubmitDisposition, UnknownContractCode,
};

fn repo_root() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .canonicalize()
        .expect("repository root must resolve relative to CARGO_MANIFEST_DIR")
}

fn read_repo_file(relative: &str) -> String {
    let path = repo_root().join(relative);
    let display = path.display();
    fs::read_to_string(&path).unwrap_or_else(|err| panic!("failed to read {display}: {err}"))
}

fn read_repo_json<T: for<'de> Deserialize<'de>>(relative: &str) -> T {
    let raw = read_repo_file(relative);
    serde_json::from_str(&raw)
        .unwrap_or_else(|err| panic!("failed to parse {relative} as JSON: {err}"))
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct IdentityFixtureCase {
    id: String,
    code_key: String,
    claim: String,
    expected_status: IdentityStatus,
    expected_evidence: IdentityEvidence,
    dom: String,
}

fn case_by_id<'a>(cases: &'a [IdentityFixtureCase], id: &str) -> &'a IdentityFixtureCase {
    cases
        .iter()
        .find(|case| case.id == id)
        .unwrap_or_else(|| panic!("missing fixture {id}"))
}

#[test]
fn identity_fixtures_cover_required_cases_and_obey_invariants() {
    let cases: Vec<IdentityFixtureCase> = read_repo_json("contracts/identity-fixtures/cases.json");
    assert!(
        cases.len() >= 9,
        "expected at least 9 identity fixtures, got {}",
        cases.len()
    );

    let mut ids = HashSet::new();
    for case in &cases {
        assert!(
            ids.insert(case.id.as_str()),
            "duplicate fixture id: {}",
            case.id
        );
        assert!(!case.id.is_empty(), "fixture id must not be empty");
        assert!(!case.code_key.is_empty(), "{}: empty code_key", case.id);
        assert!(!case.claim.is_empty(), "{}: empty claim", case.id);
        assert!(!case.dom.trim().is_empty(), "{}: empty dom", case.id);
        assert!(
            validate_identity(case.expected_status, case.expected_evidence).is_ok(),
            "{}: ({}, {}) violates the status/evidence invariant",
            case.id,
            case.expected_status,
            case.expected_evidence
        );

        let lower = case.dom.to_ascii_lowercase();
        for forbidden in [
            "http://", "https://", "cookie", "proxy", "session", "href=", "<script",
        ] {
            assert!(
                !lower.contains(forbidden),
                "{}: fixture dom must stay desensitized (found {forbidden:?})",
                case.id
            );
        }
    }

    for required in [
        "panel_label_traditional_chinese",
        "panel_label_japanese",
        "panel_mismatch_other_code",
        "title_prefix_panel_missing",
        "unreadable_page_no_identity",
        "panel_fullwidth_colon_unicode_space_nested",
        "title_prefix_nested_span_unicode_space",
        "fc2_short_panel_label",
        "fc2_ppv_title_prefix",
        "numeric_prefix_panel_label",
        "date_style_numeric_panel_label",
        "longer_code_continuation_rejected",
    ] {
        assert!(
            ids.contains(required),
            "missing required identity fixture: {required}"
        );
    }

    // Traditional Chinese label "番號" and Japanese label "番号" both appear.
    assert!(case_by_id(&cases, "panel_label_traditional_chinese")
        .dom
        .contains("番號"));
    assert!(case_by_id(&cases, "panel_label_japanese")
        .dom
        .contains("番号"));

    // Full-width colon, Unicode whitespace, and nested elements.
    let nested = case_by_id(&cases, "panel_fullwidth_colon_unicode_space_nested");
    assert!(nested.dom.contains('：'));
    assert!(nested.dom.contains('\u{3000}'));
    assert!(nested.dom.contains("<span"));
    assert!(nested.dom.contains("<a>"));

    let title_nested = case_by_id(&cases, "title_prefix_nested_span_unicode_space");
    assert!(title_nested.dom.contains('\u{3000}'));
    assert!(title_nested.dom.contains('\u{00a0}'));
    assert!(title_nested.dom.contains("<span"));

    // Date-style numeric code keeps the zero-padded sequence in the key.
    let date = case_by_id(&cases, "date_style_numeric_panel_label");
    assert_eq!(date.claim, "121626-001");
    assert_eq!(date.code_key, "121626001");

    // FC2 short form and FC2-PPV form share the normalized key.
    let fc2_panel = case_by_id(&cases, "fc2_short_panel_label");
    let fc2_title = case_by_id(&cases, "fc2_ppv_title_prefix");
    assert_eq!(fc2_panel.code_key, "FC25009781");
    assert_eq!(fc2_title.code_key, "FC25009781");
    assert!(fc2_panel.dom.contains("FC2-5009781"));
    assert!(fc2_title.dom.contains("FC2-PPV-5009781"));

    // A longer code continuation must never be accepted as the shorter claim.
    let longer = case_by_id(&cases, "longer_code_continuation_rejected");
    assert_eq!(longer.claim, "SSIS-858");
    assert_eq!(longer.code_key, "SSIS858");
    assert!(longer.dom.contains("SSIS-8584"));
    assert_ne!(longer.expected_status, IdentityStatus::Matched);

    // Every status and the core evidence kinds appear in the fixture set.
    for status in IdentityStatus::ALL {
        assert!(
            cases.iter().any(|case| case.expected_status == status),
            "fixtures never expect status {status}"
        );
    }
    for evidence in [
        IdentityEvidence::PanelLabel,
        IdentityEvidence::TitlePrefix,
        IdentityEvidence::None,
    ] {
        assert!(
            cases.iter().any(|case| case.expected_evidence == evidence),
            "fixtures never expect evidence {evidence}"
        );
    }
}

#[test]
fn identity_status_wire_codes_round_trip() {
    let expected = ["matched", "mismatched", "unreadable"];
    assert_eq!(IdentityStatus::ALL.len(), expected.len());
    for (status, code) in IdentityStatus::ALL.into_iter().zip(expected) {
        assert_eq!(status.as_str(), code);
        assert_eq!(status.to_string(), code);
        assert_eq!(IdentityStatus::from_code(code), Some(status));
        assert_eq!(IdentityStatus::from_str(code), Ok(status));
        let json = serde_json::to_string(&status).expect("serialize status");
        assert_eq!(json, format!("\"{code}\""));
        let parsed: IdentityStatus =
            serde_json::from_str(&json).expect("deserialize identity status");
        assert_eq!(parsed, status);
    }
}

#[test]
fn identity_evidence_wire_codes_round_trip() {
    let expected = [
        "panel_label",
        "title_prefix",
        "canonical",
        "structured_attribute",
        "none",
    ];
    assert_eq!(IdentityEvidence::ALL.len(), expected.len());
    for (evidence, code) in IdentityEvidence::ALL.into_iter().zip(expected) {
        assert_eq!(evidence.as_str(), code);
        assert_eq!(evidence.to_string(), code);
        assert_eq!(IdentityEvidence::from_code(code), Some(evidence));
        assert_eq!(IdentityEvidence::from_str(code), Ok(evidence));
        let json = serde_json::to_string(&evidence).expect("serialize evidence");
        assert_eq!(json, format!("\"{code}\""));
        let parsed: IdentityEvidence =
            serde_json::from_str(&json).expect("deserialize identity evidence");
        assert_eq!(parsed, evidence);
    }
    assert!(IdentityEvidence::None.is_none());
    assert!(IdentityEvidence::ALL
        .into_iter()
        .filter(|evidence| *evidence != IdentityEvidence::None)
        .all(|evidence| !evidence.is_none()));
}

fn assert_unknown_rejected<T>(valid: &[&str], bad_values: &[&str])
where
    T: for<'de> Deserialize<'de> + FromStr + fmt::Debug,
    <T as FromStr>::Err: fmt::Display,
{
    for bad in bad_values {
        let json = serde_json::to_string(bad).expect("encode bad value");
        let err = serde_json::from_str::<T>(&json)
            .expect_err("unknown wire value must fail to deserialize");
        assert!(
            err.to_string().contains("unknown variant"),
            "unexpected serde error for {bad:?}: {err}"
        );
        let parsed = T::from_str(bad);
        assert!(parsed.is_err(), "FromStr must reject {bad:?}");
        let message = parsed.unwrap_err().to_string();
        assert!(
            message.contains("unknown"),
            "FromStr error should name the failure for {bad:?}: {message}"
        );
    }
    for raw in ["null", "0", "true", "[]", "{}"] {
        assert!(
            serde_json::from_str::<T>(raw).is_err(),
            "{raw} must fail to deserialize as enum"
        );
    }
    for valid_code in valid {
        let json = serde_json::to_string(valid_code).expect("encode valid value");
        serde_json::from_str::<T>(&json).expect("valid wire value must deserialize");
    }
}

#[test]
fn unknown_enum_values_are_rejected() {
    const BAD: &[&str] = &[
        "",
        "unknown",
        "MATCHED",
        "Matched",
        "matched ",
        " matched",
        "matched\n",
        "rate-limited",
        "RateLimited",
        "None",
        "0",
        "true",
        "null",
    ];

    assert_unknown_rejected::<IdentityStatus>(&["matched", "mismatched", "unreadable"], BAD);
    assert_unknown_rejected::<IdentityEvidence>(
        &[
            "panel_label",
            "title_prefix",
            "canonical",
            "structured_attribute",
            "none",
        ],
        BAD,
    );
    assert_unknown_rejected::<CollectorReason>(&["rate_limited", "unknown_result"], BAD);
    assert_unknown_rejected::<SubmitDisposition>(&["eligible", "deferred", "blocked"], BAD);

    for bad in BAD {
        assert_eq!(IdentityStatus::from_code(bad), None);
        assert_eq!(IdentityEvidence::from_code(bad), None);
        assert_eq!(CollectorReason::from_code(bad), None);
        assert_eq!(SubmitDisposition::from_code(bad), None);
    }
}

#[test]
fn parse_errors_expose_type_and_code() {
    let err: UnknownContractCode = IdentityStatus::from_str("nope").unwrap_err();
    assert_eq!(err.type_name(), "IdentityStatus");
    assert_eq!(err.code(), "nope");
    assert_eq!(err.to_string(), "unknown IdentityStatus code: \"nope\"");
    let _: &dyn std::error::Error = &err;

    let err = CollectorReason::from_str("rate-limited").unwrap_err();
    assert_eq!(err.type_name(), "CollectorReason");
    assert_eq!(err.code(), "rate-limited");

    let err = SubmitDisposition::from_str("Eligible").unwrap_err();
    assert_eq!(err.type_name(), "SubmitDisposition");
    assert_eq!(err.code(), "Eligible");

    let err = IdentityEvidence::from_str("panel-label").unwrap_err();
    assert_eq!(err.type_name(), "IdentityEvidence");
    assert_eq!(err.code(), "panel-label");
}

#[test]
fn identity_status_and_evidence_invariants_hold_exhaustively() {
    for status in IdentityStatus::ALL {
        for evidence in IdentityEvidence::ALL {
            let valid = match status {
                IdentityStatus::Matched | IdentityStatus::Mismatched => {
                    evidence != IdentityEvidence::None
                }
                IdentityStatus::Unreadable => evidence == IdentityEvidence::None,
            };
            assert_eq!(
                status.accepts_evidence(evidence),
                valid,
                "accepts_evidence({status}, {evidence})"
            );
            let result = validate_identity(status, evidence);
            assert_eq!(
                result.is_ok(),
                valid,
                "validate_identity({status}, {evidence})"
            );
            if valid {
                assert_eq!(result, Ok(()));
            } else {
                let err = result.expect_err("invalid pair must be rejected");
                assert_eq!(err, IdentityInvariantViolation { status, evidence });
                assert_eq!(err.status, status);
                assert_eq!(err.evidence, evidence);
                let text = err.to_string();
                assert!(
                    text.contains("identity invariant violated"),
                    "unexpected message: {text}"
                );
                let _: &dyn std::error::Error = &err;
            }
        }
    }

    // Spot checks for the three named rules.
    assert!(validate_identity(IdentityStatus::Matched, IdentityEvidence::None).is_err());
    assert!(validate_identity(IdentityStatus::Mismatched, IdentityEvidence::None).is_err());
    assert!(validate_identity(IdentityStatus::Unreadable, IdentityEvidence::PanelLabel).is_err());
    assert!(validate_identity(IdentityStatus::Matched, IdentityEvidence::PanelLabel).is_ok());
    assert!(validate_identity(IdentityStatus::Mismatched, IdentityEvidence::TitlePrefix).is_ok());
    assert!(validate_identity(IdentityStatus::Unreadable, IdentityEvidence::None).is_ok());
}

fn python_reasons(source: &str) -> Vec<String> {
    let header = "REASONS = (";
    let start = source
        .find(header)
        .expect("backend/app/collect_reasons.py must define REASONS = (");
    let rest = &source[start + header.len()..];
    let end = rest.find(')').expect("REASONS tuple must close with )");
    rest[..end]
        .lines()
        .filter_map(|line| {
            let trimmed = line.trim().trim_end_matches(',');
            let value = trimmed.strip_prefix('"')?.strip_suffix('"')?;
            Some(value.to_owned())
        })
        .collect()
}

#[test]
fn collector_reasons_match_python_source_and_shared_fixture() {
    let fixture: Vec<String> = read_repo_json("contracts/collector-reasons.json");
    let python_source = read_repo_file("backend/app/collect_reasons.py");
    let python = python_reasons(&python_source);
    let rust: Vec<String> = CollectorReason::ALL
        .iter()
        .map(|reason| reason.as_str().to_owned())
        .collect();

    assert_eq!(python.len(), 15, "Python REASONS must contain 15 codes");
    assert_eq!(
        fixture, python,
        "contracts/collector-reasons.json drifted from backend/app/collect_reasons.py"
    );
    assert_eq!(
        rust, python,
        "CollectorReason enum drifted from backend/app/collect_reasons.py"
    );
    assert_eq!(CollectorReason::ALL.len(), 15);

    let unique: HashSet<&str> = fixture.iter().map(String::as_str).collect();
    assert_eq!(
        unique.len(),
        fixture.len(),
        "collector reason codes must be unique"
    );

    for reason in CollectorReason::ALL {
        let code = reason.as_str();
        assert!(
            fixture.iter().any(|item| item == code),
            "fixture is missing {code}"
        );
        assert_eq!(CollectorReason::from_code(code), Some(reason));
        assert_eq!(code.parse::<CollectorReason>(), Ok(reason));
        assert_eq!(reason.to_string(), code);
        let json = serde_json::to_string(&reason).expect("serialize collector reason");
        assert_eq!(json, format!("\"{code}\""));
        assert_eq!(
            serde_json::from_str::<CollectorReason>(&json).expect("deserialize collector reason"),
            reason
        );
        let from_fixture: CollectorReason =
            serde_json::from_value(serde_json::Value::String(code.to_owned()))
                .expect("fixture code must deserialize");
        assert_eq!(from_fixture, reason);
    }
}

#[test]
fn submit_disposition_reserved_codes_round_trip() {
    let expected = ["eligible", "deferred", "blocked"];
    assert_eq!(SubmitDisposition::ALL.len(), expected.len());
    let mut wire = Vec::new();
    for (disposition, code) in SubmitDisposition::ALL.into_iter().zip(expected) {
        assert_eq!(disposition.as_str(), code);
        assert_eq!(disposition.to_string(), code);
        assert_eq!(SubmitDisposition::from_code(code), Some(disposition));
        assert_eq!(SubmitDisposition::from_str(code), Ok(disposition));
        let json = serde_json::to_string(&disposition).expect("serialize submit disposition");
        assert_eq!(json, format!("\"{code}\""));
        let parsed: SubmitDisposition =
            serde_json::from_str(&json).expect("deserialize submit disposition");
        assert_eq!(parsed, disposition);
        wire.push(serde_json::to_value(disposition).expect("serialize submit disposition value"));
    }
    assert_eq!(
        serde_json::to_value(SubmitDisposition::ALL).expect("serialize dispositions"),
        serde_json::Value::Array(wire)
    );
}
