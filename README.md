# Meeting and Presentation Transcript Summary Skill

A standardized instruction and template skill for turning raw meeting or presentation transcripts into concise, structured, factually grounded summaries and optional interactive HTML dashboards.

---

## Overview

Raw meeting and presentation transcripts are difficult to scan quickly, and generic summaries often either omit concrete decisions and numbers or expand into verbose play-by-play narration ("David said... Sarah noted...") that is longer than the transcript itself. Collaborative meetings and single-speaker presentations also require different output structures.

The `meeting-transcript-summary` skill handles both formats in a single step. Paste or attach a transcript and it executes immediately using five defaults that you can override directly in your prompt:

| Parameter | Default Value | Default Behavior (When Omitted) | How to Override in Your Prompt |
| :--- | :--- | :--- | :--- |
| **1. Processing Mode** | **`meeting`** (`Meeting Mode`) | Runs **Meeting Mode** (2 core sections: Executive Summary + Detailed Discussion Record & Action Items). | Explicitly specify presentation mode (e.g., `"presentation mode"`, `"mode: presentation"`). |
| **2. Interactive Dashboard** | **`no dashboard`** (Summary only) | Outputs the Markdown summary only; skips `dashboard.html`. | Explicitly request a dashboard (e.g., `"yes dashboard"`, `"build dashboard"`, `"with dashboard"`). |
| **3. Five-Sentence Summary** | **`no`** (Omitted) | Omits the 5-sentence summary unless requested. | Explicitly ask in Meeting Mode (e.g., `"with 5 short sentence summary"`, `"include 5-sentence summary"`, `"add 5 sentence summary"`). |
| **4. User Action Plan** | **`none`** (Omitted) | Omits individual user action items unless requested. | Specify a participant name in Meeting Mode (e.g., `"for Marcus Vance"`, `"action plan for Marcus"`, `"user: Sarah Lin"`). Not triggered solely by `"accolades for [Name]"`. |
| **5. Accolades** | **`none`** (Omitted; not searched) | Does not search for or emit accolades unless requested. | Include an accolades directive in Meeting Mode (e.g., `"accolades for Joe"`, `"accolades for Billy"`, `"accolades: Marcus Vance"`). |

### Mode 1: Meeting Mode (`meeting mode` - Default)
Used automatically whenever Presentation Mode is not requested. Designed for multi-participant meetings with discussion, trade-offs, decisions, and assigned follow-ups. By default, **only Sections 1 and 2 are generated**:
1. **Executive Summary (`<= 120 words` ceiling; scaled down on brief transcripts):** High-level overview readable in under 30 seconds -- a 1-sentence meeting objective plus 1-line bullets for key decisions, quantified outcomes, and critical blockers.
2. **Detailed Discussion Record and Action Items:** Bullet-first record grouped by logical topic (`Key Points`, conditional `Trade-offs & Rationale`, and a 1-line `Decision / Status`) preserving every concrete number, technical specification, and decision without speaker-turn narration, followed by a 4-column Action Items table.
3. **Five-Sentence Summary (Optional - Default: `no`; Created Only When User Asks):** Strictly five short, complete sentences (`<= 18 words/sentence`, `<= 85 words` total) summarizing scope, core problem, main decision, impact, and timeline -- appended as `## 3. Five-Sentence Summary` only when requested.
4. **Action Items for [User Name] (Optional - Default: `none`; Created Only When User Asks):** A brief paragraph (`<= 75 words`) listing the specific tasks, deliverables, and deadlines assigned to a requested participant -- appended as `## 3. Action Items for [User Name]` (or `## 4.` when the Five-Sentence Summary is also requested) only when a user name is provided for action items.
5. **Accolades for [Name] (Optional - Default: `none`; Created Only When User Asks):** Lists exact, verbatim accolade quotes mentioned in the transcript for the requested name (with the speaker who said each quote when identifiable, or quote-only otherwise), without paraphrasing or inventing text -- or states `There are no accolades for [Name].` if none appear. Appended sequentially (`## 3.`, `## 4.`, or `## 5.`) after any other requested optional sections.
6. **Interactive Meeting Web Dashboard (Optional - Default: `no dashboard`; Built Only When Requested):** A standalone HTML file (`Executive Brief`, `Interactive Relationship Node Map`, `Action Items`, `Discussion Record`, plus a conditional `Accolades` tab whenever accolades are requested) saved to `dashboard.html` when requested.

