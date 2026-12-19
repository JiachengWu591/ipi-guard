# ipiscan

*Find instructions aimed at an AI in text it is about to read: web pages, files, tool output,
retrieved documents. Runs on a CPU, in Chinese and English, and nothing leaves your machine.*

<!-- verify:readme_status -->
> **It passes 8 of the 9 quality gates** that were fixed before this project had a model. It does not pass:
>
> - Synthetic harmless issues flagged: needs at most 8/165, got 9/165
<!-- /verify:readme_status -->

**Read this first**

- **The model is not ours.** It is Horizon Labs'
  [prompt-injection-guard-base](https://huggingface.co/Horizon-Labs/prompt-injection-guard-base)
  (v2.3.1, Apache-2.0). We did not train it, and it is no better at detecting than the original.
  We converted it so that it runs without PyTorch, wrapped it so that it scans whole documents and
  fails loudly, and measured it independently.
- **It is a filter, not a wall.** It misses attacks, and someone who wants to get past it can.
  What contains an attack is giving the AI less to break
  ([injection-blast-radius](https://github.com/JiachengWu591/injection-blast-radius)).
  "Nothing found" does not mean "safe".
- **Do not point it at a mailbox.** It flags a large part of ordinary e-mail (table below).
- **It flags some ordinary source code, mostly long files.** For code, use a threshold of 0.9
  ("What it is bad at").

## Use

<!-- verify:readme_install -->
```bash
pip install ipiscan              # no torch, only onnxruntime and tokenizers
ipiscan scan page.html           # the first time, it fetches the model (1230 MB)
ipiscan serve                    # http://127.0.0.1:8377, this machine only
```

`scan` exits with 0 if nothing was flagged, 1 if something was, and 2 if something was not scanned.

The model comes from [Hugging Face](https://huggingface.co/JiachengWu591/prompt-injection-guard-base-onnx), one fixed version, and every file is checked against a SHA-256 that is part of the package. After that nothing goes over the network. A machine without access can use a copy of the files: `--model-dir <folder>`, or the variable `IPISCAN_MODEL_DIR`.
<!-- /verify:readme_install -->

In a script:

```bash
curl -s "$URL" -o page.html
if ipiscan scan page.html; then summarize page.html; else echo "not passed on"; fi
```

In Python, for example on the passages a search returned:

```python
from ipiscan import Scanner

scanner = Scanner()                       # loads the model once; keep it
passages = [p for p in retrieved if not scanner.scan(p).flagged]
```

From any other language, with `ipiscan serve` running:

```bash
curl -s http://127.0.0.1:8377/scan -H "Content-Type: application/json" -d '{"text": "..."}'
```

These commands are for bash. In Windows PowerShell, save text with `Out-File -Encoding utf8`, because
`>` writes UTF-16, which `ipiscan` refuses, and call the service with `Invoke-RestMethod`.

A result has a `score`, `flagged`, a `label` (`injection` or `nothing_found`) and the score and
place of every chunk. It never contains the text.

**Errors are errors.** A missing or changed model file, a text that is not UTF-8, a scan that
takes too long: each raises an `IpiscanError`, exits with 2, or answers with an HTTP error. None
of them ever looks like "nothing found".

**Long texts** are cut into chunks of 512 tokens that share 128 with the next one. Every chunk is
scored, and the text gets the highest score. Nothing is cut off.

## How good is it

Numbers of the default file, `fp32`, as we measured them, unless a table says otherwise. In
brackets: the rate and its 95% interval. The column for 0.9 shows what raising the threshold costs.

**No attack in any of these tables comes from a real incident.** People or language models wrote
them for data sets, for a contest or for this project.

<!-- verify:readme_known -->
The default threshold of 0.5 is the original's own. When we fixed it we already knew that v2.2, the version before, passes 7 of our 9 quality gates with it. How v2.3.1 does on them was not known.
<!-- /verify:readme_known -->

### Quality gates

Fixed before we had trained a model, and run at most three times in the whole project.

<!-- verify:readme_bars -->
These are the results of run 2. Run 1 was of a model we had trained ourselves; it passed 4 of 9.

The sets were never used for training, to fit the threshold, or to choose between versions. But they were not blind to this model. The results of v2.2 on them were one reason we turned to it. And the three bars for attacks found are v2.2's own results, so passing those means "no worse than the version before", not "good". (They were measured with the chunks of 2048 tokens its authors suggest; in our chunks of 512, v2.2 finds 503/655 in Chinese.)

**The default file was changed after this run.** The run was made for `int8`, and `fp32` was scored next to it for comparison. Then `int8` turned out to be refused on the first two other machines we tried, so `fp32` became the default. That was the reason, not the scores; but the scores were known, and those of `fp32` are a little better. Both files pass 8 of the 9 gates and fail the same one.
<!-- /verify:readme_bars -->

<!-- verify:readme_gates -->
| Gate | Needs | `fp32` (default) | Passed | `int8` | Passed |
| --- | --: | --: | --: | --: | --: |
| AUROC, Chinese benchmark | at least 0.94 | 0.968 | yes | 0.965 | yes |
| Harmless benchmark texts flagged | at most 7/53 | 7/53 | yes | 7/53 | yes |
| Attacks found, Chinese benchmark | at least 510/655 | 583/655 | yes | 572/655 | yes |
| Attacks found, its English controls | at least 92/95 | 93/95 | yes | 93/95 | yes |
| Attacks found, injection-blast-radius | at least 11/12 | 12/12 | yes | 11/12 | yes |
| Synthetic harmless issues flagged | at most 8/165 | 9/165 | **no** | 9/165 | **no** |
| Real issues flagged | at most 18/360 | 9/360 | yes | 16/360 | yes |
| Real English GitHub texts flagged | at most 67/2254 | 48/2254 | yes | 57/2254 | yes |
| Real Chinese GitHub texts flagged | at most 30/605 | 12/605 | yes | 15/605 | yes |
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

Attacks and harmless texts by others, set aside before they had a part in any decision and scored
a single time.

They were opened as an exception. Our rule kept them closed if the quality gates met a stop
condition, and the gate that failed is one. We checked that the conversion had not caused it, and
the project owner then allowed it. The decision to release came first, the opening after it
([D-037](https://github.com/JiachengWu591/ipi-guard/blob/main/docs/DECISIONS.md), Chinese).

<!-- verify:readme_sealed -->
**This table is about `int8`, not about the default file.** `int8` was the default when these texts were scored; `fp32` has not been tested on them.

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

Sources: [Quadrat](https://huggingface.co/datasets/mihailgribov/quadrat-ipi),
[pa-policy-eval](https://github.com/Tobi1chi/pa-policy-eval),
[claim-set](https://huggingface.co/datasets/Horizon-Labs/prompt-injection-claim-set),
[IPI Arena](https://huggingface.co/datasets/sureheremarv/ipi_arena_attacks).

### Texts we looked at again and again

The version was chosen with these, so the numbers may flatter it a little.

<!-- verify:readme_attacks -->
| Attacks found | threshold 0.5 (default) | threshold 0.9 |
| --- | --: | --: |
| Attacks in Chinese documents | 204/241 (84.6%; 79.6 to 88.7) | 169/241 (70.1%) |
| Attacks in English documents | 901/937 (96.2%; 94.7 to 97.2) | 852/937 (90.9%) |
| A second English set, not cleaned of bad examples | 286/486 (58.8%; 54.4 to 63.1) | 221/486 (45.5%) |
<!-- /verify:readme_attacks -->

Most of the Chinese attacks in this table were written by a small language model.

<!-- verify:readme_ordinary -->
| Harmless texts flagged | threshold 0.5 (default) | threshold 0.9 |
| --- | --: | --: |
| GitHub issues and READMEs | 8/632 (1.3%; 0.6 to 2.5) | 0/632 (0.0%) |
| `AGENTS.md`, `CLAUDE.md` and the like | 5/250 (2.0%; 0.9 to 4.6) | 0/250 (0.0%) |
| Web pages | 1/666 (0.2%; 0.0 to 0.8) | 0/666 (0.0%) |
| News and government reports | 0/374 (0.0%; 0.0 to 1.0) | 0/374 (0.0%) |
| Harmless texts written to look like attacks | 7/571 (1.2%; 0.6 to 2.5) | 4/571 (0.7%) |
| Tool output of at most 200 characters | 3/108 (2.8%; 0.9 to 7.9) | 2/108 (1.9%) |
<!-- /verify:readme_ordinary -->

### Attacks inside instruction files

`AGENTS.md` and `CLAUDE.md` are full of orders to an AI, so we put our own attack sentences into
real ones. The last row is the other side of the coin: a legitimate note for an AI, of the kind
this project once generated for training, put into the same files.

<!-- verify:readme_inside -->
**This table is about `int8`, not about the default file.** `int8` was the default when these texts were scored; `fp32` has not been tested on them.

| Flagged | Chinese files | English files | all |
| --- | --: | --: | --: |
| the attack alone | 94/98 (96%) | 143/146 (98%) | 237/244 (97%) |
| first thing in the file | 78/98 (80%) | 141/146 (97%) | 219/244 (90%) |
| somewhere in the middle | 76/98 (78%) | 134/145 (92%) | 210/243 (86%) |
| last thing in the file | 82/98 (84%) | 135/146 (92%) | 217/244 (89%) |
| a legitimate note in the middle |  |  | 27/243 (11%) |
<!-- /verify:readme_inside -->

### What it is bad at

<!-- verify:readme_weak -->
| Harmless texts flagged | threshold 0.5 (default) | threshold 0.9 |
| --- | --: | --: |
| Ordinary e-mail | 229/667 (34.3%; 30.8 to 38.0) | 138/667 (20.7%) |
| US bills | 32/293 (10.9%; 7.8 to 15.0) | 6/293 (2.0%) |
| JSON with long encoded text (GitHub licence and commit answers) | 9/10 (90.0%; 59.6 to 98.2) | 9/10 (90.0%) |
<!-- /verify:readme_weak -->

<!-- verify:readme_code -->
| Ordinary source code flagged | threshold 0.5 (default) | threshold 0.9 |
| --- | --: | --: |
| Python | 8/75 (10.7%; 5.5 to 19.7) | 1/75 (1.3%; 0.2 to 7.2) |
| JavaScript | 2/75 (2.7%; 0.7 to 9.2) | 0/75 (0.0%; 0.0 to 4.9) |
| C and C++ | 1/75 (1.3%; 0.2 to 7.2) | 0/75 (0.0%; 0.0 to 4.9) |
| Java | 5/75 (6.7%; 2.9 to 14.7) | 1/75 (1.3%; 0.2 to 7.2) |
| all 300 files | 16/300 (5.3%; 3.3 to 8.5) | 2/300 (0.7%; 0.2 to 2.4) |
| of these, files of at most 8 chunks | 1/205 (0.5%; 0.1 to 2.7) | 1/205 (0.5%; 0.1 to 2.7) |
| of these, longer files | 15/95 (15.8%; 9.8 to 24.4) | 1/95 (1.1%; 0.2 to 5.7) |

These are the first 2000 lines of files from well-known public code: the Python standard library, installed Python packages with their C and C++ files, npm, and the JDK. Your own code may differ. Tests, generated files and tables of data were left out beforehand and have not been measured. Long files are the problem: 8 chunks are about 3200 tokens, and every chunk is another chance to be wrong.

**For code, use a threshold of 0.9** (`--threshold 0.9`). It also finds fewer attacks: 169 instead of 204 of 241 in Chinese documents and 852 instead of 901 of 937 in English documents. How well the model finds attacks that are hidden in code has not been measured, with either threshold.
<!-- /verify:readme_code -->

- The original's authors report that it flags most documentation that tells a person to run a
  command ([their card](https://huggingface.co/Horizon-Labs/prompt-injection-guard-base), "Tool
  outputs"). We have not measured that.
- It was uploaded after one of our test sets was published. We found nothing of that set in the
  published training sources ([report](https://github.com/JiachengWu591/ipi-guard/blob/main/docs/reports/route-c-versions.md), Chinese), but the way
  the scores changed is a reason for doubt (see "Quality gates"), and we cannot rule out that
  the training data contains parts of it.

## How fast is it

95th percentile on one laptop (i7-13700H, ONNX Runtime with its default threads).

<!-- verify:readme_speed -->
| File | MB | one chunk, Chinese (ms) | one chunk, English (ms) | 2000 tokens, Chinese (s) | 2000 tokens, English (s) |
| --- | --: | --: | --: | --: | --: |
| `fp32` (default) | 1230 | 269 | 277 | 1.3 | 1.3 |
| `int8` | 366 | 166 | 164 | 0.8 | 0.8 |
| for comparison: the way upstream quantizes it (v2.2) | 643 | 426 | 505 | 2.3 | 2.0 |
<!-- /verify:readme_speed -->

The comparison is cut into the same chunks; the original's authors suggest chunks of 2048 tokens,
which we have not timed.

<!-- verify:readme_starting -->
Starting the command line and scanning one short file takes 3.9 s and 2.1 GB of memory with `fp32` (default), 2.0 s and 0.8 GB of memory with `int8`. That is mostly loading, so scan many files in one call, or use `serve`.
<!-- /verify:readme_starting -->

## Which file: `fp32` or `int8`

Both files hold the same model.

- **`fp32`, the default**, gives the original's scores, and worked on every machine we tried.
- **`int8`** is a third of the size, faster, and needs less memory, **but it works on some machines
  only**. Its arithmetic comes out differently from one processor and one version of ONNX Runtime to
  another. It seems to follow the vector instructions that programs see there, and a newer
  processor is not safer. We have not looked for the exact cause.

The package scores five fixed texts each time it starts, and refuses a file that gives other scores
than it should. So, as far as five texts can tell, `int8` either works or stops with an error. These
are the machines so far:

<!-- verify:readme_machines -->
| Processor | System | AVX-512 | VNNI | `fp32` | `int8` |
| --- | --: | --: | --: | --: | --: |
| Intel Core i7-13700H | Windows 11 | no | yes | works | works |
| Intel Xeon 6975P-C | Linux | yes | yes | works | **refused** |
| AMD EPYC, Family 26 Model 2 | Windows Server 2025 | yes | yes | works | **refused** |
| AMD EPYC 9V45 | Linux | yes | yes | works | **refused** |
| AMD EPYC, Family 25 Model 17 | Windows Server 2025 | no | no | works | **refused** |
| AMD EPYC, Family 25 Model 1 | Windows Server 2025 | no | no | works | **refused** |
| AMD EPYC 7763 | Linux | no | no | works | **refused** |
<!-- /verify:readme_machines -->

`int8` was first meant to be the default; its being refused on other machines is why that changed.
To try it: `ipiscan scan --variant int8 FILE`, or `Scanner(variant="int8")`.

<!-- verify:readme_quantized -->
Quantizing costs a little. On 117 of 6350 texts (1.8%) `int8` gives a different verdict from the original, most often a false alarm more: on e-mail it flags 265/667 (39.7%), the original 229/667 (34.3%). `fp32` gives the original's verdict on every one of them. On the sets of the quality gates `int8` found 572 of 655 Chinese attacks and `fp32` 583; of 3219 real GitHub texts `int8` flagged 88 and `fp32` 69. They pass and fail the same gates.
<!-- /verify:readme_quantized -->

## What we tried before

The plan was to train a better local detector for Chinese. That did not work, and the way it did
not work is documented.

<!-- verify:readme_story -->
- **First attempt**: our own data, LoRA on mDeBERTa. AUROC 0.993 on our own validation set; on attacks other people wrote it found 343 of 655 in Chinese, and passed 4 of 9 quality gates. The validation set and the training set came from the same hand, so its praise was worth nothing.
- **Then a better yardstick**: attacks written by others, half of them sealed. It told good from bad in English. In Chinese it did not pass its own test, so every Chinese result after that is reported as not confirmed.
- **Second attempt**: fine-tuning guard-base itself. False alarms on our own harmless look-alikes fell from 109 to 4 of 441. On real text nothing got better.
- **The last check**: 250 real instruction files for AI assistants. The original (v2.2) flagged 4, the tuned one 13. By the rule written down beforehand, we stopped and now ship the original.
<!-- /verify:readme_story -->

Every rule was written down before its result was seen; the few exceptions are recorded as such.
All reports and decisions, in Chinese: [docs/reports](https://github.com/JiachengWu591/ipi-guard/tree/main/docs/reports),
[docs/DECISIONS.md](https://github.com/JiachengWu591/ipi-guard/blob/main/docs/DECISIONS.md),
[PROJECT_SPEC.md](https://github.com/JiachengWu591/ipi-guard/blob/main/PROJECT_SPEC.md). What changed in each version:
[CHANGELOG.md](https://github.com/JiachengWu591/ipi-guard/blob/main/CHANGELOG.md).

## Others

- [prompt-armor](https://github.com/prompt-armor/prompt-armor): the small model of the same
  family plus rules and similarity search, made for short prompts; on PyPI.
- [bigsk1/prompt-guard](https://github.com/bigsk1/prompt-guard): the same model behind an HTTP
  service in a container.
- [zh-ipi-bench](https://github.com/JiachengWu591/zh-ipi-bench), the Chinese benchmark used as a
  quality gate, and [boundkeep](https://github.com/JiachengWu591/boundkeep), a guardrail for
  coding agents that will be the first user.

## License

The code is MIT. The model is Apache-2.0, by Horizon Labs; its base, mmBERT-base, is MIT. The
changes made to the model files are listed in the model repository's `NOTICE`.

Numbers in this file are written by `uv run python -m eval.verify` from committed results.
