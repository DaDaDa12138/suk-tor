use std::fs;
use std::path::PathBuf;

use serde_json::Value;
use suk_core::{resolve_alias, AliasCandidate, AliasStatus};

fn fixture() -> Value {
    let path = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../contracts/identity-fixtures/alias-cases.json");
    serde_json::from_str(&fs::read_to_string(path).expect("fixture")).expect("json")
}

#[test]
fn identity_alias_cases_match_shared_contract() {
    let data = fixture();
    assert_eq!(data["contract"], "work_identity_alias_v1");
    for case in data["cases"].as_array().expect("cases") {
        let name = case["name"].as_str().unwrap();
        let requested = case["requested"].as_str().unwrap();
        let rows: Vec<AliasCandidate> = serde_json::from_value(case["rows"].clone()).unwrap();
        let got = resolve_alias(requested, &rows);
        let expected = &case["expected"];
        let status = match got.status {
            AliasStatus::Verified => "verified",
            AliasStatus::Ambiguous => "ambiguous",
            AliasStatus::Unresolved => "unresolved",
        };
        assert_eq!(status, expected["status"].as_str().unwrap(), "{name}");
        assert_eq!(
            serde_json::to_value(&got.keys).unwrap(),
            expected["keys"],
            "{name}"
        );
        assert_eq!(
            got.canonical_key,
            expected["canonical_key"].as_str().unwrap(),
            "{name}"
        );
        assert_eq!(got.reason, expected["reason"].as_str().unwrap(), "{name}");
    }
}
