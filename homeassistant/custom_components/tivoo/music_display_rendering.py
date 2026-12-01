"""Pure 16x16 music and receiver display command builders."""

from .commands import TivooCommand
from .rendering import gen_text_frames

BLACK = (0, 0, 0)
WHITE = (255, 255, 255)
VINYL = (28, 28, 32)
VINYL_HIGHLIGHT = (92, 92, 100)
ACCENT = (222, 118, 34)
PROGRESS_EMPTY = (48, 48, 48)

_DIGITS = {
    "0": ("111", "101", "101", "101", "111"),
    "1": ("010", "110", "010", "010", "111"),
    "2": ("111", "001", "111", "100", "111"),
    "3": ("111", "001", "111", "001", "111"),
    "4": ("101", "101", "111", "001", "001"),
    "5": ("111", "100", "111", "001", "111"),
    "6": ("111", "100", "111", "101", "111"),
    "7": ("111", "001", "001", "001", "001"),
    "8": ("111", "101", "111", "101", "111"),
    "9": ("111", "101", "111", "001", "111"),
}


def _blank_frame():
    return [[BLACK for _ in range(16)] for _ in range(16)]


def _apply_progress(frame, segment):
    if segment is None:
        return
    segment = max(0, min(16, int(segment)))
    frame[-1] = [
        ACCENT if index < segment else PROGRESS_EMPTY
        for index in range(16)
    ]


def _vinyl_frame(highlight, segment):
    frame = _blank_frame()
    cx = cy = 7
    for y in range(1, 14):
        for x in range(1, 14):
            distance = (x - cx) ** 2 + (y - cy) ** 2
            if distance <= 36:
                frame[y][x] = VINYL
    for x, y in highlight:
        frame[y][x] = VINYL_HIGHLIGHT
    for y in range(6, 9):
        for x in range(6, 9):
            frame[y][x] = ACCENT
    frame[7][7] = BLACK
    _apply_progress(frame, segment)
    return frame


def build_music_playing_command(segment: int | None) -> TivooCommand:
    """Build a local-looping vinyl animation with optional 16-step progress."""
    highlights = (
        ((4, 3), (5, 3), (10, 10)),
        ((10, 4), (11, 5), (4, 10)),
        ((10, 9), (9, 10), (3, 5)),
        ((4, 10), (3, 9), (9, 3)),
    )
    frames = [_vinyl_frame(points, segment) for points in highlights]
    return TivooCommand(
        name="play_animation",
        data={"frames": frames, "delays": [180] * len(frames)},
    )


def build_music_paused_command(segment: int | None) -> TivooCommand:
    """Build one static pause frame with the same optional progress row."""
    frame = _blank_frame()
    for y in range(3, 12):
        for x in (5, 6, 9, 10):
            frame[y][x] = WHITE
    _apply_progress(frame, segment)
    return TivooCommand(name="show_image", data={"frames": [frame], "delays": [0]})


def _draw_digit(frame, digit, x, y, color):
    for row_index, row in enumerate(_DIGITS[digit]):
        for column_index, value in enumerate(row):
            if value == "1":
                frame[y + row_index][x + column_index] = color


def build_receiver_volume_command(percent: int) -> TivooCommand:
    """Build one static speaker plus integer receiver-volume frame."""
    percent = max(0, min(100, int(percent)))
    frame = _blank_frame()

    for y in range(5, 10):
        frame[y][1] = ACCENT
    for y in range(6, 9):
        frame[y][0] = ACCENT
        frame[y][2] = ACCENT
    frame[5][2] = ACCENT
    frame[9][2] = ACCENT
    frame[4][3] = ACCENT
    frame[10][3] = ACCENT

    text = str(percent)
    width = len(text) * 3 + max(0, len(text) - 1)
    x = 5 + (11 - width) // 2
    for digit in text:
        _draw_digit(frame, digit, x, 5, WHITE)
        x += 4

    return TivooCommand(name="show_image", data={"frames": [frame], "delays": [0]})


def build_track_announcement_command(title: str) -> tuple[TivooCommand, float]:
    """Build one complete CJK scroll and return its exact display TTL."""
    value = f"正在播放：{title}"
    frames, delays = gen_text_frames(value)
    command = TivooCommand(
        name="show_text",
        data={
            "value": value,
            "color": "white",
            "background": "black",
            "speed": 100,
            "step": 2,
            "font_size": None,
            "font": "unifont",
            "frames": frames,
            "delays": delays,
        },
    )
    return command, sum(delays) / 1000.0
