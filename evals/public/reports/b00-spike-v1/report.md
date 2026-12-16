# Public benchmark report — b00-spike-v1

**Status: Not Executed**

- Run kind: spike; manifest sha256 `739ed623752fd3ce880f3f7591406d8a22dd9c13580cbdd7da5b6cec8a179d5e`
- Upstream protocol revision: d5c8329422e0a0b834a15874545cb6a74b4f9b26
- B-12 step-down level 0: full scale (all arms x all run seeds x frozen questions)
- Abstention detector: abstain-v1
- Journal validation: Not Executed

## Per dataset × seed (scale: full scale (all arms x all run seeds x frozen questions))

| arm | dataset | seed | status | EM | F1 | contain | selective EM (coverage) | P50 ms | P95 ms | timeout | error | tokens/q | money/q |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| pure_vector | hotpotqa | 101 | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed |
| ag_single_tier | hotpotqa | 101 | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed |
| pure_vector | musique | 101 | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed |
| ag_single_tier | musique | 101 | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed |

## Provider receipts and measurement coverage (scale: full scale (all arms x all run seeds x frozen questions))

| arm | dataset | seed | chat calls/q | prompt_tokens/q | completion_tokens/q | embed_tokens/q | embed_calls/q | rerank_calls/q |
|---|---|---|---|---|---|---|---|---|
| pure_vector | hotpotqa | 101 | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed |
| ag_single_tier | hotpotqa | 101 | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed |
| pure_vector | musique | 101 | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed |
| ag_single_tier | musique | 101 | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed | Not Executed |

## Macro average over datasets (scale: full scale (all arms x all run seeds x frozen questions))

| arm | em_squad | f1_squad | contain_normalized | selective_em |
|---|---|---|---|---|
| pure_vector | Not Executed | Not Executed | Not Executed | Not Executed |
| ag_single_tier | Not Executed | Not Executed | Not Executed | Not Executed |

## Seed variance and clustered intervals (scale: full scale (all arms x all run seeds x frozen questions))

| arm | dataset | F1 mean over seeds | F1 stddev | F1 95% CI (question-clustered) |
|---|---|---|---|---|
| pure_vector | hotpotqa | Not Executed | Not Executed | Not Executed |
| ag_single_tier | hotpotqa | Not Executed | Not Executed | Not Executed |
| pure_vector | musique | Not Executed | Not Executed | Not Executed |
| ag_single_tier | musique | Not Executed | Not Executed | Not Executed |

## Paired AG: single-tier vs registry (scale: full scale (all arms x all run seeds x frozen questions))

| dataset | McNemar EM per seed | ΔF1 (registry − single) | Δlatency ms |
|---|---|---|---|
| hotpotqa | Not Executed | Not Executed | Not Executed |
| musique | Not Executed | Not Executed | Not Executed |

## Risk–coverage (scale: full scale (all arms x all run seeds x frozen questions))

- pure_vector: Not Executed
- ag_single_tier: Not Executed

## Index construction cost (scale: full scale (all arms x all run seeds x frozen questions))

| arm | dataset | status | provider tokens / elapsed ms | money | shared AG index |
|---|---|---|---|---|---|
| pure_vector | hotpotqa | Not Executed | Not Executed | unknown | unknown |
| ag_single_tier | hotpotqa | Not Executed | Not Executed | unknown | unknown |
| pure_vector | musique | Not Executed | Not Executed | unknown | unknown |
| ag_single_tier | musique | Not Executed | Not Executed | unknown | unknown |

Shared AG index receipts repeat for attribution; aggregate spend counts each shared index once.

## Comparability deviations

- AG composer emits long-form answers; EM/F1 use the shared 'Answer:' span rule, so contain_normalized is reported alongside (comparability deviation).
- Per-model charges separate chat, query embedding and rerank usage; missing usage stays null.
- LightRAG exposes final-context chunks; its full pre-truncation ranking is unavailable.
- HippoRAG retains native QA top-K; common context guards apply to provider calls.
- Seeds are forwarded only for supporting models; other trials are independent repeats.
