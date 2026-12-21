"""Titles and descriptions for uploaded videos, built from per-channel templates."""

import string
from dataclasses import dataclass

MAX_TITLE = 100
MAX_DESCRIPTION = 5000
PLACEHOLDERS = ('title', 'category', 'date', 'channel', 'part')

DEFAULT_TITLE = '{title}'
DEFAULT_DESCRIPTION = (
    'Streamed live on Twitch by {channel} on {date}.\n'
    'Category: {category}\n'
    'https://www.twitch.tv/{channel}'
)
PART_SUFFIX = ' - part {part}'


class TemplateError(ValueError):
    """A template that cannot be used."""


@dataclass(frozen=True)
class StreamDetails:
    title: str
    category: str
    date: str          # YYYY-MM-DD
    channel: str
    part: int
    parts: int         # how many parts the stream was recorded in


def check_template(template: str) -> None:
    """Raise TemplateError unless the template uses only the known placeholders."""
    try:
        fields = [field for _, field, _, _ in string.Formatter().parse(template) if field is not None]
    except ValueError as e:
        raise TemplateError(f'Malformed template: {e}') from e
    unknown = [field for field in fields if field not in PLACEHOLDERS]
    if unknown:
        raise TemplateError(
            f'Unknown placeholder {{{unknown[0]}}}. Use: ' + ', '.join(f'{{{name}}}' for name in PLACEHOLDERS))


def _clean(text: str) -> str:
    # YouTube rejects titles and descriptions containing angle brackets.
    return text.replace('<', '').replace('>', '')


def _fill(template: str, stream: StreamDetails, title: str) -> str:
    return template.format(
        title=title, category=_clean(stream.category), date=stream.date,
        channel=_clean(stream.channel), part=stream.part)


def render_title(template: str, stream: StreamDetails) -> str:
    """
    Fill in a title template. A stream recorded in several parts gets the part
    number added unless the template places it. If the result is too long for
    YouTube, the stream's own title is shortened to make it fit.
    """
    check_template(template)
    if stream.parts > 1 and '{part}' not in template:
        template += PART_SUFFIX

    stream_title = ' '.join(_clean(stream.title).split())
    title = _fill(template, stream, stream_title).strip()
    excess = len(title) - MAX_TITLE
    if excess > 0 and '{title}' in template and len(stream_title) > excess + 1:
        title = _fill(template, stream, stream_title[:len(stream_title) - excess - 1] + '…').strip()
    title = title[:MAX_TITLE].strip()
    return title or f'{_clean(stream.channel)} {stream.date}'


def render_description(template: str, stream: StreamDetails) -> str:
    check_template(template)
    title = ' '.join(_clean(stream.title).split())
    return _fill(template, stream, title)[:MAX_DESCRIPTION]
