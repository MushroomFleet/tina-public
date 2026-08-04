# Gate: Lifecycle Stage 2 → 3 (skill → baked module function)

- [ ] skill-creator's FORMAL eval loop passed (run_loop.py / run_eval.py) —
      NOT an informal success streak
- [ ] Eval output artifacts saved on disk (path recorded — Register-TINABakedFunction will demand it)
- [ ] Function name uses an approved verb (checked against Get-Verb) + TINA prefix
- [ ] Comment-based help complete: .SYNOPSIS, .DESCRIPTION, every .PARAMETER, ≥1 .EXAMPLE
- [ ] Logging contract implemented: started / terminal status / retried, sanitized params, duration_ms
- [ ] Fail-soft result object returned; any fail-fast behavior documented in help as an explicit exception
- [ ] Pester tests added under tests/ and green, with the whole suite still green
- [ ] Export-ModuleMember list updated
- [ ] Provenance registered via Register-TINABakedFunction
