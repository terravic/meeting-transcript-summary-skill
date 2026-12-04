#!/usr/bin/env python3
"""Transcript Cleaner and Normalizer.

Preprocesses raw meeting transcripts (WebVTT, SRT, plain text, and exported caption formats)
into a clean, normalized text stream suitable for skill processing.

Usage:
    python clean_transcript.py <input_file> [--output <output_file>]
"""

import argparse
import os
import re
import stat
import sys
from typing import Iterable, Iterator, List, NoReturn, Optional

DEFAULT_MAX_INPUT_BYTES = 50 * 1024 * 1024

_METADATA_PREFIXES = ("WEBVTT", "NOTE", "STYLE")

# Standard/caption cue ranges: "00:00:01.000 --> 00:00:04.000" or "00:00:01,000 --> 00:00:04,000"
_VTT_SRT_TIMESTAMP_RE = re.compile(
    r"^(\d{1,2}:)?\d{1,2}:\d{2}[\.,]\d{3}\s*-+>\s*(\d{1,2}:)?\d{1,2}:\d{2}[\.,]\d{3}"
)
# Segmented cue ranges: "0:0:1.0 -> 0:0:4.0"
_SEGMENTED_TIMESTAMP_RE = re.compile(
    r"^\d{1,2}:\d{1,2}:\d{1,2}(\.\d+)?\s*->\s*\d{1,2}:\d{1,2}:\d{1,2}(\.\d+)?"
)
# Inline bracketed timestamps: "[00:01:23]" or "(01:23)"
_INLINE_TIMESTAMP_RE = re.compile(
    r"\[\d{1,2}:\d{2}(:\d{2})?\]|\(\d{1,2}:\d{2}(:\d{2})?\)"
)
_SPEAKER_LINE_RE = re.compile(r"^([A-Z][A-Za-z0-9\s\.\-_]+?):\s*(.*)$")


def _iter_clean_vtt_srt_lines(content: str) -> Iterator[str]:
    for line in content.lstrip("\ufeff").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(_METADATA_PREFIXES) or stripped.isdigit():
            continue
        if _VTT_SRT_TIMESTAMP_RE.match(stripped) or _SEGMENTED_TIMESTAMP_RE.match(stripped):
            continue

        cleaned_line = _INLINE_TIMESTAMP_RE.sub("", stripped).strip()
        if cleaned_line:
            yield cleaned_line


def clean_vtt_srt(content: str) -> str:
    """Removes WebVTT/SRT headers, timestamps, and sequence numbers."""
    return "\n".join(_iter_clean_vtt_srt_lines(content))


def _format_speaker_block(speaker: Optional[str], parts: List[str]) -> str:
    body = " ".join(parts)
    return f"{speaker}: {body}" if speaker is not None else body


def _consolidate_speaker_lines(lines: Iterable[str]) -> str:
    output_blocks: List[str] = []
    current_speaker: Optional[str] = None
    current_text: List[str] = []

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue

        match = _SPEAKER_LINE_RE.match(line)
        if not match:
            current_text.append(line)
            continue

        speaker_name, dialogue = match.group(1).strip(), match.group(2).strip()
        if speaker_name == current_speaker:
            if dialogue:
                current_text.append(dialogue)
            continue

        if current_text:
            output_blocks.append(_format_speaker_block(current_speaker, current_text))
        current_speaker = speaker_name
        current_text = [dialogue] if dialogue else []

    if current_text:
        output_blocks.append(_format_speaker_block(current_speaker, current_text))

    return "\n\n".join(output_blocks)


def consolidate_speaker_blocks(text: str) -> str:
    """Consolidates consecutive lines from the same speaker."""
    return _consolidate_speaker_lines(text.lstrip("\ufeff").splitlines())


def clean_transcript(raw_text: str) -> str:
    """Executes full cleaning pipeline on raw transcript text."""
    return _consolidate_speaker_lines(_iter_clean_vtt_srt_lines(raw_text))


def _resolve_max_input_bytes() -> int:
    raw_limit = os.environ.get("CLEAN_TRANSCRIPT_MAX_BYTES", "").strip()
    if not raw_limit:
        return DEFAULT_MAX_INPUT_BYTES
    if not raw_limit.isascii() or not raw_limit.isdigit():
        _fail(f"Invalid CLEAN_TRANSCRIPT_MAX_BYTES value {raw_limit!r}: must be a positive integer")
    limit = int(raw_limit)
    if limit <= 0 or limit >= sys.maxsize:
        _fail(
            f"Invalid CLEAN_TRANSCRIPT_MAX_BYTES value {raw_limit!r}: "
            f"must be a positive integer below {sys.maxsize}"
        )
    return limit


def _fail(message: str) -> NoReturn:
    print(message, file=sys.stderr)
    sys.exit(1)


def _read_input_file(path: str, max_bytes: int) -> str:
    # O_NONBLOCK prevents open() from hanging on POSIX FIFOs before S_ISREG is checked.
    open_flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, open_flags)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                _fail(f"Error reading {path}: path does not exist or is not a regular file")
            if st.st_size > max_bytes:
                _fail(
                    f"Error reading {path}: file size ({st.st_size} bytes) exceeds limit ({max_bytes} bytes)"
                )
        except BaseException:
            os.close(fd)
            raise
        with os.fdopen(fd, "rb") as f:
            raw_bytes = f.read(max_bytes + 1)
    except OSError as exc:
        _fail(f"Error reading {path}: {exc}")

    if len(raw_bytes) > max_bytes:
        _fail(f"Error reading {path}: file size exceeds limit ({max_bytes} bytes)")

    return raw_bytes.decode("utf-8-sig", errors="replace")


def main():
    parser = argparse.ArgumentParser(description="Clean and normalize meeting transcripts.")
    parser.add_argument("input_file", help="Path to raw transcript file (.txt, .vtt, .srt)")
    parser.add_argument("--output", "-o", help="Path to write cleaned transcript", default=None)
    args = parser.parse_args()

    content = _read_input_file(args.input_file, _resolve_max_input_bytes())
    cleaned = clean_transcript(content)

    if args.output:
        try:
            with open(args.output, "w", encoding="utf-8") as f:
                f.write(cleaned)
                f.write("\n")
        except OSError as exc:
            _fail(f"Error writing to {args.output}: {exc}")
        print(f"Cleaned transcript written to {args.output}")
    else:
        print(cleaned)


if __name__ == "__main__":
    main()
