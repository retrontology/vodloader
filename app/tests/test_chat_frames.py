import numpy as np

from vodloader.emotes.images import EmoteImage
from vodloader.post.chat.frames import ChatFrames, Slot, Strip

W, H = 10, 20
RED = (255, 0, 0, 255)
GREEN = (0, 255, 0, 255)
BLUE = (0, 0, 255, 255)
WHITE = (255, 255, 255, 255)
CLEAR = (0, 0, 0, 0)


def block(color, height, width=W):
    image = np.zeros((height, width, 4), dtype=np.uint8)
    image[:, :] = color
    return image


def emote(*colors, size=2, duration=0.1):
    return EmoteImage([block(c, size, size) for c in colors], [duration] * len(colors))


def frames(strips, **kwargs):
    options = dict(width=W, height=H, message_duration=30.0)
    options.update(kwargs)
    return ChatFrames(strips, **options)


def rows(frame, color):
    """Row indices that are entirely the given colour."""
    return [y for y in range(frame.shape[0]) if (frame[y] == color).all()]


def test_frame_is_fully_transparent_when_no_message_is_showing():
    frame = frames([Strip(5.0, block(RED, 4))]).frame_at(0.0)
    assert frame.shape == (H, W, 4)
    assert not frame.any()


def test_message_sits_at_the_bottom_from_its_start_time():
    chat = frames([Strip(5.0, block(RED, 4))])
    assert rows(chat.frame_at(4.99), RED) == []
    assert rows(chat.frame_at(5.0), RED) == [16, 17, 18, 19]


def test_message_disappears_after_the_message_duration():
    chat = frames([Strip(5.0, block(RED, 4))], message_duration=30.0)
    assert rows(chat.frame_at(34.99), RED) == [16, 17, 18, 19]
    assert rows(chat.frame_at(35.0), RED) == []


def test_bottom_padding_lifts_the_stack():
    frame = frames([Strip(0.0, block(RED, 4))], bottom_padding=3).frame_at(0.0)
    assert rows(frame, RED) == [13, 14, 15, 16]
    assert rows(frame, CLEAR)[-3:] == [17, 18, 19]


def test_newer_messages_stack_below_older_ones():
    chat = frames([Strip(0.0, block(RED, 4)), Strip(1.0, block(GREEN, 6))])
    frame = chat.frame_at(1.0)
    assert rows(frame, GREEN) == [14, 15, 16, 17, 18, 19]
    assert rows(frame, RED) == [10, 11, 12, 13]


def test_older_messages_slide_back_down_when_a_newer_one_expires_first():
    chat = frames([Strip(0.0, block(RED, 4)), Strip(1.0, block(GREEN, 6))], message_duration=10.0)
    assert rows(chat.frame_at(10.5), RED) == []
    assert rows(chat.frame_at(10.5), GREEN) == [14, 15, 16, 17, 18, 19]


def test_messages_that_do_not_fit_are_cut_off_at_the_top():
    chat = frames([Strip(0.0, block(RED, 8)), Strip(1.0, block(GREEN, 8)), Strip(2.0, block(BLUE, 8))])
    frame = chat.frame_at(2.0)
    assert rows(frame, BLUE) == list(range(12, 20))
    assert rows(frame, GREEN) == list(range(4, 12))
    assert rows(frame, RED) == [0, 1, 2, 3]          # only its bottom half is left


def test_strips_are_accepted_in_any_order():
    chat = frames([Strip(1.0, block(GREEN, 6)), Strip(0.0, block(RED, 4))])
    assert rows(chat.frame_at(1.0), RED) == [10, 11, 12, 13]


def test_static_emote_is_drawn_in_its_slot():
    strip = Strip(0.0, block(CLEAR, 4), [Slot(x=3, y=1, emote=emote(RED))])
    frame = frames([strip]).frame_at(0.0)
    assert (frame[17:19, 3:5] == RED).all()
    assert frame[:, :, 3].sum() == 4 * 255           # nothing else was touched


def test_animated_emote_shows_the_frame_for_the_video_time():
    strip = Strip(0.0, block(CLEAR, 4), [Slot(x=0, y=0, emote=emote(RED, BLUE, duration=0.1))])
    chat = frames([strip])
    assert tuple(chat.frame_at(0.0)[16, 0]) == RED
    assert tuple(chat.frame_at(0.1)[16, 0]) == BLUE
    assert tuple(chat.frame_at(0.2)[16, 0]) == RED
    assert tuple(chat.frame_at(7.31)[16, 0]) == BLUE


def test_the_same_animated_emote_stays_in_sync_across_messages():
    anim = emote(RED, BLUE, duration=0.1)
    chat = frames([
        Strip(0.0, block(CLEAR, 4), [Slot(0, 0, anim)]),
        Strip(0.13, block(CLEAR, 4), [Slot(0, 0, anim)]),
    ])
    frame = chat.frame_at(0.15)
    assert tuple(frame[12, 0]) == tuple(frame[16, 0]) == BLUE


def test_emote_is_blended_over_what_is_behind_it():
    half_red = EmoteImage([block((255, 0, 0, 128), 2, 2)], [0.1])
    over_clear = frames([Strip(0.0, block(CLEAR, 4), [Slot(0, 0, half_red)])]).frame_at(0.0)
    assert tuple(over_clear[16, 0]) == (255, 0, 0, 128)
    over_white = frames([Strip(0.0, block(WHITE, 4), [Slot(0, 0, half_red)])]).frame_at(0.0)
    r, g, b, a = (int(v) for v in over_white[16, 0])
    assert a == 255 and r == 255 and 125 <= g <= 129 and 125 <= b <= 129


def test_emote_hanging_over_the_top_edge_is_clipped_not_an_error():
    tall = Strip(0.0, block(CLEAR, 30), [Slot(x=0, y=0, emote=emote(RED, BLUE)), Slot(x=0, y=9, emote=emote(RED, BLUE))])
    frame = frames([tall]).frame_at(0.0)             # strip rows 10..29 are visible
    assert tuple(frame[0, 0]) == RED                  # slot at y=9: only its lower row shows
    assert tuple(frame[1, 0]) == CLEAR


def test_stream_yields_one_buffer_per_video_frame():
    chat = frames([Strip(0.5, block(RED, 4))])
    buffers = list(chat.stream(fps=4.0, total_frames=6))
    assert len(buffers) == 6
    assert all(len(b) == W * H * 4 for b in buffers)
    decoded = [np.frombuffer(b, dtype=np.uint8).reshape(H, W, 4) for b in buffers]
    assert [bool(rows(f, RED)) for f in decoded] == [False, False, True, True, True, True]


def test_frames_already_handed_out_are_not_changed_by_later_ones():
    strip = Strip(0.0, block(CLEAR, 4), [Slot(0, 0, emote(RED, BLUE, duration=0.1))])
    buffers = [bytes(b) for b in frames([strip]).stream(fps=10.0, total_frames=2)]
    first = np.frombuffer(buffers[0], dtype=np.uint8).reshape(H, W, 4)
    assert tuple(first[16, 0]) == RED


def test_compressed_strip_draws_the_same_and_takes_far_less_memory():
    image = block(CLEAR, 40, 300)
    image[10:20, 5:60] = RED                       # like text: mostly transparent
    plain = frames([Strip(0.0, image.copy())], width=300, height=100).frame_at(0.0)

    strip = Strip(0.0, image.copy())
    strip.compress()
    assert strip.stored_bytes < image.nbytes / 10
    assert np.array_equal(strip.image, image)
    assert np.array_equal(frames([strip], width=300, height=100).frame_at(0.0), plain)
