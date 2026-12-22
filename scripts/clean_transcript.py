#!/usr/bin/env python3
"""Transcript Cleaner and Normalizer.

Preprocesses raw meeting transcripts (WebVTT, SRT, plain text, and exported caption formats)
into a clean, normalized text stream suitable for skill processing.

Usage:
    python clean_transcript.py <input_file> [--output <output_file>]
"""

import argparse
import contextlib
from enum import Enum
import itertools
import operator
import os
import re
import stat
import sys
import tempfile
from typing import BinaryIO, Iterable, Iterator, List, NoReturn, Optional, Tuple

DEFAULT_MAX_INPUT_BYTES = 50 * 1024 * 1024
MAX_ALLOWED_INPUT_BYTES = 1024 * 1024 * 1024
_READ_CHUNK_BYTES = 65536

_MAX_SPEAKER_NAME_LEN = 60
_FORBIDDEN_SPEAKER_PUNCT = ":,;?!"
_FORBIDDEN_SPEAKER_PUNCT_RE = re.compile(rf"[{_FORBIDDEN_SPEAKER_PUNCT}]")

_VTT_SRT_TIME = r"(?:\d{1,2}:)?\d{1,2}:\d{2}[\.,]\d{3}"
_SEG_TIME = r"\d{1,2}:\d{1,2}:\d{1,2}(?:\.\d+)?"
_CLOCK_TIME = r"\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?"

# Standard/caption cue ranges: "00:00:01.000 --> 00:00:04.000" or "00:00:01,000 --> 00:00:04,000"
_VTT_SRT_TIMESTAMP_RE = re.compile(rf"^{_VTT_SRT_TIME}\s*-+>\s*{_VTT_SRT_TIME}")
# Segmented cue ranges: "0:0:1.0 -> 0:0:4.0"
_SEGMENTED_TIMESTAMP_RE = re.compile(rf"^{_SEG_TIME}\s*->\s*{_SEG_TIME}")
# Standalone clock timestamps on their own line: "10:02 AM", "10:02:15 PM", "00:05"
_STANDALONE_CLOCK_RE = re.compile(rf"^{_CLOCK_TIME}$", re.IGNORECASE)
# Inline bracketed timestamps: "[00:01:23]", "(01:23)", "(9:02 AM)", "[10:02 AM]"
_INLINE_TIMESTAMP_RE = re.compile(
    rf"\[{_CLOCK_TIME}\]|\({_CLOCK_TIME}\)",
    re.IGNORECASE,
)
# Inline diarized speaker + timestamp: "Jane Doe 00:00" or "Jane Doe 00:00: dialogue"
# Group 1 is bounded to _MAX_SPEAKER_NAME_LEN chars and excludes forbidden speaker punctuation to avoid O(L^2) backtracking.
_SPEAKER_INLINE_TIME_RE = re.compile(
    rf"^([^{_FORBIDDEN_SPEAKER_PUNCT}\s]"
    rf"(?:[^{_FORBIDDEN_SPEAKER_PUNCT}]{{0,{_MAX_SPEAKER_NAME_LEN - 2}}}[^{_FORBIDDEN_SPEAKER_PUNCT}\s])?)"
    rf"\s+{_CLOCK_TIME}(?::(?:\s+(.*))?)?$",
    re.IGNORECASE,
)
_VTT_HEADER_RE = re.compile(r"^WEBVTT(?:\s|$)")
_VTT_BLOCK_SKIP_RE = re.compile(r"^(?:NOTE|STYLE|REGION)(?:\s|$)")
# Exclude "." from class tokens and require optional speaker text to start with non-whitespace so neither segment can backtrack quadratically.
_VTT_VOICE_TAG_RE = re.compile(r"^<v(?:\.[^>.\s]+)*\s+([^>\s][^>]*)?>(.*)$")
# Require whitespace or end-of-line after ":" so inline times ("10:02") and URLs never split.
_SPEAKER_LINE_RE = re.compile(
    rf"^([^\W\d_][\w\s\.\-'()]{{0,{_MAX_SPEAKER_NAME_LEN}}}?):(?:\s+(.*)|$)",
    re.UNICODE,
)

_NAME_PARTICLES = frozenset({
    "al", "bin", "da", "de", "del", "di", "du", "el", "ibn", "la", "las", "le", "los", "of", "van", "von",
})


class _CueTimestampKind(Enum):
    VTT_SRT = "vtt_srt"
    SEGMENTED = "segmented"


def _pairwise_fallback(iterable: Iterable[str]) -> Iterator[Tuple[str, str]]:
    a, b = itertools.tee(iterable)
    next(b, None)
    return zip(a, b)


_pairwise = getattr(itertools, "pairwise", _pairwise_fallback)


