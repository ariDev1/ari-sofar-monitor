import pytest
from ari_sofar.decoder import decode_words


@pytest.mark.parametrize(("raw", "data_type", "scale", "expected"), [
    (65535, "I16", 10, -10),
    (65526, "I16", 10, -100),
    (65397, "I16", 10, -1390),
    (162, "I16", 10, 1620),
    (5003, "U16", 0.01, 50.03),
    (4059, "U16", 0.1, 405.9),
])
def test_required_vectors(raw, data_type, scale, expected):
    assert decode_words([raw], data_type, scale) == pytest.approx(expected)


def test_u32_word_order():
    assert decode_words([1, 2], "U32") == 65538
    assert decode_words([1, 2], "U32", word_order="low_first") == 131073
    with pytest.raises(ValueError, match="word order"):
        decode_words([1, 2], "U32", word_order="reverse")


def test_missing_is_not_zero():
    with pytest.raises(ValueError, match="Missing"):
        decode_words([], "U16")


def test_invalid_lengths_and_raw_range():
    with pytest.raises(ValueError):
        decode_words([1, 2], "U16")
    with pytest.raises(ValueError):
        decode_words([65536], "U16")


def test_unknown_type():
    with pytest.raises(ValueError, match="Unsupported"):
        decode_words([1], "FLOAT")
