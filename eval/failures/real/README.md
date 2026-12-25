# Public CI logs for independent evaluation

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
