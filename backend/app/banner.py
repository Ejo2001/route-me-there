"""Startup banner for Route Me There (RMT).

No dependencies. Drop this file into the backend (for example ``app/banner.py``)
and call it once when the server starts::

    from app.banner import print_banner

    print_banner(extra=[
        "inference  http://0.0.0.0:8000/v1",
        "admin      https://0.0.0.0:8443",
    ])

Run ``python banner.py`` to preview it.

Colour follows the usual conventions: it is off when ``NO_COLOR`` is set or the
output is not a terminal, and ``FORCE_COLOR`` turns it back on (handy for
``docker logs``). 24-bit colour is used when ``COLORTERM`` says the terminal
supports it, otherwise the 16 standard ANSI colours. The block letters need a
UTF-8 stream; any other encoding gets a pure-ASCII version.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterable
from typing import TextIO

__all__ = ["PREFIX", "prefix", "print_banner", "render"]

# role -> (24-bit RGB, 16-colour SGR code)
_PALETTE: dict[str, tuple[tuple[int, int, int], str]] = {
    "ink": ((230, 238, 236), "97"),    # off-white
    "route": ((52, 211, 153), "32"),   # emerald: the chosen route
    "wait": ((251, 191, 36), "33"),    # amber: the incoming request
    "muted": ((127, 148, 154), "90"),  # grey
}

# The mark: one request (the dot) fanning out to three servers.
_MARK = (
    "            .------->",
    "           /",
    "  (@)-----+--------->",
    "           \\",
    "            '------->",
)
_LETTERS_COLUMN = 26

_RMT_UNICODE = (
    "██████╗ ███╗   ███╗████████╗",
    "██╔══██╗████╗ ████║╚══██╔══╝",
    "██████╔╝██╔████╔██║   ██║",
    "██╔══██╗██║╚██╔╝██║   ██║",
    "██║  ██║██║ ╚═╝ ██║   ██║",
    "╚═╝  ╚═╝╚═╝     ╚═╝   ╚═╝",
)
_RMT_ASCII = (
    " ____   __  __  _____",
    "|  _ \\ |  \\/  ||_   _|",
    "| |_) || |\\/| |  | |",
    "|  _ < | |  | |  | |",
    "|_| \\_\\|_|  |_|  |_|",
)

#: One-line version of the mark, for log lines.
PREFIX = "@-<"

Painter = Callable[[str, str], str]


def _painter(color: bool, truecolor: bool) -> Painter:
    def paint(text: str, role: str) -> str:
        if not color or not text:
            return text
        rgb, basic = _PALETTE[role]
        code = "38;2;{};{};{}".format(*rgb) if truecolor else basic
        return f"\x1b[{code}m{text}\x1b[0m"

    return paint


def _paint_mark(paint: Painter, row: int) -> str:
    text = _MARK[row]
    if row == 2:  # the request dot and the chosen (middle) route
        return text[:2] + paint(text[2:5], "wait") + paint(text[5:], "route")
    return paint(text, "ink")


def _paint_prefix(paint: Painter) -> str:
    return paint(PREFIX[0], "wait") + paint(PREFIX[1:], "route")


def render(
    extra: Iterable[str] = (),
    *,
    color: bool = False,
    truecolor: bool = False,
    unicode: bool = True,
) -> str:
    """Return the banner as a string. ``extra`` lines are printed under it."""
    paint = _painter(color, truecolor)
    letters = _RMT_UNICODE if unicode else _RMT_ASCII
    lines = []
    for row in range(max(len(_MARK), len(letters))):
        mark = _MARK[row] if row < len(_MARK) else ""
        left = (_paint_mark(paint, row) if mark else "") + " " * (_LETTERS_COLUMN - len(mark))
        right = paint(letters[row], "ink") if row < len(letters) else ""
        lines.append((left + right).rstrip())
    lines += ["", " " * _LETTERS_COLUMN + paint("route me there", "muted")]
    extra = list(extra)
    if extra:
        lines.append("")
        lines += [f"{_paint_prefix(paint)} {paint(text, 'ink')}" for text in extra]
    return "\n".join(lines)


def _wants_color(stream: TextIO) -> bool:
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    if os.environ.get("TERM") == "dumb":
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(isatty and isatty())


def _wants_truecolor() -> bool:
    return os.environ.get("COLORTERM", "").lower() in {"truecolor", "24bit"}


def _wants_unicode(stream: TextIO) -> bool:
    encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "").replace("_", "")
    return encoding.startswith("utf")


def prefix(stream: TextIO | None = None) -> str:
    """The one-line mark (``@-<``), coloured if ``stream`` is a colour terminal."""
    out = stream if stream is not None else sys.stdout
    return _paint_prefix(_painter(_wants_color(out), _wants_truecolor()))


def print_banner(extra: Iterable[str] = (), *, stream: TextIO | None = None) -> None:
    """Print the banner to ``stream`` (stdout by default), adapting to the terminal."""
    out = stream if stream is not None else sys.stdout
    text = render(
        extra,
        color=_wants_color(out),
        truecolor=_wants_truecolor(),
        unicode=_wants_unicode(out),
    )
    print(text, file=out, flush=True)


if __name__ == "__main__":
    print_banner(extra=[
        "inference  http://0.0.0.0:8000/v1",
        "admin      https://0.0.0.0:8443",
    ])