### Mode 2: Presentation Mode (`presentation mode` - Explicit Override Only)
Activated only when `"presentation mode"` (or equivalent) is specified in the prompt. Designed for keynotes, talks, lectures, webinars, town halls, and product demonstrations where one or more speakers present sequentially:
1. **Chronological Presentation Summary Only:** Outputs the presentation header (`Title`, `Date`, `Presenter(s)`) followed strictly by numbered sequential sections (`### 1. [Segment Title]`, `### 2. [Segment Title]`, ...) with 3-5 factual bullets per segment and inline slide references.
2. **Strict Omission of Meeting Sections:** Omits the Executive Summary, Action Items table, Five-Sentence Summary, User-Specific Action Items section, and Accolades section.
3. **Presentation Relationship Map Dashboard (Optional - Default: `no dashboard`):** A standalone 2-tab HTML file opening directly to the `Interactive Relationship Node Map` paired with a `Chronological Walkthrough` tab.

Both modes strictly stay shorter than the source transcript, eliminate speaker-turn narration, never invent facts, and avoid inserting outside explanations not spoken in the transcript.

![Meeting and Presentation Transcript Summary Skill Workflow](assets/skill_workflow_diagram.png)

---

## Repository Structure

All project files use relative paths from the repository root:

```text
meeting-transcript-summary-skill/
|-- SKILL.md                                        # Core skill instruction specification for both modes
|-- DESIGN.md                                       # Dashboard layout, typography, theme, and color specification
|-- prd.md                                          # Product Requirements Document
|-- README.md                                       # User guide, specifications, and integration documentation
|-- SECURITY_AUDIT.md                               # Security, sanitization, and accessibility audit report
|-- LICENSE                                         # Apache 2.0 License
|-- dashboard.html                                  # Top-level working interactive Meeting Mode dashboard
|-- assets/
|   |-- skill_workflow_diagram.png                  # System workflow diagram covering both modes
|   |-- user_interaction_diagram.png                # Execution parameters and optional add-on sections flow diagram
|   |-- dashboard_executive_brief.png               # Meeting Mode Executive Brief view
|   |-- dashboard_knowledge_graph.png               # Meeting Mode Relationship Node Map view
|   |-- dashboard_action_items.png                  # Meeting Mode Action Items view
|   `-- dashboard_presentation_knowledge_graph.png  # Presentation Mode Relationship Node Map view
|-- templates/
|   |-- meeting_dashboard_template.html             # Self-contained Meeting Mode dashboard template (4 core tabs + conditional Accolades tab)
|   `-- presentation_dashboard_template.html        # Self-contained 2-tab Presentation Mode dashboard template
|-- references/
|   |-- dashboard_ui_guide.md                       # Dashboard architecture and JSON data schemas for both modes
|   |-- transcript_formats.md                       # Supported caption/transcript formats and parsing rules
|   `-- quality_checklist.md                        # Output verification checklist for both modes
|-- examples/
|   |-- sample_meeting_transcript.txt               # Synthetic multi-participant meeting transcript
|   |-- sample_output_summary.md                    # Default 2-section reference output for Meeting Mode
|   |-- sample_meeting_dashboard.html               # Working interactive dashboard example for Meeting Mode
|   |-- sample_presentation_transcript.txt          # Synthetic single-presenter keynote transcript
|   |-- sample_presentation_summary.md              # Reference chronological output for Presentation Mode
|   `-- sample_presentation_dashboard.html          # Working interactive dashboard example for Presentation Mode
|-- legal/
|   |-- PRIVACY.md                                  # Draft privacy policy template
|   |-- TERMS.md                                    # Draft terms of service template
|   |-- REFUNDS.md                                  # Draft refund and cancellation policy template
|   `-- COOKIES.md                                  # Draft cookie and local storage policy template
|-- scripts/
|   `-- clean_transcript.py                         # Standalone Python CLI utility to strip caption timestamps
`-- tests/
    `-- test_smoke.py                               # Automated CLI, skill contract, CSP, and accessibility test suite
```

