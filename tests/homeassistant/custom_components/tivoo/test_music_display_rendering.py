"""B0 contracts for pure music/receiver display rendering."""

from custom_components.tivoo.music_display_rendering import (
    build_music_paused_command,
    build_music_playing_command,
    build_receiver_volume_command,
    build_track_announcement_command,
)
from custom_components.tivoo.rendering import gen_text_frames

BLACK = (0, 0, 0)


def _assert_frame(frame):
    assert len(frame) == 16
    assert all(len(row) == 16 for row in frame)
    assert all(
        len(pixel) == 3
        and all(isinstance(channel, int) and 0 <= channel <= 255 for channel in pixel)
        for row in frame
        for pixel in row
    )


def _freeze(frame):
    return tuple(tuple(row) for row in frame)


def test_playing_is_local_multiframe_animation_and_none_has_no_fake_progress():
    command = build_music_playing_command(None)

    assert command.name == "play_animation"
    frames = command.data["frames"]
    delays = command.data["delays"]
    assert 3 <= len(frames) <= 4
    assert len(frames) == len(delays)
    assert all(delay > 0 for delay in delays)
    for frame in frames:
        _assert_frame(frame)
        assert frame[-1] == [BLACK] * 16

    assert len({_freeze(frame) for frame in frames}) >= 3


def test_playing_progress_uses_exactly_zero_half_and_full_16_pixel_segments():
    empty = build_music_playing_command(0).data["frames"][0][-1]
    half = build_music_playing_command(8).data["frames"][0][-1]
    full = build_music_playing_command(16).data["frames"][0][-1]

    assert len(set(empty)) == 1
    assert len(set(full)) == 1
    assert empty[0] != full[0]
    assert half == full[:8] + empty[8:]


def test_paused_is_one_static_frame_with_same_progress_semantics():
    command = build_music_paused_command(8)
    playing_row = build_music_playing_command(8).data["frames"][0][-1]

    assert command.name == "show_image"
    assert command.data["delays"] == [0]
    assert len(command.data["frames"]) == 1
    frame = command.data["frames"][0]
    _assert_frame(frame)
    assert frame[-1] == playing_row
    assert any(pixel != BLACK for row in frame[:-1] for pixel in row)


def test_receiver_volume_is_static_and_0_45_100_all_fit_one_screen():
    frames = []
    for percent in (0, 45, 100):
        command = build_receiver_volume_command(percent)
        assert command.name == "show_image"
        assert command.data["delays"] == [0]
        assert len(command.data["frames"]) == 1
        frame = command.data["frames"][0]
        _assert_frame(frame)
        frames.append(_freeze(frame))

    assert len(set(frames)) == 3


def test_track_announcement_uses_existing_cjk_scroll_once_and_ttl_matches_delays():
    expected_text = "正在播放：夜曲"
    expected_frames, expected_delays = gen_text_frames(expected_text)

    command, ttl = build_track_announcement_command("夜曲")

    assert command.name == "show_text"
    assert command.data["value"] == expected_text
    assert command.data["frames"] == expected_frames
    assert command.data["delays"] == expected_delays
    assert command.data["speed"] == 100
    assert command.data["step"] == 2
    assert ttl == sum(expected_delays) / 1000.0
    assert ttl > 0