def _is_ascii_digits(text: str) -> bool:
    return text.isascii() and text.isdigit()


def _classify_cue_timestamp(line: str) -> Optional[_CueTimestampKind]:
    if not line or not ("0" <= line[0] <= "9") or "->" not in line:
        return None
    if _VTT_SRT_TIMESTAMP_RE.match(line):
        return _CueTimestampKind.VTT_SRT
    if _SEGMENTED_TIMESTAMP_RE.match(line):
        return _CueTimestampKind.SEGMENTED
    return None


def _is_cue_timestamp(line: str) -> bool:
    return _classify_cue_timestamp(line) is not None


def _match_cue_boundary(
    line: str, next_line: str, *, allow_vtt_cue_id: bool
) -> Optional[Tuple[_CueTimestampKind, bool]]:
    """Matches a cue timestamp or cue-identifier/index + timestamp pair.

    Returns ``(timestamp_kind, consumed_next_line)`` or ``None``.
    """
    if not line:
        return None

    # Per W3C WebVTT, a single line opening a cue block before a cue timing line is a cue identifier (e.g. UUID).
    if (
        allow_vtt_cue_id
        and "-->" not in line
        and _classify_cue_timestamp(next_line) is _CueTimestampKind.VTT_SRT
    ):
        return _CueTimestampKind.VTT_SRT, True

    if not ("0" <= line[0] <= "9"):
        return None

    # Drop numeric cue indices only when immediately followed by a cue timestamp, skipping both lines at once.
    if _is_ascii_digits(line):
        next_ts_kind = _classify_cue_timestamp(next_line)
        return (next_ts_kind, True) if next_ts_kind is not None else None

    ts_kind = _classify_cue_timestamp(line)
    if ts_kind is not None:
        return ts_kind, False

    return None


def _is_speaker_name_candidate(text: str) -> bool:
    """Returns True if text looks like a bare speaker name rather than spoken prose."""
    if not text or len(text) > _MAX_SPEAKER_NAME_LEN or _FORBIDDEN_SPEAKER_PUNCT_RE.search(text):
        return False
    tokens = text.split()
    if not (1 <= len(tokens) <= 6) or not tokens[0][0].isalpha():
        return False
    if len(tokens) == 1 and tokens[0].endswith("."):
        return False
    for tok in tokens:
        if (tok.startswith("(") and tok.endswith(")") and len(tok) > 2) or _is_ascii_digits(tok):
            continue
        if tok.lower() in _NAME_PARTICLES:
            continue
        if tok[0].islower():
            return False
    return True


def _strip_vtt_voice_tag(line: str, *, in_vtt: bool, in_vtt_voice: bool) -> Tuple[str, bool]:
    v_match = _VTT_VOICE_TAG_RE.match(line) if line.startswith("<v") and ">" in line else None
    if not v_match:
        if (in_vtt or in_vtt_voice) and "</v>" in line:
            return line.replace("</v>", "").strip(), False
        return line, in_vtt_voice

    speaker = (v_match.group(1) or "").strip()
    raw_rest = v_match.group(2)
    has_close = "</v>" in raw_rest
    rest = (raw_rest.replace("</v>", "") if has_close else raw_rest).strip()
    next_in_voice = not has_close
    if not speaker:
        return rest, next_in_voice
    return (f"{speaker}: {rest}" if rest else f"{speaker}:"), next_in_voice


def _normalize_inline_speaker_time(line: str, next_line: str) -> Optional[str]:
    # Fast reject standard "Speaker: text" lines: the first ":" in a valid inline timestamp must be flanked by digits.
    colon_idx = line.find(":")
    if colon_idx < 3 or colon_idx + 2 >= len(line):
        return None
    if not (line[colon_idx - 1].isdecimal() and line[colon_idx + 1].isdecimal()):
        return None
    inline_time_match = _SPEAKER_INLINE_TIME_RE.match(line)
    if not inline_time_match:
        return None
    candidate = inline_time_match.group(1).strip()
    if not _is_speaker_name_candidate(candidate):
        return None
    inline_dialogue = inline_time_match.group(2)
    if inline_dialogue is not None:
        return f"{candidate}: {inline_dialogue.strip()}"
    if next_line and not _is_cue_timestamp(next_line):
        return f"{candidate}:"
    return None


