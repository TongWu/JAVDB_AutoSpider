import os
import sys
import logging

project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, project_root)

from javdb.spider import html_validators as validators


def test_validators_is_login_page_python_fallback(monkeypatch):
    monkeypatch.setattr(validators, "RUST_PARSER_EXTRAS_AVAILABLE", False)
    html = "<html><head><title>JavDB Login</title></head><body></body></html>"
    assert validators.is_login_page(html) is True


def test_validators_is_login_page_logs_rust_fallback(monkeypatch, caplog):
    monkeypatch.setattr(validators, "RUST_PARSER_EXTRAS_AVAILABLE", True)
    caplog.set_level(logging.DEBUG, logger="javdb.spider.html_validators")

    def fail_rust_login(_html):
        raise RuntimeError("rust login failed")

    monkeypatch.setattr(validators, "_rust_is_login_page", fail_rust_login)
    html = "<html><head><title>JavDB Login</title></head><body></body></html>"

    assert validators.is_login_page(html) is True
    assert "Rust login-page detection failed" in caplog.text


def test_validators_copyright_restriction_is_login_page_before_rust(monkeypatch):
    monkeypatch.setattr(validators, "RUST_PARSER_EXTRAS_AVAILABLE", True)
    monkeypatch.setattr(validators, "_rust_is_login_page", lambda _html: False)
    html = (
        "<html><body>Due to copyright restrictions, "
        "this page is not available in your country.</body></html>"
    )

    assert validators.is_login_page(html) is True


def test_validators_validate_index_html_python_fallback(monkeypatch):
    monkeypatch.setattr(validators, "RUST_PARSER_EXTRAS_AVAILABLE", False)
    html = "<html><body><div class='movie-list'><div class='item'></div></div></body></html>"
    has_movies, is_empty = validators.validate_index_html(html)
    assert has_movies is True
    assert is_empty is False


def test_validators_validate_index_html_logs_rust_fallback(monkeypatch, caplog):
    monkeypatch.setattr(validators, "RUST_PARSER_EXTRAS_AVAILABLE", True)
    caplog.set_level(logging.DEBUG, logger="javdb.spider.html_validators")

    def fail_rust_validation(_html):
        raise RuntimeError("rust validation failed")

    monkeypatch.setattr(validators, "_rust_validate_index_html", fail_rust_validation)
    html = "<html><body><div class='movie-list'><div class='item'></div></div></body></html>"

    assert validators.validate_index_html(html) == (True, False)
    assert "Rust index HTML validation failed" in caplog.text


def test_validators_validate_index_html_over18_modal_class_order(monkeypatch):
    monkeypatch.setattr(validators, "RUST_PARSER_EXTRAS_AVAILABLE", False)
    html = (
        "<html><body>"
        "<div class='over18-modal modal is-active'></div>"
        "No content yet"
        "</body></html>"
    )

    assert validators.validate_index_html(html) == (False, False)


_LARGE_NON_LISTING = (
    "<html><head><title>Access denied</title></head><body>"
    "<div class='movie-grid'>" + "x" * 25_000 + "</div></body></html>"
)


def test_validators_large_non_listing_page_is_unreadable_not_empty(monkeypatch):
    # BFR-052: a page over 20KB with no listing and no empty marker used to
    # read as end-of-content and end the daily scan green.
    monkeypatch.setattr(validators, "RUST_PARSER_EXTRAS_AVAILABLE", False)
    assert validators.validate_index_html(_LARGE_NON_LISTING) == (False, False)


def test_validators_empty_message_page_stays_valid_empty(monkeypatch):
    monkeypatch.setattr(validators, "RUST_PARSER_EXTRAS_AVAILABLE", False)
    html = "<html><body><div class='empty-message'>暫無內容</div></body></html>"
    assert validators.validate_index_html(html) == (False, True)


def test_fallback_large_non_listing_page_is_unreadable(monkeypatch):
    # The second (BeautifulSoup) stage must agree, so the cascade tries the
    # next proxy instead of returning a valid-empty page.
    from javdb.spider.fetch import fallback

    monkeypatch.setattr(validators, "RUST_PARSER_EXTRAS_AVAILABLE", False)
    assert fallback.validate_index_html(_LARGE_NON_LISTING, page_num=1) == (None, False, False)
