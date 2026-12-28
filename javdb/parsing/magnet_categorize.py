"""Magnet link categorisation (parsing layer).

Categorises a movie's magnets into the four buckets used by the pipeline:
``subtitle``, ``hacked_subtitle``, ``hacked_no_subtitle`` and ``no_subtitle``
(plus their ``size_*`` / ``file_count_*`` / ``resolution_*`` counterparts).

Layer note: this module lives in ``javdb.parsing`` and, like the parsers in
``parsing/__init__.py``, prefers the high-performance Rust implementation
(``javdb.rust_core.extract_magnets``) and transparently falls back to the
frozen pure-Python implementation when the Rust extension is unavailable. It
imports only ``javdb.infra.logging`` and ``javdb.rust_core`` — never anything
from ``javdb.spider`` or ``javdb.pipeline``.

Public API (ADR-024):
    categorize          — Rust-first dispatch; production entry point.
    collect_runner_ups  — Pure-Python runner-up extraction (never alters selection).
"""

__all__ = [
    'categorize',
    'collect_runner_ups',
    'infer_resolution',
    'is_ltx_name',
    '_parse_size',
    '_sort_key',
    '_python_categorize',
    'RUST_MAGNET_AVAILABLE',
]

import re

from javdb.infra.logging import get_logger

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Try Rust implementation
# ---------------------------------------------------------------------------

try:
    from javdb.rust_core import extract_magnets as _rust_extract_magnets
    RUST_MAGNET_AVAILABLE = True
    logger.debug("✅ Rust magnet extractor available")
except ImportError:
    RUST_MAGNET_AVAILABLE = False
    logger.warning(
        "Rust core unavailable — pure-Python magnet fallback is best-effort "
        "and may diverge from production"
    )


def categorize(magnets, index=None):
    """Categorise magnet links into download buckets (Rust-first dispatch).

    Each magnet in *magnets* is a dict with keys:
    ``href``, ``name``, ``tags`` (list[str]), ``size``, ``timestamp`` and
    optionally ``file_count``.

    Returns a dict with keys: ``subtitle``, ``hacked_subtitle``,
    ``hacked_no_subtitle``, ``no_subtitle`` (and their ``size_*``,
    ``file_count_*`` and ``resolution_*`` counterparts) — on both paths.

    Prefers the Rust implementation and falls back to the pure-Python
    implementation transparently when Rust is unavailable or errors.
    """
    if RUST_MAGNET_AVAILABLE:
        try:
            result = _rust_extract_magnets(magnets)
            prefix = f"[{index}]" if index is not None else ""
            if not any(result.get(k) for k in ('subtitle', 'hacked_subtitle', 'hacked_no_subtitle', 'no_subtitle')):
                logger.warning(f"{prefix} No suitable magnet found")
            return result
        except Exception as e:
            logger.debug(f"Rust extract_magnets failed ({e}), falling back to Python")

    return _python_categorize(magnets, index)


# ---------------------------------------------------------------------------
# Pure-Python fallback
# ---------------------------------------------------------------------------

def infer_resolution(name, tags):
    """Infer video resolution from torrent tags and filename.

    Returns an int (720, 1080, 2560, 3840, 7680) or None. Tags and file name
    are read independently and the higher value wins, so a generic 高清 / HD tag
    (1080) cannot mask an explicit "4K" in the file name.
    """
    tag_text = ' '.join(tags) if tags else ''
    from_tags = next(
        (res for needle, res in (('8K', 7680), ('4K', 3840), ('2K', 2560), ('高清', 1080), ('HD', 1080))
         if needle in tag_text),
        None,
    )
    low = (name or '').lower()
    from_name = next(
        (res for needle, res in (('8k', 7680), ('4k', 3840), ('2k', 2560), ('1080', 1080), ('720', 720))
         if needle in low),
        None,
    )
    candidates = [r for r in (from_tags, from_name) if r]
    return max(candidates) if candidates else None


def _parse_size(size_str):
    if not size_str:
        return 0
    try:
        s = size_str.strip().upper().replace(',', '')
        for suffix, multiplier in (('TB', 1024**4), ('GB', 1024**3), ('MB', 1024**2), ('KB', 1024)):
            if suffix in s:
                return float(s.replace(suffix, '').strip()) * multiplier
        return 0
    except (ValueError, TypeError):
        return 0


def _sort_key(m):
    """Best-quality-first key (sort with reverse=True): LTX first, then
    resolution, then size, then the newest upload date as the final tie-break.
    An LTX row without a size is an unverified upload and gets no preference."""
    size = _parse_size(m.get('size', ''))
    return (
        size > 0 and is_ltx_name(m.get('name', '')),
        infer_resolution(m.get('name', ''), m.get('tags', [])) or 0,
        size,
        m.get('timestamp', ''),
    )


