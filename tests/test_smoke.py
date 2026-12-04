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


def _dump_dom(chrome_bin: str, html_path: Path) -> str:
    with tempfile.TemporaryDirectory() as profile_dir:
        return subprocess.check_output(
            [
                chrome_bin,
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                f"--user-data-dir={profile_dir}",
                "--dump-dom",
                html_path.as_uri(),
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )


class TestCleanTranscript(unittest.TestCase):
    def test_vtt_cleaning_and_consolidation(self):
        raw_vtt = (
            "WEBVTT\n\n"
            "1\n"
            "00:00:01.000 --> 00:00:04.500\n"
            "Jane Doe: Welcome everyone.\n\n"
            "2\n"
            "00:00:05.000 --> 00:00:08.000\n"
            "Jane Doe: Today we review Q3 goals.\n\n"
            "3\n"
            "00:00:09.000 --> 00:00:12.000\n"
            "John Smith: Latency dropped to 14ms.\n\n"
            "4\n"
            "00:00:13.000 --> 00:00:15.000\n"
            "John Smith: Throughput reached 65k QPS.\n"
        )
        cleaned = clean_transcript.clean_transcript(raw_vtt)
        self.assertNotIn("WEBVTT", cleaned)
        self.assertNotIn("-->", cleaned)
        self.assertIn("Jane Doe: Welcome everyone. Today we review Q3 goals.", cleaned)
        self.assertIn("John Smith: Latency dropped to 14ms. Throughput reached 65k QPS.", cleaned)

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

    def test_cli_stdout_output_and_size_guard(self):
        sample_in = str(REPO_ROOT / "examples" / "sample_meeting_transcript.txt")
        script_path = str(REPO_ROOT / "scripts" / "clean_transcript.py")
        clean_env = {k: v for k, v in os.environ.items() if k != "CLEAN_TRANSCRIPT_MAX_BYTES"}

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

        env = dict(clean_env, CLEAN_TRANSCRIPT_MAX_BYTES="128")
        rejected = subprocess.run(
            [sys.executable, script_path, sample_in],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("exceeds limit", rejected.stderr)

        for bad_limit in ("0", "-1", "10MB", "²", str(sys.maxsize)):
            with self.subTest(bad_limit=bad_limit):
                bad_proc = subprocess.run(
                    [sys.executable, script_path, sample_in],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=dict(clean_env, CLEAN_TRANSCRIPT_MAX_BYTES=bad_limit),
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
                self.assertNotIn("DM Sans", html)
                self.assertNotIn("fonts.googleapis.com", html)
                self.assertNotIn("fonts.gstatic.com", html)
                self.assertIn('role="tablist"', html)
                self.assertIn('role="tab"', html)
                self.assertIn('role="tabpanel"', html)
                self.assertIn(":focus-visible", html)
                self.assertIn("<footer", html)
                self.assertEqual(len(re.findall(r"<h1\b", html)), 1, f"Expected single h1 in {rel}")

    def test_headless_browser_dom_and_xss_neutralization(self):
        chrome_bin = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
        if not chrome_bin:
            self.skipTest("Headless Chromium binary not available")

        tpl_html = (REPO_ROOT / "templates" / "meeting_dashboard_template.html").read_text(encoding="utf-8")
        adversarial_data = {
            "mode": "meeting",
            "meetingTitle": "<img src=x onerror=\"document.body.dataset.pwned='1'\">",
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

        # Escape "<" in inline script JSON so "</script>" inside payloads cannot close the script tag.
        safe_json = json.dumps(adversarial_data).replace("<", "\\u003c")
        injected_script = (
            f"const MEETING_DATA = {safe_json};\n"
            "    window.addEventListener('DOMContentLoaded', () => {\n"
            "      document.body.setAttribute('data-csv-check', sanitizeCsvCell(MEETING_DATA.actionItems[0].description));\n"
            "    });"
        )
        injected_html, replacements = re.subn(
            r"const MEETING_DATA = \{[\s\S]*?\n    \};",
            lambda _: injected_script,
            tpl_html,
            count=1,
        )
        self.assertEqual(replacements, 1, "Failed to inject MEETING_DATA into meeting template")

        with tempfile.TemporaryDirectory() as tmpdir:
            adversarial_path = Path(tmpdir) / "adversarial_meeting.html"
            adversarial_path.write_text(injected_html, encoding="utf-8")

            targets = {rel: REPO_ROOT / rel for rel in self.HTML_FILES}
            targets["__adversarial__"] = adversarial_path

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

        # 2. Verify adversarial XSS + CSV formula payloads are neutralized in rendered DOM
        adversarial_dom = doms["__adversarial__"]
        rendered_adversarial = _strip_script_blocks(adversarial_dom)
        collector = _BodyAttrCollector()
        collector.feed(adversarial_dom)

        self.assertNotIn("data-pwned", collector.body_attrs)
        self.assertNotIn("iframe", collector.non_script_tags)
        self.assertNotIn("javascript:alert(1)", rendered_adversarial)
        self.assertIn("&lt;svg onload=", rendered_adversarial)
        self.assertEqual(collector.body_attrs.get("data-csv-check"), "\"'=CMD|' /C calc'!A0\"")


if __name__ == "__main__":
    unittest.main(verbosity=2)
