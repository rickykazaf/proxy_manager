import re
from server.app.credentials import render_template


def test_literal_template_is_stable():
    results = {render_template("fixeduser") for _ in range(20)}
    assert results == {"fixeduser"}


def test_session_placeholder_varies():
    results = {render_template("user_{session}") for _ in range(20)}
    assert len(results) > 1


def test_eng_placeholder_shape():
    for _ in range(50):
        out = render_template("{eng:6-8}")
        assert re.fullmatch(r"[a-z]{6,8}", out)


def test_num_placeholder_shape():
    for _ in range(50):
        out = render_template("{num:6-8}")
        assert re.fullmatch(r"[0-9]{6,8}", out)


def test_combined_template():
    out = render_template("u-{eng:3-3}-{num:3-3}")
    assert re.fullmatch(r"u-[a-z]{3}-[0-9]{3}", out)


import pytest

from server.app.credentials import MAX_PLACEHOLDER_LENGTH, validate_template


@pytest.mark.parametrize("template", ["{eng:8-6}", "u-{num:9-1}", "{eng:1-999}",
                                      "{num:1-99999999}"])
def test_validate_template_rejects_bad_ranges(template):
    with pytest.raises(ValueError):
        validate_template(template)


@pytest.mark.parametrize("template", ["plain", "{session}", "{eng:6-8}",
                                      f"{{num:{MAX_PLACEHOLDER_LENGTH}-{MAX_PLACEHOLDER_LENGTH}}}",
                                      "{unknown:9-1}"])
def test_validate_template_accepts_good_templates(template):
    validate_template(template)


def test_render_never_raises_on_legacy_bad_range():
    assert render_template("x{eng:8-6}") == "x{eng:8-6}"
    assert render_template("{num:1-99999999}") == "{num:1-99999999}"
