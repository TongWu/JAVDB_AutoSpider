use pyo3::prelude::*;
use std::collections::HashMap;

#[derive(FromPyObject, Clone)]
pub struct MagnetInput {
    #[pyo3(item)]
    href: String,
    #[pyo3(item)]
    name: String,
    #[pyo3(item)]
    tags: Vec<String>,
    #[pyo3(item)]
    size: String,
    #[pyo3(item)]
    timestamp: String,
}

fn parse_size(size_str: &str) -> f64 {
    if size_str.is_empty() {
        return 0.0;
    }
    let upper = size_str.to_uppercase();
    if let Some(rest) = upper.strip_suffix("GB") {
        rest.trim().parse::<f64>().unwrap_or(0.0) * 1024.0 * 1024.0 * 1024.0
    } else if let Some(rest) = upper.strip_suffix("MB") {
        rest.trim().parse::<f64>().unwrap_or(0.0) * 1024.0 * 1024.0
    } else if let Some(rest) = upper.strip_suffix("KB") {
        rest.trim().parse::<f64>().unwrap_or(0.0) * 1024.0
    } else {
        0.0
    }
}

/// Mirrors Python `infer_resolution`: tags and file name are read independently
/// and the higher value wins, so a generic 高清 tag cannot mask "4K" in the name.
fn infer_resolution(name: &str, tags: &[String]) -> u32 {
    let tag_text = tags.join(" ");
    let from_tags = [("8K", 7680), ("4K", 3840), ("2K", 2560), ("高清", 1080)]
        .iter()
        .find(|(needle, _)| tag_text.contains(needle))
        .map_or(0, |(_, res)| *res);
    let low = name.to_lowercase();
    let from_name = [("8k", 7680), ("4k", 3840), ("2k", 2560), ("1080", 1080), ("720", 720)]
        .iter()
        .find(|(needle, _)| low.contains(needle))
        .map_or(0, |(_, res)| *res);
    from_tags.max(from_name)
}

/// Best-quality-first (sorted descending): resolution, then size, then the
/// newest upload date as the final tie-break. Mirrors Python `_sort_key`.
fn sort_key(m: &MagnetInput) -> (u32, i64, String) {
    (
        infer_resolution(&m.name, &m.tags),
        parse_size(&m.size) as i64,
        m.timestamp.clone(),
    )
}

fn sort_magnets(magnets: &mut [MagnetInput]) {
    magnets.sort_by(|a, b| sort_key(b).cmp(&sort_key(a)));
}

fn has_subtitle_tag(tags: &[String]) -> bool {
    tags.iter()
        .any(|t| t.contains("字幕") || t.contains("Subtitle"))
}

fn is_hacked_subtitle(name: &str) -> bool {
    name.contains("-UC")
        || name.contains("-CU")
        || name.contains("-C.无码破解")
        || name.contains("-U-C")
        || name.contains("-C-U")
}

fn is_hacked_no_subtitle(name: &str) -> bool {
    name.contains("-U") || name.contains(".无码破解")
}

fn is_hacked(name: &str) -> bool {
    is_hacked_subtitle(name) || is_hacked_no_subtitle(name)
}

fn best_from(magnets: &mut Vec<MagnetInput>) -> Option<MagnetInput> {
    if magnets.is_empty() {
        return None;
    }
    sort_magnets(magnets);
    Some(magnets[0].clone())
}

#[pyfunction]
pub fn extract_magnets(magnets: Vec<MagnetInput>) -> HashMap<String, String> {
    let mut result: HashMap<String, String> = HashMap::with_capacity(8);
    for key in &[
        "hacked_subtitle",
        "hacked_no_subtitle",
        "subtitle",
        "no_subtitle",
        "size_hacked_subtitle",
        "size_hacked_no_subtitle",
        "size_subtitle",
        "size_no_subtitle",
    ] {
        result.insert(key.to_string(), String::new());
    }

    // --- subtitle ---
    let mut subtitle_magnets: Vec<MagnetInput> = magnets
        .iter()
        // 有码中字 excludes every hacked naming, not just ".无码破解": otherwise
        // e.g. "ABC-123-UC.torrent" with a 字幕 tag lands in both buckets.
        .filter(|m| has_subtitle_tag(&m.tags) && !is_hacked(&m.name))
        .cloned()
        .collect();

    if let Some(best) = best_from(&mut subtitle_magnets) {
        result.insert("subtitle".into(), best.href);
        result.insert("size_subtitle".into(), best.size);
    }

    // --- hacked_subtitle / hacked_no_subtitle ---
    let mut hacked_sub: Vec<MagnetInput> = Vec::new();
    let mut hacked_nosub: Vec<MagnetInput> = Vec::new();

    for m in &magnets {
        if is_hacked_subtitle(&m.name) {
            hacked_sub.push(m.clone());
        } else if is_hacked_no_subtitle(&m.name) {
            hacked_nosub.push(m.clone());
        }
    }

    if let Some(best) = best_from(&mut hacked_sub) {
        result.insert("hacked_subtitle".into(), best.href);
        result.insert("size_hacked_subtitle".into(), best.size);
    } else if let Some(best) = best_from(&mut hacked_nosub) {
        result.insert("hacked_no_subtitle".into(), best.href);
        result.insert("size_hacked_no_subtitle".into(), best.size);
    }

    // --- no_subtitle (resolution in sort_key ranks 4K first) ---
    let mut no_sub: Vec<MagnetInput> = magnets
        .iter()
        .filter(|m| !has_subtitle_tag(&m.tags) && !is_hacked(&m.name))
        .cloned()
        .collect();
    if let Some(best) = best_from(&mut no_sub) {
        result.insert("no_subtitle".into(), best.href);
        result.insert("size_no_subtitle".into(), best.size);
    }
    result
}
