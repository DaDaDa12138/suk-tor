//! JavBus formal-source contract (v2026-12-23g).
//!
//! This module mirrors the Python adapter's *validation* decisions without any
//! network, database, or scheduling behaviour.  It is deliberately a pure
//! parser: nullable structured metadata, size/time evidence, unknown peer
//! counts, and the distinction between a real zero and "not reported".

use serde::{Deserialize, Serialize};
use serde_json::Value;

/// Largest size we accept as plausible (1 TiB).
pub const MAX_PLAUSIBLE_SIZE: u64 = 1 << 40;

const MAX_NAME_CHARS: usize = 120;
const MAX_ID_CHARS: usize = 80;
const MAX_TITLE_CHARS: usize = 1000;
const MAX_TAG_CHARS: usize = 40;
const MAX_TAGS: usize = 30;
const MAX_DESC_CHARS: usize = 2000;
const SHANGHAI_OFFSET_SECS: i64 = 8 * 3600;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Property {
    pub id: Option<String>,
    pub name: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PropertyError {
    WrongType,
    MissingName,
    EmptyName,
    NameTooLong,
    IdWrongType,
    IdTooLong,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum PropertyRead {
    Missing,
    Legacy { value: String },
    Structured { value: Property },
    Invalid { reason: PropertyError },
}

impl PropertyRead {
    pub fn name(&self) -> Option<&str> {
        match self {
            PropertyRead::Legacy { value } => Some(value),
            PropertyRead::Structured { value } => Some(&value.name),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct MetaStats {
    pub ok: u32,
    pub invalid: u32,
    pub missing: u32,
    pub legacy: u32,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SizeSource {
    Both,
    TextOnly,
    NumberOnly,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum SizeEvidence {
    Known { bytes: u64, source: SizeSource },
    Conflict { text_bytes: u64, number_bytes: u64 },
    Unknown,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TimePrecision {
    Second,
    Minute,
    Day,
    Unknown,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TimeStatus {
    Ok,
    Missing,
    Invalid,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DateStatus {
    Ok,
    Missing,
    Invalid,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TimeEvidence {
    pub timestamp: Option<i64>,
    pub precision: TimePrecision,
    pub status: TimeStatus,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ReleaseDate {
    pub timestamp: Option<i64>,
    pub status: DateStatus,
}

/// JavBus reports no peer counts.  This is `Unknown`, never a measured zero.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum PeerEvidence {
    Known {
        seeders: u32,
        leechers: u32,
        completed: u32,
    },
    Unknown,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TimeKind {
    SourcePublished,
    Unknown,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct JavbusWork {
    pub infohash: String,
    pub title: String,
    pub code: String,
    pub maker: Option<String>,
    pub tags: Vec<String>,
    pub version_tags: Vec<String>,
    pub desc_text: String,
    pub size: SizeEvidence,
    pub share_time: TimeEvidence,
    pub release_date: ReleaseDate,
    pub peers: PeerEvidence,
    pub time_kind: TimeKind,
    pub published_at: i64,
    pub source_published_at: i64,
    pub meta: MetaStats,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum JavbusError {
    MissingLink,
    InvalidLink,
    InvalidInfohash,
    MissingId,
    InvalidId,
    MissingTitle,
}

fn char_len(value: &str) -> usize {
    value.chars().count()
}

fn text_field(value: Option<&Value>, limit: usize) -> String {
    match value {
        Some(Value::String(text)) => {
            let trimmed = text.trim();
            if char_len(trimmed) <= limit {
                trimmed.to_string()
            } else {
                String::new()
            }
        }
        _ => String::new(),
    }
}

fn valid_id(value: &str) -> bool {
    let mut chars = value.chars();
    let Some(first) = chars.next() else {
        return false;
    };
    if !first.is_ascii_alphanumeric() {
        return false;
    }
    let rest: Vec<char> = chars.collect();
    if rest.is_empty() || rest.len() > 63 {
        return false;
    }
    rest.iter()
        .all(|c| c.is_ascii_alphanumeric() || *c == '_' || *c == '-')
}

/// Parse a nullable `Property` (or the legacy plain-string form).
pub fn read_property(value: Option<&Value>, stats: &mut MetaStats) -> PropertyRead {
    match value {
        None | Some(Value::Null) => {
            stats.missing += 1;
            PropertyRead::Missing
        }
        Some(Value::String(text)) => {
            let name = text.trim();
            if name.is_empty() {
                stats.invalid += 1;
                PropertyRead::Invalid {
                    reason: PropertyError::EmptyName,
                }
            } else if char_len(name) > MAX_NAME_CHARS {
                stats.invalid += 1;
                PropertyRead::Invalid {
                    reason: PropertyError::NameTooLong,
                }
            } else {
                stats.legacy += 1;
                PropertyRead::Legacy {
                    value: name.to_string(),
                }
            }
        }
        Some(Value::Object(map)) => {
            let name = match map.get("name") {
                Some(Value::String(name)) => name.trim(),
                Some(_) => {
                    stats.invalid += 1;
                    return PropertyRead::Invalid {
                        reason: PropertyError::WrongType,
                    };
                }
                None => {
                    stats.invalid += 1;
                    return PropertyRead::Invalid {
                        reason: PropertyError::MissingName,
                    };
                }
            };
            if name.is_empty() {
                stats.invalid += 1;
                return PropertyRead::Invalid {
                    reason: PropertyError::EmptyName,
                };
            }
            if char_len(name) > MAX_NAME_CHARS {
                stats.invalid += 1;
                return PropertyRead::Invalid {
                    reason: PropertyError::NameTooLong,
                };
            }
            let id = match map.get("id") {
                None | Some(Value::Null) => None,
                Some(Value::String(id)) if char_len(id) <= MAX_ID_CHARS => Some(id.clone()),
                Some(Value::String(_)) => {
                    stats.invalid += 1;
                    return PropertyRead::Invalid {
                        reason: PropertyError::IdTooLong,
                    };
                }
                Some(_) => {
                    stats.invalid += 1;
                    return PropertyRead::Invalid {
                        reason: PropertyError::IdWrongType,
                    };
                }
            };
            stats.ok += 1;
            PropertyRead::Structured {
                value: Property {
                    id,
                    name: name.to_string(),
                },
            }
        }
        Some(_) => {
            stats.invalid += 1;
            PropertyRead::Invalid {
                reason: PropertyError::WrongType,
            }
        }
    }
}

/// Read a nullable list of `Property` values, deduplicating by display name.
pub fn read_property_list(
    value: Option<&Value>,
    limit: usize,
    stats: &mut MetaStats,
) -> Vec<String> {
    let Some(value) = value else {
        stats.missing += 1;
        return Vec::new();
    };
    if matches!(value, Value::Null) {
        stats.missing += 1;
        return Vec::new();
    }
    let Some(items) = value.as_array() else {
        stats.invalid += 1;
        return Vec::new();
    };
    let mut out: Vec<String> = Vec::new();
    for item in items.iter().take(limit) {
        if let Some(name) = read_property(Some(item), stats).name() {
            if !out.iter().any(|existing| existing == name) {
                out.push(name.to_string());
            }
        }
    }
    out
}

fn is_leap(year: i64) -> bool {
    (year % 4 == 0 && year % 100 != 0) || year % 400 == 0
}

fn days_in_month(year: i64, month: u32) -> u32 {
    match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if is_leap(year) => 29,
        2 => 28,
        _ => 0,
    }
}

/// Days since 1970-01-01 (Howard Hinnant's civil calendar algorithm).
fn days_from_civil(year: i64, month: u32, day: u32) -> i64 {
    let year = if month <= 2 { year - 1 } else { year };
    let era = if year >= 0 { year } else { year - 399 } / 400;
    let year_of_era = year - era * 400;
    let month_prime = (month as i64 + 9) % 12;
    let day_of_year = (153 * month_prime + 2) / 5 + day as i64 - 1;
    let day_of_era = year_of_era * 365 + year_of_era / 4 - year_of_era / 100 + day_of_year;
    era * 146_097 + day_of_era - 719_468
}

fn parse_ymd(value: &str) -> Option<(i64, u32, u32)> {
    let value = value.trim();
    let sep = if value.contains('-') {
        '-'
    } else if value.contains('/') {
        '/'
    } else {
        return None;
    };
    let parts: Vec<&str> = value.split(sep).collect();
    if parts.len() != 3 {
        return None;
    }
    if parts[0].len() != 4 || !parts[0].chars().all(|c| c.is_ascii_digit()) {
        return None;
    }
    if parts[1].is_empty()
        || parts[1].len() > 2
        || !parts[1].chars().all(|c| c.is_ascii_digit())
        || parts[2].is_empty()
        || parts[2].len() > 2
        || !parts[2].chars().all(|c| c.is_ascii_digit())
    {
        return None;
    }
    let year: i64 = parts[0].parse().ok()?;
    let month: u32 = parts[1].parse().ok()?;
    let day: u32 = parts[2].parse().ok()?;
    if !(1..=9999).contains(&year) || !(1..=12).contains(&month) {
        return None;
    }
    if day == 0 || day > days_in_month(year, month) {
        return None;
    }
    Some((year, month, day))
}

fn timestamp_at_midnight(year: i64, month: u32, day: u32) -> i64 {
    days_from_civil(year, month, day) * 86_400 - SHANGHAI_OFFSET_SECS
}

fn parse_time_part(value: &str) -> Option<(u32, u32, u32, bool, i64)> {
    let mut text = value.trim().to_string();
    let mut offset = SHANGHAI_OFFSET_SECS;
    if text.ends_with('Z') || text.ends_with('z') {
        offset = 0;
        text.pop();
    } else if let Some(index) = text.rfind(['+', '-']) {
        if index > 0 {
            let raw_offset = &text[index..];
            let sign = if raw_offset.starts_with('-') { -1 } else { 1 };
            let body = &raw_offset[1..];
            let (hours, minutes) = if let Some((h, m)) = body.split_once(':') {
                (h.parse::<i64>().ok()?, m.parse::<i64>().ok()?)
            } else if body.len() == 4 {
                (
                    body[0..2].parse::<i64>().ok()?,
                    body[2..4].parse::<i64>().ok()?,
                )
            } else {
                (body.parse::<i64>().ok()?, 0)
            };
            if !(0..=23).contains(&hours) || !(0..=59).contains(&minutes) {
                return None;
            }
            offset = sign * (hours * 3600 + minutes * 60);
            text.truncate(index);
        }
    }
    let text = text.trim();
    let (core, fraction) = match text.split_once('.') {
        Some((core, fraction)) => (core, Some(fraction)),
        None => (text, None),
    };
    if let Some(fraction) = fraction {
        if fraction.is_empty() || !fraction.chars().all(|c| c.is_ascii_digit()) {
            return None;
        }
    }
    let parts: Vec<&str> = core.split(':').collect();
    if parts.len() != 2 && parts.len() != 3 {
        return None;
    }
    let mut numbers = [0u32; 3];
    for (index, part) in parts.iter().enumerate() {
        if part.is_empty() || part.len() > 2 || !part.chars().all(|c| c.is_ascii_digit()) {
            return None;
        }
        numbers[index] = part.parse().ok()?;
    }
    if numbers[0] > 23 || numbers[1] > 59 || numbers[2] > 59 {
        return None;
    }
    Some((numbers[0], numbers[1], numbers[2], parts.len() == 3, offset))
}

/// Parse a source publication time.  Never truncates the input string.
pub fn parse_share_time(value: Option<&str>) -> TimeEvidence {
    let Some(value) = value.map(str::trim).filter(|v| !v.is_empty()) else {
        return TimeEvidence {
            timestamp: None,
            precision: TimePrecision::Unknown,
            status: TimeStatus::Missing,
        };
    };
    let (date_part, time_part) = if let Some(index) = value.find(['T', 't']) {
        (&value[..index], Some(&value[index + 1..]))
    } else if let Some(index) = value.find(' ') {
        (&value[..index], Some(&value[index + 1..]))
    } else {
        (value, None)
    };
    let Some((year, month, day)) = parse_ymd(date_part) else {
        return TimeEvidence {
            timestamp: None,
            precision: TimePrecision::Unknown,
            status: TimeStatus::Invalid,
        };
    };
    let Some(time_part) = time_part.map(str::trim).filter(|v| !v.is_empty()) else {
        return TimeEvidence {
            timestamp: Some(timestamp_at_midnight(year, month, day)),
            precision: TimePrecision::Day,
            status: TimeStatus::Ok,
        };
    };
    let Some((hour, minute, second, has_seconds, offset)) = parse_time_part(time_part) else {
        return TimeEvidence {
            timestamp: None,
            precision: TimePrecision::Unknown,
            status: TimeStatus::Invalid,
        };
    };
    let timestamp = days_from_civil(year, month, day) * 86_400
        + hour as i64 * 3600
        + minute as i64 * 60
        + second as i64
        - offset;
    TimeEvidence {
        timestamp: Some(timestamp),
        precision: if has_seconds {
            TimePrecision::Second
        } else {
            TimePrecision::Minute
        },
        status: TimeStatus::Ok,
    }
}

/// Parse the work release date (date only; time is never inferred).
pub fn parse_release_date(value: Option<&str>) -> ReleaseDate {
    let Some(value) = value.map(str::trim).filter(|v| !v.is_empty()) else {
        return ReleaseDate {
            timestamp: None,
            status: DateStatus::Missing,
        };
    };
    match parse_ymd(value) {
        Some((year, month, day)) => ReleaseDate {
            timestamp: Some(timestamp_at_midnight(year, month, day)),
            status: DateStatus::Ok,
        },
        None => ReleaseDate {
            timestamp: None,
            status: DateStatus::Invalid,
        },
    }
}

fn parse_size_text(raw: &str) -> Option<u64> {
    let text = raw.trim();
    if text.is_empty() {
        return None;
    }
    let unit_start = text
        .char_indices()
        .find(|(_, c)| c.is_ascii_alphabetic())
        .map(|(index, _)| index)?;
    let number_part = text[..unit_start].trim();
    let unit = text[unit_start..].trim().to_ascii_lowercase();
    if number_part.is_empty() || unit.is_empty() {
        return None;
    }
    let multiplier: u64 = match unit.as_str() {
        "b" => 1,
        "kb" | "kib" => 1024,
        "mb" | "mib" => 1024u64.pow(2),
        "gb" | "gib" => 1024u64.pow(3),
        "tb" | "tib" => 1024u64.pow(4),
        _ => return None,
    };
    if !number_part.chars().all(|c| c.is_ascii_digit() || c == '.') {
        return None;
    }
    if number_part.matches('.').count() > 1 {
        return None;
    }
    let value: f64 = number_part.parse().ok()?;
    if !value.is_finite() || value <= 0.0 {
        return None;
    }
    let bytes = (value * multiplier as f64).round();
    if bytes >= 1.0 && bytes <= MAX_PLAUSIBLE_SIZE as f64 {
        Some(bytes as u64)
    } else {
        None
    }
}

fn number_size(value: Option<&Value>) -> Option<u64> {
    match value {
        Some(Value::Number(number)) => {
            if let Some(unsigned) = number.as_u64() {
                if unsigned > 0 && unsigned <= MAX_PLAUSIBLE_SIZE {
                    return Some(unsigned);
                }
                return None;
            }
            let float = number.as_f64()?;
            if !float.is_finite() || float <= 0.0 {
                return None;
            }
            let rounded = float.round();
            if rounded >= 1.0 && rounded <= MAX_PLAUSIBLE_SIZE as f64 {
                Some(rounded as u64)
            } else {
                None
            }
        }
        _ => None,
    }
}

/// Validate the text size and structured `numberSize` together.
pub fn size_evidence(magnet: &Value) -> SizeEvidence {
    let text_bytes = magnet
        .get("size")
        .and_then(Value::as_str)
        .and_then(parse_size_text);
    let number_bytes = number_size(magnet.get("numberSize"));
    match (text_bytes, number_bytes) {
        (Some(text), Some(number)) => {
            let tolerance = (text as f64 * 0.005).max(1.0);
            if (text as f64 - number as f64).abs() <= tolerance {
                SizeEvidence::Known {
                    bytes: number,
                    source: SizeSource::Both,
                }
            } else {
                SizeEvidence::Conflict {
                    text_bytes: text,
                    number_bytes: number,
                }
            }
        }
        (Some(text), None) => SizeEvidence::Known {
            bytes: text,
            source: SizeSource::TextOnly,
        },
        (None, Some(number)) => SizeEvidence::Known {
            bytes: number,
            source: SizeSource::NumberOnly,
        },
        (None, None) => SizeEvidence::Unknown,
    }
}

fn normalize_hash(raw: &str) -> Option<String> {
    let value = raw.trim();
    if value.len() == 40 && value.chars().all(|c| c.is_ascii_hexdigit()) {
        return Some(value.to_ascii_lowercase());
    }
    if value.len() != 32 {
        return None;
    }
    let mut accumulator: u32 = 0;
    let mut bits: u32 = 0;
    let mut bytes: Vec<u8> = Vec::with_capacity(20);
    for byte in value.bytes() {
        let upper = byte.to_ascii_uppercase();
        let digit = match upper {
            b'A'..=b'Z' => upper - b'A',
            b'2'..=b'7' => upper - b'2' + 26,
            _ => return None,
        };
        accumulator = (accumulator << 5) | digit as u32;
        bits += 5;
        if bits >= 8 {
            bits -= 8;
            bytes.push(((accumulator >> bits) & 0xff) as u8);
            accumulator &= (1u32 << bits) - 1;
        }
    }
    if bytes.len() != 20 {
        return None;
    }
    let mut out = String::with_capacity(40);
    for byte in bytes {
        out.push_str(&format!("{:02x}", byte));
    }
    Some(out)
}

fn truthy(value: Option<&Value>) -> bool {
    match value {
        None | Some(Value::Null) => false,
        Some(Value::Bool(flag)) => *flag,
        Some(Value::Number(number)) => number.as_f64().map(|n| n != 0.0).unwrap_or(false),
        Some(Value::String(text)) => !text.is_empty(),
        Some(Value::Array(items)) => !items.is_empty(),
        Some(Value::Object(map)) => !map.is_empty(),
    }
}

fn get<'a>(value: &'a Value, key: &str) -> Option<&'a Value> {
    value.as_object().and_then(|map| map.get(key))
}

/// Validate one JavBus movie + detail + magnet triple.
///
/// Mirrors `backend/app/sites_javbus.py::_work_item` for the contract fields.
pub fn parse_work(
    movie: &Value,
    detail: &Value,
    magnet: &Value,
) -> Result<JavbusWork, JavbusError> {
    let link = get(magnet, "link")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim();
    if link.is_empty() {
        return Err(JavbusError::MissingLink);
    }
    let lower = link.to_ascii_lowercase();
    const PREFIX: &str = "magnet:?xt=urn:btih:";
    if !lower.starts_with(PREFIX) {
        return Err(JavbusError::InvalidLink);
    }
    let rest = &link[PREFIX.len()..];
    let hash_part = rest.split('&').next().unwrap_or("");
    if hash_part.is_empty()
        || hash_part.len() > 40
        || !hash_part.chars().all(|c| c.is_ascii_alphanumeric())
    {
        return Err(JavbusError::InvalidLink);
    }
    let infohash = normalize_hash(hash_part).ok_or(JavbusError::InvalidInfohash)?;

    let code = text_field(get(movie, "id"), 64);
    if code.is_empty() {
        return Err(JavbusError::MissingId);
    }
    if !valid_id(&code) {
        return Err(JavbusError::InvalidId);
    }
    let title = text_field(get(movie, "title"), MAX_TITLE_CHARS);
    if title.is_empty() {
        return Err(JavbusError::MissingTitle);
    }

    let mut meta = MetaStats::default();
    let movie_tags: Vec<String> = match get(movie, "tags").and_then(Value::as_array) {
        Some(tags) => tags
            .iter()
            .take(20)
            .filter_map(Value::as_str)
            .filter(|tag| !tag.is_empty() && char_len(tag) <= MAX_TAG_CHARS)
            .map(str::to_string)
            .collect(),
        None => Vec::new(),
    };
    let genres = read_property_list(get(detail, "genres"), 40, &mut meta);
    let mut tags: Vec<String> = Vec::new();
    for tag in movie_tags.into_iter().chain(genres) {
        if !tags.iter().any(|existing| existing == &tag) {
            tags.push(tag);
        }
    }
    tags.truncate(MAX_TAGS);

    let mut version_tags: Vec<String> = Vec::new();
    if matches!(get(magnet, "isHD"), Some(Value::Bool(true))) {
        version_tags.push("HD".to_string());
    }
    if matches!(get(magnet, "hasSubtitle"), Some(Value::Bool(true))) {
        version_tags.push("字幕".to_string());
    }

    let mut desc_parts: Vec<String> = Vec::new();
    let mut names: [Option<String>; 4] = [None, None, None, None];
    for (index, (key, label)) in [
        ("director", "导演"),
        ("producer", "制作"),
        ("publisher", "发行"),
        ("series", "系列"),
    ]
    .into_iter()
    .enumerate()
    {
        if let Some(name) = read_property(get(detail, key), &mut meta).name() {
            let name = name.to_string();
            desc_parts.push(format!("{}：{}", label, name));
            names[index] = Some(name);
        }
    }
    let stars = read_property_list(get(detail, "stars"), 20, &mut meta);
    if !stars.is_empty() {
        desc_parts.push(format!("演员：{}", stars.join("、")));
    }
    let mut desc_text: String = desc_parts.join("\n");
    if char_len(&desc_text) > MAX_DESC_CHARS {
        desc_text = desc_text.chars().take(MAX_DESC_CHARS).collect();
    }
    let maker = names[2]
        .clone()
        .or_else(|| names[1].clone())
        .or_else(|| names[0].clone());

    let size = size_evidence(magnet);
    let share_time = parse_share_time(get(magnet, "shareDate").and_then(Value::as_str));
    let detail_date = get(detail, "date");
    let release_raw = if truthy(detail_date) {
        detail_date.and_then(Value::as_str)
    } else {
        get(movie, "date").and_then(Value::as_str)
    };
    let release_date = parse_release_date(release_raw);

    let time_kind = if share_time.timestamp.is_some() {
        TimeKind::SourcePublished
    } else {
        TimeKind::Unknown
    };
    let published_at = release_date.timestamp.unwrap_or(0);
    let source_published_at = share_time.timestamp.unwrap_or(0);
    Ok(JavbusWork {
        infohash,
        title,
        code,
        maker,
        tags,
        version_tags,
        desc_text,
        size,
        share_time,
        release_date,
        peers: PeerEvidence::Unknown,
        time_kind,
        published_at,
        source_published_at,
        meta,
    })
}
