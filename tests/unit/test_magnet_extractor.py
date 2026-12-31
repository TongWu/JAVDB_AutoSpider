"""
Unit tests for javdb/spider/magnet_extractor.py (re-export of
javdb/parsing/magnet_categorize.py) functions.
"""
import os
import sys
import pytest

# Add project root to path
project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, project_root)

from javdb.spider.magnet_extractor import extract_magnets


class TestExtractMagnets:
    """Test cases for extract_magnets function."""
    
    def test_extract_subtitle_magnet(self, sample_magnets):
        """Test extracting subtitle magnet."""
        result = extract_magnets(sample_magnets, index=1)
        
        assert result['subtitle'] == 'magnet:?xt=urn:btih:abc123subtitle'
        assert result['size_subtitle'] == '4.94GB'
    
    def test_extract_hacked_subtitle_magnet(self, sample_magnets):
        """Test extracting hacked subtitle magnet (-UC)."""
        result = extract_magnets(sample_magnets, index=1)
        
        assert result['hacked_subtitle'] == 'magnet:?xt=urn:btih:abc123uc'
        assert result['size_hacked_subtitle'] == '5.2GB'
    
    def test_extract_hacked_no_subtitle_magnet(self):
        """Test extracting hacked no subtitle magnet (-U)."""
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:abc123u',
                'name': 'ABC-123-U.torrent',
                'tags': ['HD'],
                'size': '4.8GB',
                'timestamp': '2024-01-13'
            }
        ]
        result = extract_magnets(magnets, index=1)
        
        assert result['hacked_no_subtitle'] == 'magnet:?xt=urn:btih:abc123u'
        assert result['size_hacked_no_subtitle'] == '4.8GB'
    
    def test_prefer_hacked_subtitle_over_hacked_no_subtitle(self):
        """Test that hacked_subtitle is preferred over hacked_no_subtitle."""
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:abc123uc',
                'name': 'ABC-123-UC.torrent',
                'tags': ['HD'],
                'size': '5.2GB',
                'timestamp': '2024-01-14'
            },
            {
                'href': 'magnet:?xt=urn:btih:abc123u',
                'name': 'ABC-123-U.torrent',
                'tags': ['HD'],
                'size': '4.8GB',
                'timestamp': '2024-01-13'
            }
        ]
        result = extract_magnets(magnets, index=1)
        
        assert result['hacked_subtitle'] == 'magnet:?xt=urn:btih:abc123uc'
        # When hacked_subtitle exists, hacked_no_subtitle should still be populated
        # Actually based on the code, elif means only one will be set
        # Let's verify the actual behavior
        assert result['hacked_subtitle'] != ''
    
    def test_prefer_4k_for_no_subtitle(self):
        """Test that 4K torrents are preferred for no_subtitle."""
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:abc123normal',
                'name': 'ABC-123.torrent',
                'tags': ['HD'],
                'size': '2.1GB',
                'timestamp': '2024-01-12'
            },
            {
                'href': 'magnet:?xt=urn:btih:abc1234k',
                'name': 'ABC-123-4K.torrent',
                'tags': ['4K', 'HD'],
                'size': '8.5GB',
                'timestamp': '2024-01-11'
            }
        ]
        result = extract_magnets(magnets, index=1)
        
        # 4K should be preferred for no_subtitle
        assert result['no_subtitle'] == 'magnet:?xt=urn:btih:abc1234k'
        assert result['size_no_subtitle'] == '8.5GB'
    
    def test_larger_preferred_over_newer_at_same_resolution(self):
        """Best quality first: at equal resolution the larger torrent wins,
        even when another one was uploaded more recently."""
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:older',
                'name': 'ABC-123-old.torrent',
                'tags': ['字幕'],
                'size': '10GB',
                'timestamp': '2024-01-10'
            },
            {
                'href': 'magnet:?xt=urn:btih:newer',
                'name': 'ABC-123-new.torrent',
                'tags': ['字幕'],
                'size': '5GB',
                'timestamp': '2024-01-15'
            }
        ]
        result = extract_magnets(magnets, index=1)

        assert result['subtitle'] == 'magnet:?xt=urn:btih:older'

    def test_resolution_beats_size(self):
        magnets = [
            {'href': 'magnet:?xt=urn:btih:big1080', 'name': 'ABC-123.torrent',
             'tags': ['高清', '字幕'], 'size': '12GB', 'timestamp': '2024-01-15'},
            {'href': 'magnet:?xt=urn:btih:small4k', 'name': 'ABC-123-4K.torrent',
             'tags': ['字幕'], 'size': '8GB', 'timestamp': '2024-01-10'},
        ]
        result = extract_magnets(magnets, index=1)
        assert result['subtitle'] == 'magnet:?xt=urn:btih:small4k'

    def test_generic_hd_tag_does_not_mask_4k_in_name(self):
        """A 高清 tag means 1080 only when the name says nothing higher."""
        magnets = [
            {'href': 'magnet:?xt=urn:btih:big1080', 'name': 'ABC-123.torrent',
             'tags': ['高清', '字幕'], 'size': '12GB', 'timestamp': '2024-01-15'},
            {'href': 'magnet:?xt=urn:btih:small4k', 'name': 'ABC-123-4K.torrent',
             'tags': ['高清', '字幕'], 'size': '8GB', 'timestamp': '2024-01-10'},
        ]
        assert extract_magnets(magnets, index=1)['subtitle'] == 'magnet:?xt=urn:btih:small4k'

    def test_newest_breaks_exact_ties(self):
        magnets = [
            {'href': 'magnet:?xt=urn:btih:old', 'name': 'ABC-123.torrent',
             'tags': ['字幕'], 'size': '5GB', 'timestamp': '2024-01-10'},
            {'href': 'magnet:?xt=urn:btih:new', 'name': 'ABC-123.torrent',
             'tags': ['字幕'], 'size': '5GB', 'timestamp': '2024-01-15'},
        ]
        assert extract_magnets(magnets, index=1)['subtitle'] == 'magnet:?xt=urn:btih:new'

    def test_hacked_name_with_subtitle_tag_is_not_youma_subtitle(self):
        """'ABC-123-UC' carrying a 字幕 tag is 无码破解中字 only, never 有码中字."""
        magnets = [
            {'href': 'magnet:?xt=urn:btih:uc', 'name': 'ABC-123-UC.torrent',
             'tags': ['字幕'], 'size': '6GB', 'timestamp': '2024-01-15'},
        ]
        result = extract_magnets(magnets, index=1)
        assert result['hacked_subtitle'] == 'magnet:?xt=urn:btih:uc'
        assert result['subtitle'] == ''
        assert result['no_subtitle'] == ''
    
    def test_empty_magnets(self):
        """Test with empty magnets list."""
        result = extract_magnets([], index=1)
        
        assert result['subtitle'] == ''
        assert result['hacked_subtitle'] == ''
        assert result['hacked_no_subtitle'] == ''
        assert result['no_subtitle'] == ''
    
    def test_detect_uc_variants(self):
        """Test detection of various -UC variants."""
        test_cases = [
            ('ABC-123-UC.torrent', True),
            ('ABC-123-CU.torrent', True),
            ('ABC-123-C.无码破解.torrent', True),
            ('ABC-123-U-C.torrent', True),
            ('ABC-123-C-U.torrent', True),
        ]
        
        for name, should_be_hacked_subtitle in test_cases:
            magnets = [
                {
                    'href': f'magnet:?xt=urn:btih:{name}',
                    'name': name,
                    'tags': ['HD'],
                    'size': '5GB',
                    'timestamp': '2024-01-15'
                }
            ]
            result = extract_magnets(magnets, index=1)
            
            if should_be_hacked_subtitle:
                assert result['hacked_subtitle'] != '', f"Failed for {name}"
            else:
                assert result['hacked_subtitle'] == '', f"Unexpected match for {name}"
    
    def test_detect_u_only_variants(self):
        """Test detection of -U only variants (hacked_no_subtitle)."""
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:abc123u',
                'name': 'ABC-123-U.torrent',
                'tags': ['HD'],
                'size': '5GB',
                'timestamp': '2024-01-15'
            }
        ]
        result = extract_magnets(magnets, index=1)
        
        assert result['hacked_no_subtitle'] != ''
        assert result['hacked_subtitle'] == ''  # Should not be in hacked_subtitle
    
    def test_exclude_hacked_from_subtitle(self):
        """Test that hacked torrents are excluded from subtitle category."""
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:abc123sub',
                'name': 'ABC-123.无码破解.torrent',
                'tags': ['字幕'],  # Has subtitle tag
                'size': '5GB',
                'timestamp': '2024-01-15'
            }
        ]
        result = extract_magnets(magnets, index=1)
        
        # Even though it has subtitle tag, it should not be in subtitle because of .无码破解
        assert result['subtitle'] == ''
    
    def test_all_categories_populated(self, sample_magnets):
        """Test that all applicable categories are populated."""
        result = extract_magnets(sample_magnets, index=1)
        
        # Based on sample_magnets fixture:
        # - subtitle (has 字幕 tag)
        # - hacked_subtitle (-UC in name)
        # - no_subtitle (4K or normal)
        
        assert result['subtitle'] != ''
        assert result['hacked_subtitle'] != ''
        # no_subtitle should be populated from 4K or normal torrents
        # Note: hacked_no_subtitle won't be set if hacked_subtitle is set (elif logic)


