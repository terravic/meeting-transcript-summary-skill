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
    env = {k: v for k, v in os.environ.items() if k != "CLEAN_TRANSCRIPT_MAX_BYTES"}
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env.update(overrides)
    return env


def _dump_dom(chrome_bin: str, html_path: Path) -> str:
    profile_dir = tempfile.mkdtemp(prefix="mts_chrome_")
    chrome_env = {
        k: v
        for k, v in os.environ.items()
        if k.lower() not in {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
    }
    try:
        return subprocess.check_output(
            [
                chrome_bin,
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--no-proxy-server",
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
    finally:
        shutil.rmtree(profile_dir, ignore_errors=True)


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
        # Spoken dialogue lines starting with NOTE/STYLE/numbers must never be silently dropped.
        spoken_plain = (
            "NOTES on Q3 rollout are finalized.\n"
            "STYLE guide must be followed.\n"
            "42\n"
            "²\n"
            "Let's meet at 10:00\n"
        )
        cleaned_spoken = clean_transcript.clean_transcript(spoken_plain)
        self.assertIn("NOTES on Q3 rollout are finalized.", cleaned_spoken)
        self.assertIn("STYLE guide must be followed.", cleaned_spoken)
        self.assertIn("42", cleaned_spoken)
        self.assertIn("²", cleaned_spoken)
        self.assertIn("Let's meet at 10:00", cleaned_spoken)
        self.assertEqual(clean_transcript.clean_transcript(cleaned_spoken), cleaned_spoken)

        # Format 1.1: Speaker name & AM/PM clock time on separate lines (must be idempotent).
        fmt_1_1 = (
            "Jane Doe\n"
            "10:02 AM\n"
            "Let's review the architectural migration plan for Q3.\n\n"
            "John Smith\n"
            "10:03 AM\n"
            "I prepared the latency benchmarks.\n"
        )
        cleaned_1_1 = clean_transcript.clean_transcript(fmt_1_1)
        self.assertEqual(
            cleaned_1_1,
            "Jane Doe: Let's review the architectural migration plan for Q3.\n\n"
            "John Smith: I prepared the latency benchmarks.",
        )
        self.assertEqual(clean_transcript.clean_transcript(cleaned_1_1), cleaned_1_1)

        # Format 1.4: Segmented timestamp followed by bare speaker name and dialogue.
        fmt_1_4 = (
            "0:0:1.0 -> 0:0:4.0\n"
            "Jane Doe\n"
            "We need to finalize the Q3 infrastructure budget.\n\n"
            "0:0:5.0 -> 0:0:11.0\n"
            "Alex Johnson\n"
            "The primary cost driver is multi-region replication.\n"
        )
        cleaned_1_4 = clean_transcript.clean_transcript(fmt_1_4)
        self.assertEqual(
            cleaned_1_4,
            "Jane Doe: We need to finalize the Q3 infrastructure budget.\n\n"
            "Alex Johnson: The primary cost driver is multi-region replication.",
        )
        self.assertEqual(clean_transcript.clean_transcript(cleaned_1_4), cleaned_1_4)

        # Format 1.5: Inline timestamp & diarized transcript.
        fmt_1_5 = (
            "Jane Doe 00:00\n"
            "Let's walk through the schema evolution strategy.\n\n"
            "John Smith 00:45\n"
            "We are proposing Protocol Buffers over JSON Schema.\n"
        )
        cleaned_1_5 = clean_transcript.clean_transcript(fmt_1_5)
        self.assertEqual(
            cleaned_1_5,
            "Jane Doe: Let's walk through the schema evolution strategy.\n\n"
            "John Smith: We are proposing Protocol Buffers over JSON Schema.",
        )
        self.assertEqual(clean_transcript.clean_transcript(cleaned_1_5), cleaned_1_5)

        # Unicode, apostrophe, parenthesized role, and parenthesized AM/PM timestamp speakers.
        unicode_speakers = (
            "José García: First point.\n"
            "José García: Second point.\n"
            "Dr. O'Connor: Confirmed.\n"
            "Sarah Lin (Architect): Approved.\n"
            "Maya Patel (9:02 AM): Ready for staging.\n"
        )
        cleaned_unicode = clean_transcript.clean_transcript(unicode_speakers)
        self.assertEqual(
            cleaned_unicode,
            "José García: First point. Second point.\n\n"
            "Dr. O'Connor: Confirmed.\n\n"
            "Sarah Lin (Architect): Approved.\n\n"
            "Maya Patel: Ready for staging.",
        )
        self.assertEqual(clean_transcript.clean_transcript(cleaned_unicode), cleaned_unicode)

    def test_cli_stdout_output_and_size_guard(self):
        sample_in = str(REPO_ROOT / "examples" / "sample_meeting_transcript.txt")
        script_path = str(REPO_ROOT / "scripts" / "clean_transcript.py")
        clean_env = _clean_cli_env()

        proc = subprocess.run(
            [sys.executable, script_path, sample_in],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=clean_env,
            check=True,
        )
        self.assertIn("Sarah Lin:", proc.stdout)
        self.assertNotIn("[00:00:02]", proc.stdout)

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "cleaned.txt"
            subprocess.run(
                [sys.executable, script_path, sample_in, "--output", str(out_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=clean_env,
                check=True,
            )
            self.assertIn("Marcus Vance:", out_path.read_text(encoding="utf-8"))

            # Explicit empty/whitespace --output must fail closed and never dump to stdout.
            for bad_output in ("", "   "):
                with self.subTest(bad_output=bad_output):
                    bad_out_proc = subprocess.run(
                        [sys.executable, script_path, sample_in, "--output", bad_output],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        env=clean_env,
                    )
                    self.assertNotEqual(bad_out_proc.returncode, 0)
                    self.assertEqual(bad_out_proc.stdout, "")
                    self.assertIn("--output", bad_out_proc.stderr)

            # Exact size boundary (len == max_bytes passes; len == max_bytes + 1 fails) + chunked huge limit.
            small_path = Path(tmpdir) / "small.txt"
            small_payload = "José García: Latency ✓\n".encode("utf-8")
            small_path.write_bytes(small_payload)

            self.assertEqual(
                clean_transcript._read_input_file(str(small_path), sys.maxsize - 1),
                "José García: Latency ✓\n",
            )

            exact_proc = subprocess.run(
                [sys.executable, script_path, str(small_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=_clean_cli_env(CLEAN_TRANSCRIPT_MAX_BYTES=str(len(small_payload))),
            )
            self.assertEqual(exact_proc.returncode, 0)
            self.assertIn("José García: Latency ✓", exact_proc.stdout)

            over_proc = subprocess.run(
                [sys.executable, script_path, str(small_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=_clean_cli_env(CLEAN_TRANSCRIPT_MAX_BYTES=str(len(small_payload) - 1)),
            )
            self.assertNotEqual(over_proc.returncode, 0)
            self.assertIn("exceeds limit", over_proc.stderr)

            # Simulated Windows cp1252 stdio must reconfigure to UTF-8 and never crash with UnicodeEncodeError.
            cp1252_env = _clean_cli_env(PYTHONIOENCODING="cp1252", PYTHONUTF8="0")
            cp1252_proc = subprocess.run(
                [sys.executable, script_path, str(small_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=cp1252_env,
            )
            self.assertEqual(cp1252_proc.returncode, 0, cp1252_proc.stderr)
            self.assertIn("José García: Latency ✓", cp1252_proc.stdout)

            cp1252_err = subprocess.run(
                [sys.executable, script_path, str(small_path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=dict(cp1252_env, CLEAN_TRANSCRIPT_MAX_BYTES="²"),
            )
            self.assertNotEqual(cp1252_err.returncode, 0)
            self.assertIn("CLEAN_TRANSCRIPT_MAX_BYTES", cp1252_err.stderr)

            missing = subprocess.run(
                [sys.executable, script_path, str(Path(tmpdir) / "nonexistent.txt")],
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=clean_env,
            )
            self.assertNotEqual(missing.returncode, 0)
            self.assertIn("Error reading", missing.stderr)

            if hasattr(os, "mkfifo"):
                fifo_path = Path(tmpdir) / "pipe.vtt"
                os.mkfifo(fifo_path)
                fifo_proc = subprocess.run(
                    [sys.executable, script_path, str(fifo_path)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=clean_env,
                    timeout=5,
                )
                self.assertNotEqual(fifo_proc.returncode, 0)
                self.assertIn("not a regular file", fifo_proc.stderr)

        env = _clean_cli_env(CLEAN_TRANSCRIPT_MAX_BYTES="128")
        rejected = subprocess.run(
            [sys.executable, script_path, sample_in],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("exceeds limit", rejected.stderr)

        for bad_limit in ("", "   ", "0", "-1", "10MB", "²", str(sys.maxsize - 1), str(sys.maxsize), "1000000000000"):
            with self.subTest(bad_limit=bad_limit):
                bad_proc = subprocess.run(
                    [sys.executable, script_path, sample_in],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=_clean_cli_env(CLEAN_TRANSCRIPT_MAX_BYTES=bad_limit),
                )
                self.assertNotEqual(bad_proc.returncode, 0)
                self.assertIn("CLEAN_TRANSCRIPT_MAX_BYTES", bad_proc.stderr)


def _fold_block_lines(lines: list[str]) -> str:
    paragraphs = []
    current_paragraph = []
    for line in lines:
        if line == "":
            if current_paragraph:
                paragraphs.append(" ".join(current_paragraph))
                current_paragraph = []
            paragraphs.append("")
        else:
            current_paragraph.append(line.strip())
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

    def test_html_security_and_wcag_contracts(self):
        for rel in self.HTML_FILES:
            with self.subTest(file=rel):
                full = REPO_ROOT / rel
                self.assertTrue(full.is_file(), f"Missing {rel}")
                html = full.read_text(encoding="utf-8")
                self.assertIn("<!DOCTYPE html>", html)
                self.assertIn('http-equiv="Content-Security-Policy"', html)
                self.assertIn("connect-src 'none'", html)
                self.assertIn("font-src 'none'", html)
                self.assertIn("function escapeHtml(", html)
                self.assertIn("function sanitizeHexColor(", html)
                self.assertIn("function sanitizeCsvCell(", html)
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

        self.assertEqual(
            (REPO_ROOT / "dashboard.html").read_bytes(),
            (REPO_ROOT / "examples" / "sample_meeting_dashboard.html").read_bytes(),
            "dashboard.html and examples/sample_meeting_dashboard.html must stay synchronized",
        )

        # Verify Executive Summary word budget (<= 120 words) and default omission of Accolades.
        summary_md = (REPO_ROOT / "examples" / "sample_output_summary.md").read_text(encoding="utf-8")
        exec_summary = summary_md.split("## 1. Executive Summary")[1].split("---")[0]
        self.assertLessEqual(len(re.findall(r"\S+", exec_summary)), 120)
        self.assertIsNone(re.search(r"^##\s+.*Accolades", summary_md, flags=re.MULTILINE))

        # Verify sample dashboard accolades match examples/sample_meeting_transcript.txt verbatim.
        dashboard_html = (REPO_ROOT / "dashboard.html").read_text(encoding="utf-8")
        acc_match = re.search(r"accolades:\s*\{[\s\S]*?\n      \}", dashboard_html)
        self.assertIsNotNone(acc_match, "dashboard.html must populate sample accolades")
        sample_quotes = re.findall(r'quote:\s*"([^"]+)"', acc_match.group(0))
        self.assertEqual(len(sample_quotes), 2)
        sample_transcript = (REPO_ROOT / "examples" / "sample_meeting_transcript.txt").read_text(encoding="utf-8")
        for quote in sample_quotes:
            self.assertIn(quote, sample_transcript)

    def test_headless_browser_dom_and_xss_neutralization(self):
        chrome_bin = _find_chrome_bin()
        if not chrome_bin:
            self.skipTest("Headless Chromium binary not available")

        local_storage_blocker = (
            "<script>"
            "Object.defineProperty(window, 'localStorage', {"
            "  configurable: true,"
            "  get() { throw new DOMException('Blocked', 'SecurityError'); }"
            "});"
            "</script>"
        )

        # 1. Adversarial Meeting Mode payload (XSS + </script> breakout + CSV/MD + export + focus + localStorage)
        meeting_tpl = (REPO_ROOT / "templates" / "meeting_dashboard_template.html").read_text(encoding="utf-8")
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
            "relationships": [],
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
        meeting_script = (
            f"const MEETING_DATA = {_safe_inline_json(adversarial_meeting)};\n"
            "    window.addEventListener('DOMContentLoaded', () => {\n"
            "      toggleTheme();\n"
            "      document.body.setAttribute('data-theme-after-toggle', document.documentElement.getAttribute('data-theme') || '');\n"
            "      document.body.setAttribute('data-csv-check', sanitizeCsvCell(MEETING_DATA.actionItems[0].description));\n"
            "      document.body.setAttribute('data-csv-cr', sanitizeCsvCell('a\\rb'));\n"
            "      document.body.setAttribute('data-md-esc', sanitizeMdCell('foo\\\\|bar\\rbaz'));\n"
            "      const csvBtn = document.getElementById('btn-export-csv');\n"
            "      exportActionItemsCSV(csvBtn);\n"
            "      document.body.setAttribute('data-csv-export-status', csvBtn.getAttribute('data-export-status') || '');\n"
            "      const mdBtn = document.getElementById('btn-export-md');\n"
            "      exportActionItemsMarkdown(mdBtn);\n"
            "      document.body.setAttribute('data-md-export-status', mdBtn.getAttribute('data-export-status') || '');\n"
            "      switchMainTab('graph', document.getElementById('tab-btn-graph'));\n"
            "      const topicNode = graphState.nodes.find(n => !n.isRoot);\n"
            "      if (topicNode && topicNode.domG) {\n"
            "        graphState.lastFocusedNodeEl = topicNode.domG;\n"
            "        selectGraphNode(topicNode);\n"
            "      }\n"
            "      const graphSearch = document.getElementById('graph-search-input');\n"
            "      graphSearch.focus();\n"
            "      filterGraphNodes('Topic');\n"
            "      filterGraphNodes('');\n"
            "      document.body.setAttribute('data-active-after-clear', document.activeElement ? document.activeElement.id : '');\n"
            "    });\n"
            "    window.addEventListener('load', () => {\n"
            "      const accBtn = document.getElementById('tab-btn-accolades');\n"
            "      document.body.setAttribute('data-acc-hidden-default', String(accBtn.hidden));\n"
            "      const discBtn = document.getElementById('tab-btn-discussion');\n"
            "      discBtn.focus();\n"
            "      discBtn.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }));\n"
            "      document.body.setAttribute('data-tab-after-arrow', document.activeElement ? document.activeElement.id : '');\n"
            "      renderAccolades({ targetName: 'Billy', quotes: [] });\n"
            "      document.body.setAttribute('data-acc-empty-hidden', String(accBtn.hidden));\n"
            "      document.body.setAttribute('data-acc-empty-text', document.getElementById('accolades-list').textContent.trim());\n"
            "      renderAccolades({\n"
            "        targetName: '<img src=x onerror=\"document.body.dataset.pwned=\\'a1\\'\">',\n"
            "        quotes: [\n"
            "          { speaker: '<script>document.body.dataset.pwned=\"a2\"\\u003c/script>', quote: '<svg onload=\"document.body.dataset.pwned=\\'a3\\'\"> Great job!' },\n"
            "          { speaker: null, quote: 'Unattributed verbatim shout-out.' }\n"
            "        ]\n"
            "      });\n"
            "      document.body.setAttribute('data-acc-populated-hidden', String(accBtn.hidden));\n"
            "      document.body.setAttribute('data-acc-count', document.getElementById('accolades-count-text').textContent);\n"
            "      document.body.setAttribute('data-acc-figcaptions', String(document.querySelectorAll('#accolades-list figcaption').length));\n"
            "    });"
        )
        injected_meeting, m_repl = re.subn(
            r"const MEETING_DATA = \{[\s\S]*?\n    \};",
            lambda _: meeting_script,
            meeting_tpl.replace("</head>", f"{local_storage_blocker}\n</head>", 1),
            count=1,
        )
        self.assertEqual(m_repl, 1, "Failed to inject MEETING_DATA into meeting template")

        # 2. Adversarial Presentation Mode payload (XSS + </script> breakout + omitted seg.title + export + localStorage)
        pres_tpl = (REPO_ROOT / "templates" / "presentation_dashboard_template.html").read_text(encoding="utf-8")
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
            "relationships": [],
        }
        pres_script = (
            f"const PRESENTATION_DATA = {_safe_inline_json(adversarial_pres)};\n"
            "    window.addEventListener('DOMContentLoaded', () => {\n"
            "      toggleTheme();\n"
            "      openInspector(PRESENTATION_DATA.segments[1], false);\n"
            "      document.body.setAttribute('data-pres-untitled', document.getElementById('inspector-title').textContent);\n"
            "      const mdBtn = document.getElementById('btn-export-md');\n"
            "      exportChronologicalMarkdown(mdBtn);\n"
            "      document.body.setAttribute('data-pres-export-status', mdBtn.getAttribute('data-export-status') || '');\n"
            "    });"
        )
        injected_pres, p_repl = re.subn(
            r"const PRESENTATION_DATA = \{[\s\S]*?\n    \};",
            lambda _: pres_script,
            pres_tpl.replace("</head>", f"{local_storage_blocker}\n</head>", 1),
            count=1,
        )
        self.assertEqual(p_repl, 1, "Failed to inject PRESENTATION_DATA into presentation template")

        # 3. Sample Meeting Dashboard interactive probe (SVG viewBox fit + heatmap cross-filter)
        sample_meeting_html = (REPO_ROOT / "dashboard.html").read_text(encoding="utf-8")
        sample_probe = (
            "    window.addEventListener('DOMContentLoaded', () => {\n"
            "      const svg = document.querySelector('#benchmark-chart-container svg');\n"
            "      const texts = svg ? Array.from(svg.querySelectorAll('text')) : [];\n"
            "      const maxRight = texts.reduce((acc, el) => {\n"
            "        const box = el.getBBox();\n"
            "        return Math.max(acc, box.x + box.width);\n"
            "      }, 0);\n"
            "      document.body.setAttribute('data-svg-max-right', String(Math.ceil(maxRight)));\n"
            "      document.getElementById('action-search-input').value = 'Terraform';\n"
            "      inspectFromMatrix('Elena Rostova');\n"
            "      document.body.setAttribute('data-elena-select', document.getElementById('action-owner-select').value);\n"
            "      document.body.setAttribute('data-elena-search', document.getElementById('action-search-input').value);\n"
            "      document.body.setAttribute('data-elena-count', document.getElementById('action-count-text').textContent);\n"
            "      document.getElementById('action-search-input').value = 'Terraform';\n"
            "      inspectFromMatrix('Sarah Lin');\n"
            "      document.body.setAttribute('data-sarah-select', document.getElementById('action-owner-select').value);\n"
            "      document.body.setAttribute('data-sarah-count', document.getElementById('action-count-text').textContent);\n"
            "      const accBtn = document.getElementById('tab-btn-accolades');\n"
            "      switchMainTab('accolades', accBtn);\n"
            "      document.body.setAttribute('data-sample-acc-hidden', String(accBtn.hidden));\n"
            "      document.body.setAttribute('data-sample-acc-active', String(document.getElementById('tab-accolades').classList.contains('active')));\n"
            "      document.body.setAttribute('data-sample-acc-heading', document.getElementById('accolades-heading').textContent);\n"
            "      document.body.setAttribute('data-sample-acc-count', document.getElementById('accolades-count-text').textContent);\n"
            "      document.body.setAttribute('data-sample-acc-text', document.getElementById('accolades-list').textContent);\n"
            "    });\n"
            "  </script>"
        )
        probed_sample = sample_meeting_html.replace("  </script>", sample_probe, 1)

        with tempfile.TemporaryDirectory() as tmpdir:
            meeting_path = Path(tmpdir) / "adversarial_meeting.html"
            meeting_path.write_text(injected_meeting, encoding="utf-8")
            pres_path = Path(tmpdir) / "adversarial_pres.html"
            pres_path.write_text(injected_pres, encoding="utf-8")
            sample_probe_path = Path(tmpdir) / "sample_probe.html"
            sample_probe_path.write_text(probed_sample, encoding="utf-8")

            targets = {rel: REPO_ROOT / rel for rel in self.HTML_FILES}
            targets["__adversarial_meeting__"] = meeting_path
            targets["__adversarial_pres__"] = pres_path
            targets["__sample_probe__"] = sample_probe_path

            max_workers = min(len(targets), os.cpu_count() or 4)
            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futures = {key: pool.submit(_dump_dom, chrome_bin, path) for key, path in targets.items()}
                doms = {key: fut.result() for key, fut in futures.items()}

        # 1. Verify all 5 dashboards execute JS and render live SVG nodes outside <script>
        for rel in self.HTML_FILES:
            with self.subTest(rendered_file=rel):
                rendered_dom = _strip_script_blocks(doms[rel])
                self.assertIn('id="display-title"', rendered_dom)
                self.assertIn('id="graph-nodes-layer"', rendered_dom)
                self.assertIn('class="node-group"', rendered_dom)

        # 2. Verify Meeting Mode XSS, localStorage resilience, CSV/MD sanitizers, file:// export, and focus retention
        meeting_dom = doms["__adversarial_meeting__"]
        rendered_meeting = _strip_script_blocks(meeting_dom)
        m_collector = _BodyAttrCollector()
        m_collector.feed(meeting_dom)

        self.assertNotIn("data-pwned", m_collector.body_attrs)
        self.assertNotIn("iframe", m_collector.non_script_tags)
        self.assertNotIn("javascript:alert(1)", rendered_meeting)
        self.assertIn("&lt;svg onload=", rendered_meeting)
        self.assertEqual(m_collector.body_attrs.get("data-theme-after-toggle"), "light")
        self.assertEqual(m_collector.body_attrs.get("data-csv-check"), "\"'=CMD|' /C calc'!A0\"")
        self.assertEqual(m_collector.body_attrs.get("data-csv-cr"), '"a b"')
        self.assertEqual(m_collector.body_attrs.get("data-md-esc"), "foo\\\\\\|bar baz")
        self.assertIn("Downloaded", m_collector.body_attrs.get("data-csv-export-status", ""))
        self.assertIn("Downloaded", m_collector.body_attrs.get("data-md-export-status", ""))
        self.assertEqual(m_collector.body_attrs.get("data-active-after-clear"), "graph-search-input")
        self.assertEqual(m_collector.body_attrs.get("data-acc-hidden-default"), "true")
        self.assertEqual(m_collector.body_attrs.get("data-tab-after-arrow"), "tab-btn-overview")
        self.assertEqual(m_collector.body_attrs.get("data-acc-empty-hidden"), "false")
        self.assertEqual(m_collector.body_attrs.get("data-acc-empty-text"), "There are no accolades for Billy.")
        self.assertEqual(m_collector.body_attrs.get("data-acc-populated-hidden"), "false")
        self.assertEqual(m_collector.body_attrs.get("data-acc-count"), "2 quotes")
        self.assertEqual(m_collector.body_attrs.get("data-acc-figcaptions"), "1")
        self.assertIn("Unattributed verbatim shout-out.", rendered_meeting)

        # 3. Verify Presentation Mode XSS, localStorage resilience, omitted title fallback, and file:// export
        pres_dom = doms["__adversarial_pres__"]
        rendered_pres = _strip_script_blocks(pres_dom)
        p_collector = _BodyAttrCollector()
        p_collector.feed(pres_dom)

        self.assertNotIn("data-pwned", p_collector.body_attrs)
        self.assertNotIn("iframe", p_collector.non_script_tags)
        self.assertNotIn("javascript:alert(1)", rendered_pres)
        self.assertEqual(p_collector.body_attrs.get("data-pres-untitled"), "#2 - Segment Detail")
        self.assertIn("Downloaded", p_collector.body_attrs.get("data-pres-export-status", ""))

        # 4. Verify sample dashboard SVG viewBox fit and heatmap cross-filtering
        s_collector = _BodyAttrCollector()
        s_collector.feed(doms["__sample_probe__"])
        self.assertLessEqual(int(s_collector.body_attrs.get("data-svg-max-right", "9999")), 660)
        self.assertEqual(s_collector.body_attrs.get("data-elena-select"), "all")
        self.assertEqual(s_collector.body_attrs.get("data-elena-search"), "")
        self.assertIn("6 / 6", s_collector.body_attrs.get("data-elena-count", ""))
        self.assertEqual(s_collector.body_attrs.get("data-sarah-select"), "Sarah Lin")
        self.assertIn("1 / 6", s_collector.body_attrs.get("data-sarah-count", ""))
        self.assertEqual(s_collector.body_attrs.get("data-sample-acc-hidden"), "false")
        self.assertEqual(s_collector.body_attrs.get("data-sample-acc-active"), "true")
        self.assertEqual(s_collector.body_attrs.get("data-sample-acc-heading"), "Accolades for Marcus Vance")
        self.assertEqual(s_collector.body_attrs.get("data-sample-acc-count"), "2 quotes")
        sample_acc_text = s_collector.body_attrs.get("data-sample-acc-text", "")
        self.assertIn("Marcus, great work pulling together those pilot benchmarks and the cost comparison so thoroughly.", sample_acc_text)
        self.assertIn("Huge kudos to Marcus for putting in the extra effort to benchmark all three microservice languages before recommending a switch.", sample_acc_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
