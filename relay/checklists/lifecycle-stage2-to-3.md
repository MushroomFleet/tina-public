# Gate: Lifecycle Stage 2 → 3 (skill → baked module function)

- [ ] skill-creator's FORMAL eval loop passed (run_loop.py / run_eval.py) —
      NOT an informal success streak
- [ ] Eval output artifacts saved on disk (path recorded — Register-TINABakedFunction will demand it)
- [ ] Function name uses an approved verb (checked against Get-Verb) + TINA prefix
      (Python port: snake_case verb_noun using the same verbs)
- [ ] Comment-based help complete: .SYNOPSIS, .DESCRIPTION, every .PARAMETER, ≥1 .EXAMPLE
      (Python port: docstring with summary, description, Args:, ≥1 Example:)
- [ ] Logging contract implemented: started / terminal status / retried, sanitized params, duration_ms
- [ ] Fail-soft result object returned; any fail-fast behavior documented in help as an explicit exception
- [ ] Pester tests added under tests/ and green, with the whole suite still green
      (Python port: unittest under tests/python/, whole suite green)
- [ ] Export-ModuleMember list updated (Python port: `__all__` in TINA/tina.py)
- [ ] Provenance registered via Register-TINABakedFunction
