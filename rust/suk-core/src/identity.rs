//! Evidence-driven, read-only work identity aliases (v2026-12-23h).
//!
//! Mirrors the Python resolver's *decision* only.  It never rewrites a key,
//! merges rows, or touches authorization/download policy.  The caller supplies
//! the stored rows; this module returns a verified alias group, an ambiguous
//! hint, or an unresolved answer.

use std::collections::{BTreeMap, BTreeSet};

use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AliasCandidate {
    pub code_key: String,
    #[serde(default)]
    pub code: Option<String>,
    #[serde(default)]
    pub title: Option<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AliasStatus {
    Verified,
    Ambiguous,
    Unresolved,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct AliasEvidence {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub candidates: Option<usize>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub code_values: BTreeMap<String, String>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub titles_match: BTreeMap<String, bool>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct AliasResolution {
    pub status: AliasStatus,
    pub requested_key: String,
    pub keys: Vec<String>,
    pub canonical_key: String,
    pub reason: String,
    pub evidence: AliasEvidence,
}

/// `normalize_query`: uppercase alphanumerics, FC2 PPV spelling folded to
/// `FC2<digits>`, and only values that look like a code (length >= 5, at
/// least one letter and one digit).
pub fn normalize_query(text: &str) -> Option<String> {
    let raw = text.trim();
    let count = raw.chars().count();
    if !(4..=24).contains(&count) {
        return None;
    }
    if !raw
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || c == ' ' || c == '_' || c == '-')
    {
        return None;
    }
    let mut key: String = raw
        .chars()
        .filter(|c| c.is_ascii_alphanumeric())
        .map(|c| c.to_ascii_uppercase())
        .collect();
    if key.starts_with("FC2PPV") && key[6..].chars().all(|c| c.is_ascii_digit()) {
        key = format!("FC2{}", &key[6..]);
    }
    if key.len() < 5
        || !key.chars().any(|c| c.is_ascii_alphabetic())
        || !key.chars().any(|c| c.is_ascii_digit())
    {
        return None;
    }
    Some(key)
}

fn norm(value: Option<&str>) -> String {
    normalize_query(value.unwrap_or("")).unwrap_or_default()
}

fn key_variants(key: &str) -> BTreeSet<String> {
    let raw = key.trim();
    if raw.is_empty() {
        return BTreeSet::new();
    }
    let normalized = normalize_query(raw).unwrap_or_else(|| raw.to_ascii_uppercase());
    let mut out = BTreeSet::new();
    out.insert(raw.to_string());
    out.insert(raw.to_ascii_uppercase());
    out.insert(normalized.clone());
    let split = normalized
        .char_indices()
        .find(|(_, c)| c.is_ascii_digit())
        .map(|(i, _)| i);
    if let Some(i) = split {
        let (letters, digits) = normalized.split_at(i);
        if !letters.is_empty()
            && letters.chars().all(|c| c.is_ascii_uppercase())
            && !digits.is_empty()
            && digits.chars().all(|c| c.is_ascii_digit())
        {
            out.insert(format!("{letters}-{digits}"));
            out.insert(format!("{letters}_{digits}"));
            out.insert(format!("{letters} {digits}"));
        }
    }
    out
}

fn unresolved(
    raw: &str,
    keys: Vec<String>,
    canonical: String,
    reason: &str,
    evidence: AliasEvidence,
) -> AliasResolution {
    AliasResolution {
        status: AliasStatus::Unresolved,
        requested_key: raw.to_string(),
        keys,
        canonical_key: canonical,
        reason: reason.to_string(),
        evidence,
    }
}

/// Resolve one requested key against the supplied stored rows.  The caller is
/// responsible for supplying every distinct `code_key` it wants considered;
/// rows with the same key may repeat.
pub fn resolve_alias(requested: &str, rows: &[AliasCandidate]) -> AliasResolution {
    let raw = requested.trim();
    if raw.is_empty() || raw.starts_with("h:") {
        return unresolved(
            raw,
            if raw.is_empty() {
                vec![]
            } else {
                vec![raw.to_string()]
            },
            normalize_query(raw).unwrap_or_else(|| raw.to_ascii_uppercase()),
            "not_a_code",
            AliasEvidence::default(),
        );
    }
    let normalized = normalize_query(raw).unwrap_or_else(|| raw.to_ascii_uppercase());
    let variants = key_variants(raw);
    let mut all_keys: Vec<String> = rows
        .iter()
        .map(|row| row.code_key.clone())
        .filter(|key| !key.is_empty())
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    all_keys.sort();
    let candidates: Vec<String> = all_keys
        .into_iter()
        .filter(|key| variants.contains(key) || norm(Some(key)) == normalized)
        .collect();
    if candidates.is_empty() {
        return unresolved(
            raw,
            vec![raw.to_string()],
            normalized,
            "no_stored_key",
            AliasEvidence {
                candidates: Some(0),
                ..Default::default()
            },
        );
    }
    if candidates.len() == 1 {
        return unresolved(
            raw,
            candidates,
            normalized,
            "no_alias_candidate",
            AliasEvidence {
                candidates: Some(1),
                ..Default::default()
            },
        );
    }
    if candidates.len() > 50 {
        return AliasResolution {
            status: AliasStatus::Ambiguous,
            requested_key: raw.to_string(),
            keys: vec![raw.to_string()],
            canonical_key: normalized,
            reason: "too_many_candidates".to_string(),
            evidence: AliasEvidence {
                candidates: Some(candidates.len()),
                ..Default::default()
            },
        };
    }

    let mut code_values: BTreeMap<String, String> = BTreeMap::new();
    let mut titles_match: BTreeMap<String, bool> = BTreeMap::new();
    for key in &candidates {
        let key_rows: Vec<&AliasCandidate> = rows.iter().filter(|r| &r.code_key == key).collect();
        let mut codes: BTreeSet<String> = BTreeSet::new();
        for row in &key_rows {
            if let Some(code) = row.code.as_deref().filter(|c| !c.is_empty()) {
                let value = norm(Some(code));
                if !value.is_empty() {
                    codes.insert(value);
                }
            }
        }
        let code_value = if codes.len() == 1 {
            codes.iter().next().cloned().unwrap_or_default()
        } else {
            String::new()
        };
        code_values.insert(key.clone(), code_value);

        let display = key_rows
            .iter()
            .filter_map(|r| r.code.as_deref())
            .find(|c| !c.is_empty())
            .unwrap_or("");
        let mut needles: BTreeSet<String> = BTreeSet::new();
        needles.insert(display.to_ascii_uppercase());
        needles.insert(display.replace('-', "").to_ascii_uppercase());
        needles.insert(normalized.clone());
        needles.retain(|n| !n.is_empty());
        let matched = needles.iter().any(|needle| {
            key_rows.iter().any(|row| {
                row.title
                    .as_deref()
                    .map(|title| title.to_ascii_uppercase().contains(needle))
                    .unwrap_or(false)
            })
        });
        titles_match.insert(key.clone(), matched);
    }

    let codes_ok = code_values.values().all(|value| value == &normalized);
    let titles_ok = titles_match.values().all(|value| *value);
    if codes_ok && titles_ok {
        let mut ordered = Vec::new();
        if candidates.iter().any(|key| key == raw) {
            ordered.push(raw.to_string());
        }
        for key in &candidates {
            if key != raw {
                ordered.push(key.clone());
            }
        }
        return AliasResolution {
            status: AliasStatus::Verified,
            requested_key: raw.to_string(),
            keys: ordered,
            canonical_key: normalized,
            reason: "same_code_and_title_evidence".to_string(),
            evidence: AliasEvidence {
                candidates: Some(candidates.len()),
                code_values,
                titles_match,
            },
        };
    }
    AliasResolution {
        status: AliasStatus::Ambiguous,
        requested_key: raw.to_string(),
        keys: vec![raw.to_string()],
        canonical_key: normalized,
        reason: "code_or_title_evidence_conflict".to_string(),
        evidence: AliasEvidence {
            candidates: Some(candidates.len()),
            code_values,
            titles_match,
        },
    }
}

/// Keys safe for a browse query: verified group, otherwise only the requested
/// key (ambiguous/unresolved fail closed).
pub fn keys_for(requested: &str, rows: &[AliasCandidate]) -> Vec<String> {
    resolve_alias(requested, rows).keys
}
