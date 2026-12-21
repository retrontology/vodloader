from vodloader.emotes.matching import EmoteRef
from vodloader.post.chat.lines import EmoteUse, message_parts

CATJAM = EmoteRef('bttv', 'b1')
# An emote keeps the word it replaced, to fall back on if its image is missing.
KAPPA_USE = EmoteUse(EmoteRef('twitch', '25'), 'Kappa')
CATJAM_USE = EmoteUse(CATJAM, 'catJAM')


def test_plain_message_is_one_piece_of_text():
    assert message_parts('hello there', {}, {}) == ['hello there']


def test_twitch_and_third_party_emotes_split_the_text_in_order():
    parts = message_parts('Kappa that was catJAM ok', {'25': [(0, 4)]}, {CATJAM: [(15, 20)]})
    assert parts == [KAPPA_USE, ' that was ', CATJAM_USE, ' ok']


def test_repeated_emote_appears_each_time():
    parts = message_parts('catJAM catJAM', {}, {CATJAM: [(0, 5), (7, 12)]})
    assert parts == [CATJAM_USE, ' ', CATJAM_USE]


def test_positions_count_code_points():
    parts = message_parts('\U0001F600 Kappa', {'25': [(2, 6)]}, {})
    assert parts == ['\U0001F600 ', KAPPA_USE]


def test_position_outside_the_message_is_ignored():
    assert message_parts('short', {'25': [(3, 40)]}, {}) == ['short']
    assert message_parts('short', {'25': [(4, 2)]}, {}) == ['short']


def test_overlapping_positions_keep_the_earlier_emote():
    parts = message_parts('abcdefgh', {'25': [(0, 4)]}, {CATJAM: [(3, 7)]})
    assert parts == [EmoteUse(EmoteRef('twitch', '25'), 'abcde'), 'fgh']


def test_empty_message_has_no_parts():
    assert message_parts('', {}, {}) == []
    assert message_parts(None, {}, {}) == []
