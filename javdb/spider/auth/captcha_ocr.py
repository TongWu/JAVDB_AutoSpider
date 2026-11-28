"""Local captcha solver for JavDB's login captcha (optional ``ddddocr``).

JavDB's rucaptcha is always 5 letters (the input has ``maxlength=5`` and
``pattern=[a-zA-Z]*``). A 98-captcha live benchmark (2026-11) found:

* each ddddocr model alone: ~60% correct when it returns 5 letters, but it
  only does so for ~40-50% of images;
* both models (default + beta) returning the SAME 5 letters: 13/15 correct.

Fetching a new captcha is a cheap GET that does not consume a login attempt,
so the caller re-rolls the image until ``solve`` reports a confident answer.

``ddddocr`` (onnxruntime + opencv, ~400MB installed) is not in
requirements.txt; it is installed from requirements-captcha.txt only where a
login can happen. Without it, ``solve`` returns ``(None, False)`` and login
falls back to the AI solver.
"""

import logging
import re

logger = logging.getLogger(__name__)

CAPTCHA_LENGTH = 5

_models = None  # None = not loaded yet; () = unavailable; else (default, beta)


def _load_models():
    global _models
    if _models is None:
        try:
            import ddddocr
            _models = (
                ddddocr.DdddOcr(show_ad=False),
                ddddocr.DdddOcr(show_ad=False, beta=True),
            )
        except Exception as e:  # ImportError, or onnxruntime/opencv load failure
            logger.info("ddddocr unavailable (%s); local captcha solving disabled", e)
            _models = ()
    return _models


def available():
    """True when the local OCR models can be loaded."""
    return bool(_load_models())


def _clean(text):
    return re.sub(r'[^a-z]', '', (text or '').lower())


def solve(image_data):
    """Return ``(answer, confident)`` for one captcha image.

    ``confident`` is True only when both models agree on a 5-letter answer.
    Otherwise ``answer`` is the first 5-letter candidate (beta first: 65% vs
    59% in the benchmark) or None when neither model produced 5 letters.
    """
    models = _load_models()
    if not models:
        return None, False
    default_ans, beta_ans = (_clean(m.classification(image_data)) for m in models)
    if default_ans == beta_ans and len(beta_ans) == CAPTCHA_LENGTH:
        return beta_ans, True
    for candidate in (beta_ans, default_ans):
        if len(candidate) == CAPTCHA_LENGTH:
            return candidate, False
    return None, False
