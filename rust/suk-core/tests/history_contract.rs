use std::fs;
use std::path::PathBuf;

use serde_json::Value;
use suk_core::{
    confirmation_need, history_verdict, send_readiness, ConfirmationNeed, HistoryFacts,
    HistoryVerdict, SendReadiness,
};

fn fixture() -> Value {
    let path =
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../contracts/history-fixtures.json");
    serde_json::from_str(&fs::read_to_string(path).expect("fixture")).expect("json")
}

fn verdict_code(v: HistoryVerdict) -> &'static str {
    v.as_str()
}

fn readiness_code(r: SendReadiness) -> &'static str {
    r.as_str()
}

fn need_code(n: ConfirmationNeed) -> &'static str {
    n.as_str()
}

#[test]
fn history_verdict_cases_match_shared_contract() {
    let data = fixture();
    assert_eq!(data["contract"], "download_history_contract_v1");
    for case in data["history_cases"].as_array().expect("cases") {
        let name = case["name"].as_str().unwrap();
        let facts: HistoryFacts = serde_json::from_value(case["input"].clone()).unwrap();
        let got = history_verdict(&facts);
        assert_eq!(
            verdict_code(got),
            case["expected"].as_str().unwrap(),
            "{name}"
        );
    }
}

#[test]
fn send_readiness_cases_match_shared_contract() {
    let data = fixture();
    for case in data["readiness_cases"].as_array().expect("cases") {
        let name = case["name"].as_str().unwrap();
        let input = &case["input"];
        let got = send_readiness(
            input["can_send"].as_bool().unwrap(),
            input["needs_confirmation"].as_bool().unwrap(),
            input["probe_fresh"].as_bool().unwrap(),
        );
        assert_eq!(
            readiness_code(got),
            case["expected"].as_str().unwrap(),
            "{name}"
        );
    }
}

#[test]
fn confirmation_need_cases_match_shared_contract() {
    let data = fixture();
    for case in data["confirmation_cases"].as_array().expect("cases") {
        let name = case["name"].as_str().unwrap();
        let got = confirmation_need(case["size_bytes"].as_u64().unwrap());
        assert_eq!(need_code(got), case["expected"].as_str().unwrap(), "{name}");
    }
}

#[test]
fn contract_enums_reject_unknown_codes() {
    assert!(HistoryVerdict::from_code("known").is_some());
    assert!(HistoryVerdict::from_code("maybe").is_none());
    assert!(SendReadiness::from_code("static_candidate").is_some());
    assert!(SendReadiness::from_code("ready").is_none());
    assert!(ConfirmationNeed::from_code("oversize").is_some());
    assert!(ConfirmationNeed::from_code("always").is_none());
    assert_eq!(suk_core::OVERSIZE_THRESHOLD_BYTES, 10 * 1024 * 1024 * 1024);
}
