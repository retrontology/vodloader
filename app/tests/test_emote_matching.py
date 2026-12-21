from vodloader.emotes.matching import (
    EmoteRef,
    find_third_party_emotes,
    format_third_party_tag,
    parse_third_party_tag,
    parse_twitch_tag,
)

PEPE = EmoteRef('7tv', '01F6MQ33FG000FFJ97ZB8MWV52')
OMEGA = EmoteRef('bttv', '583089f4737a8e61abb0186b')
NAMES = {'pepeLaugh': PEPE, 'OMEGALUL': OMEGA}


def test_parse_twitch_tag_keeps_non_numeric_ids():
    tag = 'emotesv2_593b3a5bd2d44d7d99ae2b514f3b2ad2:0-15/25:17-21,23-27'
    assert parse_twitch_tag(tag) == {
        'emotesv2_593b3a5bd2d44d7d99ae2b514f3b2ad2': [(0, 15)],
        '25': [(17, 21), (23, 27)],
    }


def test_parse_twitch_tag_empty_is_no_emotes():
    assert parse_twitch_tag(None) == {}
    assert parse_twitch_tag('') == {}


def test_finds_emote_words_with_inclusive_positions():
    found = find_third_party_emotes('lol pepeLaugh nice OMEGALUL', NAMES)
    assert found == {PEPE: [(4, 12)], OMEGA: [(19, 26)]}


def test_repeated_emote_collects_every_position():
    found = find_third_party_emotes('OMEGALUL OMEGALUL', NAMES)
    assert found == {OMEGA: [(0, 7), (9, 16)]}


def test_emote_name_inside_a_longer_word_is_not_matched():
    assert find_third_party_emotes('pepeLaughing xOMEGALUL', NAMES) == {}


def test_matching_is_case_sensitive():
    assert find_third_party_emotes('omegalul', NAMES) == {}


def test_word_already_claimed_by_a_twitch_emote_is_skipped():
    found = find_third_party_emotes('OMEGALUL pepeLaugh', NAMES, twitch_tag='123:0-7')
    assert found == {PEPE: [(9, 17)]}


def test_positions_count_code_points_like_twitch():
    # Twitch indexes by code point, so an emoji before the emote counts as one.
    found = find_third_party_emotes('\U0001F600 OMEGALUL', NAMES)
    assert found == {OMEGA: [(2, 9)]}


def test_third_party_tag_round_trips():
    found = {PEPE: [(4, 12)], OMEGA: [(19, 26), (28, 35)]}
    tag = format_third_party_tag(found)
    assert tag == '7tv:01F6MQ33FG000FFJ97ZB8MWV52:4-12/bttv:583089f4737a8e61abb0186b:19-26,28-35'
    assert parse_third_party_tag(tag) == found


def test_no_emotes_formats_to_none():
    assert format_third_party_tag({}) is None
    assert parse_third_party_tag(None) == {}


def test_malformed_tag_sections_are_ignored():
    assert parse_third_party_tag('garbage/bttv:abc:0-3') == {EmoteRef('bttv', 'abc'): [(0, 3)]}
