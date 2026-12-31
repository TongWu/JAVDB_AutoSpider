use log::debug;
use once_cell::sync::Lazy;
use regex::Regex;
use scraper::{ElementRef, Html, Selector};

use crate::models::{ActorCredit, MagnetInfo, MovieDetail, MovieLink};
use crate::scraper::common::{
    extract_all_movie_links, extract_movie_link, extract_rate_and_comments, get_text_content,
};

static SEL_CURRENT_TITLE: Lazy<Selector> =
    Lazy::new(|| Selector::parse("strong.current-title").unwrap());
static SEL_VIDEO_META_PANEL: Lazy<Selector> =
    Lazy::new(|| Selector::parse("div.video-meta-panel").unwrap());
static SEL_PANEL_BLOCK: Lazy<Selector> =
    Lazy::new(|| Selector::parse("div.panel-block").unwrap());
static SEL_STRONG: Lazy<Selector> = Lazy::new(|| Selector::parse("strong").unwrap());
static SEL_VALUE: Lazy<Selector> = Lazy::new(|| Selector::parse("span.value").unwrap());
static SEL_A: Lazy<Selector> = Lazy::new(|| Selector::parse("a").unwrap());
static SEL_MAGNETS_CONTENT: Lazy<Selector> =
    Lazy::new(|| Selector::parse("div#magnets-content").unwrap());
static SEL_MAGNET_NAME: Lazy<Selector> =
    Lazy::new(|| Selector::parse("div.magnet-name").unwrap());
static SEL_NAME_SPAN: Lazy<Selector> = Lazy::new(|| Selector::parse("span.name").unwrap());
static SEL_META_SPAN: Lazy<Selector> = Lazy::new(|| Selector::parse("span.meta").unwrap());
static SEL_TIME_SPAN: Lazy<Selector> = Lazy::new(|| Selector::parse("span.time").unwrap());
static SEL_TAGS_DIV: Lazy<Selector> = Lazy::new(|| Selector::parse("div.tags").unwrap());
static SEL_TAG_SPAN: Lazy<Selector> = Lazy::new(|| Selector::parse("span.tag").unwrap());
static SEL_COVER_COL: Lazy<Selector> =
    Lazy::new(|| Selector::parse("div.column-video-cover").unwrap());
static SEL_COVER_IMG: Lazy<Selector> =
    Lazy::new(|| Selector::parse("img.video-cover").unwrap());
static SEL_TILE_IMAGES: Lazy<Selector> =
    Lazy::new(|| Selector::parse("div.tile-images.preview-images").unwrap());
static SEL_TILE_ITEM: Lazy<Selector> = Lazy::new(|| Selector::parse("a.tile-item").unwrap());
static SEL_PREVIEW_CONTAINER: Lazy<Selector> =
    Lazy::new(|| Selector::parse("a.preview-video-container").unwrap());
static SEL_PREVIEW_VIDEO: Lazy<Selector> =
    Lazy::new(|| Selector::parse("video#preview-video").unwrap());
static SEL_SOURCE: Lazy<Selector> = Lazy::new(|| Selector::parse("source").unwrap());
static SEL_REVIEW_TAB: Lazy<Selector> =
    Lazy::new(|| Selector::parse("a.review-tab").unwrap());
static SEL_SIZE7: Lazy<Selector> = Lazy::new(|| Selector::parse("span.is-size-7").unwrap());

// Match the "item" class token: the 2026-11 redesign dropped "columns is-desktop"
// (now `<div class="item " data-files=...>`).
static MAGNET_ITEM_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"(^|\s)item(\s|$)").unwrap());
static SIZE_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"([\d.]+(?:GB|MB|KB|TB))").unwrap());
static FILE_COUNT_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(\d+)\s*(?:個文件|files?)").unwrap());
static REVIEW_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?:短評|Reviews)\((\d+)\)").unwrap());
static WANT_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(\d+)\s*(?:人想看|want to watch)").unwrap());
static WATCHED_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(\d+)\s*(?:人看過|have seen)").unwrap());

// Bilingual label sets for panel-block matching.
// JavDB serves both Traditional Chinese (zh-Hant) and English; Cloudflare
// bypass paths sometimes return EN. Mirrors apps/api/parsers/detail_parser.py:51-60.
const L_CODE: &[&str] = &["番號:", "ID:"];
const L_DATE: &[&str] = &["日期:", "Released Date:"];
const L_DURATION: &[&str] = &["時長:", "Duration:"];
const L_DIRECTOR: &[&str] = &["導演:", "Director:"];
const L_MAKER: &[&str] = &["片商:", "Maker:"];
const L_PUBLISHER: &[&str] = &["發行商:", "Publisher:"];
const L_SERIES: &[&str] = &["系列:", "Series:"];
const L_RATING: &[&str] = &["評分:", "Rating:"];
const L_TAGS: &[&str] = &["類別:", "Tags:"];
const L_ACTOR: &[&str] = &["演員:", "Actor(s):"];