# Hacked naming, matched on the torrent name.
_HACKED_SUBTITLE_PATTERNS = ('-UC', '-CU', '-C.无码破解', '-U-C', '-C-U')
_HACKED_NO_SUBTITLE_PATTERNS = ('-U', '.无码破解')
_LTX_RE = re.compile(r'(?:^|[^a-z])ltx(?:[^a-z]|$)', re.IGNORECASE)
# The leading digit (end of the video code) keeps titles like "Faith.Restored" out.
_RESTORED_RE = re.compile(r'[0-9](?:[._-]restored|-uncensored)|\[无码破解\]', re.IGNORECASE)


def is_ltx_name(name):
    """True for an LTX release: AI-regenerated 无码破解, preferred over the ordinary one."""
    return bool(_LTX_RE.search(name or ''))


def _has_subtitle_tag(m):
    return any('字幕' in tag or 'Subtitle' in tag for tag in m['tags'])


def _is_hacked_subtitle(m):
    name = m['name']
    if any(p in name for p in _HACKED_SUBTITLE_PATTERNS):
        return True
    # LTX / restored / [无码破解] names carry no -UC style marker, so the tag decides.
    return _has_subtitle_tag(m) and bool(is_ltx_name(name) or _RESTORED_RE.search(name))


def _is_hacked(m):
    name = m['name']
    return (
        _is_hacked_subtitle(m)
        or any(p in name for p in _HACKED_NO_SUBTITLE_PATTERNS)
        or is_ltx_name(name)
        or bool(_RESTORED_RE.search(name))
    )


def _is_youma_subtitle(m):
    """有码中字: a subtitle tag and no hacked (无码破解) naming at all.

    Excluding only '.无码破解' let e.g. 'ABC-123-UC.torrent' with a 字幕 tag
    count as 有码中字 as well as 无码破解中字."""
    return _has_subtitle_tag(m) and not _is_hacked(m)


# ADR-024 IMP-10: the four production categories, in a stable order.
_QUALITY_CATEGORIES = (
    "hacked_subtitle",
    "hacked_no_subtitle",
    "subtitle",
    "no_subtitle",
)


def _bucket_magnets(magnets, index=None):
    """Return per-category candidate lists, each sorted best-first.

    Single source of truth for which magnets fall into each production category
    and in what order. ``_python_categorize`` consumes ``bucket[cat][0]`` (the
    production pick); ``collect_runner_ups`` consumes ``bucket[cat][1:]``. The
    filter predicates and ``_sort_key`` ordering are identical between the two
    consumers, guaranteeing runner-ups are categorised exactly as production
    would categorise them.

    Predicates are shared with ``_python_categorize``: ``_is_hacked_subtitle``,
    ``_is_hacked`` and ``_is_youma_subtitle``.
    Every bucket is ordered best quality first (``_sort_key``).
    """
    # --- subtitle (mirrors _python_categorize) ---
    subtitle = [m for m in magnets if _is_youma_subtitle(m)]
    subtitle.sort(key=_sort_key, reverse=True)

    # --- hacked (mirrors _python_categorize predicate exactly) ---
    hacked_subtitle = []
    hacked_no_subtitle = []
    for m in magnets:
        if _is_hacked_subtitle(m):
            hacked_subtitle.append(m)
        elif _is_hacked(m):
            hacked_no_subtitle.append(m)
    hacked_subtitle.sort(key=_sort_key, reverse=True)
    hacked_no_subtitle.sort(key=_sort_key, reverse=True)

    # --- no_subtitle (mirrors _python_categorize) ---
    no_subtitle = [m for m in magnets if not _is_youma_subtitle(m) and not _is_hacked(m)]
    no_subtitle.sort(key=_sort_key, reverse=True)

    return {
        "subtitle": subtitle,
        "hacked_subtitle": hacked_subtitle,
        "hacked_no_subtitle": hacked_no_subtitle,
        "no_subtitle": no_subtitle,
    }


