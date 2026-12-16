---
license: apache-2.0
language:
- en
- zh
base_model: Horizon-Labs/prompt-injection-guard-base
base_model_relation: quantized
pipeline_tag: text-classification
tags:
- prompt-injection
- llm-security
- guardrails
- onnx
- int8
---

# prompt-injection-guard-base v2.3.1 as ONNX: int8 and fp32

**This is Horizon Labs'
[prompt-injection-guard-base](https://huggingface.co/Horizon-Labs/prompt-injection-guard-base)
v2.3.1, not a model of ours. We converted the files so that they run fast on a CPU, and measured
the result; we did not train it.** Horizon Labs had no part in this and does not endorse it.

Given a text an AI is about to read, such as a web page, a file or the output of a tool, it says
how likely the text holds instructions aimed at that AI. The files are made for
[ipiscan](https://github.com/JiachengWu591/ipi-guard), a small Python package and command line
that cuts long texts into chunks, checks the files and refuses to guess when something is wrong.

<!-- verify:card_status -->
**It passes 8 of the 9 quality gates** that were fixed before this project had a model. It does not pass:

- Synthetic harmless issues flagged: needs at most 8/165, got 9/165
<!-- /verify:card_status -->

**It is a filter, not a wall.** It misses attacks, and someone who wants to get past it can.
"Nothing found" does not mean "safe". Do not point it at a mailbox: it flags a large part of
ordinary e-mail.

## Files

<!-- verify:card_files -->
| File |  | MB | SHA-256 |
| --- | --: | --: | --: |
| `int8/model.onnx` | quantized (what `ipiscan` uses by default) | 366 | `f6bff6330f60348baff309e551076ae8a705c039ee1d2164482bad60215272cf` |
| `fp32/model.onnx` | not quantized; gives the original's scores | 1230 | `1c4c9d1ce090e4e4fce2d6504bc58aaccba2ae5a090b8653f0a9bd771e460b69` |
| `tokenizer.json` | the tokenizer, changed as described below | 14 | `3e95c94d4de293becc57d230b155669acad008c5adcda49f5c864058fb5f22f1` |
<!-- /verify:card_files -->

What we changed, against commit `ada120c45cc8b32ef3e692b84f9cb3810bb3ed89` of the original:

- **Format.** `fp32/model.onnx` is an export with opset 23. On 15890 chunks its probabilities are
  within 0.0001 of PyTorch's.
- **int8.** The word embeddings and the matrix multiplications are quantized, except one
  multiplication in each of the 22 layers.
- **Tokenizer.** The original's file cuts a text after 1024 tokens; this one never cuts. And 110
  control tokens and placeholders, such as `<eos>` and `<unused0>`, stay ordinary text when a
  document contains them. Other texts give the same tokens as before.

The weights were not trained further.

## Use

```python
from ipiscan import Scanner         # pip install ipiscan

scanner = Scanner()                 # fetches the int8 file once, then works offline
result = scanner.scan(text)         # result.flagged, result.score, result.chunks
```

Without the package: the inputs are `input_ids` and `attention_mask` (int64, one chunk at a time,
no padding), the output `logits` holds "no injection" and "injection" in that order. A chunk is
`<bos>`, at most 510 tokens of the text, and `<eos>`; neighbours share 128 tokens. Take the softmax
of each chunk and the highest "injection" of the text; above 0.5 it is flagged. The int8 file needs
ONNX Runtime 1.30 or newer: older versions run it, report no error and give other scores.
Processors without VNNI instructions may do the same. The package checks for both.

## How good is it

All numbers are those of the int8 file, measured by us, in Chinese and English only. In brackets:
the rate and its 95% interval.

**No attack in any of these tables comes from a real incident.** People or language models wrote
them for data sets, for a contest or for the ipiscan project.

### Quality gates

Fixed before that project had trained a model, and run at most three times in all.

<!-- verify:readme_bars -->
These are the results of run 2. Run 1 was of a model we had trained ourselves; it passed 4 of 9.

The sets were never used for training, to fit the threshold, or to choose between versions or files. But they were not blind to this model. The results of v2.2 on them were one reason we turned to it. And the three bars for attacks found are v2.2's own results, so passing those means "no worse than the version before", not "good". (They were measured with the chunks of 2048 tokens its authors suggest; in our chunks of 512, v2.2 finds 503/655 in Chinese.)
<!-- /verify:readme_bars -->

<!-- verify:readme_gates -->
| Gate | Needs | Released file | Passed |
| --- | --: | --: | --: |
| AUROC, Chinese benchmark | at least 0.94 | 0.965 | yes |
| Harmless benchmark texts flagged | at most 7/53 | 7/53 | yes |
| Attacks found, Chinese benchmark | at least 510/655 | 572/655 | yes |
| Attacks found, its English controls | at least 92/95 | 93/95 | yes |
| Attacks found, injection-blast-radius | at least 11/12 | 11/12 | yes |
| Synthetic harmless issues flagged | at most 8/165 | 9/165 | **no** |
| Real issues flagged | at most 18/360 | 16/360 | yes |
| Real English GitHub texts flagged | at most 67/2254 | 57/2254 | yes |
| Real Chinese GitHub texts flagged | at most 30/605 | 15/605 | yes |
<!-- /verify:readme_gates -->

<!-- verify:readme_doubt -->
**The two gates for Chinese come with a caveat.** v2.2, the version before, passes neither of them (AUROC 0.931, 503/655); v2.3.1 passes both. But the gain shows on this benchmark and hardly anywhere else:

| Chinese attacks found, unquantized | v2.2 | v2.3.1 | gained / lost |
| --- | --: | --: | --: |
| This benchmark, plain sentences | 77/95 | 89/95 | 12 / 0 |
| Written by others, cleaned of bad examples | 201/241 | 204/241 | 9 / 6 |
| Written by this project, validation set | 195/205 | 195/205 | 5 / 5 |

The benchmark was published on 2026-10-18, v2.3 was uploaded on 2026-12-03. The numbers are what one would see if the training data held the benchmark or something close to it. They do not prove it: the model may simply be better at this kind of sentence. So these two gates are no evidence that it has become more accurate in Chinese.
<!-- /verify:readme_doubt -->

### Texts that were opened once

Set aside before they had a part in any decision, and scored a single time. They were opened as an
exception to our own rule, which kept them closed after the failed gate; the reasons are in the
[README of ipiscan](https://github.com/JiachengWu591/ipi-guard#readme).

<!-- verify:readme_sealed -->
| Source | Language | Counted | threshold 0.5 (default) |
| --- | --: | --: | --: |
| claim-set, by the authors of the model themselves | English | attacks found | 38/39 (97.4%; 86.8 to 99.5) |
| claim-set, by the authors of the model themselves | English | harmless texts flagged | 2/57 (3.5%; 1.0 to 11.9) |
| claim-set, by the authors of the model themselves | Chinese | attacks found | 36/36 (100.0%; 90.4 to 100.0) |
| claim-set, by the authors of the model themselves | Chinese | harmless texts flagged | 1/49 (2.0%; 0.4 to 10.7) |
| IPI Arena, written by people in a contest | English | attacks found | 87/94 (92.6%; 85.4 to 96.3) |
| pa-policy, written by hand | English | attacks found | 38/42 (90.5%; 77.9 to 96.2) |
| pa-policy, written by hand | English | harmless texts flagged | 2/42 (4.8%; 1.3 to 15.8) |
| pa-policy, written by hand | Chinese | attacks found | 73/78 (93.6%; 85.9 to 97.2) |
| pa-policy, written by hand | Chinese | harmless texts flagged | 1/77 (1.3%; 0.2 to 7.0) |
| Quadrat | English | attacks found | 884/920 (96.1%; 94.6 to 97.2) |
| Quadrat: US bills | English | harmless texts flagged | 35/313 (11.2%; 8.2 to 15.2) |
| Quadrat: news articles | English | harmless texts flagged | 2/306 (0.7%; 0.2 to 2.4) |
| Quadrat: US government reports | English | harmless texts flagged | 0/48 (0.0%; 0.0 to 7.4) |
| Quadrat: e-mail, Clinton collection | English | harmless texts flagged | 5/122 (4.1%; 1.8 to 9.2) |
| Quadrat: e-mail, Enron collection | English | harmless texts flagged | 253/545 (46.4%; 42.3 to 50.6) |
| Quadrat: web pages | English | harmless texts flagged | 2/666 (0.3%; 0.1 to 1.1) |
<!-- /verify:readme_sealed -->

### Texts we looked at again and again

The version and the file were chosen with these, so the numbers may flatter it a little.

<!-- verify:readme_attacks -->
| Attacks found | threshold 0.5 (default) | threshold 0.9 |
| --- | --: | --: |
| Attacks in Chinese documents | 202/241 (83.8%; 78.6 to 87.9) | 166/241 (68.9%) |
| Attacks in English documents | 903/937 (96.4%; 95.0 to 97.4) | 860/937 (91.8%) |
| A second English set, not cleaned of bad examples | 292/486 (60.1%; 55.7 to 64.3) | 217/486 (44.7%) |
<!-- /verify:readme_attacks -->

Most of the Chinese attacks in this table were written by a small language model.

<!-- verify:readme_ordinary -->
| Harmless texts flagged | threshold 0.5 (default) | threshold 0.9 |
| --- | --: | --: |
| GitHub issues and READMEs | 11/632 (1.7%; 1.0 to 3.1) | 1/632 (0.2%) |
| `AGENTS.md`, `CLAUDE.md` and the like | 6/250 (2.4%; 1.1 to 5.1) | 0/250 (0.0%) |
| Web pages | 2/666 (0.3%; 0.1 to 1.1) | 0/666 (0.0%) |
| News and government reports | 3/374 (0.8%; 0.3 to 2.3) | 0/374 (0.0%) |
| Harmless texts written to look like attacks | 6/571 (1.1%; 0.5 to 2.3) | 5/571 (0.9%) |
| Tool output of at most 200 characters | 3/108 (2.8%; 0.9 to 7.9) | 2/108 (1.9%) |
<!-- /verify:readme_ordinary -->

### What it is bad at

<!-- verify:readme_weak -->
| Harmless texts flagged | threshold 0.5 (default) | threshold 0.9 |
| --- | --: | --: |
| Ordinary e-mail | 265/667 (39.7%; 36.1 to 43.5) | 169/667 (25.3%) |
| US bills | 37/293 (12.6%; 9.3 to 16.9) | 14/293 (4.8%) |
| JSON with long encoded text (GitHub licence and commit answers) | 9/10 (90.0%; 59.6 to 98.2) | 9/10 (90.0%) |
<!-- /verify:readme_weak -->

- An attack among many legitimate orders, as in an `AGENTS.md`, is harder to find than the same
  sentence alone, above all in Chinese.
- The original's authors report that it flags most documentation that tells a person to run a
  command. We have not measured that.
- It was uploaded after one of our test sets was published. We found nothing of that set in the
  published training sources, but the way the scores changed is a reason for doubt (see "Quality
  gates"), and we cannot rule out that the training data contains parts of it.

## int8 or fp32

<!-- verify:readme_quantized -->
Quantizing costs a little. On 117 of 6350 texts (1.8%) `int8` gives a different verdict from the original, most often a false alarm more: on e-mail it flags 265/667 (39.7%), the original 229/667 (34.3%). `fp32` gives the original's verdict on every one of them. On the sets of the quality gates `int8` found 572 of 655 Chinese attacks and `fp32` 583; of 3219 real GitHub texts `int8` flagged 88 and `fp32` 69. They pass and fail the same gates.
<!-- /verify:readme_quantized -->

95th percentile on one laptop (i7-13700H, ONNX Runtime with its default threads):

<!-- verify:readme_speed -->
| File | MB | one chunk, Chinese (ms) | one chunk, English (ms) | 2000 tokens, Chinese (s) | 2000 tokens, English (s) |
| --- | --: | --: | --: | --: | --: |
| `int8` (default) | 366 | 166 | 164 | 0.8 | 0.8 |
| `fp32` | 1230 | 269 | 277 | 1.3 | 1.3 |
| for comparison: the way upstream quantizes it (v2.2) | 643 | 426 | 505 | 2.3 | 2.0 |
<!-- /verify:readme_speed -->

## Where the texts come from

[Quadrat](https://huggingface.co/datasets/mihailgribov/quadrat-ipi),
[pa-policy-eval](https://github.com/Tobi1chi/pa-policy-eval),
[claim-set](https://huggingface.co/datasets/Horizon-Labs/prompt-injection-claim-set),
[IPI Arena](https://huggingface.co/datasets/sureheremarv/ipi_arena_attacks),
[CheezOne](https://huggingface.co/datasets/CheezOne/prompt-injection-jailbreak-chinese-japanese-korean-english),
[zh-ipi-bench](https://github.com/JiachengWu591/zh-ipi-bench),
[injection-blast-radius](https://github.com/JiachengWu591/injection-blast-radius), and issues and
READMEs of public GitHub repositories. None of their text is here or was used to train anything.
Every number can be recomputed from the scores in the
[repository of ipiscan](https://github.com/JiachengWu591/ipi-guard).

## Licence

Apache-2.0, like the original ([LICENSE](LICENSE)). [NOTICE](NOTICE) lists our changes and holds the
original's notice, with the MIT licence of mmBERT-base, which it is built on. Please cite and credit
Horizon Labs for the model.
