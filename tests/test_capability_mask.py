"""Independent capability-mask vectors and contradiction handling.

These vectors are derived from the documented layout (four words, most
significant first, bit n = base + n) and from stored device evidence, not by
copying another implementation's test data.
"""
from ari_sofar.auxiliary import mask_supports
from ari_sofar.web.capability import ac_capability, mask_value


def words(value):
    return tuple((value >> shift) & 0xFFFF for shift in (48, 32, 16, 0))


def test_word_and_bit_order_are_explicit():
    base = 0x0480
    # Only the low word's low nibble: the four addresses holding the mask.
    low_nibble = words(0x000000000000000F)
    assert [address for address in range(base, base + 8)
            if mask_supports(low_nibble, base, address)] == [base, base + 1,
                                                             base + 2, base + 3]
    # Bit 0 is the base address, so the value 1 in the last word means base+0.
    assert mask_supports(words(0x0000000000000001), base, base)
    assert not mask_supports(words(0x0000000000000001), base, base + 48)
    # A leading 0x8000 is bit 63, not bit 48.
    top = words(0x8000000000000000)
    assert mask_supports(top, base, base + 63)
    assert not mask_supports(top, base, base + 15)
    # A word in the second position is the 32..47 group.
    middle = words(0x0000000100000000)
    assert mask_supports(middle, base, base + 32)
    assert not mask_supports(middle, base, base + 16)


def test_mask_value_keeps_four_original_words():
    assert mask_value((0x0000, 0xC338, 0x670C, 0xE17F)) == 0x0000C338670CE17F


def test_stored_device_masks_mark_known_good_addresses_supported():
    # device_1-like evidence: total P/Q and per-phase U/I/P are served, per-phase Q is not.
    device_1 = words(0x0000C338670CE17F)
    for address in (0x0484, 0x0485, 0x0486, 0x048F, 0x049A, 0x04A5, 0x04AF):
        assert mask_supports(device_1, 0x0480, address), hex(address)
    for address in (0x0487, 0x0490, 0x0491, 0x049B, 0x04BD):
        assert not mask_supports(device_1, 0x0480, address), hex(address)
    # device_2-like evidence clears exactly four bits, including the phase P ones
    # that nevertheless returned changing values in stored evidence.
    device_2 = words(0x0000C318630C613F)
    for address in (0x0486, 0x048F, 0x049A, 0x04A5):
        assert not mask_supports(device_2, 0x0480, address), hex(address)
    assert mask_supports(device_2, 0x0480, 0x0485)  # total active power


def test_ac_capability_keeps_declaration_and_original_word_apart():
    raw = [0] * 62
    # Declared unsupported at 0x048F, yet the device returned a nonzero word.
    raw[0:4] = list(words(0x0000C318630C613F))
    raw[0x048F - 0x0480] = 0xFFFD
    block = {"raw_words": raw, "start_address": 0x0480, "block_id": 9,
             "response_received_at": "2026-01-01T00:00:00+00:00"}

    class Definition:
        def __init__(self, id, address):
            self.id, self.address = id, address
            self.semantic_status = "provisional"

    capability = ac_capability(block, [Definition("p_l1", 0x048F),
                                       Definition("q_l1", 0x0490)])
    by_id = {item["measurement_id"]: item for item in capability["registers"]}
    assert by_id["p_l1"]["supported"] is False
    assert by_id["p_l1"]["raw_word"] == 0xFFFD
    assert by_id["q_l1"]["supported"] is False
    assert by_id["q_l1"]["raw_word"] == 0


def test_legacy_layout_reports_mask_unavailable_not_unsupported():
    block = {"raw_words": [0x1385] * 42, "start_address": 0x0484,
             "block_id": 1, "response_received_at": "2026-01-01T00:00:00+00:00"}
    capability = ac_capability(block, [])
    assert capability == {"available": False, "reason": "mask_words_not_in_block",
                          "block_start": 0x0484, "block_count": 42}
