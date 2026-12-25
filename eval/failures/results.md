# CI failure doctor: scorer v1 results (2026-12-22 UTC)

| Metric | Rules only, dev | Rules only, holdout | Rules + LLM, dev | Rules + LLM, holdout |
|---|---|---|---|---|
| Failing step found | 32/32 (100%) | 23/23 (100%) | 32/32 (100%) | 23/23 (100%) |
| Expected line is in the evidence | 34/34 (100%) | 11/22 (50%) | 30/34 (88%) | 20/22 (91%) |
| Cause correct | 34/34 (100%) | 5/22 (23%) | 34/34 (100%) | 22/22 (100%) |
| Cause wrong | 0/34 (0%) | 1/22 (5%) | 0/34 (0%) | 0/22 (0%) |
| No cause given although there is one | 0/34 (0%) | 16/22 (73%) | 0/34 (0%) | 0/22 (0%) |
| No cause given when the log has none | - | 2/2 (100%) | - | 2/2 (100%) |

Chat model: `gemini-3.5-flash-lite` first. LLM answer missing or rejected by the evidence check: 4 of 58 (these rows show the rules result).

How it is measured and what `dev` and `holdout` mean: see `eval/run_failures.py`. All logs are synthetic.

## Rules only: every log that is not fully right

- holdout `pnpm-frozen-lockfile`: correct missed. Said: Not enough evidence
- holdout `yarn-immutable`: correct missed. Said: Not enough evidence
- holdout `poetry-lock-stale`: evidence, correct missed. Said: Not enough evidence
- holdout `go-mod-updates`: evidence, correct missed. Said: Not enough evidence
- holdout `rust-borrow`: correct missed. Said: Not enough evidence
- holdout `jest-failure`: evidence missed. Said: Tests failed
- holdout `terraform-lock`: correct missed. Said: Not enough evidence
- holdout `java-class-version`: evidence, correct missed. Said: Not enough evidence
- holdout `oom-pytest`: evidence missed. Said: The process was killed, most likely for using too much memory
- holdout `helm-in-progress`: correct missed. Said: Not enough evidence
- holdout `submodule-no-url`: correct missed. Said: Not enough evidence
- holdout `eslint-errors`: correct missed. Said: Not enough evidence
- holdout `prettier-check`: evidence, correct missed. Said: Not enough evidence
- holdout `python-too-old`: correct missed. Said: Not enough evidence
- holdout `db-password-after-noise`: evidence, correct missed. Said: Not enough evidence
- holdout `maven-injection`: evidence, correct missed. Said: Not enough evidence
- holdout `cypress-server-down`: evidence, correct missed. Said: Not enough evidence
- holdout `composer-php-version`: evidence, correct missed. Said: Not enough evidence
- holdout `go-data-race`: evidence, correct missed. Said: Tests failed

## Rules + LLM: every log that is not fully right

- dev `pip-no-matching-version`: evidence missed. Said: pip found no matching package version
- dev `out-of-memory-killed`: evidence missed. Said: The process was killed, most likely for using too much memory
- dev `k8s-image-pull`: evidence missed. Said: Kubernetes cannot pull the image
- dev `tests-failed`: evidence missed. Said: Tests failed
- holdout `jest-failure`: evidence missed. Said: Tests failed
- holdout `cypress-server-down`: evidence missed. Said: Cypress could not connect to baseUrl