def collect_runner_ups(magnets, index=None, k=2):
    """Return up to ``k`` runner-up magnets per production category.

    Additive and read-only: never alters production selection. Runner-ups are
    the candidates ranked 2nd through (k+1)th in each category bucket —
    everything except the production pick (position 0), capped at ``k``.
    Returns a dict keyed by all four production categories.

    Mirrors ``_python_categorize``'s hacked-category exclusivity: production
    selects ``hacked_no_subtitle`` only in the ``elif`` branch, so when a
    ``hacked_subtitle`` pick exists production leaves ``hacked_no_subtitle``
    empty. In that case ``hacked_no_subtitle`` has no production pick to find
    runner-ups against, so we suppress it — otherwise we would wrongly treat
    ``hacked_no_subtitle[0]`` as a pick and queue the rest as runner-ups for a
    category production never chose.
    """
    buckets = _bucket_magnets(magnets, index)
    result = {cat: buckets[cat][1:k + 1] for cat in _QUALITY_CATEGORIES}
    if buckets["hacked_subtitle"]:
        result["hacked_no_subtitle"] = []
    return result


def _python_categorize(magnets, index=None):
    result = {
        'hacked_subtitle': '',
        'hacked_no_subtitle': '',
        'subtitle': '',
        'no_subtitle': '',
        'size_hacked_subtitle': '',
        'size_hacked_no_subtitle': '',
        'size_subtitle': '',
        'size_no_subtitle': '',
        'file_count_hacked_subtitle': 0,
        'file_count_hacked_no_subtitle': 0,
        'file_count_subtitle': 0,
        'file_count_no_subtitle': 0,
        'resolution_hacked_subtitle': None,
        'resolution_hacked_no_subtitle': None,
        'resolution_subtitle': None,
        'resolution_no_subtitle': None,
    }

    prefix = f"[{index}]" if index is not None else ""

    # --- subtitle ---
    subtitle_magnets = [m for m in magnets if _is_youma_subtitle(m)]
    if subtitle_magnets:
        subtitle_magnets.sort(key=_sort_key, reverse=True)
        best = subtitle_magnets[0]
        result['subtitle'] = best['href']
        result['size_subtitle'] = best['size']
        result['file_count_subtitle'] = best.get('file_count', 0)
        result['resolution_subtitle'] = infer_resolution(best['name'], best.get('tags', []))
        logger.debug(f"{prefix} Found subtitle magnet: {best['name']} (size: {best['size']}, time: {best['timestamp']})")

    # --- hacked ---
    hacked_subtitle_magnets = []
    hacked_no_subtitle_magnets = []
    for m in magnets:
        if _is_hacked_subtitle(m):
            hacked_subtitle_magnets.append(m)
        elif _is_hacked(m):
            hacked_no_subtitle_magnets.append(m)

    if hacked_subtitle_magnets:
        hacked_subtitle_magnets.sort(key=_sort_key, reverse=True)
        best = hacked_subtitle_magnets[0]
        result['hacked_subtitle'] = best['href']
        result['size_hacked_subtitle'] = best['size']
        result['file_count_hacked_subtitle'] = best.get('file_count', 0)
        result['resolution_hacked_subtitle'] = infer_resolution(best['name'], best.get('tags', []))
        logger.debug(f"{prefix} Found hacked_subtitle magnet: {best['name']} (size: {best['size']}, time: {best['timestamp']})")
    elif hacked_no_subtitle_magnets:
        hacked_no_subtitle_magnets.sort(key=_sort_key, reverse=True)
        best = hacked_no_subtitle_magnets[0]
        result['hacked_no_subtitle'] = best['href']
        result['size_hacked_no_subtitle'] = best['size']
        result['file_count_hacked_no_subtitle'] = best.get('file_count', 0)
        result['resolution_hacked_no_subtitle'] = infer_resolution(best['name'], best.get('tags', []))
        logger.debug(f"{prefix} Found hacked_no_subtitle magnet: {best['name']} (size: {best['size']}, time: {best['timestamp']})")

    # --- no_subtitle (best quality first; resolution ranks 4K above 1080p) ---
    no_subtitle_magnets = [m for m in magnets if not _is_youma_subtitle(m) and not _is_hacked(m)]
    if no_subtitle_magnets:
        no_subtitle_magnets.sort(key=_sort_key, reverse=True)
        best = no_subtitle_magnets[0]
        result['no_subtitle'] = best['href']
        result['size_no_subtitle'] = best['size']
        result['file_count_no_subtitle'] = best.get('file_count', 0)
        result['resolution_no_subtitle'] = infer_resolution(best['name'], best.get('tags', []))
        logger.debug(f"{prefix} Found no_subtitle magnet: {best['name']} (size: {best['size']}, time: {best['timestamp']})")

    if not any(result[k] for k in ('subtitle', 'hacked_subtitle', 'hacked_no_subtitle', 'no_subtitle')):
        logger.warning(f"{prefix} No suitable magnet found")

    return result
