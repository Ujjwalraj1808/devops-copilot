# Public CI logs

## Reviewed development corpus

The supplied `dev/cases.jsonl` references 19 gzip logs. Its labels are AI drafts awaiting human verification.
The scorer displays these development logs as **real dev**. The labels are AI drafts.
The parser was developed on these examples. The 16/16 cause matches measure keyword agreement
on this set and cannot establish accuracy on unseen logs. The three symptom cases are scored separately.
The ordinary rules-only check includes real dev. A model run on this corpus requires explicit selection.

- `uv run python eval/run_failures.py --set real-dev --check` runs the rules locally without writing results.
- `uv run python eval/run_failures.py --set real-dev --llm --pause 5` compares the rules and the configured provider. It writes `dev/results-v2.md` and sends redacted excerpts externally. Review them first. Expect 19 logical model requests. Retries and provider fallbacks can increase the number of HTTP requests. Both scorer versions reuse each response.

## New cases awaiting human labels

Start with a public GitHub Actions log saved outside this checkout. Run
`uv run python scripts/import_real_log.py /path/to/run.log case-id` from the project root.
Input must be a UTF-8 .log or .txt file up to 10 MiB. No network access is needed by the importer.

Each case is one new `<case-id>.json` object with three string fields.

- `id` identifies the case. Use lowercase letters, digits, hyphens or underscores.
- `log` holds normalized, redacted text with line breaks. The importer strips ANSI and keeps the final state of progress lines.
- `expected_cause` starts as an empty string. Leave it empty until a human labels the cause from the evidence, before looking at predictions.

Review every file for secrets and personal data before sharing. Automatic redaction can miss unknown formats.
Keep raw logs out of Git. The importer never overwrites existing labels.
These cases are separate from the synthetic regression sets. Unlabelled cases must never count as abstentions or correct answers.
