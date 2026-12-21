from datetime import datetime, timedelta, timezone

from vodloader.emotes.matching import EmoteRef
from vodloader.models import Message
from vodloader.post.chat.lines import EmoteUse
from vodloader.post.chat.overlay import chat_lines, emotes_used

START = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def message(seconds, content='hi', id=None, **overrides):
    fields = dict(
        id=id or f'm{seconds}', content=content, channel=42, display_name='someone',
        badge_info=None, badges=None, color='#ff0000', emotes=None,
        first_message=False, flags=None, moderator=False, returning_chatter=False,
        subscriber=False, timestamp=START + timedelta(seconds=seconds),
        turbo=False, user_id=7, user_type=None,
    )
    fields.update(overrides)
    return Message(**fields)


def test_line_time_is_measured_from_the_start_of_the_video():
    # Not from the first message: a quiet first minute must stay quiet.
    lines = chat_lines([message(60), message(75.5)], START, duration=600)
    assert [line.start for line in lines] == [60.0, 75.5]


def test_naive_video_start_is_treated_as_utc():
    lines = chat_lines([message(60)], START.replace(tzinfo=None), duration=600)
    assert lines[0].start == 60.0


def test_messages_outside_the_video_are_dropped():
    lines = chat_lines([message(-5), message(10), message(601)], START, duration=600)
    assert [line.start for line in lines] == [10.0]


def test_lines_are_in_time_order():
    lines = chat_lines([message(30), message(10), message(20)], START, duration=600)
    assert [line.start for line in lines] == [10.0, 20.0, 30.0]


def test_line_carries_name_colour_and_emotes():
    stored = message(5, 'Kappa wow catJAM', emotes='25:0-4', third_party_emotes='bttv:b1:10-15')
    line = chat_lines([stored], START, duration=600)[0]
    assert (line.username, line.color) == ('someone', '#ff0000')
    assert line.parts == [
        EmoteUse(EmoteRef('twitch', '25'), 'Kappa'), ' wow ', EmoteUse(EmoteRef('bttv', 'b1'), 'catJAM')]


def test_emotes_used_lists_each_emote_once():
    lines = chat_lines([
        message(1, 'Kappa Kappa', emotes='25:0-4,6-10'),
        message(2, 'catJAM Kappa', emotes='25:7-11', third_party_emotes='bttv:b1:0-5'),
        message(3, 'no emotes'),
    ], START, duration=600)
    assert emotes_used(lines) == {EmoteRef('twitch', '25'), EmoteRef('bttv', 'b1')}


def test_load_emotes_maps_every_emote_and_none_for_failures():
    import asyncio
    from vodloader.post.chat.overlay import load_emotes

    class FakeStore:
        def __init__(self):
            self.running = self.peak = 0

        async def get(self, ref):
            self.running += 1
            self.peak = max(self.peak, self.running)
            await asyncio.sleep(0.01)
            self.running -= 1
            return None if ref.id == 'bad' else f'image-{ref.id}'

    store = FakeStore()
    refs = [EmoteRef('bttv', str(i)) for i in range(20)] + [EmoteRef('bttv', 'bad')]
    emotes = asyncio.run(load_emotes(store, refs))
    assert emotes[EmoteRef('bttv', '3')] == 'image-3'
    assert emotes[EmoteRef('bttv', 'bad')] is None
    assert len(emotes) == 21
    # Downloads overlap, but only a few at a time so the CDNs are not hammered.
    assert 1 < store.peak <= 8
