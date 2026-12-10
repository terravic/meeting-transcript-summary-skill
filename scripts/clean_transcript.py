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
MAX_ALLOWED_INPUT_BYTES = 1024 * 1024 * 1024
_READ_CHUNK_BYTES = 65536

# Standard/caption cue ranges: "00:00:01.000 --> 00:00:04.000" or "00:00:01,000 --> 00:00:04,000"
_VTT_SRT_TIMESTAMP_RE = re.compile(
    r"^(\d{1,2}:)?\d{1,2}:\d{2}[\.,]\d{3}\s*-+>\s*(\d{1,2}:)?\d{1,2}:\d{2}[\.,]\d{3}"
)
# Segmented cue ranges: "0:0:1.0 -> 0:0:4.0"
_SEGMENTED_TIMESTAMP_RE = re.compile(
    r"^\d{1,2}:\d{1,2}:\d{1,2}(\.\d+)?\s*->\s*\d{1,2}:\d{1,2}:\d{1,2}(\.\d+)?"
)
# Standalone clock timestamps on their own line: "10:02 AM", "10:02:15 PM", "00:05"
_STANDALONE_CLOCK_RE = re.compile(
    r"^\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?$",
    re.IGNORECASE,
)
# Inline bracketed timestamps: "[00:01:23]", "(01:23)", "(9:02 AM)", "[10:02 AM]"
_INLINE_TIMESTAMP_RE = re.compile(
    r"\[\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?\]|\(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?\)",
    re.IGNORECASE,
)
# Inline diarized speaker + timestamp: "Jane Doe 00:00" or "Jane Doe 00:00: dialogue"
_SPEAKER_INLINE_TIME_RE = re.compile(
    r"^(.+?)\s+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?(?::\s+(.*))?$",
    re.IGNORECASE,
)
_VTT_HEADER_RE = re.compile(r"^WEBVTT(?:\s|$)")
_VTT_BLOCK_SKIP_RE = re.compile(r"^(?:NOTE|STYLE|REGION)(?:\s|$)")
_VTT_VOICE_TAG_RE = re.compile(r"^<v(?:\.[^>\s]+)*\s+([^>]+)>(.*)$")
# Require whitespace or end-of-line after ":" so inline times ("10:02") and URLs never split.
_SPEAKER_LINE_RE = re.compile(r"^([^\W\d_][\w\s\.\-'()]{0,60}?):(?:\s+(.*)|$)", re.UNICODE)

_NAME_PARTICLES = frozenset({
    "al", "bin", "da", "de", "del", "di", "du", "el", "ibn", "la", "las", "le", "los", "of", "van", "von",
})


def _is_cue_timestamp(line: str) -> bool:
    return bool(_VTT_SRT_TIMESTAMP_RE.match(line) or _SEGMENTED_TIMESTAMP_RE.match(line))


def _is_speaker_name_candidate(text: str) -> bool:
    """Returns True if text looks like a bare speaker name rather than spoken prose."""
    if not text or len(text) > 60 or ":" in text or any(ch in text for ch in ",;?!"):
        return False
    tokens = text.split()
    if not (1 <= len(tokens) <= 6) or not tokens[0][0].isalpha():
        return False
    if len(tokens) == 1 and tokens[0].endswith("."):
        return False
    for tok in tokens:
        if (tok.startswith("(") and tok.endswith(")") and len(tok) > 2) or (
            tok.isascii() and tok.isdigit()
        ):
            continue
        if tok.lower() in _NAME_PARTICLES:
            continue
        if tok[0].islower():
            return False
    return True


