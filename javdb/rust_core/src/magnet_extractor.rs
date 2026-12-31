use once_cell::sync::Lazy;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use regex::Regex;

static LTX_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?i)(?:^|[^a-z])ltx(?:[^a-z]|$)").unwrap());
/// The leading digit (end of the video code) keeps titles like "Faith.Restored" out.
static RESTORED_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?i)[0-9](?:[._-]restored|-uncensored)|\[无码破解\]").unwrap());

#[derive(Clone)]
pub struct MagnetInput {
    href: String,
    name: String,
    tags: Vec<String>,
    size: String,
    file_count: u32,
    timestamp: String,
}

impl<'py> FromPyObject<'py> for MagnetInput {
    fn extract_bound(ob: &Bound<'py, PyAny>) -> PyResult<Self> {
        Ok(Self {
            href: ob.get_item("href")?.extract()?,
            name: ob.get_item("name")?.extract()?,
            tags: ob.get_item("tags")?.extract()?,
            size: ob.get_item("size")?.extract()?,
            // Optional, like Python's `m.get('file_count', 0)`.
            file_count: match ob.get_item("file_count") {
                Ok(v) => v.extract()?,
                Err(_) => 0,
            },
            timestamp: ob.get_item("timestamp")?.extract()?,
        })
    }
}

