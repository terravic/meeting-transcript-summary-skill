#!/usr/bin/env python3
"""Automated smoke, security, and accessibility verification suite."""

from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import clean_transcript  # noqa: E402


class _BodyAttrCollector(HTMLParser):
    """Extracts body attributes and non-script HTML tags from dumped DOM."""

    def __init__(self):
        super().__init__()
        self.body_attrs = {}
        self.in_script = False
        self.non_script_tags = set()

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.in_script = True
            return
        if self.in_script:
            return
        self.non_script_tags.add(tag)
        if tag == "body":
            self.body_attrs = dict(attrs)

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False


_VOID_HTML_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})

_THEME_PROBE_JS = textwrap.dedent("""
    const btnLight = document.getElementById('themeBtnLight');
    const btnDark = document.getElementById('themeBtnDark');
    const btnSystem = document.getElementById('themeBtnSystem');
    const getPressed = () => [btnLight, btnDark, btnSystem].map(b => b.getAttribute('aria-pressed')).join(',');
    const getGridStroke = () => document.querySelector('#chart-grid-pattern path')?.getAttribute('stroke') || '';
    document.body.setAttribute('data-theme-selector-text', (document.getElementById('themeSelector').textContent || '').trim());
    document.body.setAttribute('data-theme-init-pref', document.documentElement.getAttribute('data-theme-pref') || '');
    document.body.setAttribute('data-theme-init-pressed', getPressed());
    btnLight.click();
    document.body.setAttribute('data-theme-after-light', document.documentElement.getAttribute('data-theme') || '');
    document.body.setAttribute('data-theme-light-pressed', getPressed());
    document.body.setAttribute('data-grid-stroke-light', getGridStroke());
    btnDark.click();
    document.body.setAttribute('data-theme-after-dark', document.documentElement.getAttribute('data-theme') || '');
    document.body.setAttribute('data-theme-dark-pressed', getPressed());
    document.body.setAttribute('data-grid-stroke-dark', getGridStroke());
    btnSystem.click();
    document.body.setAttribute('data-theme-after-system-pref', document.documentElement.getAttribute('data-theme-pref') || '');
    if (systemThemeQuery && typeof MediaQueryListEvent === 'function') {
      systemThemeQuery.dispatchEvent(new MediaQueryListEvent('change', { matches: true, media: '(prefers-color-scheme: dark)' }));
      document.body.setAttribute('data-theme-sys-dark', document.documentElement.getAttribute('data-theme') || '');
      systemThemeQuery.dispatchEvent(new MediaQueryListEvent('change', { matches: false, media: '(prefers-color-scheme: dark)' }));
      document.body.setAttribute('data-theme-sys-light', document.documentElement.getAttribute('data-theme') || '');
    }
""").strip()


class _ThemeSelectorParser(HTMLParser):
    """Extracts #themeSelector button metadata and visible text."""

    def __init__(self):
        super().__init__()
        self.depth = 0
        self.in_selector = False
        self.found_selector = False
        self.selector_attrs = {}
        self.buttons = []
        self.current_btn = None
        self.visible_text = []

    def handle_starttag(self, tag, attrs):
        attr_map = dict(attrs)
        if not self.in_selector:
            if attr_map.get("id") == "themeSelector":
                self.in_selector = True
                self.found_selector = True
                self.selector_attrs = attr_map
                self.depth = 1
            return
        if tag not in _VOID_HTML_TAGS:
            self.depth += 1
        if tag == "button":
            self.current_btn = {
                "attrs": attr_map,
                "svg_count": 0,
                "svg_aria_hidden": [],
            }
            self.buttons.append(self.current_btn)
        elif tag == "svg" and self.current_btn is not None:
            self.current_btn["svg_count"] += 1
            self.current_btn["svg_aria_hidden"].append(attr_map.get("aria-hidden"))

    def handle_endtag(self, tag):
        if not self.in_selector:
            return
        if tag == "button" and self.current_btn is not None:
            self.current_btn = None
        if tag not in _VOID_HTML_TAGS:
            self.depth -= 1
            if self.depth == 0:
                self.in_selector = False

    def handle_data(self, data):
        if not self.in_selector:
            return
        stripped = data.strip()
        if stripped:
            self.visible_text.append(stripped)


def _strip_script_blocks(html_text: str) -> str:
    return re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", html_text, flags=re.IGNORECASE)