def _iter_clean_vtt_srt_lines(content: str) -> Iterator[str]:
    lines = content.lstrip("\ufeff").splitlines()
    n = len(lines)
    in_vtt = False
    in_vtt_header = False
    in_vtt_skip_block = False
    prev_blank = True
    after_segmented_ts = False

    idx = 0
    while idx < n and not lines[idx].strip():
        idx += 1
    if idx < n and _VTT_HEADER_RE.match(lines[idx].strip()):
        in_vtt = True
        in_vtt_header = True
        prev_blank = False
        idx += 1

    while idx < n:
        stripped = lines[idx].strip()
        if not stripped:
            in_vtt_header = False
            in_vtt_skip_block = False
            after_segmented_ts = False
            prev_blank = True
            idx += 1
            continue

        next_stripped = lines[idx + 1].strip() if idx + 1 < n else ""

        if in_vtt_header:
            if _is_cue_timestamp(stripped) or (
                stripped.isascii() and stripped.isdigit() and _is_cue_timestamp(next_stripped)
            ):
                in_vtt_header = False
            else:
                idx += 1
                continue

        if in_vtt_skip_block:
            idx += 1
            continue

        if in_vtt and prev_blank and _VTT_BLOCK_SKIP_RE.match(stripped):
            in_vtt_skip_block = True
            prev_blank = False
            idx += 1
            continue

        prev_blank = False

        # Drop numeric cue indices only when immediately followed by a cue timestamp.
        if stripped.isascii() and stripped.isdigit() and _is_cue_timestamp(next_stripped):
            idx += 1
            continue

        if _VTT_SRT_TIMESTAMP_RE.match(stripped):
            after_segmented_ts = False
            idx += 1
            continue

        if _SEGMENTED_TIMESTAMP_RE.match(stripped):
            after_segmented_ts = True
            idx += 1
            continue

        v_match = _VTT_VOICE_TAG_RE.match(stripped)
        if v_match:
            speaker = v_match.group(1).strip()
            rest = v_match.group(2).replace("</v>", "").strip()
            stripped = f"{speaker}: {rest}" if rest else f"{speaker}:"
        elif in_vtt and "</v>" in stripped:
            stripped = stripped.replace("</v>", "").strip()
            if not stripped:
                idx += 1
                continue

        cleaned_line = _INLINE_TIMESTAMP_RE.sub("", stripped).strip()
        if not cleaned_line:
            after_segmented_ts = False
            idx += 1
            continue

        # Format 1.4: bare speaker line immediately after "H:M:S -> H:M:S" followed by dialogue.
        if after_segmented_ts:
            after_segmented_ts = False
            if (
                next_stripped
                and not _is_cue_timestamp(next_stripped)
                and _is_speaker_name_candidate(cleaned_line)
            ):
                yield f"{cleaned_line}:"
                idx += 1
                continue

        # Format 1.1: bare speaker line followed by standalone clock timestamp ("10:02 AM").
        if _STANDALONE_CLOCK_RE.match(next_stripped) and _is_speaker_name_candidate(cleaned_line):
            yield f"{cleaned_line}:"
            idx += 2
            continue

        # Format 1.5: speaker name with inline timestamp ("Jane Doe 00:00" or "Jane Doe 00:00: text").
        inline_time_match = _SPEAKER_INLINE_TIME_RE.match(cleaned_line)
        if inline_time_match:
            candidate = inline_time_match.group(1).strip()
            inline_dialogue = inline_time_match.group(2)
            if _is_speaker_name_candidate(candidate):
                if inline_dialogue is not None:
                    yield f"{candidate}: {inline_dialogue.strip()}"
                    idx += 1
                    continue
                if next_stripped and not _is_cue_timestamp(next_stripped):
                    yield f"{candidate}:"
                    idx += 1
                    continue

        yield cleaned_line
        idx += 1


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

        speaker_name, dialogue = match.group(1).strip(), (match.group(2) or "").strip()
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
    raw_env = os.environ.get("CLEAN_TRANSCRIPT_MAX_BYTES")
    if raw_env is None:
        return DEFAULT_MAX_INPUT_BYTES
    raw_limit = raw_env.strip()
    if not raw_limit or not raw_limit.isascii() or not raw_limit.isdigit():
        _fail(f"Invalid CLEAN_TRANSCRIPT_MAX_BYTES value {raw_env!r}: must be a positive integer")
    limit = int(raw_limit)
    if limit <= 0 or limit > MAX_ALLOWED_INPUT_BYTES:
        _fail(
            f"Invalid CLEAN_TRANSCRIPT_MAX_BYTES value {raw_env!r}: "
            f"must be a positive integer <= {MAX_ALLOWED_INPUT_BYTES}"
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
        chunks: List[bytes] = []
        total = 0
        with os.fdopen(fd, "rb") as f:
            while total <= max_bytes:
                to_read = min(_READ_CHUNK_BYTES, (max_bytes + 1) - total)
                chunk = f.read(to_read)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
        raw_bytes = b"".join(chunks)
    except OSError as exc:
        _fail(f"Error reading {path}: {exc}")

    if len(raw_bytes) > max_bytes:
        _fail(f"Error reading {path}: file size exceeds limit ({max_bytes} bytes)")

    return raw_bytes.decode("utf-8-sig", errors="replace")


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Clean and normalize meeting transcripts.")
    parser.add_argument("input_file", help="Path to raw transcript file (.txt, .vtt, .srt)")
    parser.add_argument("--output", "-o", help="Path to write cleaned transcript", default=None)
    args = parser.parse_args()

    content = _read_input_file(args.input_file, _resolve_max_input_bytes())
    cleaned = clean_transcript(content)

    if args.output is not None:
        if not args.output.strip():
            _fail("Error writing output: --output path must be non-empty")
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
