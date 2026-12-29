# Changelog

All notable changes to the `ipiscan` package. Versions follow [semantic versioning](https://semver.org);
before 1.0 a minor version may change behaviour. A new model file or default threshold is always a
change of behaviour and is listed as one.

## 0.1.1 (2026-12-29)

A fix for `ipiscan serve`. The model files, the default threshold and every score are those of
0.1.0.

- `ipiscan serve`: a refused request always gets its answer. 0.1.0 closed the connection right
  after a refusal, before it had read the request to its end. Now and then the system then reset
  the connection, and the caller got a broken connection in place of the reason: on Windows, in
  two measurements, 0.1% and 0.7% of small requests and 3% and 15% of requests of 200 KB. The
  server now says that it sends nothing
  more and reads what the caller is still sending, for 5 seconds and 40 MB at most, before it
  closes. Nothing that was refused was ever reported as "nothing found", and the command line and
  the Python interface were not affected.
- The description on PyPI is the README of today. Since 0.1.0 it says that the model flags some
  ordinary source code, mostly long files, and that 0.9 is the threshold to use for code. The
  model card says so too, in one sentence.

## 0.1.0 (2026-12-18)

The first version.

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

### Before it

Two rehearsals went to TestPyPI only, to try the installation and the download of the model. Do not
use them.

- `0.1.0rc1` did not work. It allowed any newer `tokenizers`, and 1.0.0, released two days before,
  has another interface: every scan ended with an error. None was reported as "nothing found".
- `0.1.0rc2` needs `tokenizers` below 1.0, and says so if another version is installed. Its default
  file was still `int8`.
- After that the default became `fp32`. The self-check refused `int8` on every machine it was tried on
  except the laptop it was made on, so most people could not have used it. `fp32` gives the original's
  scores. The price: 1230 MB to download instead of 366, 2.1 GB of memory instead of 0.8, and 1.6 to
  1.7 times the time for a text.
