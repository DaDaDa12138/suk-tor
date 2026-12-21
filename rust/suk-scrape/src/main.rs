use std::io::Read;

fn main() {
    let mut data = Vec::new();
    if std::io::stdin().read_to_end(&mut data).is_err() {
        println!("{{}}");
        return;
    }
    let parsed = suk_scrape::parse_scrape(&data);
    println!("{}", suk_scrape::to_json(&parsed));
}
