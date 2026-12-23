# Evaluation

The golden set and results for Fernhollow Assist. Code: `src/fernhollow/evaluation.py`.

## The golden set

[golden.jsonl](golden.jsonl) has 27 synthetic questions:

- 24 **answerable**, each with the document that should be found (`expected_docs`) and words the answer must contain (`must_include`).
- 3 **out of scope** (stock prices, recipes, sport), which must get "I don't know".

## Metrics

| Metric | Question it answers |
|---|---|
| `hit_rate` | Did retrieval find an expected document in the top 4? |
| `mrr` | How high was the first expected document ranked? (1.0 = always first) |
| `precision_at_k` | What fraction of the k positions contain distinct expected documents? |
| `recall_at_k` | What fraction of the distinct expected documents were found? |
| `ndcg_at_k` | How well are expected documents ranked, compared with an ideal ranking? (1.0 is ideal) |
| `keyword_coverage` | Does the answer contain the key facts? |
| `citation_rate` | Does the answer cite at least one source? |
| `refusal_accuracy` | Are out-of-scope questions refused? |
| `avg_prompt_tokens`, `avg_completion_tokens` | How many tokens a question costs (from the model's usage report; 0 for the stub). Used for cost per question in module 01. |
| `avg_latency_ms`, `p95_latency_ms` | How long a question takes, retrieval plus generation. |

These are cheap and deterministic. Model-graded metrics (groundedness, relevance) come in module 09.

The Python retrieval metrics use document IDs, deduplicated in the order of the retrieved chunks.
Here k is the service's chunk retrieval limit (normally 4), so there can be fewer than k
distinct documents; precision still divides by k. nDCG uses binary relevance and discounts
lower ranks. Recall and nDCG are 1 when no documents are expected, but summary retrieval
metrics average only answerable questions, excluding out-of-scope questions. Each item reports
its expected documents, precision, recall and nDCG.

The .NET twin runs the same golden set with `src/dotnet/Fernhollow.Eval`. Its tests check
that the .NET stub gives the same answers and existing metrics as [results/stub.json](results/stub.json),
so regenerate that file when the Python app or golden set changes
([src/dotnet/README.md](../src/dotnet/README.md)). The new retrieval metrics and nDCG gate
are currently Python-only.

## Results

| Date | Profile | Model | hit_rate | mrr | keyword_coverage | citation_rate | refusal_accuracy | File |
|---|---|---|---|---|---|---|---|---|
| 2026-12-03 | stub | stub-extractive + hashing embeddings | 0.958 | 0.938 | 0.812 | 1.0 | 0.667 | [results/stub.json](results/stub.json) |
| _Sunday_ | payg | gpt-5.4-mini + text-embedding-3-small | _pending real run_ | | | | | |
| _later_ | local | llama3.2:3b + nomic-embed-text | _pending real run_ | | | | | |

**How to read the stub row.** The stub "model" copies sentences that share words with the question, and the stub embeddings are word hashes. The row proves the pipeline and the harness work end to end, with no network. It says nothing about AI quality. Its imperfect refusal score is expected: a word-matching stub cannot tell that "Fernhollow shares" is off-topic. CI fails if the stub hit rate or nDCG@k drops below 0.9, which catches broken chunking or retrieval code. The current stub nDCG@k is 0.943.

## Run it

```bash
python scripts/run_eval.py --profile stub      # no network
python scripts/run_eval.py --profile local     # docker compose running
python scripts/run_eval.py --profile payg      # after azd up
```

Results go to `eval/results/<profile>-<date>.json`. When a challenge asks for evidence, commit the before and after files and add a row to the table above.
To enforce an nDCG threshold, add `--min-ndcg 0.9`; the command exits nonzero if the
rounded summary nDCG falls below the threshold.

## Adding questions

Add a line to `golden.jsonl`. Keep questions realistic, use only facts from `data/docs`, and give each a new `id`. Adding a hard question that today's pipeline fails is a great first contribution.