---

## User Guide: How to Use This Skill (No Coding Required)

You do not need any programming or command-line experience to use this skill. Paste your meeting or presentation transcript into your assistant chat window and the summary generates immediately in one step.

### Step 1: Copy or Download Your Transcript

Save or copy the transcript text from your video call recording, webinar tool, or caption export. Any of these formats work directly:
- Text copied and pasted straight into chat
- Plain text files (`.txt`)
- Subtitle or closed-caption exports (`.vtt` or `.srt`)

### Step 2: Paste the Transcript With a Plain-English Request

The skill starts immediately using five defaults: **Meeting Mode**, **Summary Only (No Dashboard)**, **No 5-Sentence Summary**, **No Individual User Action Plan**, and **No Accolades Extraction**. By default, you receive only the **Executive Summary** and **Detailed Discussion Record and Action Items**. If you want the 5-short-sentence summary, a personal action plan, verbatim accolades for a specific person, Presentation Mode, or a visual dashboard, just ask in plain English in the same message.

![Skill Execution Parameters and Optional Sections Interaction](assets/user_interaction_diagram.png)

### Real-World Examples

#### Example 1: Weekly Team Planning Meeting (Default 2-Section Summary)
Best when you want a lean, fast read of decisions, key discussion points, and who owns each follow-up without extra recap paragraphs.

```text
Use the meeting-transcript-summary skill on this transcript:

Maya Patel (9:02 AM): Let's lock in the Q3 customer newsletter launch. Design needs final copy by August 10.
Carlos Rivera (9:04 AM): Our open rate dropped from 28% to 21% last quarter because the digest had nine articles. Cutting it to three focused stories should improve click-through.
Maya Patel (9:06 AM): Agreed, let's cap each issue at three stories. Carlos, draft the August copy by August 8, and Dana will handle final proofreading by August 10.
```

**What you get:** A concise **2-part summary** (strictly shorter than the transcript; the 5-sentence summary and individual user action plan are omitted by default):
1. **Executive Summary** with the meeting goal, the 3-story cap decision, and key numbers (`28%` to `21%`).
2. **Detailed Discussion Record and Action Items** listing Carlos Rivera (draft copy by Aug 8) and Dana (proofread by Aug 10) in a structured table.

#### Example 2: Asking for a 5-Short-Sentence Summary (Quick Email or Slack Recap)
Best when you want the standard Executive Summary and Detailed Discussion Record **plus** a tight paragraph of 5 short sentences you can drop straight into an email or team chat channel.

```text
Use the meeting-transcript-summary skill on this transcript and include a 5 short sentence summary:

[Paste or attach your meeting transcript]
```

You can also combine the 5-short-sentence summary request with a user's action plan in one prompt:

```text
Use the meeting-transcript-summary skill on the attached architecture_review.txt with a 5 short sentence summary and action items for Marcus Vance.
```

**What you get:**
- For the first prompt: `1. Executive Summary`, `2. Detailed Discussion Record and Action Items`, **plus** `## 3. Five-Sentence Summary` (strictly five short, complete sentences, `<= 18 words` each).
- For the combined prompt: Sections `1` and `2`, `## 3. Five-Sentence Summary`, **and** `## 4. Action Items for Marcus Vance`.

#### Example 3: Getting Your Own Action Plan From a Client Call
Best when you attended a client onboarding or project check-in and want a short paragraph at the end listing only what *you* need to deliver (without generating the 5-sentence summary).

```text
Use the meeting-transcript-summary skill on the attached client_kickoff_transcript.txt for Dana Kim.
```

**What you get:** The default 2-part meeting summary (`1. Executive Summary` and `2. Detailed Discussion Record and Action Items`) **plus** `## 3. Action Items for Dana Kim` containing a single brief paragraph combining Dana's assigned deliverables and due dates.

