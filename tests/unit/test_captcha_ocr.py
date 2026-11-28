"""Local captcha OCR selection + the re-fetch loop in get_captcha_from_user."""
import pytest

from javdb.spider.auth import captcha_ocr
from javdb.spider.auth import login as login_mod


class _Model:
    def __init__(self, answers):
        self._answers = iter(answers)

    def classification(self, _image):
        return next(self._answers)


@pytest.fixture
def models(monkeypatch):
    def install(default_answers, beta_answers):
        monkeypatch.setattr(captcha_ocr, "_models", (_Model(default_answers), _Model(beta_answers)))
    return install


class TestSolve:
    def test_agreeing_five_letters_is_confident(self, models):
        models(["AbCde"], ["abcde"])
        assert captcha_ocr.solve(b"img") == ("abcde", True)

    def test_disagreement_prefers_beta_candidate(self, models):
        models(["abcdf"], ["abcde"])
        assert captcha_ocr.solve(b"img") == ("abcde", False)

    def test_falls_back_to_default_when_beta_wrong_length(self, models):
        models(["abcdf"], ["abcd"])
        assert captcha_ocr.solve(b"img") == ("abcdf", False)

    def test_agreeing_but_wrong_length_is_not_an_answer(self, models):
        models(["abcd"], ["abcd"])
        assert captcha_ocr.solve(b"img") == (None, False)

    def test_non_letters_are_stripped(self, models):
        models(["ab1cde"], ["ab cde"])
        assert captcha_ocr.solve(b"img") == ("abcde", True)

    def test_unavailable_returns_none(self, monkeypatch):
        monkeypatch.setattr(captcha_ocr, "_models", ())
        assert captcha_ocr.available() is False
        assert captcha_ocr.solve(b"img") == (None, False)


class _Resp:
    def __init__(self, content, status_code=200):
        self.content = content
        self.status_code = status_code


class _Session:
    """Each GET returns a new image: img1, img2, ..."""

    def __init__(self):
        self.calls = 0

    def get(self, url, headers=None, timeout=None, proxies=None):
        self.calls += 1
        return _Resp(f"img{self.calls}".encode())


@pytest.fixture
def quiet(monkeypatch, tmp_path):
    monkeypatch.setenv("JAVDB_CAPTCHA_DIR", str(tmp_path))
    monkeypatch.setattr(login_mod, "LOCAL_CAPTCHA_MAX_FETCHES", 3)
    monkeypatch.setattr(captcha_ocr, "_models", ("loaded",))


class TestGetCaptchaFromUser:
    def test_refetches_until_confident(self, monkeypatch, quiet):
        results = iter([("abcde", False), (None, False), ("fghij", True)])
        monkeypatch.setattr(captcha_ocr, "solve", lambda img: next(results))
        session = _Session()
        assert login_mod.get_captcha_from_user("u", session, {}) == "fghij"
        assert session.calls == 3

    def test_unconfident_answer_only_used_for_last_image(self, monkeypatch, quiet):
        # The session's valid code is the LAST fetched image's, so an earlier
        # unconfident guess must never be returned.
        seen = []

        def solve(img):
            seen.append(img)
            return ("aaaaa", False) if img != b"img3" else ("ccccc", False)

        monkeypatch.setattr(captcha_ocr, "solve", solve)
        assert login_mod.get_captcha_from_user("u", _Session(), {}) == "ccccc"
        assert seen == [b"img1", b"img2", b"img3"]

    def test_falls_back_to_ai_on_last_image(self, monkeypatch, quiet):
        monkeypatch.setattr(captcha_ocr, "solve", lambda img: (None, False))
        monkeypatch.setattr(login_mod, "GPT_API_AVAILABLE", True)
        got = {}

        def ai(img, proxies=None):
            got["img"] = img
            return "zzzzz"

        monkeypatch.setattr(login_mod, "solve_captcha_with_ai", ai)
        assert login_mod.get_captcha_from_user("u", _Session(), {}) == "zzzzz"
        assert got["img"] == b"img3"

    def test_without_ddddocr_uses_ai_after_single_fetch(self, monkeypatch, quiet):
        monkeypatch.setattr(captcha_ocr, "_models", ())
        monkeypatch.setattr(login_mod, "GPT_API_AVAILABLE", True)
        monkeypatch.setattr(login_mod, "solve_captcha_with_ai", lambda img, proxies=None: "yyyyy")
        session = _Session()
        assert login_mod.get_captcha_from_user("u", session, {}) == "yyyyy"
        assert session.calls == 1

    def test_fetch_failure_returns_none(self, monkeypatch, quiet):
        class Bad(_Session):
            def get(self, *a, **k):
                return _Resp(b"", status_code=500)

        assert login_mod.get_captcha_from_user("u", Bad(), {}) is None
