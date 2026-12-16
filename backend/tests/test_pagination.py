import pytest

from advisor.common.pagination import decode_cursor, encode_cursor
from advisor.common.problems import ProblemError

SECRET = "test-secret"


def test_round_trip():
    pos = {"createdAt": "2026-12-15T21:00:00Z", "id": "a1f"}
    assert decode_cursor(encode_cursor(pos, SECRET), SECRET) == pos


def test_cursor_is_url_safe():
    c = encode_cursor({"k": "x" * 50}, SECRET)
    assert all(ch.isalnum() or ch in "-_" for ch in c)


@pytest.mark.parametrize("bad", ["", "!!!", "abc", encode_cursor({"id": 1}, "other-secret")])
def test_invalid_or_forged_cursor_is_400(bad):
    with pytest.raises(ProblemError) as exc:
        decode_cursor(bad, SECRET)
    assert exc.value.status == 400


def test_tampered_cursor_is_rejected():
    c = encode_cursor({"id": 1}, SECRET)
    tampered = c[:-2] + ("A" if c[-2] != "A" else "B") + c[-1]
    with pytest.raises(ProblemError):
        decode_cursor(tampered, SECRET)