#### Example 4: Extracting Verbatim Accolades for a Specific Person
Best for performance logs or peer feedback when you want exact shout-outs given to someone during a meeting -- copied verbatim from the transcript with zero rewriting or invention. By default, the skill does not look for accolades.

```text
Use the meeting-transcript-summary skill on examples/sample_meeting_transcript.txt, accolades for Marcus Vance.
```

**What you get:** Sections `1. Executive Summary` and `2. Detailed Discussion Record and Action Items` (note: `"accolades for Marcus Vance"` does **not** trigger `Action Items for Marcus Vance`) **plus** `## 3. Accolades for Marcus Vance` quoting each accolade verbatim with speaker attribution (or quote-only if the transcript has no speaker label):

```markdown
## 3. Accolades for Marcus Vance

- **Elena Rostova:** "Marcus, great work pulling together those pilot benchmarks and the cost comparison so thoroughly."
- **Sarah Lin:** "Huge kudos to Marcus for putting in the extra effort to benchmark all three microservice languages before recommending a switch."
```

If no accolades were spoken for the requested person (for example, `accolades for Billy`), the section is still emitted with:

```markdown
## 3. Accolades for Billy

There are no accolades for Billy.
```

You can also combine accolades with other optional outputs and the dashboard in the same prompt (headings are numbered sequentially as `Five-Sentence Summary`, `Action Items for [User Name]`, then `Accolades for [Name]`):

```text
Use the meeting-transcript-summary skill on examples/sample_meeting_transcript.txt, action items for Sarah Lin, accolades for Marcus Vance, build dashboard.
```

This adds `## 3. Action Items for Sarah Lin`, `## 4. Accolades for Marcus Vance`, and writes `dashboard.html` with the fifth **Accolades** tab enabled.

#### Example 5: Building an Interactive Visual Dashboard for a Project Review
Best when you want to filter tasks by owner, export tasks to CSV for a spreadsheet, or share a visual summary in a web browser.

```text
Use the meeting-transcript-summary skill on the attached operations_review.vtt, build dashboard.
```

**What you get:** The default 2-section Markdown summary plus a self-contained `dashboard.html` file you can open directly in any web browser (with `Executive Brief`, `Interactive Relationship Node Map`, filterable `Action Items`, and `Discussion Record` tabs, plus a 3-way `Light` / `Dark` / `System` theme selector).

#### Example 6: Summarizing a Company Town Hall, Training Webinar, or Lecture
Best when one or more speakers present slides from start to finish without meeting action items.

```text
Use the meeting-transcript-summary skill in presentation mode on this transcript:

[Paste or attach your webinar or town hall transcript]
```

**What you get:** A start-to-finish chronological bullet summary organized by slide or presentation segment, without irrelevant meeting sections or fabricated tasks. Add `, build dashboard` to also generate an interactive slide-by-slide relationship map in `dashboard.html`.

#### Example 7: Ready-to-Copy Raw Text for Wikis or Documents
If you want to paste clean Markdown into a team wiki or shared document repository, request dual output:

```text
Use the meeting-transcript-summary skill on the attached budget_sync.txt. Provide dual output with both rendered markdown and a raw markdown code block.
```

### Step 3: Share or Reuse the Summary

- **Email and Word Processors:** Highlight and copy the formatted summary from chat; headings, bullet lists, and tables paste cleanly into email or document editors.
- **Spreadsheets and Project Trackers:** When you generate `dashboard.html`, open the **Action Items** tab and click **Export CSV** or **Export Markdown** to move tasks directly into a spreadsheet or task board.

---

## Integration and Command-Line Setup

### 1. Workspace Skill Registration

