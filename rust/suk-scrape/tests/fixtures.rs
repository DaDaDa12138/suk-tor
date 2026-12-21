use suk_scrape::parse_scrape;

fn fixture(name: &str) -> Vec<u8> {
    let path = format!("{}/../fixtures/{}", env!("CARGO_MANIFEST_DIR"), name);
    std::fs::read(path).expect("fixture")
}

#[test]
fn valid_matches_python_shape() {
    let out = parse_scrape(&fixture("valid.bin"));
    assert_eq!(out.len(), 2);
    let a = out.get(&"a".repeat(40)).expect("a");
    assert_eq!((a.seeders, a.leechers, a.completed), (5, 2, 9));
    let b = out.get(&"b".repeat(40)).expect("b");
    assert_eq!((b.seeders, b.leechers, b.completed), (0, 0, 0));
}

#[test]
fn three_hash_fixture() {
    let out = parse_scrape(&fixture("three.bin"));
    assert_eq!(out.len(), 2);
    let c = out.get(&"c".repeat(40)).expect("c");
    assert_eq!((c.seeders, c.leechers, c.completed), (7, 0, 0));
}

#[test]
fn malformed_fixtures_fail_closed() {
    for name in [
        "missing_complete.bin",
        "negative.bin",
        "short_hash.bin",
        "duplicate_key.bin",
        "deep.bin",
        "trailing.bin",
        "not_dict.bin",
    ] {
        assert!(parse_scrape(&fixture(name)).is_empty(), "{name}");
    }
}

#[test]
fn oversize_input_fails_closed() {
    let data = vec![b'l'; 1024 * 1024 + 1];
    assert!(parse_scrape(&data).is_empty());
}

#[test]
fn json_is_compact() {
    let out = parse_scrape(&fixture("valid.bin"));
    let text = suk_scrape::to_json(&out);
    assert!(text.starts_with('{'));
    assert!(text.contains("\"seeders\":5"));
    assert!(text.contains("\"completed\":9"));
}