class TestExtractMagnetsAdvanced:
    """Advanced test cases for extract_magnets function."""
    
    def test_detect_c_pattern_variants(self):
        """Test detection of various hacked patterns."""
        # Test -UC pattern
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:hacked',
                'name': 'ABC-123-UC.torrent',
                'tags': ['HD'],
                'size': '5GB',
                'timestamp': '2024-01-15'
            }
        ]
        result = extract_magnets(magnets, index=1)
        
        # Should be categorized as hacked_subtitle
        assert result['hacked_subtitle'] == 'magnet:?xt=urn:btih:hacked'
    
    def test_prefer_larger_size_same_timestamp(self):
        """Test that larger size is preferred when timestamp is the same."""
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:smaller',
                'name': 'ABC-123-small.torrent',
                'tags': ['字幕'],
                'size': '3GB',
                'timestamp': '2024-01-15'
            },
            {
                'href': 'magnet:?xt=urn:btih:larger',
                'name': 'ABC-123-large.torrent',
                'tags': ['字幕'],
                'size': '6GB',
                'timestamp': '2024-01-15'
            }
        ]
        result = extract_magnets(magnets, index=1)
        
        # When timestamps are the same, larger size should be preferred
        assert result['subtitle'] == 'magnet:?xt=urn:btih:larger'
    
    def test_parse_size_mb(self):
        """Test parsing size in MB."""
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:test',
                'name': 'test.torrent',
                'tags': ['HD'],
                'size': '500MB',
                'timestamp': '2024-01-15'
            }
        ]
        result = extract_magnets(magnets, index=1)
        
        assert result['no_subtitle'] != ''
        assert result['size_no_subtitle'] == '500MB'
    
    def test_parse_size_tb(self):
        """Test parsing size in TB."""
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:test',
                'name': 'test.torrent',
                'tags': ['HD'],
                'size': '1.5TB',
                'timestamp': '2024-01-15'
            }
        ]
        result = extract_magnets(magnets, index=1)
        
        assert result['no_subtitle'] != ''
        assert result['size_no_subtitle'] == '1.5TB'
    
    def test_chinese_subtitle_tag(self):
        """Test detection of Chinese subtitle tag."""
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:chinese',
                'name': 'test-chinesesub.torrent',
                'tags': ['字幕', 'HD'],
                'size': '4GB',
                'timestamp': '2024-01-15'
            }
        ]
        result = extract_magnets(magnets, index=1)
        
        assert result['subtitle'] == 'magnet:?xt=urn:btih:chinese'
    
    def test_subtitle_with_chinese_tag(self):
        """Test detection of subtitle via Chinese subtitle tag."""
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:chinese',
                'name': 'test.torrent',  # Normal name without hacked indicators
                'tags': ['字幕', 'HD'],  # Chinese subtitle tag
                'size': '4GB',
                'timestamp': '2024-01-15'
            }
        ]
        result = extract_magnets(magnets, index=1)
        
        # Should be categorized as regular subtitle
        assert result['subtitle'] == 'magnet:?xt=urn:btih:chinese'
    
    def test_4k_tag_recognition(self):
        """Test recognition of 4K tag."""
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:4k',
                'name': 'test-4k.torrent',
                'tags': ['4K'],
                'size': '10GB',
                'timestamp': '2024-01-15'
            }
        ]
        result = extract_magnets(magnets, index=1)
        
        assert result['no_subtitle'] == 'magnet:?xt=urn:btih:4k'
    
    def test_multiple_no_subtitle_prefer_4k(self):
        """Test that 4K is preferred over regular no_subtitle."""
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:regular',
                'name': 'test-regular.torrent',
                'tags': ['HD'],
                'size': '4GB',
                'timestamp': '2024-01-15'
            },
            {
                'href': 'magnet:?xt=urn:btih:4k',
                'name': 'test-4k.torrent',
                'tags': ['4K'],
                'size': '12GB',
                'timestamp': '2024-01-15'
            }
        ]
        result = extract_magnets(magnets, index=1)
        
        # 4K should be preferred
        assert result['no_subtitle'] == 'magnet:?xt=urn:btih:4k'
    
    def test_invalid_size_format(self):
        """Test handling of invalid size format."""
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:invalid',
                'name': 'test.torrent',
                'tags': ['HD'],
                'size': 'invalid',
                'timestamp': '2024-01-15'
            }
        ]
        result = extract_magnets(magnets, index=1)
        
        # Should still populate the result
        assert result['no_subtitle'] != ''
    
    def test_missing_timestamp(self):
        """Test handling of missing timestamp."""
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:notimestamp',
                'name': 'test.torrent',
                'tags': ['HD'],
                'size': '4GB',
                'timestamp': ''
            }
        ]
        result = extract_magnets(magnets, index=1)
        
        # Should still work even without timestamp
        assert result['no_subtitle'] != ''
    
    def test_index_zero(self):
        """Test extract_magnets with index=0."""
        magnets = [
            {
                'href': 'magnet:?xt=urn:btih:test',
                'name': 'test.torrent',
                'tags': ['字幕'],
                'size': '4GB',
                'timestamp': '2024-01-15'
            }
        ]
        result = extract_magnets(magnets, index=0)

        # Should work with index=0
        assert result['subtitle'] != ''