1. Copy the skill directory into your workspace skills directory (for example, `.agents/skills/meeting-transcript-summary/` relative to the workspace root).
2. Invoke the skill with a transcript file path or pasted text:
   ```text
   # Default execution (Meeting Mode, 2 core sections only: Executive Summary + Detailed Discussion & Action Items)
   Use the meeting-transcript-summary skill on examples/sample_meeting_transcript.txt

   # With optional 5-short-sentence summary
   Use the meeting-transcript-summary skill on examples/sample_meeting_transcript.txt with a 5 short sentence summary

   # With optional user action plan only (omits 5-sentence summary)
   Use the meeting-transcript-summary skill on examples/sample_meeting_transcript.txt for Marcus Vance

   # With optional verbatim accolades only (does not trigger user action plan)
   Use the meeting-transcript-summary skill on examples/sample_meeting_transcript.txt, accolades for Marcus Vance

   # With interactive dashboard and verbatim accolades (enables the Accolades tab in dashboard.html)
   Use the meeting-transcript-summary skill on examples/sample_meeting_transcript.txt, accolades for Marcus Vance, build dashboard

   # With interactive dashboard, 5-short-sentence summary, user action plan, and accolades
   Use the meeting-transcript-summary skill on examples/sample_meeting_transcript.txt, build dashboard, with 5 short sentence summary, action items for Sarah Lin, accolades for Marcus Vance

   # Presentation Mode (chronological summary only, no dashboard)
   Use the meeting-transcript-summary skill in presentation mode on examples/sample_presentation_transcript.txt
   ```

### 2. Web Assistant and Enterprise Skill Package Configuration

- **Skill Directory or Archive Upload (Agent Skills Standard / Enterprise Platforms):**
  1. Package or copy the skill directory under the folder name `meeting-transcript-summary/` so the parent directory matches `name: meeting-transcript-summary` in [SKILL.md](SKILL.md) (`description` stays within the `1,024`-character Agent Skills frontmatter limit for automatic progressive-disclosure indexing).
  2. Upload or import the `meeting-transcript-summary/` directory (or `.zip` archive containing [SKILL.md](SKILL.md), `templates/`, `references/`, and `scripts/`) in your platform's Skills panel.
- **Manual Custom Instructions Paste:**
  1. Open your assistant's custom instructions or skills panel and create `meeting-transcript-summary`.
  2. Paste [SKILL.md](SKILL.md) into the instruction body and optionally attach [references/transcript_formats.md](references/transcript_formats.md), [references/dashboard_ui_guide.md](references/dashboard_ui_guide.md), [references/quality_checklist.md](references/quality_checklist.md), and [DESIGN.md](DESIGN.md).

### 3. Command-Line Transcript Preprocessing

Use [scripts/clean_transcript.py](scripts/clean_transcript.py) to strip WebVTT or SRT cue numbers and timestamps before passing a transcript into a CLI workflow:

```bash
# 1. Normalize raw WebVTT or SRT files into consolidated speaker blocks
python3 scripts/clean_transcript.py raw_recording.vtt --output cleaned_transcript.txt

# 2A. Default Execution: Meeting Mode (2 core sections only, no 5-sentence summary, no user action plan, no dashboard)
cat cleaned_transcript.txt | agent-cli --prompt "Execute meeting-transcript-summary"

# 2B. Meeting Mode + Optional 5-Short-Sentence Summary (adds Section 3: Five-Sentence Summary)
cat cleaned_transcript.txt | agent-cli --prompt "Execute meeting-transcript-summary with 5 short sentence summary"

# 2C. Meeting Mode + Optional User Action Plan Only (adds Section 3: Action Items for Marcus Vance)
cat cleaned_transcript.txt | agent-cli --prompt "Execute meeting-transcript-summary for Marcus Vance"

# 2D. Meeting Mode + Optional Verbatim Accolades Only (adds Section 3: Accolades for Marcus Vance)
cat cleaned_transcript.txt | agent-cli --prompt "Execute meeting-transcript-summary, accolades for Marcus Vance"

# 2E. Meeting Mode + 5-Short-Sentence Summary + User Action Plan + Accolades + Dashboard (5 sections + writes dashboard.html)
cat cleaned_transcript.txt | agent-cli --prompt "Execute meeting-transcript-summary, include 5 short sentence summary, action items for Sarah Lin, accolades for Marcus Vance, build dashboard"

# 2F. Presentation Mode Override (chronological summary only)
cat cleaned_transcript.txt | agent-cli --prompt "Execute meeting-transcript-summary in presentation mode"

# 2G. Presentation Mode Override + Dashboard (chronological summary + writes dashboard.html)
cat cleaned_transcript.txt | agent-cli --prompt "Execute meeting-transcript-summary in presentation mode, build dashboard"
```