fn find_panel_block<'a>(
    panel_blocks: &[ElementRef<'a>],
    labels: &[&str],
) -> Option<ElementRef<'a>> {
    panel_blocks
        .iter()
        .find(|block| {
            block.select(&SEL_STRONG).next().map_or(false, |strong| {
                let text = get_text_content(&strong);
                let trimmed = text.trim();
                labels.iter().any(|lbl| trimmed == *lbl)
            })
        })
        .copied()
}

fn extract_link_from_panel(panel_blocks: &[ElementRef], labels: &[&str]) -> Option<MovieLink> {
    let block = find_panel_block(panel_blocks, labels)?;
    let value_span = block.select(&SEL_VALUE).next()?;
    let a_tag = value_span.select(&SEL_A).next()?;
    extract_movie_link(&a_tag)
}

fn extract_links_from_panel(panel_blocks: &[ElementRef], labels: &[&str]) -> Vec<MovieLink> {
    let block = match find_panel_block(panel_blocks, labels) {
        Some(b) => b,
        None => return Vec::new(),
    };
    let value_span = match block.select(&SEL_VALUE).next() {
        Some(v) => v,
        None => return Vec::new(),
    };
    extract_all_movie_links(&value_span)
}

/// Gender from ``<strong class="symbol female|male">`` immediately after each actor ``<a>``.
fn gender_after_actor(actor: &ElementRef<'_>) -> String {
    for sib in actor.next_siblings() {
        if let Some(el) = ElementRef::wrap(sib) {
            if el.value().name() == "strong" {
                let class = el.value().attr("class").unwrap_or("");
                if class.contains("female") {
                    return "female".into();
                }
                if class.contains("male") {
                    return "male".into();
                }
                return String::new();
            }
            if el.value().name() == "a" {
                break;
            }
        }
    }
    String::new()
}

fn extract_actors_with_gender(panel_blocks: &[ElementRef]) -> Vec<ActorCredit> {
    let block = match find_panel_block(panel_blocks, L_ACTOR) {
        Some(b) => b,
        None => return Vec::new(),
    };
    let value_span = match block.select(&SEL_VALUE).next() {
        Some(v) => v,
        None => return Vec::new(),
    };
    let mut actors = Vec::new();
    for a_tag in value_span.select(&SEL_A) {
        let href = a_tag.value().attr("href").unwrap_or("");
        if !href.contains("/actors/") {
            continue;
        }
        let Some(ml) = extract_movie_link(&a_tag) else {
            continue;
        };
        let gender = gender_after_actor(&a_tag);
        actors.push(ActorCredit {
            name: ml.name,
            href: ml.href,
            gender,
        });
    }
    actors
}

fn value_span_has_actor_link(value_span: ElementRef) -> bool {
    for a_tag in value_span.select(&SEL_A) {
        let href = a_tag.value().attr("href").unwrap_or("");
        if href.contains("/actors/") {
            return true;
        }
    }
    false
}

fn is_no_actor_placeholder_text(text: &str) -> bool {
    let t = text.trim();
    if t.is_empty() {
        return false;
    }
    if t.eq_ignore_ascii_case("n/a") {
        return true;
    }
    matches!(
        t,
        "N/A" | "无" | "無" | "—" | "–" | "-" | "－" | "暂无" | "暂无演员"
    )
}

fn detect_no_actor_listing(panel_blocks: &[ElementRef]) -> bool {
    let block = match find_panel_block(panel_blocks, L_ACTOR) {
        Some(b) => b,
        None => return false,
    };
    let value_span = match block.select(&SEL_VALUE).next() {
        Some(v) => v,
        None => return false,
    };
    if value_span_has_actor_link(value_span) {
        return false;
    }
    let raw = get_text_content(&value_span).trim().to_string();
    is_no_actor_placeholder_text(&raw)
}

fn extract_text_from_panel(panel_blocks: &[ElementRef], labels: &[&str]) -> String {
    let block = match find_panel_block(panel_blocks, labels) {
        Some(b) => b,
        None => return String::new(),
    };
    block
        .select(&SEL_VALUE)
        .next()
        .map_or(String::new(), |v| get_text_content(&v).trim().to_string())
}

