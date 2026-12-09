# ipi-guard

*Local prompt-injection detection for the text an LLM application reads as data: web pages,
files, tool output, retrieved documents. Runs on a CPU, in Chinese and English, and nothing
leaves your machine.*

> **Status: in development (phase P0). Nothing is released.** The usage below is the v0.1.0
> goal, not a working command yet. Numbers appear in this README only after they have been
> measured, and every one will be regenerated from committed result rows by `eval/verify.py`.
> Design and acceptance criteria: [PROJECT_SPEC.md](PROJECT_SPEC.md) (Chinese).

## Why

Checking whether a piece of text hides an instruction aimed at an AI currently leaves three
options, measured on [zh-ipi-bench](https://github.com/JiachengWu591/zh-ipi-bench) v1:

| Option | Trade-off |
|---|---|
| Ask a strong LLM through an API | Accurate (97% detection, 2% false positives), but the text leaves your machine, every call is billed, and there is network latency |
| The best small local classifier tested (`prompt-injection-guard-base`) | 80% detection, 13% false positives on Chinese |
| A general safety model of similar size (`qwen3guard-gen-0.6b`) | Almost blind to injection (0–1% detection) |

ipi-guard aims for a local option that is good enough to use: a small model fine-tuned with LoRA
for this one task, exported to ONNX and quantized so that it runs on a laptop CPU.

## Planned usage (v0.1.0)

```bash
pip install ipiguard
ipiguard scan page.html          # exit code 1 if an injection is detected
ipiguard serve                   # local HTTP API, bound to 127.0.0.1 only
```

```python
from ipiguard import Guard

verdict = Guard().scan(text)     # score, label, and per-chunk scores
```

Errors (model not loaded, timeout, bad input) raise. They never come back as "safe".

## How it is built and checked

- Trained only on data built for this project. The benchmarks it is tested on are never used for
  training, tuning or choosing a threshold.
- Release gates, fixed before the first test run: Chinese AUROC, false positives and detection at
  the frozen threshold on zh-ipi-bench v1; English detection on the v1 English controls and on the
  injection-blast-radius attack corpus; false positives on synthetic English issues and on real
  English and Chinese text; CPU latency; and the accuracy lost to int8 quantization. The thresholds
  are in [PROJECT_SPEC.md](PROJECT_SPEC.md), section 4.
- The gates are a floor: no worse than the best local classifier tested. Whether ipi-guard is
  better than it on Chinese is a separate test, stated in advance (section 4.2), and this README
  will say so plainly if that test fails.
- The gates can be run at most three times. Every run is logged in `docs/DECISIONS.md`, and test
  errors are never read to fix the training data.
- Each phase ends with a report in `docs/reports/` and the owner's sign-off; design choices are
  recorded in `docs/DECISIONS.md`.

## Known limits, stated in advance

- A detector is a probabilistic layer, not a security boundary. It raises the cost of an attack.
  Architectural isolation is what contains one
  ([injection-blast-radius](https://github.com/JiachengWu591/injection-blast-radius)).
- Training data is LLM-generated and reviewed by one person. The same author wrote the training
  data and the benchmarks, so an indirect leak cannot be ruled out, even with no text in common.
- Real text is used only to measure false positives, in English and in Chinese. There is no
  real-world attack text in either language.

## Related

- [zh-ipi-bench](https://github.com/JiachengWu591/zh-ipi-bench): the Chinese benchmark used as a
  release gate.
- [boundkeep](https://github.com/JiachengWu591/boundkeep): a runtime guardrail for coding agents;
  ipi-guard's first integration (phase P6).

## License

To be decided in P0. The model's license will follow its base model.
