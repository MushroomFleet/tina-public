---
name: {{SKILL_NAME}}
description: {{DESCRIPTION}}
---

# {{SKILL_NAME}}

## Purpose

{{DESCRIPTION}}

Origin: lifecycle Stage 1 script `scripts/{{SCRIPT_FILE}}`, graduated on
{{DATE}} via the TINA relay (see relay/RELAY.md).

## When to use

<!-- skill-creator: refine trigger phrases and contexts here -->

## How to use

Run the bundled script `scripts/{{SCRIPT_FILE}}` with its interpreter:
`python3` for `.py`, `bash` for `.sh`, `pwsh -NoProfile -File` (7+) for `.ps1`.

    <interpreter> scripts/{{SCRIPT_FILE}} [parameters]

<!-- skill-creator: document parameters, expected output, failure modes -->

## Graduation status

- [ ] Formalized by skill-creator (triggers, instructions, references)
- [ ] Eval/test cases authored (train/test split)
- [ ] Formal eval loop passed (run_loop.py / run_eval.py) — evidence path: _______
- [ ] Baked into TINA.psm1 as: _______ (then registered via Register-TINABakedFunction)