fn parse_size(size_str: &str) -> f64 {
    if size_str.is_empty() {
        return 0.0;
    }
    let upper = size_str.to_uppercase();
    if let Some(rest) = upper.strip_suffix("TB") {
        rest.trim().parse::<f64>().unwrap_or(0.0) * 1024.0 * 1024.0 * 1024.0 * 1024.0
    } else if let Some(rest) = upper.strip_suffix("GB") {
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
/// and the higher value wins, so a generic 高清 / HD tag cannot mask "4K" in the name.
fn infer_resolution(name: &str, tags: &[String]) -> u32 {
    let tag_text = tags.join(" ");
    let from_tags = [("8K", 7680), ("4K", 3840), ("2K", 2560), ("高清", 1080), ("HD", 1080)]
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

/// Best-quality-first (sorted descending): LTX first, then resolution, then
/// size, then the newest upload date as the final tie-break. An LTX row without
/// a size gets no preference. Mirrors Python `_sort_key`.
fn sort_key(m: &MagnetInput) -> (bool, u32, i64, String) {
    let size = parse_size(&m.size) as i64;
    (
        size > 0 && LTX_RE.is_match(&m.name),
        infer_resolution(&m.name, &m.tags),
        size,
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

/// LTX (AI-regenerated) / restored / [无码破解] names: hacked, but without a -U/-UC marker.
fn is_restored_name(name: &str) -> bool {
    LTX_RE.is_match(name) || RESTORED_RE.is_match(name)
}

fn is_hacked_subtitle(m: &MagnetInput) -> bool {
    let name = &m.name;
    name.contains("-UC")
        || name.contains("-CU")
        || name.contains("-C.无码破解")
        || name.contains("-U-C")
        || name.contains("-C-U")
        // No -UC style marker to read, so the subtitle tag decides.
        || (is_restored_name(name) && has_subtitle_tag(&m.tags))
}

fn is_hacked(m: &MagnetInput) -> bool {
    is_hacked_subtitle(m)
        || m.name.contains("-U")
        || m.name.contains(".无码破解")
        || is_restored_name(&m.name)
}

fn best_from(magnets: &mut Vec<MagnetInput>) -> Option<MagnetInput> {
    if magnets.is_empty() {
        return None;
    }
    sort_magnets(magnets);
    Some(magnets[0].clone())
}

/// The four production categories, in output order (mirrors Python
/// `_QUALITY_CATEGORIES`).
const CATEGORIES: [&str; 4] = ["hacked_subtitle", "hacked_no_subtitle", "subtitle", "no_subtitle"];

/// Best magnet per category, in `CATEGORIES` order.
fn pick_magnets(magnets: &[MagnetInput]) -> [Option<MagnetInput>; 4] {
    // 有码中字 excludes every hacked naming, not just ".无码破解": otherwise
    // e.g. "ABC-123-UC.torrent" with a 字幕 tag lands in both buckets.
    let mut subtitle: Vec<MagnetInput> = magnets
        .iter()
        .filter(|m| has_subtitle_tag(&m.tags) && !is_hacked(m))
        .cloned()
        .collect();

    let mut hacked_sub: Vec<MagnetInput> = Vec::new();
    let mut hacked_nosub: Vec<MagnetInput> = Vec::new();
    for m in magnets {
        if is_hacked_subtitle(m) {
            hacked_sub.push(m.clone());
        } else if is_hacked(m) {
            hacked_nosub.push(m.clone());
        }
    }
    let best_hacked_sub = best_from(&mut hacked_sub);
    // hacked_no_subtitle is only picked when there is no hacked_subtitle.
    let best_hacked_nosub = if best_hacked_sub.is_none() {
        best_from(&mut hacked_nosub)
    } else {
        None
    };

    // no_subtitle (resolution in sort_key ranks 4K first)
    let mut no_sub: Vec<MagnetInput> = magnets
        .iter()
        .filter(|m| !has_subtitle_tag(&m.tags) && !is_hacked(m))
        .cloned()
        .collect();

    [
        best_hacked_sub,
        best_hacked_nosub,
        best_from(&mut subtitle),
        best_from(&mut no_sub),
    ]
}

/// Same 16-key contract as Python `_python_categorize`: per category the
/// href, `size_*`, `file_count_*` (int) and `resolution_*` (int, or None when
/// unknown). BFR-052: the old 8-key map left TorrentHistory.ResolutionType /
/// FileCount empty in production.
#[pyfunction]
pub fn extract_magnets<'py>(
    py: Python<'py>,
    magnets: Vec<MagnetInput>,
) -> PyResult<Bound<'py, PyDict>> {
    let result = PyDict::new_bound(py);
    for (cat, best) in CATEGORIES.iter().zip(pick_magnets(&magnets)) {
        let (href, size, file_count, resolution) = match &best {
            Some(m) => {
                let res = infer_resolution(&m.name, &m.tags);
                (m.href.as_str(), m.size.as_str(), m.file_count, (res > 0).then_some(res))
            }
            None => ("", "", 0, None),
        };
        result.set_item(*cat, href)?;
        result.set_item(format!("size_{cat}"), size)?;
        result.set_item(format!("file_count_{cat}"), file_count)?;
        result.set_item(format!("resolution_{cat}"), resolution)?;
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn magnet(href: &str, name: &str, tags: &[&str], file_count: u32) -> MagnetInput {
        MagnetInput {
            href: href.into(),
            name: name.into(),
            tags: tags.iter().map(|t| t.to_string()).collect(),
            size: "1.00GB".into(),
            file_count,
            timestamp: "2026-01-01".into(),
        }
    }

    fn hrefs(picks: &[Option<MagnetInput>; 4]) -> Vec<Option<&str>> {
        picks.iter().map(|p| p.as_ref().map(|m| m.href.as_str())).collect()
    }

    #[test]
    fn pick_magnets_keeps_the_whole_picked_magnet() {
        let picks = pick_magnets(&[
            magnet("sub", "ABC-123.torrent", &["字幕", "4K"], 3),
            magnet("hacked", "ABC-123-UC.torrent", &[], 1),
            magnet("plain", "ABC-123-1080p.torrent", &[], 2),
        ]);
        assert_eq!(hrefs(&picks), vec![Some("hacked"), None, Some("sub"), Some("plain")]);
        let sub = picks[2].as_ref().unwrap();
        assert_eq!(sub.file_count, 3);
        assert_eq!(infer_resolution(&sub.name, &sub.tags), 3840);
    }

    #[test]
    fn hacked_no_subtitle_only_without_hacked_subtitle() {
        let picks = pick_magnets(&[magnet("u", "ABC-123-U.torrent", &[], 1)]);
        assert_eq!(hrefs(&picks), vec![None, Some("u"), None, None]);
    }
}