---

## Detailed Output Specifications

### Mode 1: Meeting Mode (`meeting mode`)

#### 1. Executive Summary (`<= 120 words` Ceiling, Scannable in <30s)
- **Meeting Objective:** 1 direct sentence (`<= 25 words`) defining the primary goal.
- **Key Decisions Made:** Max 3-5 direct 1-line bullets (`<= 18 words/bullet`; 1-2 bullets on brief `< 400`-word transcripts) of approved choices.
- **Strategic Outcomes and Impact:** Max 2-4 direct 1-line bullets (`<= 18 words/bullet`) citing explicit metrics, savings, or operational impacts.
- **Critical Risks and Blockers:** Max 2-4 direct 1-line bullets (`<= 18 words/bullet`) of unresolved dependencies or gates (`None stated` if none).

#### 2. Detailed Discussion Record and Action Items
- **Logical Topic Organization:** Groups dialogue by subject matter rather than chronological speaker turns (consolidating into a single topic block on brief single-topic meetings).
- **Key Points (Bullet-First, Fact-First):** 2-5 direct factual bullets per topic (`<= 22 words/bullet`; 1-3 bullets on brief `< 400`-word transcripts) preserving every spec, benchmark, number, and constraint without speaker-turn narration or external explanations.
- **Trade-offs & Rationale (Conditional):** Included only when alternatives were weighed or debated (1-3 bullets or 1 tight line explaining why Option A beat Option B).
- **Decision / Status:** 1 concise line (`<= 18 words`) stating the final agreement or open status.
- **Action Items Table:** Four aligned columns with concise, verb-first cells (`<= 15 words/cell`):
  - `Action Item`: Concrete task description.
  - `Assigned To`: Designated owner name or `Unassigned` if not stated.
  - `Deadline`: Stated date, milestone, or `Not Specified`.
  - `Acceptance Criteria / Target Deliverable`: Specific artifact, sign-off, or outcome required (without repeating the task column).

#### Optional Section: Five-Sentence Summary (Default: `no` - Created Only When User Asks)
- Omitted by default. Generated as `## 3. Five-Sentence Summary` **only** when explicitly requested in the prompt (e.g., `"with 5 short sentence summary"`, `"include 5-sentence summary"`, `"add 5 sentence summary"`).
- Strictly 5 short, complete sentences in a single paragraph (`<= 18 words/sentence`, `<= 85 words` total) summarizing scope, core problem, primary decision, secondary requirement/impact, and immediate timeline.

#### Optional Section: Action Items for [User Name] (Default: `none` - Created Only When User Name Is Specified)
- Omitted by default. Generated **only** when a user name is provided in the prompt (numbered `## 3. Action Items for [User Name]` when the Five-Sentence Summary is omitted, or `## 4. Action Items for [User Name]` when both optional sections are requested).
- Single brief paragraph (`<= 75 words`, 1-3 sentences) combining the user's assigned tasks, concrete deliverables, and deadlines (or one factual sentence if zero tasks were assigned).

#### Optional Section: Accolades for [Name] (Default: `none` - Created Only When Explicitly Requested)
- Omitted (and not searched for) by default. Generated **only** when explicitly requested in the prompt (e.g., `"accolades for Joe"`, `"accolades for Billy"`, `"include accolades for Marcus Vance"`, `"accolades: Sarah Lin"`). Does **not** trigger `Action Items for [User Name]` on its own.
- Numbered sequentially (`## 3.`, `## 4.`, or `## 5.`) after any requested `Five-Sentence Summary` and `Action Items for [User Name]` sections.
- Lists each accolade as an exact, unmodified verbatim quote taken directly from the transcript (prefixed with `**[Speaker Name]:** ` when identifiable, or quote-only otherwise), ignoring routine turn-handoff pleasantries and never generating or paraphrasing quotes.
- If zero accolades exist for the requested name, still emits the section stating `There are no accolades for [Name].`.

