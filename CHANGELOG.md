# Changelog

All notable changes to the `ipiscan` package. Versions follow [semantic versioning](https://semver.org);
before 1.0 a minor version may change behaviour. A new model file or default threshold is always a
change of behaviour and is listed as one.

## 0.1.0 (not released yet)

The first version. Rehearsals of it, on TestPyPI only, to try the installation and the download of
the model:

- `0.1.0rc3`: **the default file is `fp32`, not `int8`.** The self-check refused `int8` on both other
  machines it was tried on, with and without VNNI instructions, so most people could not have used
  the default. `fp32` gives the original's scores. The price: 1230 MB to download instead of 366,
  2.1 GB of memory instead of 0.8, and 1.6 to 1.7 times the time for a text. `--variant int8` still
  takes the small one.
- `0.1.0rc2`: needs `tokenizers` below 1.0, and says so if another version is installed.
- `0.1.0rc1`: does not work, do not use it. It allowed any newer `tokenizers`, and 1.0.0, released
  two days before, has another interface: every scan ended with an error. None was reported as
  "nothing found".

- `Scanner().scan(text)`: score, verdict, and the score and place of every chunk.
- `ipiscan scan FILE...`: exit code 0 nothing flagged, 1 flagged, 2 not scanned. JSON on request,
  reads standard input.
- `ipiscan serve`: the same over HTTP, on 127.0.0.1 only. Refuses requests that come from a web page.
- The model is Horizon Labs' prompt-injection-guard-base v2.3.1, converted to ONNX and not trained by
  this project. Two files: `fp32` (default) and `int8`, which works on some machines only.
- The default threshold is 0.5, the original's own.
- Every model file is checked against its SHA-256 each time, and against recorded scores when it is
  loaded. Whatever fails raises an error; nothing that went wrong looks like "nothing found".

It passes 8 of its 9 quality gates. The README names the one it fails, and what else it is bad at.