/// Returns ``(magnets, ed2k_links, parse_success)``.
fn parse_magnets(document: &Html) -> (Vec<MagnetInfo>, Vec<MagnetInfo>, bool) {
    let magnets_content = match document.select(&SEL_MAGNETS_CONTENT).next() {
        Some(mc) => mc,
        None => return (Vec::new(), Vec::new(), false),
    };

    let mut magnets = Vec::new();
    let mut ed2k_links = Vec::new();

    // Find all magnet items by class pattern
    for item in magnets_content
        .descendants()
        .filter_map(|n| ElementRef::wrap(n))
        .filter(|el| {
            el.value().name() == "div"
                && el
                    .value()
                    .attr("class")
                    .map_or(false, |c| MAGNET_ITEM_RE.is_match(c))
        })
    {
        let magnet_name_div = match item.select(&SEL_MAGNET_NAME).next() {
            Some(d) => d,
            None => continue,
        };

        let magnet_a = match magnet_name_div.select(&SEL_A).next() {
            Some(a) => a,
            None => continue,
        };

        let magnet_href = magnet_a.value().attr("href").unwrap_or("").to_string();
        let is_ed2k = magnet_href.starts_with("ed2k://");
        if !is_ed2k && !magnet_href.starts_with("magnet:") {
            // Anonymous visitors get "/login" in place of an ed2k link.
            continue;
        }
        let name = magnet_a
            .select(&SEL_NAME_SPAN)
            .next()
            .map_or(String::new(), |s| get_text_content(&s).trim().to_string());

        // Size + file count (both extracted from the same .meta span text)
        let (size, file_count) = magnet_a
            .select(&SEL_META_SPAN)
            .next()
            .map(|meta| {
                let meta_text = get_text_content(&meta).trim().to_string();
                let size = SIZE_RE
                    .captures(&meta_text)
                    .and_then(|c| c.get(1))
                    .map(|m| m.as_str().to_string())
                    .unwrap_or_default();
                let file_count = FILE_COUNT_RE
                    .captures(&meta_text)
                    .and_then(|c| c.get(1))
                    .and_then(|m| m.as_str().parse::<u32>().ok())
                    .unwrap_or(0);
                (size, file_count)
            })
            .unwrap_or_default();
        // The redesign moved the file count from the meta text to data-files.
        let file_count = if file_count == 0 {
            item.value()
                .attr("data-files")
                .and_then(|v| v.trim().parse::<u32>().ok())
                .unwrap_or(0)
        } else {
            file_count
        };

        // Timestamp
        let timestamp = item
            .select(&SEL_TIME_SPAN)
            .next()
            .map_or(String::new(), |t| get_text_content(&t).trim().to_string());

        // Tags
        let mut tags = Vec::new();
        if let Some(tags_div) = magnet_a.select(&SEL_TAGS_DIV).next() {
            for span in tags_div.select(&SEL_TAG_SPAN) {
                let tag_text = get_text_content(&span).trim().to_string();
                if !tag_text.is_empty() {
                    tags.push(tag_text);
                }
            }
        }

        // qBittorrent can't add ed2k:// rows (2026-11), so they never join the magnets.
        let target = if is_ed2k { &mut ed2k_links } else { &mut magnets };
        target.push(MagnetInfo {
            href: magnet_href,
            name,
            tags,
            size,
            file_count,
            timestamp,
        });
    }

    (magnets, ed2k_links, true)
}