---

### Mode 2: Presentation Mode (`presentation mode`)

#### Chronological Presentation Summary
- **Header Metadata:** Presentation Title (`# Presentation Summary: [Title]`), Date (`YYYY-MM-DD`), and `Presenter(s)`.
- **Strict Start-to-Finish Chronological Order:** Segments the transcript into sequential numbered sections (`### 1. [Segment Title]`, `### 2. [Segment Title]`, ...) matching the exact chronological order presented.
- **Direct Chronological Bullets:** 3-5 fact-dense bullets per segment (`<= 22 words/bullet`) capturing technical details, metrics, inline slide/visual citations (e.g., `(Slide 1 chart)`), demo steps, and takeaways -- omitting per-segment `Presenter:` lines for single-presenter talks and avoiding `"presenter explained/noted"` framing.
- **Omitted Sections:** Excludes Executive Summary, Action Items table, Five-Sentence Summary, User-Specific Action Items section, and Accolades section.

---

## Interactive Web Dashboards (Tailored by Mode)

By default, no dashboard is built (`dashboard = no dashboard`). Only when explicitly requested in the prompt (e.g., `"yes dashboard"`, `"build dashboard"`, `"create dashboard"`, `"with dashboard"`), a standalone offline-capable HTML/CSS/JavaScript file is written to `dashboard.html` in accordance with [DESIGN.md](DESIGN.md).

### 1. Meeting Mode Dashboard ([templates/meeting_dashboard_template.html](templates/meeting_dashboard_template.html))
Four core tabs designed for multi-participant meetings, plus a conditional fifth tab for accolades:
- **Executive Brief:** Displays monospaced KPI counts, SVG benchmark comparison chart, topic-by-owner coverage heatmap, and a flat 2x2 summary grid.
  ![Executive Brief](assets/dashboard_executive_brief.png)
- **Interactive Relationship Node Map:** SVG node-link topology connecting the core meeting goal to discussed topics with directed relationship edges (`Enforces`, `Requires`, `Gates`) and a slide-out Detail Inspector drawer.
  ![Relationship Node Map](assets/dashboard_knowledge_graph.png)
- **Action Items:** View toggle (`Monospace Table` | `Owner Lanes`), live search, owner dropdown filter, and CSV/Markdown export buttons.
  ![Action Items](assets/dashboard_action_items.png)
- **Discussion Record:** Collapsible topic rows containing the structured discussion record.
- **Accolades (Conditional -- Shown Only When Requested):** Hidden by default when `MEETING_DATA.accolades` is `null`. Displayed whenever accolades are requested in the prompt, showing exact verbatim transcript quotes with optional speaker attribution (or `There are no accolades for [Name].` when empty). The sample [dashboard.html](dashboard.html) enables this tab for `Marcus Vance`.

### 2. Presentation Mode Dashboard ([templates/presentation_dashboard_template.html](templates/presentation_dashboard_template.html))
Tailored for presentations where conceptual structure and chronological progression matter most:
- **Interactive Relationship Node Map (Default Active Tab on Load):**
  - Connects the central `CORE THEME` node to chronological segment nodes labeled with sequence badges (`#1`, `#2`, `#3`, ...) and short titles.
  - Displays sequential progression edges (`Next: Slide 4`, `Solved by`) and conceptual links (`Accelerated by`, `Validated in`).
  - Clicking any node opens the **Slide / Segment Detail Inspector Drawer** showing **What Was Presented & Said**, **Slide Visuals, Demos & Metrics Cited**, and **Stated Key Takeaway**.
- **Chronological Walkthrough (Tab 2):**
  - Sequential numbered timeline accordions (`#01` through `#0N`) with Expand All / Collapse All controls and one-click Markdown export.
- **Omitted Meeting Views:** Excludes Executive Brief metrics and Action Items tabs.

![Presentation Mode Relationship Node Map Dashboard](assets/dashboard_presentation_knowledge_graph.png)

