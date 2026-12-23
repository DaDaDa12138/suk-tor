use serde_json::Value;
use suk_core::{parse_work, JavbusError, PeerEvidence};

const FIXTURE: &str = include_str!("../../../contracts/javbus-fixtures/work-cases.json");

#[test]
fn javbus_fixture_matches_contract() {
    let doc: Value = serde_json::from_str(FIXTURE).expect("fixture is valid JSON");
    assert_eq!(doc["contract"], "javbus_api_v1");
    let cases = doc["cases"].as_array().expect("cases array");
    assert!(!cases.is_empty());
    for case in cases {
        let name = case["name"].as_str().unwrap_or("unnamed");
        let work = parse_work(&case["movie"], &case["detail"], &case["magnet"])
            .unwrap_or_else(|err| panic!("{}: unexpected error {:?}", name, err));
        let actual = serde_json::to_value(&work).expect("work serializes");
        assert_eq!(&actual, &case["expected"], "case {}", name);
        assert_eq!(work.peers, PeerEvidence::Unknown, "case {}", name);
    }
}

#[test]
fn javbus_rejects_missing_or_malformed_magnet() {
    let movie = serde_json::json!({"id": "SYN-0001", "title": "Synthetic Work"});
    let detail = serde_json::json!({});
    assert_eq!(
        parse_work(&movie, &detail, &serde_json::json!({})),
        Err(JavbusError::MissingLink)
    );
    assert_eq!(
        parse_work(
            &movie,
            &detail,
            &serde_json::json!({"link": "https://example.invalid/"})
        ),
        Err(JavbusError::InvalidLink)
    );
    assert_eq!(
        parse_work(
            &movie,
            &detail,
            &serde_json::json!({"link": "magnet:?xt=urn:btih:not-a-real-hash"})
        ),
        Err(JavbusError::InvalidLink)
    );
    assert_eq!(
        parse_work(
            &movie,
            &detail,
            &serde_json::json!({"link": "magnet:?xt=urn:btih:zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz"})
        ),
        Err(JavbusError::InvalidInfohash)
    );
}
