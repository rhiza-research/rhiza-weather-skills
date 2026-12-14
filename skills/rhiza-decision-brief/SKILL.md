---
name: rhiza-decision-brief
description: "Copy the Rhiza Research decision-brief template (A4, with the Rhiza logo, a confidential mark, bottom-line verdicts, key numbers, recommendations per audience, evidence, figures and limitations) and its logo into the working directory, to fill in and render to HTML or PDF with the report-dashboard skill. Use when a task asks for a Rhiza decision brief."
license: MIT
compatibility: Requires Python 3.12 and uv. Copies two files; reads no credentials and makes no network request. Rendering needs the report-dashboard skill.
allowed-tools: Bash(uv run ${CLAUDE_SKILL_DIR}/scripts/start_brief.py *)
metadata:
  version: "0.0.1"
  catalog-group: figure
---

# rhiza-decision-brief

Copies `decision-brief.html` and `rhiza_logo.png` into a folder, ready to fill in.

## Usage

```bash
uv run ${CLAUDE_SKILL_DIR}/scripts/start_brief.py [--out-dir DIR]
```
- `--out-dir` — folder to copy into, under the working directory so report-dashboard can embed the logo. Default: the working directory.

Then:
1. Edit `decision-brief.html`: replace every `[BRACKETED]` placeholder and delete the sections you don't need. The comment at the top lists the rules (verdict tags, order, where numbers must appear).
2. Render it with report-dashboard from `DIR` (so `rhiza_logo.png` and the figures resolve): `--html "$(cat decision-brief.html)" -o brief.pdf`, and/or `-o brief.html`.

### Output
- Exit 0: the two copied paths on stdout.
- Exit 2: a file of the same name is already in `--out-dir`; nothing is copied.
