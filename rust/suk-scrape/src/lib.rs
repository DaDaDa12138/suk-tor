//! Bounded, read-only bencode tracker scrape parser (R1a shadow).
//!
//! The Python implementation remains authoritative. This crate only parses
//! bytes already fetched by Python and returns the same shape:
//! infohash_hex -> {seeders, leechers, completed}. No I/O, no network, no
//! unsafe code.
#![forbid(unsafe_code)]

use std::collections::BTreeMap;

pub const MAX_INPUT_BYTES: usize = 1024 * 1024;
pub const MAX_DEPTH: usize = 32;
const MAX_INT_DIGITS: usize = 19;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ScrapeStat {
    pub seeders: u64,
    pub leechers: u64,
    pub completed: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
enum Value {
    Int(i64),
    Bytes(Vec<u8>),
    List(Vec<Value>),
    Dict(BTreeMap<Vec<u8>, Value>),
}

struct Parser<'a> {
    data: &'a [u8],
    pos: usize,
}

impl<'a> Parser<'a> {
    fn new(data: &'a [u8]) -> Self {
        Self { data, pos: 0 }
    }

    fn parse_value(&mut self, depth: usize) -> Result<Value, &'static str> {
        if depth > MAX_DEPTH {
            return Err("depth");
        }
        let byte = *self.data.get(self.pos).ok_or("eof")?;
        match byte {
            b'i' => self.parse_int(),
            b'l' => {
                self.pos += 1;
                let mut items = Vec::new();
                loop {
                    match self.data.get(self.pos) {
                        Some(b'e') => {
                            self.pos += 1;
                            return Ok(Value::List(items));
                        }
                        Some(_) => items.push(self.parse_value(depth + 1)?),
                        None => return Err("eof"),
                    }
                }
            }
            b'd' => {
                self.pos += 1;
                let mut map = BTreeMap::new();
                loop {
                    match self.data.get(self.pos) {
                        Some(b'e') => {
                            self.pos += 1;
                            return Ok(Value::Dict(map));
                        }
                        Some(_) => {
                            let key = self.parse_bytes()?;
                            if map.contains_key(&key) {
                                return Err("duplicate_key");
                            }
                            let value = self.parse_value(depth + 1)?;
                            map.insert(key, value);
                        }
                        None => return Err("eof"),
                    }
                }
            }
            b'0'..=b'9' => {
                let bytes = self.parse_bytes()?;
                Ok(Value::Bytes(bytes))
            }
            _ => Err("bad_bencode"),
        }
    }

    fn parse_int(&mut self) -> Result<Value, &'static str> {
        self.pos += 1; // i
        let start = self.pos;
        while let Some(&b) = self.data.get(self.pos) {
            if b == b'e' {
                break;
            }
            if !(b.is_ascii_digit() || b == b'-') {
                return Err("bad_int");
            }
            self.pos += 1;
        }
        if self.data.get(self.pos) != Some(&b'e') {
            return Err("eof");
        }
        let raw = &self.data[start..self.pos];
        self.pos += 1;
        if raw.is_empty() || raw.len() > MAX_INT_DIGITS {
            return Err("int_range");
        }
        let text = std::str::from_utf8(raw).map_err(|_| "bad_int")?;
        let value: i64 = text.parse().map_err(|_| "int_range")?;
        Ok(Value::Int(value))
    }

    fn parse_bytes(&mut self) -> Result<Vec<u8>, &'static str> {
        let start = self.pos;
        while let Some(&b) = self.data.get(self.pos) {
            if b == b':' {
                break;
            }
            if !b.is_ascii_digit() {
                return Err("bad_len");
            }
            self.pos += 1;
        }
        if self.data.get(self.pos) != Some(&b':') {
            return Err("eof");
        }
        let raw_len = &self.data[start..self.pos];
        if raw_len.is_empty() || raw_len.len() > 9 {
            return Err("len_range");
        }
        let len_text = std::str::from_utf8(raw_len).map_err(|_| "bad_len")?;
        let len: usize = len_text.parse().map_err(|_| "len_range")?;
        self.pos += 1;
        let end = self.pos.checked_add(len).ok_or("len_range")?;
        if end > self.data.len() {
            return Err("eof");
        }
        let out = self.data[self.pos..end].to_vec();
        self.pos = end;
        Ok(out)
    }
}

fn count(stat: &BTreeMap<Vec<u8>, Value>, key: &[u8], required: bool) -> Option<u64> {
    match stat.get(key) {
        None => {
            if required {
                None
            } else {
                Some(0)
            }
        }
        Some(Value::Int(v)) if *v >= 0 => u64::try_from(*v).ok(),
        Some(_) => None,
    }
}

/// Parse a tracker scrape response. Any malformed input fails closed to an
/// empty map, mirroring Python's parse_scrape.
pub fn parse_scrape(data: &[u8]) -> BTreeMap<String, ScrapeStat> {
    let mut out = BTreeMap::new();
    if data.is_empty() || data.len() > MAX_INPUT_BYTES {
        return out;
    }
    let mut parser = Parser::new(data);
    let root = match parser.parse_value(0) {
        Ok(v) => v,
        Err(_) => return out,
    };
    // Trailing garbage is not a valid single bencode value.
    if parser.pos != data.len() {
        return out;
    }
    let files = match root {
        Value::Dict(mut map) => match map.remove(b"files".as_slice()) {
            Some(Value::Dict(files)) => files,
            _ => return out,
        },
        _ => return out,
    };
    for (raw_hash, stat) in files {
        if raw_hash.len() != 20 {
            continue;
        }
        let stat = match stat {
            Value::Dict(map) => map,
            _ => continue,
        };
        let seeders = match count(&stat, b"complete", true) {
            Some(v) => v,
            None => continue,
        };
        let leechers = match count(&stat, b"incomplete", false) {
            Some(v) => v,
            None => continue,
        };
        let completed = match count(&stat, b"downloaded", false) {
            Some(v) => v,
            None => continue,
        };
        let hex: String = raw_hash.iter().map(|b| format!("{b:02x}")).collect();
        out.insert(
            hex,
            ScrapeStat {
                seeders,
                leechers,
                completed,
            },
        );
    }
    out
}

/// Serialize to compact JSON without pulling a JSON dependency into the core.
pub fn to_json(map: &BTreeMap<String, ScrapeStat>) -> String {
    let mut out = String::from("{");
    for (i, (hash, stat)) in map.iter().enumerate() {
        if i > 0 {
            out.push(',');
        }
        out.push_str(&format!(
            "\"{hash}\":{{\"seeders\":{},\"leechers\":{},\"completed\":{}}}",
            stat.seeders, stat.leechers, stat.completed
        ));
    }
    out.push('}');
    out
}