def _find_chrome_bin():
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome", "chrome.exe"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _safe_inline_json(obj) -> str:
    return (
        json.dumps(obj)
        .replace("<", "\\u003c")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _clean_cli_env(**overrides) -> dict:
    env = {k: v for k, v in os.environ.items() if k.upper() != "CLEAN_TRANSCRIPT_MAX_BYTES"}
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(overrides)
    return env


def _collect_body_attrs(dom_html: str) -> _BodyAttrCollector:
    collector = _BodyAttrCollector()
    collector.feed(dom_html)
    return collector


def _dump_dom(chrome_bin: str, html_path: Path) -> str:
    chrome_env = {
        k: v
        for k, v in os.environ.items()
        if k.lower() not in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
    }
    with tempfile.TemporaryDirectory(prefix="mts_chrome_", ignore_cleanup_errors=True) as profile_dir:
        # Isolate POSIX home/XDG dirs per run so parallel headless Chromium instances never contend on ~/.config or ~/Downloads.
        if os.name == "posix":
            chrome_env["HOME"] = profile_dir
            chrome_env["XDG_CONFIG_HOME"] = profile_dir
            chrome_env["XDG_CACHE_HOME"] = profile_dir
        return subprocess.check_output(
            [
                chrome_bin,
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--no-proxy-server",
                "--no-first-run",
                "--disable-extensions",
                "--disable-background-networking",
                f"--user-data-dir={profile_dir}",
                "--dump-dom",
                html_path.as_uri(),
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=chrome_env,
            timeout=30,
        )


class TestCleanTranscript(unittest.TestCase):
    def test_vtt_cleaning_and_consolidation(self):
        raw_vtt = (
            "WEBVTT\n"
            "Kind: captions\n"
            "Language: en\n\n"
            "STYLE\n"
            "::cue {\n"
            "  color: white;\n"
            "}\n\n"
            "NOTE\n"
            "This is a multi-line comment\n"
            "that must be stripped.\n\n"
            "REGION\n"
            "id:r1\n"
            "width:40%\n\n"
            "1\n"
            "00:00:01.000 --> 00:00:04.500\n"
            "<v Jane Doe>Welcome everyone.</v>\n\n"
            "2\n"
            "00:00:05.000 --> 00:00:08.000\n"
            "Jane Doe: Today we review Q3 goals.\n\n"
            "3\n"
            "00:00:09.000 --> 00:00:12.000\n"
            "<v.loud John Smith>Latency dropped to 14ms.</v>\n\n"
            "4\n"
            "00:00:13.000 --> 00:00:15.000\n"
            "John Smith: Throughput reached 65k QPS.\n"
        )
        cleaned = clean_transcript.clean_transcript(raw_vtt)
        for forbidden in ("WEBVTT", "Kind:", "Language:", "::cue", "multi-line comment", "REGION", "id:r1", "-->", "<v", "</v>"):
            self.assertNotIn(forbidden, cleaned)
        self.assertIn("Jane Doe: Welcome everyone. Today we review Q3 goals.", cleaned)
        self.assertIn("John Smith: Latency dropped to 14ms. Throughput reached 65k QPS.", cleaned)
        self.assertEqual(clean_transcript.clean_transcript(cleaned), cleaned)

    def test_vtt_non_numeric_cue_ids_and_voice_edge_cases(self):
        uuid_vtt = (
            "WEBVTT\n\n"
            "e3b0c442-98fc-1c14-9afb-f4c8996fb924/12-0\n"
            "00:00:01.000 --> 00:00:04.000\n"
            "<v Jane Doe>First cue.</v>\n\n"
            "cue-alpha\n"
            "00:00:05.000 --> 00:00:08.000\n"
            "<v   >Unattributed line.</v>\n"
        )
        cleaned_uuid = clean_transcript.clean_transcript(uuid_vtt)
        self.assertNotIn("e3b0c442", cleaned_uuid)
        self.assertNotIn("cue-alpha", cleaned_uuid)
        self.assertEqual(cleaned_uuid, "Jane Doe: First cue. Unattributed line.")

        headerless_vtt = (
            "00:00:01.000 --> 00:00:04.000\n"
            "<v Jane Doe>First part.\n"
            "Second part.</v>\n\n"
            "Jane Doe 00:05:\n"
            "Third part.\n"
        )
        cleaned_headerless = clean_transcript.clean_transcript(headerless_vtt)
        self.assertNotIn("</v>", cleaned_headerless)
        self.assertEqual(cleaned_headerless, "Jane Doe: First part. Second part. Third part.")

    def test_srt_cleaning(self):
        raw_srt = (
            "1\n"
            "00:00:01,000 --> 00:00:04,500\n"
            "Alice: First point.\n\n"
            "2\n"
            "00:00:05,000 --> 00:00:09,000\n"
            "Bob: Second point.\n"
        )
        cleaned = clean_transcript.clean_transcript(raw_srt)
        self.assertNotIn("00:00:01,000", cleaned)
        self.assertIn("Alice: First point.", cleaned)
        self.assertIn("Bob: Second point.", cleaned)

    def test_utf8_bom_stripping(self):
        raw_bom_vtt = (
            "\ufeffWEBVTT\n\n"
            "1\n"
            "00:00:01.000 --> 00:00:02.000\n"
            "Alice: First.\n\n"
            "2\n"
            "00:00:03.000 --> 00:00:04.000\n"
            "Alice: Second.\n"
        )
        cleaned = clean_transcript.clean_transcript(raw_bom_vtt)
        self.assertEqual(cleaned, "Alice: First. Second.")

    def test_spoken_lines_and_documented_formats_idempotent(self):
        # Spoken dialogue lines starting with NOTE/STYLE/numbers and pathological lines must stay fast & intact.
        unclosed_voice_tag = "<v" + " " * 20_000 + "a"
        self.assertIsNone(clean_transcript._VTT_VOICE_TAG_RE.match(unclosed_voice_tag))
        spoken_plain = (
            "NOTES on Q3 rollout are finalized.\n"
            "STYLE guide must be followed.\n"
            "42\n"
            "²\n"
            "Let's meet at 10:00\n"
            "<v" + ".cls" * 40 + " malformed\n"
            + unclosed_voice_tag + "\n"
            "a" + " " * 2000 + "b\n"
        )
        cleaned_spoken = clean_transcript.clean_transcript(spoken_plain)
        self.assertIn("NOTES on Q3 rollout are finalized.", cleaned_spoken)
        self.assertIn("STYLE guide must be followed.", cleaned_spoken)
        self.assertIn("42", cleaned_spoken)
        self.assertIn("²", cleaned_spoken)
        self.assertIn("Let's meet at 10:00", cleaned_spoken)
        self.assertIn(unclosed_voice_tag, cleaned_spoken)
        self.assertEqual(clean_transcript.clean_transcript(cleaned_spoken), cleaned_spoken)

        format_cases = [
            (
                "format_1_1_separate_clock_line",
                (
                    "Jane Doe\n"
                    "10:02 AM\n"
                    "Let's review the architectural migration plan for Q3.\n\n"
                    "John Smith\n"
                    "10:03 AM\n"
                    "I prepared the latency benchmarks.\n"
                ),
                "Jane Doe: Let's review the architectural migration plan for Q3.\n\n"
                "John Smith: I prepared the latency benchmarks.",
            ),
            (
                "format_1_4_segmented_timestamp",
                (
                    "0:0:1.0 -> 0:0:4.0\n"
                    "Jane Doe\n"
                    "We need to finalize the Q3 infrastructure budget.\n\n"
                    "0:0:5.0 -> 0:0:11.0\n"
                    "Alex Johnson\n"
                    "The primary cost driver is multi-region replication.\n"
                ),
                "Jane Doe: We need to finalize the Q3 infrastructure budget.\n\n"
                "Alex Johnson: The primary cost driver is multi-region replication.",
            ),
            (
                "format_1_5_inline_timestamp_diarized",
                (
                    "Jane Doe 00:00\n"
                    "Let's walk through the schema evolution strategy.\n\n"
                    "John Smith 00:45\n"
                    "We are proposing Protocol Buffers over JSON Schema.\n"
                ),
                "Jane Doe: Let's walk through the schema evolution strategy.\n\n"
                "John Smith: We are proposing Protocol Buffers over JSON Schema.",
            ),
            (
                "unicode_and_role_speakers",
                (
                    "José García: First point.\n"
                    "José García: Second point.\n"
                    "Dr. O'Connor: Confirmed.\n"
                    "Sarah Lin (Architect): Approved.\n"
                    "Maya Patel (9:02 AM): Ready for staging.\n"
                ),
                "José García: First point. Second point.\n\n"
                "Dr. O'Connor: Confirmed.\n\n"
                "Sarah Lin (Architect): Approved.\n\n"
                "Maya Patel: Ready for staging.",
            ),
        ]
        for label, raw_input, expected in format_cases:
            with self.subTest(format=label):
                cleaned = clean_transcript.clean_transcript(raw_input)
                self.assertEqual(cleaned, expected)
                self.assertEqual(clean_transcript.clean_transcript(cleaned), cleaned)

    def test_vtt_srt_boundary_paths_and_helpers(self):
        boundary_cases = [
            ("empty", "", ""),
            ("whitespace_only", "   \n\t\n  ", ""),
            ("bom_whitespace_only", "\ufeff   \n", ""),
            ("header_only_vtt", "WEBVTT\n", ""),
            ("header_metadata_only_vtt", "WEBVTT\nKind: captions\n", ""),
            (
                "vtt_header_without_blank_line_timestamp",
                "WEBVTT\nKind: captions\n00:00:01.000 --> 00:00:02.000\nAlice: Hi.\n",
                "Alice: Hi.",
            ),
            (
                "vtt_header_without_blank_line_index_and_timestamp",
                "WEBVTT\nKind: captions\n1\n00:00:01.000 --> 00:00:02.000\nAlice: Hi.\n",
                "Alice: Hi.",
            ),
            (
                "eof_vtt_cue_id_and_timestamp",
                (
                    "WEBVTT\n\n"
                    "1\n00:00:01.000 --> 00:00:02.000\nAlice: Done.\n\n"
                    "cue-eof\n00:00:03.000 --> 00:00:04.000\n"
                ),
                "Alice: Done.",
            ),
            (
                "eof_srt_numeric_index_and_timestamp",
                (
                    "1\n00:00:01,000 --> 00:00:02,000\nAlice: Done.\n\n"
                    "2\n00:00:03,000 --> 00:00:04,000\n"
                ),
                "Alice: Done.",
            ),
            (
                "eof_bare_speaker_and_clock",
                "Alice\n10:02 AM\nHello.\n\nBob\n10:03 AM\n",
                "Alice: Hello.",
            ),
        ]
        for label, raw_input, expected in boundary_cases:
            with self.subTest(boundary=label):
                self.assertEqual(clean_transcript.clean_transcript(raw_input), expected)

        self.assertEqual(
            clean_transcript.clean_vtt_srt("Alice\n10:02 AM\nHello.\n\nBob\n10:03 AM\n"),
            "Alice:\nHello.\nBob:",
        )

        # Direct helper boundary checks: empty line safety and numeric non-cue fast-exit.
        self.assertIsNone(
            clean_transcript._match_cue_boundary(
                "", "00:00:01.000 --> 00:00:02.000", allow_vtt_cue_id=True
            )
        )
        self.assertIsNone(
            clean_transcript._match_cue_boundary("", "hello", allow_vtt_cue_id=False)
        )
        self.assertIsNone(
            clean_transcript._match_cue_boundary("42", "hello", allow_vtt_cue_id=False)
        )

        # Fallback pairwise helper preserves Python <3.10 lookahead and skip semantics.
        self.assertEqual(list(clean_transcript._pairwise_fallback([])), [])
        self.assertEqual(list(clean_transcript._pairwise_fallback(["only"])), [])
        pairs = clean_transcript._pairwise_fallback(["a", "b", "c", "d"])
        self.assertEqual(next(pairs), ("a", "b"))
        self.assertEqual(next(pairs, None), ("b", "c"))
        self.assertEqual(next(pairs), ("c", "d"))
        self.assertIsNone(next(pairs, None))

    @staticmethod
    def _run_clean_cli(*args, env=None, timeout=30, check=False):
        script_path = str(REPO_ROOT / "scripts" / "clean_transcript.py")
        return subprocess.run(
            [sys.executable, script_path, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=_clean_cli_env() if env is None else env,
            timeout=timeout,
            check=check,
        )

    def test_cli_stdout_and_output_file(self):
        sample_in = str(REPO_ROOT / "examples" / "sample_meeting_transcript.txt")
        proc = self._run_clean_cli(sample_in, check=True)
        self.assertIn("Sarah Lin:", proc.stdout)
        self.assertNotIn("[00:00:02]", proc.stdout)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "cleaned.txt"
            self._run_clean_cli(sample_in, "--output", str(out_path), check=True)
            self.assertIn("Marcus Vance:", out_path.read_text(encoding="utf-8"))
            self.assertEqual([p.name for p in Path(tmpdir).iterdir()], ["cleaned.txt"])

            # In-place atomic write (--output == input_file) succeeds and leaves no temp files behind.
            inplace_path = Path(tmpdir) / "inplace.vtt"
            inplace_path.write_text("WEBVTT\n\n1\n00:00:01.000 --> 00:00:02.000\nAlice: Done.\n", encoding="utf-8")
            self._run_clean_cli(str(inplace_path), "--output", str(inplace_path), check=True)
            self.assertEqual(inplace_path.read_text(encoding="utf-8"), "Alice: Done.\n")
            self.assertEqual(sorted(p.name for p in Path(tmpdir).iterdir()), ["cleaned.txt", "inplace.vtt"])

            # Explicit empty/whitespace --output must fail closed before reading input and never dump to stdout.
            missing_in = str(Path(tmpdir) / "does_not_exist.txt")
            for bad_output in ("", "   "):
                with self.subTest(bad_output=bad_output):
                    bad_out_proc = self._run_clean_cli(missing_in, "--output", bad_output)
                    self.assertNotEqual(bad_out_proc.returncode, 0)
                    self.assertEqual(bad_out_proc.stdout, "")
                    self.assertIn("--output", bad_out_proc.stderr)

    def test_cli_size_and_env_limits(self):
        sample_in = str(REPO_ROOT / "examples" / "sample_meeting_transcript.txt")

        with tempfile.TemporaryDirectory() as tmpdir:
            # Exact size boundary (len == max_bytes passes; len == max_bytes + 1 fails) + chunked huge limit.
            small_path = Path(tmpdir) / "small.txt"
            small_payload = "José García: Latency ✓\n".encode("utf-8")
            small_path.write_bytes(small_payload)

            self.assertEqual(
                clean_transcript._read_input_file(str(small_path), sys.maxsize - 1),
                "José García: Latency ✓\n",
            )

            exact_proc = self._run_clean_cli(
                str(small_path),
                env=_clean_cli_env(CLEAN_TRANSCRIPT_MAX_BYTES=str(len(small_payload))),
            )
            self.assertEqual(exact_proc.returncode, 0)
            self.assertIn("José García: Latency ✓", exact_proc.stdout)

            over_proc = self._run_clean_cli(
                str(small_path),
                env=_clean_cli_env(CLEAN_TRANSCRIPT_MAX_BYTES=str(len(small_payload) - 1)),
            )
            self.assertNotEqual(over_proc.returncode, 0)
            self.assertIn("exceeds limit", over_proc.stderr)

        rejected = self._run_clean_cli(
            sample_in,
            env=_clean_cli_env(CLEAN_TRANSCRIPT_MAX_BYTES="128"),
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("exceeds limit", rejected.stderr)

        bad_limits = ("", "   ", "0", "-1", "10MB", "²", str(sys.maxsize - 1), str(sys.maxsize), "1000000000000")
        with ThreadPoolExecutor(max_workers=min(len(bad_limits), os.cpu_count() or 4)) as pool:
            futures = {
                limit: pool.submit(
                    self._run_clean_cli,
                    sample_in,
                    env=_clean_cli_env(CLEAN_TRANSCRIPT_MAX_BYTES=limit),
                )
                for limit in bad_limits
            }
            for bad_limit, fut in futures.items():
                with self.subTest(bad_limit=bad_limit):
                    bad_proc = fut.result()
                    self.assertNotEqual(bad_proc.returncode, 0)
                    self.assertIn("CLEAN_TRANSCRIPT_MAX_BYTES", bad_proc.stderr)

    def test_cli_cp1252_encoding_and_special_files(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            small_path = Path(tmpdir) / "small.txt"
            small_path.write_bytes("José García: Latency ✓\n".encode("utf-8"))

            # Simulated Windows cp1252 stdio must reconfigure to UTF-8 and never crash with UnicodeEncodeError.
            cp1252_env = _clean_cli_env(PYTHONIOENCODING="cp1252", PYTHONUTF8="0")
            cp1252_proc = self._run_clean_cli(str(small_path), env=cp1252_env)
            self.assertEqual(cp1252_proc.returncode, 0, cp1252_proc.stderr)
            self.assertIn("José García: Latency ✓", cp1252_proc.stdout)

            cp1252_err = self._run_clean_cli(
                str(small_path),
                env=dict(cp1252_env, CLEAN_TRANSCRIPT_MAX_BYTES="²"),
            )
            self.assertNotEqual(cp1252_err.returncode, 0)
            self.assertIn("CLEAN_TRANSCRIPT_MAX_BYTES", cp1252_err.stderr)

            missing = self._run_clean_cli(str(Path(tmpdir) / "nonexistent.txt"))
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn("Error reading", missing.stderr)

            devnull_proc = self._run_clean_cli(str(small_path), "--output", os.devnull)
            self.assertEqual(devnull_proc.returncode, 0, devnull_proc.stderr)

            dir_out_proc = self._run_clean_cli(str(small_path), "--output", tmpdir)
            self.assertNotEqual(dir_out_proc.returncode, 0)
            self.assertIn("Error writing", dir_out_proc.stderr)

            if os.name == "posix" and Path("/dev/zero").exists():
                devzero_proc = self._run_clean_cli(str(small_path), "--output", "/dev/zero")
                self.assertNotEqual(devzero_proc.returncode, 0)
                self.assertIn("Error writing", devzero_proc.stderr)

            if hasattr(os, "symlink"):
                target_file = Path(tmpdir) / "target.txt"
                target_file.write_text("original\n", encoding="utf-8")
                existing_link = Path(tmpdir) / "existing_link.txt"
                try:
                    os.symlink(target_file, existing_link)
                except NotImplementedError:
                    existing_link = None
                except OSError as exc:
                    if getattr(exc, "winerror", None) != 1314:
                        raise
                    existing_link = None

                if existing_link is not None:
                    existing_link_proc = self._run_clean_cli(
                        str(small_path), "--output", str(existing_link)
                    )
                    self.assertNotEqual(existing_link_proc.returncode, 0)
                    self.assertIn("Error writing", existing_link_proc.stderr)
                    self.assertEqual(target_file.read_text(encoding="utf-8"), "original\n")

                    dangling_target = Path(tmpdir) / "dangling_target.txt"
                    dangling_link = Path(tmpdir) / "dangling_link.txt"
                    os.symlink(dangling_target, dangling_link)
                    dangling_link_proc = self._run_clean_cli(
                        str(small_path), "--output", str(dangling_link)
                    )
                    self.assertNotEqual(dangling_link_proc.returncode, 0)
                    self.assertIn("Error writing", dangling_link_proc.stderr)
                    self.assertFalse(dangling_target.exists())

            if hasattr(os, "mkfifo"):
                fifo_path = Path(tmpdir) / "pipe.vtt"
                os.mkfifo(fifo_path)
                fifo_proc = self._run_clean_cli(str(fifo_path), timeout=5)
                self.assertNotEqual(fifo_proc.returncode, 0)
                self.assertIn("not a regular file", fifo_proc.stderr)

                fifo_out_proc = self._run_clean_cli(
                    str(small_path), "--output", str(fifo_path), timeout=5
                )
                self.assertNotEqual(fifo_out_proc.returncode, 0)
                self.assertIn("Error writing", fifo_out_proc.stderr)

    def test_write_null_device_toctou_invariants(self):
        # Happy path: os.devnull succeeds cleanly.
        clean_transcript._write_null_device(os.devnull, "Alice: Hello.")

        with tempfile.TemporaryDirectory() as tmpdir:
            # Regular file must fail closed without truncating existing contents and close fd on POSIX.
            reg_file = Path(tmpdir) / "regular.txt"
            reg_file.write_text("keep intact\n", encoding="utf-8")
            with mock.patch.object(os, "close", wraps=os.close) as close_spy:
                with self.assertRaises(OSError):
                    clean_transcript._write_null_device(str(reg_file), "overwritten")
            self.assertEqual(reg_file.read_text(encoding="utf-8"), "keep intact\n")
            if os.name == "posix":
                close_spy.assert_called_once()

            # Symlinks (both to regular files and to os.devnull) must fail closed via O_NOFOLLOW / path check.
            if hasattr(os, "symlink"):
                reg_link = Path(tmpdir) / "reg_link.txt"
                try:
                    os.symlink(reg_file, reg_link)
                except NotImplementedError:
                    reg_link = None
                except OSError as exc:
                    if getattr(exc, "winerror", None) != 1314:
                        raise
                    reg_link = None

                if reg_link is not None:
                    with self.assertRaises(OSError):
                        clean_transcript._write_null_device(str(reg_link), "overwritten")
                    self.assertEqual(reg_file.read_text(encoding="utf-8"), "keep intact\n")

                    devnull_link = Path(tmpdir) / "devnull_link"
                    os.symlink(os.devnull, devnull_link)
                    with self.assertRaises(OSError):
                        clean_transcript._write_null_device(str(devnull_link), "payload")

            # POSIX FIFO must fail closed without hanging both with no reader (ENXIO) and with an active reader (fstat).
            if hasattr(os, "mkfifo"):
                fifo_path = Path(tmpdir) / "out.fifo"
                os.mkfifo(fifo_path)
                with self.assertRaises(OSError):
                    clean_transcript._write_null_device(str(fifo_path), "payload")

                reader_fd = os.open(fifo_path, os.O_RDONLY | os.O_NONBLOCK)
                try:
                    with mock.patch.object(os, "close", wraps=os.close) as fifo_close_spy:
                        with self.assertRaises(OSError):
                            clean_transcript._write_null_device(str(fifo_path), "payload")
                    fifo_close_spy.assert_called_once()
                finally:
                    os.close(reader_fd)

            # Non-null POSIX character devices (e.g., PTY slave) must be rejected before os.open() and inside fstat().
            if os.name == "posix":
                import pty

                try:
                    master_fd, slave_fd = pty.openpty()
                except OSError:
                    master_fd = slave_fd = None
                if master_fd is not None and slave_fd is not None:
                    try:
                        slave_path = os.ttyname(slave_fd)
                        with mock.patch.object(os, "open", wraps=os.open) as open_spy:
                            with self.assertRaises(OSError):
                                clean_transcript._write_output_file(slave_path, "payload")
                        open_spy.assert_not_called()

                        with mock.patch.object(os, "close", wraps=os.close) as pty_close_spy:
                            with self.assertRaises(OSError):
                                clean_transcript._write_null_device(slave_path, "payload")
                        pty_close_spy.assert_called_once()
                    finally:
                        os.close(slave_fd)
                        os.close(master_fd)


def _fold_block_lines(lines: list[str]) -> str:
    paragraphs = []
    current_paragraph = []
    for line in lines:
        if line != "":
            current_paragraph.append(line.strip())
            continue
        if current_paragraph:
            paragraphs.append(" ".join(current_paragraph))
            current_paragraph = []
        paragraphs.append("")
    if current_paragraph:
        paragraphs.append(" ".join(current_paragraph))
    return "\n".join(paragraphs)


def _parse_block_scalar(lines: list[str], start_idx: int, indicator: str) -> tuple[str, int]:
    block_lines = []
    idx = start_idx
    while idx < len(lines) and (lines[idx].startswith((" ", "\t")) or not lines[idx].strip()):
        block_lines.append(lines[idx])
        idx += 1

    dedented_lines = textwrap.dedent("\n".join(block_lines)).splitlines()
    joined = _fold_block_lines(dedented_lines) if indicator.startswith(">") else "\n".join(dedented_lines)
    if indicator.endswith("-"):
        return joined.rstrip("\n"), idx
    return (joined.rstrip("\n") + "\n") if joined else "", idx


def parse_simple_frontmatter(frontmatter_raw: str) -> dict:
    """Minimal zero-dependency YAML frontmatter parser for scalar string fields."""
    fields = {}
    lines = frontmatter_raw.splitlines()
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        if not line.strip() or line.lstrip().startswith("#"):
            idx += 1
            continue

        match = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if not match:
            raise ValueError(f"Invalid top-level YAML frontmatter line: {line!r}")

        key, raw_val = match.group(1), match.group(2).strip()
        if raw_val in (">-", ">", "|-", "|"):
            fields[key], idx = _parse_block_scalar(lines, idx + 1, raw_val)
            continue

        if len(raw_val) >= 2 and raw_val[0] == raw_val[-1] and raw_val[0] in ('"', "'"):
            raw_val = raw_val[1:-1]
        fields[key] = raw_val
        idx += 1
    return fields


class TestSkillAndDashboardContracts(unittest.TestCase):
    HTML_FILES = [
        "dashboard.html",
        "templates/meeting_dashboard_template.html",
        "templates/presentation_dashboard_template.html",
        "examples/sample_meeting_dashboard.html",
        "examples/sample_presentation_dashboard.html",
    ]

    def test_skill_frontmatter_and_sections(self):
        content = (REPO_ROOT / "SKILL.md").read_text(encoding="utf-8")

        self.assertLessEqual(len(content), 500_000, "SKILL.md exceeds 500,000-character limit")
        fm_match = re.match(r"^---\n(.*?)\n---\n", content, flags=re.DOTALL)
        self.assertIsNotNone(fm_match, "SKILL.md must start with a valid YAML frontmatter block")

        frontmatter_raw = fm_match.group(1)
        fields = parse_simple_frontmatter(frontmatter_raw)

        name = fields.get("name", "")
        self.assertEqual(name, "meeting-transcript-summary")
        self.assertLessEqual(len(name), 64)
        self.assertRegex(name, r"^[a-z0-9]+(-[a-z0-9]+)*$")

        description = fields.get("description", "")
        self.assertGreater(len(description), 0, "SKILL.md description must be non-empty")
        self.assertLessEqual(
            len(description),
            1024,
            f"SKILL.md description is {len(description)} chars (must be <= 1,024)",
        )
        self.assertLessEqual(
            len(frontmatter_raw),
            1024,
            f"Raw YAML frontmatter is {len(frontmatter_raw)} chars (keep <= 1,024 for strict parsers)",
        )

        self.assertIn("## 1. Executive Summary", content)
        self.assertIn("## 2. Detailed Discussion Record and Action Items", content)
        self.assertIn("Accolades for [Name]", content)
        self.assertIn("## Chronological Presentation Summary", content)

    def test_frontmatter_parser_folded_and_limit_guard(self):
        folded = "name: test-skill\ndescription: >-\n  First line of\n  folded text.\n"
        parsed = parse_simple_frontmatter(folded)
        self.assertEqual(parsed["name"], "test-skill")
        self.assertEqual(parsed["description"], "First line of folded text.")

    def _assert_theme_selector_markup(self, html: str, rel: str):
        selector_parser = _ThemeSelectorParser()
        selector_parser.feed(_strip_script_blocks(html))
        self.assertTrue(selector_parser.found_selector, f"Missing #themeSelector in {rel}")
        self.assertEqual(selector_parser.depth, 0, f"Unbalanced tags inside #themeSelector in {rel}")
        self.assertEqual(selector_parser.selector_attrs.get("role"), "group")
        self.assertEqual(selector_parser.selector_attrs.get("aria-label"), "Color theme")
        self.assertEqual(selector_parser.visible_text, [], f"Theme selector must have zero visible text in {rel}")
        self.assertEqual(
            [b["attrs"].get("id") for b in selector_parser.buttons],
            ["themeBtnLight", "themeBtnDark", "themeBtnSystem"],
        )
        self.assertEqual(
            [b["attrs"].get("data-theme") for b in selector_parser.buttons],
            ["light", "dark", "system"],
        )
        for btn in selector_parser.buttons:
            self.assertNotIn("onclick", btn["attrs"])
            self.assertEqual(btn["svg_count"], 1)
            self.assertEqual(btn["svg_aria_hidden"], ["true"])
            self.assertTrue(btn["attrs"].get("aria-label"))
            self.assertTrue(btn["attrs"].get("title"))
            self.assertIn("aria-pressed", btn["attrs"])

    def test_html_security_and_wcag_contracts(self):
        raw_by_rel = {}
        html_by_rel = {}
        for rel in self.HTML_FILES:
            with self.subTest(file=rel):
                full = REPO_ROOT / rel
                self.assertTrue(full.is_file(), f"Missing {rel}")
                raw = full.read_bytes()
                html = raw.decode("utf-8")
                raw_by_rel[rel] = raw
                html_by_rel[rel] = html

                self.assertIn("<!DOCTYPE html>", html)
                self.assertIn('http-equiv="Content-Security-Policy"', html)
                self.assertIn("connect-src 'none'", html)
                self.assertIn("font-src 'none'", html)
                self.assertIn("function escapeHtml(", html)
                self.assertIn("function sanitizeHexColor(", html)
                self.assertIn("function sanitizeCsvCell(", html)
                self.assertIn("function sanitizeMdCell(", html)
                self.assertIn("function exportTextArtifact(", html)
                self.assertIn("\\u003c", html)
                self.assertIn(".replace(/\\r\\n|\\r|\\n/g, ' ')", html)
                self.assertIn(".replace(/\\\\/g, '\\\\\\\\')", html)
                self.assertNotIn("DM Sans", html)
                self.assertNotIn("fonts.googleapis.com", html)
                self.assertNotIn("fonts.gstatic.com", html)
                self.assertIn('role="tablist"', html)
                self.assertIn('role="tab"', html)
                self.assertIn('role="tabpanel"', html)
                self.assertIn(":focus-visible", html)
                self.assertIn("<footer", html)
                self.assertEqual(len(re.findall(r"<h1\b", html)), 1, f"Expected single h1 in {rel}")
                self.assertEqual(
                    len(re.findall(r"<script\b", html, flags=re.IGNORECASE)),
                    len(re.findall(r"</script\s*>", html, flags=re.IGNORECASE)),
                    f"Unbalanced <script> tags in {rel}",
                )
                self.assertNotIn("theme-toggle-btn", html)
                self.assertNotIn("toggleTheme(", html)
                self.assertIn("prefers-color-scheme: dark", html)
                styles = "\n".join(re.findall(r"<style\b[^>]*>([\s\S]*?)</style>", html, flags=re.IGNORECASE))
                self.assertIsNone(
                    re.search(r'(?<!:root)\[data-theme="(?:light|dark)"\]', styles),
                    f"Unscoped [data-theme=...] CSS selector found in {rel}",
                )
                self._assert_theme_selector_markup(html, rel)

        self.assertEqual(
            raw_by_rel["dashboard.html"],
            raw_by_rel["examples/sample_meeting_dashboard.html"],
            "dashboard.html and examples/sample_meeting_dashboard.html must stay synchronized",
        )

        # Verify Executive Summary word budget (<= 120 words) and default omission of Accolades.
        summary_md = (REPO_ROOT / "examples" / "sample_output_summary.md").read_text(encoding="utf-8")
        exec_summary = summary_md.split("## 1. Executive Summary")[1].split("---")[0]
        self.assertLessEqual(len(re.findall(r"\S+", exec_summary)), 120)
        self.assertIsNone(re.search(r"^##\s+.*Accolades", summary_md, flags=re.MULTILINE))

        # Verify sample dashboard accolades match examples/sample_meeting_transcript.txt verbatim.
        dashboard_html = html_by_rel["dashboard.html"]
        acc_match = re.search(r"accolades:\s*\{[\s\S]*?quotes:\s*\[([\s\S]*?)\]", dashboard_html)
        self.assertIsNotNone(acc_match, "dashboard.html must populate sample accolades")
        sample_quotes = [
            json.loads(raw_quote)
            for raw_quote in re.findall(r'quote:\s*("(?:\\.|[^"\\])*")', acc_match.group(1))
        ]
        self.assertEqual(len(sample_quotes), 2)
        sample_transcript = (REPO_ROOT / "examples" / "sample_meeting_transcript.txt").read_text(encoding="utf-8")
        for quote in sample_quotes:
            self.assertIn(quote, sample_transcript)

    def _append_inline_probe(self, html: str, probe_js: str) -> str:
        parts = html.rsplit("</script>", 1)
        self.assertEqual(len(parts), 2, "Expected at least one </script> closing tag")
        return f"{parts[0]}\n{probe_js}\n</script>{parts[1]}"

    def _inject_dashboard_probe(self, template_path: Path, data_var: str, payload: dict, probe_js: str) -> str:
        local_storage_blocker = (
            "<script>"
            "Object.defineProperty(window, 'localStorage', {"
            "  configurable: true,"
            "  get() { throw new DOMException('Blocked', 'SecurityError'); }"
            "});"
            "</script>"
        )
        raw_html = template_path.read_text(encoding="utf-8")
        self.assertIn("<head>", raw_html, f"Missing <head> in {template_path.name}")
        html = raw_html.replace("<head>", f"<head>\n{local_storage_blocker}", 1)
        injected, repl = re.subn(
            rf"const {data_var} = \{{[\s\S]*?\n    \}};",
            lambda _: f"const {data_var} = {_safe_inline_json(payload)};",
            html,
            count=1,
        )
        self.assertEqual(repl, 1, f"Failed to inject {data_var} into {template_path.name}")
        return self._append_inline_probe(injected, probe_js)

    def _build_adversarial_meeting_html(self) -> str:
        adversarial_meeting = {
            "mode": "meeting",
            "meetingTitle": "<img src=x onerror=\"document.body.dataset.pwned='1'\"></script><script>document.body.dataset.pwned='breakout'</script>",
            "date": "2026-08-14",
            "participants": ["<script>document.body.dataset.pwned='2'</script>"],
            "metrics": {"decisionsCount": 1, "topicsCount": 1, "actionsCount": 1, "targetCutover": "2026-10-03"},
            "executiveSummary": {
                "objective": "Verify escaping",
                "decisions": ["<svg onload=\"document.body.dataset.pwned='3'\">"],
                "impacts": ["Safe impact"],
                "risks": ["Safe risk"],
            },
            "topics": [
                {
                    "id": "topic-1",
                    "title": "<b onmouseover=alert(1)>Topic</b>",
                    "shortTitle": "<img src=x>",
                    "color": "javascript:alert(1)",
                    "context": "<iframe src='https://example.com'></iframe>",
                    "explanation": "Details",
                    "rationale": "Rationale",
                    "conclusion": "Done",
                }
            ],
            "relationships": [
                {"from": "topic-1", "to": "topic-1", "label": "Self"},
            ],
            "actionItems": [
                {
                    "id": "act-1",
                    "description": "=CMD|' /C calc'!A0",
                    "assignee": "<img src=x onerror=alert(1)>",
                    "deadline": "2026-09-01",
                    "deliverable": "@SUM(1+1)",
                }
            ],
        }
        probe_js = (
            "window.addEventListener('DOMContentLoaded', () => {\n"
            + _THEME_PROBE_JS
            + "\n"
            + textwrap.dedent(r"""
              document.body.setAttribute('data-csv-check', sanitizeCsvCell(MEETING_DATA.actionItems[0].description));
              document.body.setAttribute('data-csv-cr', sanitizeCsvCell('a\rb'));
              document.body.setAttribute('data-md-esc', sanitizeMdCell('foo\\|bar\rbaz'));
              const csvBtn = document.getElementById('btn-export-csv');
              exportActionItemsCSV(csvBtn);
              document.body.setAttribute('data-csv-export-status', csvBtn.getAttribute('data-export-status') || '');
              const mdBtn = document.getElementById('btn-export-md');
              exportActionItemsMarkdown(mdBtn);
              document.body.setAttribute('data-md-export-status', mdBtn.getAttribute('data-export-status') || '');
              switchMainTab('graph', document.getElementById('tab-btn-graph'));
              const drawer = document.getElementById('inspector-drawer');
              document.body.setAttribute('data-drawer-init-inert', String(drawer.inert));
              document.body.setAttribute('data-selfloop-edges', String(graphState.links.filter(l => !l.isRadial).length));
              const topicNode = graphState.nodes.find(n => !n.isRoot);
              if (topicNode && topicNode.domG) {
                topicNode.domG.dispatchEvent(new MouseEvent('mousedown', { button: 2, bubbles: true }));
                document.body.setAttribute('data-rclick-dragged', String(Boolean(graphState.draggedNode)));
                document.getElementById('graph-svg').dispatchEvent(new MouseEvent('mousedown', { button: 2, bubbles: true }));
                document.body.setAttribute('data-rclick-panning', String(graphState.isPanning));
                graphState.lastFocusedNodeEl = topicNode.domG;
                selectGraphNode(topicNode);
                document.body.setAttribute('data-drawer-open-inert', String(drawer.inert));
              }
              const graphSearch = document.getElementById('graph-search-input');
              graphSearch.focus();
              filterGraphNodes('Topic');
              filterGraphNodes('___no_match___');
              document.body.setAttribute('data-drawer-nomatch-open', String(drawer.classList.contains('open')));
              document.body.setAttribute('data-drawer-nomatch-inert', String(drawer.inert));
              filterGraphNodes('');
              document.body.setAttribute('data-active-after-clear', document.activeElement ? document.activeElement.id : '');
              const accBtn = document.getElementById('tab-btn-accolades');
              document.body.setAttribute('data-acc-hidden-default', String(accBtn.hidden));
              const discBtn = document.getElementById('tab-btn-discussion');
              discBtn.focus();
              discBtn.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));
              document.body.setAttribute('data-tab-after-arrow', document.activeElement ? document.activeElement.id : '');
              renderAccolades({ targetName: 'Billy', quotes: [] });
              document.body.setAttribute('data-acc-empty-hidden', String(accBtn.hidden));
              document.body.setAttribute('data-acc-empty-text', document.getElementById('accolades-list').textContent.trim());
              switchMainTab('accolades', accBtn);
              renderAccolades(null);
              document.body.setAttribute('data-acc-cleared-tab', document.querySelector('.tab-btn.active')?.id || '');
              renderAccolades({
                targetName: '<img src=x onerror="document.body.dataset.pwned=\'a1\'">',
                quotes: [
                  { speaker: '<script>document.body.dataset.pwned="a2"\u003c/script>', quote: '<svg onload="document.body.dataset.pwned=\'a3\'"> Great job!' },
                  { speaker: null, quote: 'Unattributed verbatim shout-out.' }
                ]
              });
              document.body.setAttribute('data-acc-populated-hidden', String(accBtn.hidden));
              document.body.setAttribute('data-acc-count', document.getElementById('accolades-count-text').textContent);
              document.body.setAttribute('data-acc-figcaptions', String(document.querySelectorAll('#accolades-list figcaption').length));
            });
            """)
        )
        return self._inject_dashboard_probe(
            REPO_ROOT / "templates" / "meeting_dashboard_template.html",
            "MEETING_DATA",
            adversarial_meeting,
            probe_js,
        )

    def _build_adversarial_presentation_html(self) -> str:
        adversarial_pres = {
            "mode": "presentation",
            "presentationTitle": "<img src=x onerror=\"document.body.dataset.pwned='p1'\"></script><script>document.body.dataset.pwned='p-breakout'</script>",
            "date": "2026-09-18",
            "presenters": ["<svg onload=\"document.body.dataset.pwned='p2'\">"],
            "coreTheme": "<iframe src='https://example.com'></iframe>",
            "segments": [
                {
                    "id": "seg-1",
                    "order": 1,
                    "title": "<b onmouseover=alert(1)>Slide 1</b>",
                    "shortTitle": "<img src=x>",
                    "color": "javascript:alert(1)",
                    "presenter": "<script>document.body.dataset.pwned='p3'</script>",
                    "summary": "Summary text",
                    "visualsAndMetrics": "<svg onload=alert(1)>",
                    "takeaway": "Takeaway",
                },
                {
                    "id": "seg-2",
                    "order": 2,
                    "shortTitle": "Untitled",
                    "summary": "Omitted title check",
                },
            ],
            "relationships": [
                {"from": "seg-1", "to": "seg-1", "label": "Self"},
            ],
        }
        probe_js = (
            "window.addEventListener('DOMContentLoaded', () => {\n"
            + _THEME_PROBE_JS
            + "\n"
            + textwrap.dedent("""
              const drawer = document.getElementById('inspector-drawer');
              document.body.setAttribute('data-pres-drawer-init-inert', String(drawer.inert));
              document.body.setAttribute('data-pres-selfloop-edges', String(graphState.links.filter(l => !l.isRadial).length));
              openInspector(PRESENTATION_DATA.segments[1], false);
              document.body.setAttribute('data-pres-untitled', document.getElementById('inspector-title').textContent);
              filterGraphNodes('___no_match___');
              document.body.setAttribute('data-pres-nomatch-open', String(drawer.classList.contains('open')));
              document.body.setAttribute('data-pres-nomatch-inert', String(drawer.inert));
              let exportedMd = '';
              const origExport = exportTextArtifact;
              exportTextArtifact = (text, filename, mimeType, btn) => {
                exportedMd = text;
                return origExport(text, filename, mimeType, btn);
              };
              const origDate = PRESENTATION_DATA.date;
              PRESENTATION_DATA.date = 'YYYY-MM-DD';
              const mdBtn = document.getElementById('btn-export-md');
              exportChronologicalMarkdown(mdBtn);
              PRESENTATION_DATA.date = origDate;
              document.body.setAttribute('data-pres-export-status', mdBtn.getAttribute('data-export-status') || '');
              document.body.setAttribute('data-pres-export-has-placeholder', String(exportedMd.includes('YYYY-MM-DD')));
            });
            """)
        )
        return self._inject_dashboard_probe(
            REPO_ROOT / "templates" / "presentation_dashboard_template.html",
            "PRESENTATION_DATA",
            adversarial_pres,
            probe_js,
        )

    def _build_sample_probe_html(self) -> str:
        sample_meeting_html = (REPO_ROOT / "dashboard.html").read_text(encoding="utf-8")
        sample_probe = textwrap.dedent("""
            window.addEventListener('DOMContentLoaded', () => {
              const svg = document.querySelector('#benchmark-chart-container svg');
              const texts = svg ? Array.from(svg.querySelectorAll('text')) : [];
              const maxRight = texts.reduce((acc, el) => {
                const box = el.getBBox();
                return Math.max(acc, box.x + box.width);
              }, 0);
              document.body.setAttribute('data-svg-max-right', String(Math.ceil(maxRight)));
              document.getElementById('action-search-input').value = 'Terraform';
              inspectFromMatrix('Elena Rostova');
              document.body.setAttribute('data-elena-select', document.getElementById('action-owner-select').value);
              document.body.setAttribute('data-elena-search', document.getElementById('action-search-input').value);
              document.body.setAttribute('data-elena-count', document.getElementById('action-count-text').textContent);
              document.getElementById('action-search-input').value = 'Terraform';
              inspectFromMatrix('Sarah Lin');
              document.body.setAttribute('data-sarah-select', document.getElementById('action-owner-select').value);
              document.body.setAttribute('data-sarah-count', document.getElementById('action-count-text').textContent);
              switchActionSubTab('kanban', document.getElementById('view-btn-kanban'));
              document.getElementById('action-search-input').value = '___no_match___';
              applyActionFilters();
              document.getElementById('action-owner-select').value = 'David Chen';
              applyActionFilters();
              document.body.setAttribute('data-kanban-empty-text', document.getElementById('subview-kanban').textContent.trim());
              const accBtn = document.getElementById('tab-btn-accolades');
              switchMainTab('accolades', accBtn);
              document.body.setAttribute('data-sample-acc-hidden', String(accBtn.hidden));
              document.body.setAttribute('data-sample-acc-active', String(document.getElementById('tab-accolades').classList.contains('active')));
              document.body.setAttribute('data-sample-acc-heading', document.getElementById('accolades-heading').textContent);
              document.body.setAttribute('data-sample-acc-count', document.getElementById('accolades-count-text').textContent);
              document.body.setAttribute('data-sample-acc-text', document.getElementById('accolades-list').textContent);
            });
        """)
        return self._append_inline_probe(sample_meeting_html, sample_probe)

    def _assert_theme_behavior(self, attrs: dict):
        self.assertEqual(attrs.get("data-theme-selector-text"), "")
        self.assertEqual(attrs.get("data-theme-init-pref"), "system")
        self.assertEqual(attrs.get("data-theme-init-pressed"), "false,false,true")
        self.assertEqual(attrs.get("data-theme-after-light"), "light")
        self.assertEqual(attrs.get("data-theme-light-pressed"), "true,false,false")
        self.assertEqual(attrs.get("data-grid-stroke-light"), "#E7E5E4")
        self.assertEqual(attrs.get("data-theme-after-dark"), "dark")
        self.assertEqual(attrs.get("data-theme-dark-pressed"), "false,true,false")
        self.assertEqual(attrs.get("data-grid-stroke-dark"), "#292A30")
        self.assertEqual(attrs.get("data-theme-after-system-pref"), "system")
        self.assertEqual(attrs.get("data-theme-sys-dark"), "dark")
        self.assertEqual(attrs.get("data-theme-sys-light"), "light")

    def _assert_meeting_xss_and_accolades(self, meeting_dom: str):
        rendered_meeting = _strip_script_blocks(meeting_dom)
        collector = _collect_body_attrs(meeting_dom)
        attrs = collector.body_attrs

        self.assertNotIn("data-pwned", attrs)
        self.assertNotIn("iframe", collector.non_script_tags)
        self.assertNotIn("javascript:alert(1)", rendered_meeting)
        self.assertIn("&lt;svg onload=", rendered_meeting)
        self._assert_theme_behavior(attrs)
        self.assertEqual(attrs.get("data-csv-check"), "\"'=CMD|' /C calc'!A0\"")
        self.assertEqual(attrs.get("data-csv-cr"), '"a b"')
        self.assertEqual(attrs.get("data-md-esc"), "foo\\\\\\|bar baz")
        self.assertIn("Downloaded", attrs.get("data-csv-export-status", ""))
        self.assertIn("Downloaded", attrs.get("data-md-export-status", ""))
        self.assertEqual(attrs.get("data-drawer-init-inert"), "true")
        self.assertEqual(attrs.get("data-selfloop-edges"), "0")
        self.assertEqual(attrs.get("data-rclick-dragged"), "false")
        self.assertEqual(attrs.get("data-rclick-panning"), "false")
        self.assertEqual(attrs.get("data-drawer-open-inert"), "false")
        self.assertEqual(attrs.get("data-drawer-nomatch-open"), "false")
        self.assertEqual(attrs.get("data-drawer-nomatch-inert"), "true")
        self.assertEqual(attrs.get("data-active-after-clear"), "graph-search-input")
        self.assertEqual(attrs.get("data-acc-hidden-default"), "true")
        self.assertEqual(attrs.get("data-tab-after-arrow"), "tab-btn-overview")
        self.assertEqual(attrs.get("data-acc-empty-hidden"), "false")
        self.assertEqual(attrs.get("data-acc-empty-text"), "There are no accolades for Billy.")
        self.assertEqual(attrs.get("data-acc-cleared-tab"), "tab-btn-overview")
        self.assertEqual(attrs.get("data-acc-populated-hidden"), "false")
        self.assertEqual(attrs.get("data-acc-count"), "2 quotes")
        self.assertEqual(attrs.get("data-acc-figcaptions"), "1")
        self.assertIn("Unattributed verbatim shout-out.", rendered_meeting)

    def _assert_presentation_xss(self, pres_dom: str):
        rendered_pres = _strip_script_blocks(pres_dom)
        collector = _collect_body_attrs(pres_dom)
        attrs = collector.body_attrs

        self.assertNotIn("data-pwned", attrs)
        self.assertNotIn("iframe", collector.non_script_tags)
        self.assertNotIn("javascript:alert(1)", rendered_pres)
        self._assert_theme_behavior(attrs)
        self.assertEqual(attrs.get("data-pres-drawer-init-inert"), "true")
        self.assertEqual(attrs.get("data-pres-selfloop-edges"), "0")
        self.assertEqual(attrs.get("data-pres-untitled"), "#2 - Segment Detail")
        self.assertEqual(attrs.get("data-pres-nomatch-open"), "false")
        self.assertEqual(attrs.get("data-pres-nomatch-inert"), "true")
        self.assertIn("Downloaded", attrs.get("data-pres-export-status", ""))
        self.assertEqual(attrs.get("data-pres-export-has-placeholder"), "false")

    def _assert_sample_dashboard_interactions(self, sample_dom: str):
        attrs = _collect_body_attrs(sample_dom).body_attrs
        self.assertLessEqual(int(attrs.get("data-svg-max-right", "9999")), 660)
        self.assertEqual(attrs.get("data-elena-select"), "all")
        self.assertEqual(attrs.get("data-elena-search"), "")
        self.assertIn("6 / 6", attrs.get("data-elena-count", ""))
        self.assertEqual(attrs.get("data-sarah-select"), "Sarah Lin")
        self.assertIn("1 / 6", attrs.get("data-sarah-count", ""))
        self.assertEqual(attrs.get("data-kanban-empty-text"), "No action items matching filter.")
        self.assertEqual(attrs.get("data-sample-acc-hidden"), "false")
        self.assertEqual(attrs.get("data-sample-acc-active"), "true")
        self.assertEqual(attrs.get("data-sample-acc-heading"), "Accolades for Marcus Vance")
        self.assertEqual(attrs.get("data-sample-acc-count"), "2 quotes")
        sample_acc_text = attrs.get("data-sample-acc-text", "")
        self.assertIn("Marcus, great work pulling together those pilot benchmarks and the cost comparison so thoroughly.", sample_acc_text)
        self.assertIn("Huge kudos to Marcus for putting in the extra effort to benchmark all three microservice languages before recommending a switch.", sample_acc_text)

    def test_headless_browser_dom_and_xss_neutralization(self):
        chrome_bin = _find_chrome_bin()
        if not chrome_bin:
            self.skipTest("Headless Chromium binary not available")

        with tempfile.TemporaryDirectory() as tmpdir:
            meeting_path = Path(tmpdir) / "adversarial_meeting.html"
            meeting_path.write_text(self._build_adversarial_meeting_html(), encoding="utf-8")
            pres_path = Path(tmpdir) / "adversarial_pres.html"
            pres_path.write_text(self._build_adversarial_presentation_html(), encoding="utf-8")
            sample_probe_path = Path(tmpdir) / "sample_probe.html"
            sample_probe_path.write_text(self._build_sample_probe_html(), encoding="utf-8")

            targets = {rel: REPO_ROOT / rel for rel in self.HTML_FILES}
            targets["__adversarial_meeting__"] = meeting_path
            targets["__adversarial_pres__"] = pres_path
            targets["__sample_probe__"] = sample_probe_path

            # Deduplicate Chromium launches across byte-identical dashboards (e.g. dashboard.html & sample copy).
            unique_targets = {}
            alias_to_canonical = {}
            seen_bytes = {}
            for key, path in targets.items():
                raw_bytes = path.read_bytes()
                canonical = seen_bytes.get(raw_bytes)
                if canonical is not None:
                    alias_to_canonical[key] = canonical
                else:
                    seen_bytes[raw_bytes] = key
                    unique_targets[key] = path

            max_workers = min(len(unique_targets), os.cpu_count() or 4)
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = {key: pool.submit(_dump_dom, chrome_bin, path) for key, path in unique_targets.items()}
                doms = {key: fut.result() for key, fut in futures.items()}
            for alias, canonical in alias_to_canonical.items():
                doms[alias] = doms[canonical]

        for rel in self.HTML_FILES:
            with self.subTest(rendered_file=rel):
                rendered_dom = _strip_script_blocks(doms[rel])
                self.assertIn('id="display-title"', rendered_dom)
                self.assertIn('id="graph-nodes-layer"', rendered_dom)
                self.assertIn('class="node-group"', rendered_dom)

        self._assert_meeting_xss_and_accolades(doms["__adversarial_meeting__"])
        self._assert_presentation_xss(doms["__adversarial_pres__"])
        self._assert_sample_dashboard_interactions(doms["__sample_probe__"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
