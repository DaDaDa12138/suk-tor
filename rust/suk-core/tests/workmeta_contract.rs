//! Work-metadata observation contract (v2026-12-23aa).
//!
//! Asserts the shared fixture `contracts/javbus-fixtures/workmeta-cases.json`
//! against the Rust pure decisions; `backend/tests/test_workmeta_contract.py`
//! asserts the same fixture against Python.  Rust stays a contract layer: no
//! network, database, authorization or sending.

use serde_json::Value;
use suk_core::{
    decide, merged_metadata_status, property_identity, FieldMerge, FieldStatus, MetadataStatus,
};

const FIXTURE: &str = include_str!("../../../contracts/javbus-fixtures/workmeta-cases.json");

fn doc() -> Value {
    let doc: Value = serde_json::from_str(FIXTURE).expect("fixture is valid JSON");
    assert_eq!(doc["contract"], "javbus_workmeta_v1");
    doc
}

fn status(code: &str) -> FieldStatus {
    FieldStatus::from_code(code).unwrap_or_else(|| panic!("unknown field status {code:?}"))
}

#[test]
fn workmeta_fixture_statuses_match_rust() {
    let doc = doc();
    let listed: Vec<&str> = doc["field_statuses"]
        .as_array()
        .expect("field_statuses array")
        .iter()
        .map(|v| v.as_str().expect("status string"))
        .collect();
    let expected: Vec<&str> = FieldStatus::ALL.iter().map(|s| s.as_str()).collect();
    assert_eq!(listed, expected);

    let mut authoritative: Vec<&str> = doc["authoritative_statuses"]
        .as_array()
        .expect("authoritative_statuses array")
        .iter()
        .map(|v| v.as_str().expect("status string"))
        .collect();
    let mut expected_auth: Vec<&str> = FieldStatus::ALL
        .iter()
        .filter(|s| s.is_authoritative())
        .map(|s| s.as_str())
        .collect();
    authoritative.sort_unstable();
    expected_auth.sort_unstable();
    assert_eq!(authoritative, expected_auth);
}

#[test]
fn workmeta_fixture_merge_cases_match_rust() {
    let doc = doc();
    let cases = doc["merge_cases"].as_array().expect("merge_cases array");
    assert!(cases.len() >= 64, "every status pair should be covered");
    for case in cases {
        let name = case["name"].as_str().unwrap_or("unnamed");
        let got: FieldMerge = decide(
            status(case["new_status"].as_str().expect("new_status")),
            status(case["old_status"].as_str().expect("old_status")),
            case["truncated"].as_bool().expect("truncated bool"),
        );
        let actual = serde_json::to_value(got).expect("FieldMerge serializes");
        assert_eq!(actual, case["expect"], "case {name}");
    }
}

#[test]
fn workmeta_fixture_metadata_status_cases_match_rust() {
    let doc = doc();
    let cases = doc["metadata_status_cases"]
        .as_array()
        .expect("metadata_status_cases array");
    assert!(!cases.is_empty());
    for case in cases {
        let name = case["name"].as_str().unwrap_or("unnamed");
        let new_ms =
            MetadataStatus::from_code_or_unknown(case["new_status"].as_str().expect("new_status"));
        let old_ms = case["old_status"]
            .as_str()
            .map(MetadataStatus::from_code_or_unknown);
        let got = merged_metadata_status(
            status(case["date"].as_str().expect("date")),
            status(case["duration"].as_str().expect("duration")),
            new_ms,
            old_ms,
        );
        assert_eq!(
            got.as_str(),
            case["expect"].as_str().expect("expect"),
            "case {name}"
        );
    }
}

#[test]
fn workmeta_fixture_property_identity_cases_match_rust() {
    let doc = doc();
    let cases = doc["property_cases"]
        .as_array()
        .expect("property_cases array");
    assert!(!cases.is_empty());
    for case in cases {
        let name = case["name"].as_str().unwrap_or("unnamed");
        let got = property_identity(
            case["property_id"].as_str(),
            case["name"].as_str().expect("property name"),
            case["legacy"].as_bool().expect("legacy bool"),
        );
        let actual = serde_json::to_value(got).expect("PropertyIdentity serializes");
        assert_eq!(actual, case["expect"], "case {name}");
    }
}

#[test]
fn workmeta_unknown_status_is_rejected_not_mapped() {
    assert_eq!(FieldStatus::from_code("valid"), Some(FieldStatus::Valid));
    assert_eq!(FieldStatus::from_code("VALID"), None);
    assert_eq!(FieldStatus::from_code(""), None);
    assert_eq!(FieldStatus::from_code("unobserved"), None);
    assert_eq!(
        MetadataStatus::from_code("backfill_partial"),
        Some(MetadataStatus::BackfillPartial)
    );
    assert_eq!(MetadataStatus::from_code("bogus"), None);
}