def _normalize_speaker_line(
    line: str, next_line: str, *, after_segmented_ts: bool
) -> Tuple[str, bool]:
    """Normalizes bare or inline-timestamped speaker lines into 'Speaker:' form.

    Returns ``(normalized_line, consumed_next_line)``.
    """
    # Bare speaker line immediately after a segmented timestamp ("H:M:S -> H:M:S") followed by dialogue.
    if (
        after_segmented_ts
        and next_line
        and not _is_cue_timestamp(next_line)
        and _is_speaker_name_candidate(line)
    ):
        return f"{line}:", False

    # Bare speaker line followed by a standalone clock timestamp ("10:02 AM").
    if (
        next_line
        and "0" <= next_line[0] <= "9"
        and _STANDALONE_CLOCK_RE.match(next_line)
        and _is_speaker_name_candidate(line)
    ):
        return f"{line}:", True

    # Speaker name with inline timestamp ("Jane Doe 00:00" or "Jane Doe 00:00: text").
    normalized_inline = _normalize_inline_speaker_time(line, next_line)
    if normalized_inline is not None:
        return normalized_inline, False

    return line, False


def _iter_clean_vtt_srt_lines(content: str) -> Iterator[str]:
    lines_iter = itertools.dropwhile(
        operator.not_, map(str.strip, content.lstrip("\ufeff").splitlines())
    )
    first_line = next(lines_iter, None)
    if first_line is None:
        return

    in_vtt = bool(_VTT_HEADER_RE.match(first_line))
    in_vtt_header = in_vtt
    in_vtt_skip_block = False
    in_vtt_voice = False
    prev_blank = False
    after_segmented_ts = False

    remaining = (
        itertools.chain(lines_iter, ("",))
        if in_vtt
        else itertools.chain((first_line,), lines_iter, ("",))
    )
    pairs = _pairwise(remaining)

    for stripped, next_stripped in pairs:
        if not stripped:
            in_vtt_header = False
            in_vtt_skip_block = False
            in_vtt_voice = False
            after_segmented_ts = False
            prev_blank = True
            continue

        if in_vtt_skip_block:
            continue

        if in_vtt_header:
            if not (
                _is_cue_timestamp(stripped)
                or (_is_ascii_digits(stripped) and _is_cue_timestamp(next_stripped))
            ):
                continue
            in_vtt_header = False

        if in_vtt and prev_blank and _VTT_BLOCK_SKIP_RE.match(stripped):
            in_vtt_skip_block = True
            continue

        allow_vtt_cue_id = in_vtt and prev_blank
        prev_blank = False

        if allow_vtt_cue_id or "0" <= stripped[0] <= "9":
            cue_boundary = _match_cue_boundary(
                stripped, next_stripped, allow_vtt_cue_id=allow_vtt_cue_id
            )
            if cue_boundary is not None:
                ts_kind, consumed_next = cue_boundary
                after_segmented_ts = ts_kind is _CueTimestampKind.SEGMENTED
                in_vtt_voice = False
                if consumed_next:
                    next(pairs, None)
                continue

        if "<" in stripped:
            stripped, in_vtt_voice = _strip_vtt_voice_tag(
                stripped, in_vtt=in_vtt, in_vtt_voice=in_vtt_voice
            )

        if ":" in stripped and ("[" in stripped or "(" in stripped):
            cleaned_line = _INLINE_TIMESTAMP_RE.sub("", stripped).strip()
        else:
            cleaned_line = stripped
        if not cleaned_line:
            after_segmented_ts = False
            continue

        normalized_line, consumed_next = _normalize_speaker_line(
            cleaned_line, next_stripped, after_segmented_ts=after_segmented_ts
        )
        after_segmented_ts = False
        if consumed_next:
            next(pairs, None)
        yield normalized_line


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
    # Maximum index of ":" after a 1-char initial plus _MAX_SPEAKER_NAME_LEN trailing chars.
    colon_scan_end = _MAX_SPEAKER_NAME_LEN + 2

    for line in lines:
        if not line:
            continue

        colon_idx = line.find(":", 1, colon_scan_end)
        match = (
            _SPEAKER_LINE_RE.match(line)
            if colon_idx != -1 and (colon_idx + 1 == len(line) or line[colon_idx + 1].isspace())
            else None
        )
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
    return _consolidate_speaker_lines(map(str.strip, text.lstrip("\ufeff").splitlines()))


def clean_transcript(raw_text: str) -> str:
    """Executes full cleaning pipeline on raw transcript text."""
    return _consolidate_speaker_lines(_iter_clean_vtt_srt_lines(raw_text))


def _resolve_max_input_bytes() -> int:
    raw_env = os.environ.get("CLEAN_TRANSCRIPT_MAX_BYTES")
    if raw_env is None:
        return DEFAULT_MAX_INPUT_BYTES
    raw_limit = raw_env.strip()
    if not _is_ascii_digits(raw_limit):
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


def _open_regular_file(path: str, max_bytes: int) -> BinaryIO:
    # O_NONBLOCK prevents open() from hanging on POSIX FIFOs before S_ISREG is checked.
    open_flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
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
    return os.fdopen(fd, "rb")


