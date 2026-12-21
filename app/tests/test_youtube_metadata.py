import pytest

from vodloader.youtube.metadata import (
    MAX_TITLE, StreamDetails, TemplateError, check_template, render_description, render_title,
)

STREAM = StreamDetails(title='Late night speedruns', category='Celeste', date='2026-12-20',
                       channel='SomeChannel', part=1, parts=1)


def details(**changes):
    return StreamDetails(**{**STREAM.__dict__, **changes})


def test_title_template_is_filled_in():
    assert render_title('{title} | {category} | {date}', STREAM) == 'Late night speedruns | Celeste | 2026-12-20'


def test_a_single_part_stream_has_no_part_in_its_title():
    assert render_title('{title}', STREAM) == 'Late night speedruns'


def test_each_part_of_a_multi_part_stream_says_which_part_it_is():
    assert render_title('{title}', details(part=2, parts=3)) == 'Late night speedruns - part 2'
    assert render_title('{title}', details(part=1, parts=3)) == 'Late night speedruns - part 1'


def test_a_template_that_places_the_part_itself_gets_no_extra_suffix():
    assert render_title('[{part}] {title}', details(part=2, parts=3)) == '[2] Late night speedruns'


def test_a_long_stream_title_is_shortened_so_the_rest_of_the_template_survives():
    title = render_title('{title} | {date}', details(title='x' * 140, part=2, parts=2))
    assert len(title) == MAX_TITLE
    assert title.endswith('… | 2026-12-20 - part 2')
    assert title.startswith('xxxx')


def test_a_title_that_is_too_long_without_the_stream_title_is_cut():
    assert len(render_title('y' * 150, STREAM)) == MAX_TITLE


def test_characters_youtube_rejects_are_removed():
    assert render_title('{title}', details(title='<3 chill <stream>')) == '3 chill stream'


def test_an_empty_title_falls_back_to_the_channel_and_date():
    assert render_title('{title}', details(title='  ')) == 'SomeChannel 2026-12-20'


def test_description_template_is_filled_in_and_limited():
    assert render_description('{channel} played {category}', STREAM) == 'SomeChannel played Celeste'
    assert len(render_description('{title}' * 400, details(title='z' * 100))) == 5000


def test_unknown_placeholders_are_rejected():
    with pytest.raises(TemplateError, match='game'):
        check_template('{title} {game}')
    with pytest.raises(TemplateError):
        check_template('{title')
    check_template('{title} {category} {date} {channel} {part}')