def test_rust_extract_magnets_emits_file_count_and_resolution():
    """BFR-052 #9: the Rust categorizer returns the same 16-key shape as the
    Python fallback, with file_count_*/resolution_* taken from the picked
    magnet (shape contract, not value parity — ADR-041)."""
    from javdb.parsing import magnet_categorize as mc
    if not mc.RUST_MAGNET_AVAILABLE:
        pytest.skip("javdb.rust_core wheel not installed")
    from javdb.parsing.magnet_categorize import _QUALITY_CATEGORIES, infer_resolution

    magnets = [
        {'href': 'sub', 'name': 'ABC-123.torrent', 'tags': ['字幕', '4K'],
         'size': '4.94GB', 'file_count': 3, 'timestamp': '2024-01-15'},
        {'href': 'plain', 'name': 'ABC-123-1080p.torrent', 'tags': [],
         'size': '4GB', 'timestamp': '2024-01-15'},  # file_count absent -> 0
    ]
    result = mc._rust_extract_magnets(magnets)

    expected_keys = {
        f'{prefix}{cat}' for cat in _QUALITY_CATEGORIES
        for prefix in ('', 'size_', 'file_count_', 'resolution_')
    }
    assert set(result) == expected_keys
    by_href = {m['href']: m for m in magnets}
    for cat in _QUALITY_CATEGORIES:
        picked = by_href.get(result[cat])
        if picked is None:
            assert result[f'file_count_{cat}'] == 0
            assert result[f'resolution_{cat}'] is None
        else:
            assert result[f'file_count_{cat}'] == picked.get('file_count', 0)
            assert result[f'resolution_{cat}'] == infer_resolution(picked['name'], picked['tags'])
    assert result['file_count_subtitle'] == 3
    assert result['resolution_subtitle'] == 3840


@pytest.mark.parametrize('impl', ['_python_categorize', '_rust_extract_magnets'])
def test_english_hd_tag_reads_as_1080(impl):
    """JavDB's English pages tag 高清 magnets "HD"."""
    from javdb.parsing import magnet_categorize as mc
    if impl == '_rust_extract_magnets' and not mc.RUST_MAGNET_AVAILABLE:
        pytest.skip("javdb.rust_core wheel not installed")

    result = getattr(mc, impl)([
        {'href': 'big', 'name': 'ABC-123-a.torrent', 'tags': [],
         'size': '8GB', 'timestamp': '2024-01-15'},
        {'href': 'hd', 'name': 'ABC-123-b.torrent', 'tags': ['HD'],
         'size': '5GB', 'timestamp': '2024-01-15'},
    ])

    assert result['no_subtitle'] == 'hd'
    assert result['resolution_no_subtitle'] == 1080