def _read_input_file(path: str, max_bytes: int) -> str:
    chunks: List[bytes] = []
    total = 0
    try:
        with _open_regular_file(path, max_bytes) as f:
            while True:
                # Read up to max_bytes + 1 in bounded chunks to catch files that grow after fstat().
                to_read = min(_READ_CHUNK_BYTES, (max_bytes + 1) - total)
                chunk = f.read(to_read)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    _fail(f"Error reading {path}: file size exceeds limit ({max_bytes} bytes)")
                chunks.append(chunk)
    except OSError as exc:
        _fail(f"Error reading {path}: {exc}")

    raw_bytes = b"".join(chunks)
    # Release chunk buffers before UTF-8 decoding to lower peak memory on large transcripts.
    chunks.clear()
    return raw_bytes.decode("utf-8-sig", errors="replace")


def _get_posix_devnull_stat() -> Optional[os.stat_result]:
    try:
        st = os.stat(os.devnull)
    except OSError:
        return None
    return st if stat.S_ISCHR(st.st_mode) else None


def _is_null_device_stat(st: os.stat_result, devnull_st: Optional[os.stat_result]) -> bool:
    if devnull_st is None or not (stat.S_ISCHR(st.st_mode) and stat.S_ISCHR(devnull_st.st_mode)):
        return False
    return os.path.samestat(st, devnull_st) or (
        st.st_rdev != 0 and st.st_rdev == devnull_st.st_rdev
    )


def _is_windows_null_path(path: str) -> bool:
    return os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(os.devnull))


def _write_null_device(
    path: str, cleaned: str, *, devnull_st: Optional[os.stat_result] = None
) -> None:
    if os.name == "nt":
        if not _is_windows_null_path(path):
            raise OSError(f"Output path is not {os.devnull}: {path}")
    elif os.name == "posix":
        if devnull_st is None:
            devnull_st = _get_posix_devnull_stat()
        if devnull_st is None:
            raise OSError(f"Unable to verify null device {os.devnull}")
    else:
        raise OSError(f"Output path must be a regular file: {path}")

    # Open without O_CREAT/O_TRUNC and with O_NOFOLLOW|O_NONBLOCK|O_NOCTTY so a raced symlink, regular file, FIFO, or TTY fails closed.
    nonblock_flag = getattr(os, "O_NONBLOCK", 0)
    open_flags = (
        os.O_WRONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | nonblock_flag
        | getattr(os, "O_NOCTTY", 0)
    )
    fd = os.open(path, open_flags)
    try:
        fd_st = os.fstat(fd)
        is_valid_null = (
            _is_null_device_stat(fd_st, devnull_st)
            if os.name == "posix"
            else stat.S_ISCHR(fd_st.st_mode)
        )
        if not is_valid_null:
            raise OSError(f"Output path is not {os.devnull}: {path}")
        if nonblock_flag and hasattr(os, "set_blocking"):
            os.set_blocking(fd, True)
    except BaseException:
        os.close(fd)
        raise
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(cleaned)
        f.write("\n")


def _write_output_file(path: str, cleaned: str) -> None:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        st = None

    if st is not None and not stat.S_ISREG(st.st_mode):
        if stat.S_ISCHR(st.st_mode):
            if os.name == "posix":
                devnull_st = _get_posix_devnull_stat()
                if _is_null_device_stat(st, devnull_st):
                    _write_null_device(path, cleaned, devnull_st=devnull_st)
                    return
            elif os.name == "nt" and _is_windows_null_path(path):
                _write_null_device(path, cleaned)
                return
        raise OSError(f"Output path must be a regular file or {os.devnull}: {path}")

    parent_dir = os.path.dirname(os.path.abspath(path))
    tmp_path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent_dir,
            prefix=".clean_transcript_",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_path = tf.name
            tf.write(cleaned)
            tf.write("\n")
        os.replace(tmp_path, path)
    except BaseException:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)
        raise


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Clean and normalize meeting transcripts.")
    parser.add_argument("input_file", help="Path to raw transcript file (.txt, .vtt, .srt)")
    parser.add_argument("--output", "-o", help="Path to write cleaned transcript", default=None)
    args = parser.parse_args()

    if args.output is not None and not args.output.strip():
        _fail("Error writing output: --output path must be non-empty")

    content = _read_input_file(args.input_file, _resolve_max_input_bytes())
    cleaned = clean_transcript(content)

    if args.output is None:
        print(cleaned)
        return

    try:
        _write_output_file(args.output, cleaned)
    except OSError as exc:
        _fail(f"Error writing to {args.output}: {exc}")
    print(f"Cleaned transcript written to {args.output}")


if __name__ == "__main__":
    main()
