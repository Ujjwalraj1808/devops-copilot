# CI failure doctor: eval results (2026-12-22 UTC)

| Metric | Rules only, dev | Rules only, holdout |
|---|---|---|
| Failing step found | 32/32 (100%) | 23/23 (100%) |
| Expected line is in the evidence | 34/34 (100%) | 11/22 (50%) |
| Cause correct | 34/34 (100%) | 5/22 (23%) |
| Cause wrong | 0/34 (0%) | 1/22 (5%) |
| No cause given although there is one | 0/34 (0%) | 16/22 (73%) |
| No cause given when the log has none | - | 2/2 (100%) |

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