pub fn parse_detail_page(html_content: &str) -> MovieDetail {
    let document = Html::parse_document(html_content);
    let mut detail = MovieDetail::default();

    // Title
    if let Some(title_strong) = document.select(&SEL_CURRENT_TITLE).next() {
        detail.title = get_text_content(&title_strong).trim().to_string();
    }

    // Metadata panel
    let video_meta_panel = document.select(&SEL_VIDEO_META_PANEL).next();
    let panel_blocks: Vec<ElementRef> = video_meta_panel
        .map(|p| p.select(&SEL_PANEL_BLOCK).collect())
        .unwrap_or_default();

    // Video code + prefix link
    if let Some(first_block) = find_panel_block(&panel_blocks, L_CODE) {
        if let Some(value_span) = first_block.select(&SEL_VALUE).next() {
            detail.video_code = get_text_content(&value_span).trim().to_string();
            if let Some(prefix_a) = value_span.select(&SEL_A).next() {
                detail.code_prefix_link =
                    prefix_a.value().attr("href").unwrap_or("").to_string();
            }
        }
    }

    // Release date, Duration
    detail.release_date = extract_text_from_panel(&panel_blocks, L_DATE);
    detail.duration = extract_text_from_panel(&panel_blocks, L_DURATION);

    // Directors, Maker, Publisher, Series
    detail.directors = extract_links_from_panel(&panel_blocks, L_DIRECTOR);
    detail.maker = extract_link_from_panel(&panel_blocks, L_MAKER);
    detail.publisher = extract_link_from_panel(&panel_blocks, L_PUBLISHER);
    detail.series = extract_link_from_panel(&panel_blocks, L_SERIES);

    // Rating & comment count
    if let Some(rating_block) = find_panel_block(&panel_blocks, L_RATING) {
        if let Some(value_span) = rating_block.select(&SEL_VALUE).next() {
            let score_text = get_text_content(&value_span).trim().to_string();
            let (r, c) = extract_rate_and_comments(&score_text);
            detail.rate = r;
            detail.comment_count = c;
        }
    }

    // Tags, Actors (with ♀/♂ markers)
    detail.tags = extract_links_from_panel(&panel_blocks, L_TAGS);
    detail.actors = extract_actors_with_gender(&panel_blocks);
    if detail.actors.is_empty() {
        detail.no_actor_listing = detect_no_actor_listing(&panel_blocks);
    }

    // Poster URL
    if let Some(vmp) = video_meta_panel {
        if let Some(cover_col) = vmp.select(&SEL_COVER_COL).next() {
            if let Some(cover_img) = cover_col.select(&SEL_COVER_IMG).next() {
                detail.poster_url = cover_img
                    .value()
                    .attr("src")
                    .unwrap_or("")
                    .to_string();
            }
        }
    }

    // Fanart URLs
    if let Some(tile_images) = document.select(&SEL_TILE_IMAGES).next() {
        for tile in tile_images.select(&SEL_TILE_ITEM) {
            let href = tile.value().attr("href").unwrap_or("").to_string();
            if !href.is_empty() {
                detail.fanart_urls.push(href);
            }
        }
    }

    // Trailer URL
    if let Some(preview_container) = document.select(&SEL_PREVIEW_CONTAINER).next() {
        if let Some(video_el) = document.select(&SEL_PREVIEW_VIDEO).next() {
            let src = video_el.value().attr("src").unwrap_or("").to_string();
            if !src.is_empty() && !src.starts_with("blob:") {
                detail.trailer_url = Some(src);
            } else if let Some(source) = video_el.select(&SEL_SOURCE).next() {
                let source_src = source.value().attr("src").unwrap_or("").to_string();
                if !source_src.is_empty() {
                    detail.trailer_url = Some(source_src);
                }
            }
        }
        if detail.trailer_url.is_none() {
            let container_href = preview_container.value().attr("href").unwrap_or("");
            if container_href.contains("#preview-video") {
                detail.trailer_url = Some(container_href.to_string());
            }
        }
    }

    // Review count
    if let Some(review_tab) = document.select(&SEL_REVIEW_TAB).next() {
        let tab_text = get_text_content(&review_tab).trim().to_string();
        if let Some(caps) = REVIEW_RE.captures(&tab_text) {
            if let Ok(count) = caps[1].parse::<i32>() {
                detail.review_count = count;
            }
        }
    }

    // Want/Watched counts
    for block in &panel_blocks {
        if let Some(span) = block.select(&SEL_SIZE7).next() {
            let text = get_text_content(&span).trim().to_string();
            if let Some(caps) = WANT_RE.captures(&text) {
                if let Ok(count) = caps[1].parse::<i32>() {
                    detail.want_count = count;
                }
            }
            if let Some(caps) = WATCHED_RE.captures(&text) {
                if let Ok(count) = caps[1].parse::<i32>() {
                    detail.watched_count = count;
                }
            }
        }
    }

    // Magnets
    let (magnets, ed2k_links, parse_success) = parse_magnets(&document);
    detail.magnets = magnets;
    detail.ed2k_links = ed2k_links;
    detail.parse_success = parse_success;

    let title_preview: String = detail.title.chars().take(40).collect();
    let title_display = if detail.title.chars().count() > 40 {
        format!("{}…", title_preview)
    } else {
        title_preview
    };
    debug!(
        "Parsed detail: code={}, title={}, actors={}, magnets={}",
        detail.video_code,
        title_display,
        detail.actors.len(),
        detail.magnets.len(),
    );

    detail
}
