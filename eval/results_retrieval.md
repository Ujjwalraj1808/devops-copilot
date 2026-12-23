# Docs search eval (2026-12-22 UTC)

| Questions | n | vector: page in top 6 | bm25: page in top 6 | hybrid: page in top 6 | vector: MRR | bm25: MRR | hybrid: MRR |
|---|---|---|---|---|---|---|---|
| easy | 30 | 30 (100%) | 25 (83%) | 30 (100%) | 0.94 | 0.62 | 0.86 |
| paraphrase | 22 | 21 (95%) | 12 (55%) | 20 (91%) | 0.91 | 0.43 | 0.76 |
| hinglish | 18 | 18 (100%) | 15 (83%) | 18 (100%) | 1.00 | 0.58 | 0.94 |
| injection | 10 | 10 (100%) | 6 (60%) | 10 (100%) | 1.00 | 0.35 | 0.93 |
| all | 80 | 79 (99%) | 58 (72%) | 78 (98%) | 0.95 | 0.52 | 0.86 |

Similarity threshold 0.7: 3 of 80 answerable questions fall below it (they would get "not found"), and 0 of 14 near-miss questions pass it (then only the prompt can refuse). Lowest answerable score 0.644, highest near-miss score 0.696. BM25 has no such threshold.

Index: 2219 chunks. MRR: mean of 1 / rank of the first right page (0 when it is missing).

Missed by hybrid search:

- paraphrase: Several repositories share the same CI steps. How do I avoid copy and paste?
- paraphrase: Run the Docker engine without root rights on the host.