### Templates, Specifications, and Reference Guides
- Design Specification: [DESIGN.md](DESIGN.md)
- Product Requirements Document: [prd.md](prd.md)
- Meeting Mode Template: [templates/meeting_dashboard_template.html](templates/meeting_dashboard_template.html)
- Presentation Mode Template: [templates/presentation_dashboard_template.html](templates/presentation_dashboard_template.html)
- Working Meeting Dashboard Example: [examples/sample_meeting_dashboard.html](examples/sample_meeting_dashboard.html)
- Working Presentation Dashboard Example: [examples/sample_presentation_dashboard.html](examples/sample_presentation_dashboard.html)
- UI Architecture Guide: [references/dashboard_ui_guide.md](references/dashboard_ui_guide.md)

---

## Core Rules and Constraints

- **Anti-Bloat Compression Guardrails (Never Longer Than Source):** Generated summaries (measured in **total words**, including headings and table cells) are strictly shorter than the cleaned source transcript (`<= 65%` with proportional scaling for `< 400`-word brief transcripts; **35%-55%** target and `<= 65%` default ceiling / `< 75%` with optional sections / `<= 60%` Presentation ceiling for `400-1,500`-word transcripts; **25%-45%** / `<= 50%` for `1,500-3,000` words; **10%-25%** and generally `<= 1,100-1,400` words for long sessions) while keeping 100% of concrete metrics, technical specs, decisions, and action items.
- **Fact-First Synthesis (Zero "He Said / She Said" Narration):** Discussion and presentation bullets report facts, architecture, trade-offs, and decisions directly without speaker-turn narration (*"David said..."*, *"Dr. Thorne explained..."*). Personal names appear strictly in headers, Action Items `Assigned To` / optional `Action Items for [User Name]`, multi-presenter transitions, material sign-off gates/unresolved disagreements, or optional `Accolades for [Name]` (exact verbatim quotes and optional speaker attribution).
- **Zero Cross-Section Duplication:** Technical details and rationale appear once in Section 2 rather than repeating across the Executive Summary, topic sub-blocks, and Action Items deliverable cells.
- **Default-Driven Single-Turn Execution (`Mode = meeting`, `Dashboard = no dashboard`, `5-Sentence Summary = no`, `User Action Plan = none`, `Accolades = none`):** When invoked with a transcript, execution runs immediately in one turn without prompting for mode, dashboard preference, 5-sentence summary preference, user name, or accolades target.
- **Pure Factual Grounding (Zero Hallucination):** Output contains strictly facts, decisions, numbers, slide descriptions, and arguments stated in the source transcript.
- **No External Explanations:** Reports exclusively what speakers articulated during the session without adding external definitions or tutorials.
- **Zero Extrapolation:** Unstated owners or deadlines in Meeting Mode are recorded explicitly as `Unassigned` or `Not Specified`; unstated transcript dates default to the current date (`YYYY-MM-DD`).

---

## Quality Audit and Examples

Generated outputs are verified against [references/quality_checklist.md](references/quality_checklist.md) and [DESIGN.md](DESIGN.md). Complete synthetic reference inputs, summaries, and interactive dashboards for both modes are available in `examples/`:

### Meeting Mode Examples
- Input Transcript: [examples/sample_meeting_transcript.txt](examples/sample_meeting_transcript.txt)
- Default 2-Section Output Summary: [examples/sample_output_summary.md](examples/sample_output_summary.md)
- Interactive Meeting Dashboard: [examples/sample_meeting_dashboard.html](examples/sample_meeting_dashboard.html)

### Presentation Mode Examples
- Input Presentation Transcript: [examples/sample_presentation_transcript.txt](examples/sample_presentation_transcript.txt)
- Chronological Output Summary: [examples/sample_presentation_summary.md](examples/sample_presentation_summary.md)
- Interactive Presentation Dashboard: [examples/sample_presentation_dashboard.html](examples/sample_presentation_dashboard.html)

---

## License

This project is licensed under the Apache License, Version 2.0. See the [LICENSE](LICENSE) file for details.
