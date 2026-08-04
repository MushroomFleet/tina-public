---
name: {{SKILL_NAME}}
description: {{DESCRIPTION}}
---

# {{SKILL_NAME}}

## Purpose

{{DESCRIPTION}}

Origin: lifecycle Stage 1 script `scripts/{{SCRIPT_FILE}}`, graduated on
{{DATE}} via the TINA relay (see TINA-dev/relay/RELAY.md).

## When to use

<!-- skill-creator: refine trigger phrases and contexts here -->

## How to use

Run the bundled script with pwsh 7+:

    pwsh -NoProfile -File scripts/{{SCRIPT_FILE}} [parameters]

<!-- skill-creator: document parameters, expected output, failure modes -->

## Graduation status

- [ ] Formalized by skill-creator (triggers, instructions, references)
- [ ] Eval/test cases authored (train/test split)
- [ ] Formal eval loop passed (run_loop.py / run_eval.py) — evidence path: _______
- [ ] Baked into TINA.psm1 as: _______ (then registered via Register-TINABakedFunction)
