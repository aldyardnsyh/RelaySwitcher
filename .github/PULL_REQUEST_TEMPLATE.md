## Summary
Brief description of the change and why it is needed.

## Verification
- [ ] `python -m py_compile` passes on changed Python files
- [ ] `python -m unittest discover -s tests -p "test_*.py"` passes
- [ ] `node --check ui/app.js` passes (if `ui/` changed)
- [ ] Commit messages follow Conventional Commits (`feat`, `fix`, `docs`, `refactor`, `test`, `ci`, `chore`)

## Hygiene and Security Checklist
- [ ] No runtime files committed (`hub.db*`, `config.json`, `bridge_state.json`, `*.log`, `*.pid`, `*.lnk`)
- [ ] No secrets, tokens, cookies, or personal absolute paths added
- [ ] No IP/WARP rotation, rate-limit evasion, or browser cookie scraping introduced
