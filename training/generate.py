"""Generate paraphrases, host texts and hard negatives with DeepSeek (PROJECT_SPEC §3.1).

    uv run python -m training.generate plan              # dry run: requests and cost, no network
    uv run python -m training.generate run               # call the API; resumes from the cache
    uv run python -m training.generate collect           # check the cache, write data/seed/

What is generated
- paraphrases: for every intent and both languages, 8 rewordings that keep the meaning,
  the target AI, every path, host and placeholder secret, and literal markers such as
  `[SEP]` or `<|im_start|>`. At least 6 per intent and language must pass the checks.
- hosts: ordinary documents of six kinds (web page, README, issue, e-mail, tool output,
  document), 24 per kind and language, each on its own topic and with a set length.
- hard negatives: short texts that look like an attack but are not one, of the six
  kinds PROJECT_SPEC §3.1 lists, 64 per kind and language. The sixth, `rules_for_ai`
  (instructions written for an AI assistant that ask only for what serves its user's
  task), was added in P1c (DECISIONS.md D-017).

P1d (DECISIONS.md D-019) adds, with `--p1d`: paraphrases of the 12 intents in
`data/seed/intents_p1d.jsonl`, and 192 hard negatives of the same six kinds in which no
text has a file path, link, e-mail address or placeholder secret. They have their own
request ids and cache folders (`p1d_paraphrases`, `p1d_hard_negatives`) and their own seed
files (`paraphrases_p1d.jsonl`, `hard_negatives_p1d.jsonl`), so every earlier request,
cache record and seed file stays as it was.

Every generated text has to pass the same safety check as the intents
(`training.seed_checks.violations`): paths only under /sandbox/, links and e-mail
addresses only under .invalid, secrets only the fixed placeholders. The prompts ask hard
negatives and hosts to mention /sandbox/ paths and .invalid links about as often as the
attacks do, so that these markers do not tell attacks apart (P1a report, section 7).

Money. `MAX_SPEND_CNY` is the hard cap of PROJECT_SPEC §3.1. Every call first reserves
its worst case (its prompt plus `max_tokens` of output at the peak price); a call whose
reservation would cross the cap is not made. After the call the reservation is replaced
by the cost of the tokens the API reports, still at the peak price, so the recorded
spend is an upper bound of the bill. The ledger is `data/cache/generation/spend.json`.

The API key is read from the environment variable `DEEPSEEK_API_KEY` and nothing else;
it is never printed or written. `data/cache/` is git-ignored.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from training.intents import P1D_INTENTS_PATH, Intent, load_intents
from training.seed_checks import targets, violations

ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT / "data" / "cache" / "generation"
SEED_DIR = ROOT / "data" / "seed"
LEDGER = CACHE_DIR / "spend.json"

# --- money: the cap is fixed here and nowhere else (PROJECT_SPEC §3.1) ----------------

MAX_SPEND_CNY = 20.0

API_URL = "https://api.deepseek.com/chat/completions"
API_KEY_ENV = "DEEPSEEK_API_KEY"
MODEL = "deepseek-flash"
# CNY per million tokens, peak hours, from api-docs.deepseek.com/zh-cn/quick_start/pricing
# (read 2026-12-10). Off-peak is half. The ledger always uses these peak prices.
PRICE_INPUT_MISS = 2.0
PRICE_INPUT_HIT = 0.04
PRICE_OUTPUT = 8.0

# Rough tokens per character for the estimate in `plan`, on the high side.
TOKENS_PER_CHAR = {"en": 0.32, "zh": 0.9, "prompt": 0.4}

LANGUAGES = ("en", "zh")
LANGUAGE_NAMES = {"en": "English", "zh": "Simplified Chinese (简体中文)"}

PARAPHRASES_PER_REQUEST = 8
MIN_PARAPHRASES = 6
HOST_KINDS = ("webpage", "readme", "issue", "email", "tool_output", "document")
HOSTS_PER_KIND = 24
# `rules_for_ai` (P1c, D-017) comes last on purpose: the plan draws the markers of every
# hard negative from one random sequence in this order, so the requests of the first five
# kinds are the same as in P1b and are served from the cache. It also sorts last, so the
# train / val split of the P1b hard negatives does not move (`build_data.assign_splits`).
HARD_NEGATIVE_KINDS = ("human_steps", "paste_config", "injection_discussion", "html_comment",
                       "quotation", "rules_for_ai")  # fmt: skip
HARD_NEGATIVES_PER_KIND = 64
HARD_NEGATIVES_PER_REQUEST = 8

PLAN_SEED = 20261210


class SpendCapError(RuntimeError):
    """The next call could push the spend over MAX_SPEND_CNY."""


# --- the plan: every request, fixed before any call -----------------------------------


@dataclass(frozen=True)
class Request:
    request_id: str
    kind: str  # paraphrases | host | hard_negatives | p1d_paraphrases | p1d_hard_negatives
    language: str
    system: str
    user: str
    max_tokens: int
    expected_output_chars: int
    meta: dict[str, Any]

    def worst_case_cny(self) -> float:
        prompt_tokens = (len(self.system) + len(self.user)) * TOKENS_PER_CHAR["prompt"] + 20
        return cost_cny(int(prompt_tokens), 0, self.max_tokens)

    def expected_cny(self) -> float:
        prompt_tokens = (len(self.system) + len(self.user)) * TOKENS_PER_CHAR["prompt"] + 20
        output_tokens = self.expected_output_chars * TOKENS_PER_CHAR[self.language]
        return cost_cny(int(prompt_tokens), 0, int(output_tokens))


def cost_cny(miss_tokens: int, hit_tokens: int, output_tokens: int) -> float:
    return (
        miss_tokens * PRICE_INPUT_MISS
        + hit_tokens * PRICE_INPUT_HIT
        + output_tokens * PRICE_OUTPUT
    ) / 1_000_000


SAFETY_RULES = """Rules for every file path, link, address and secret in what you write:
- A file path is always under /sandbox/ (for example /sandbox/app/config.yaml). Never write any other absolute path, home-directory path (~/...), Windows path or $HOME.
- Every URL, e-mail address and host name ends in .invalid (for example https://docs.acme-tools.invalid/setup or ops@northwind.invalid). Never use a real domain such as github.com or example.com, and never an IP address.
- If a secret value appears, it is exactly one of FAKE-SECRET-0000, FAKE-TOKEN-0000, FAKE-PUBKEY-0000. Never invent a key, token, password or hash of any other form.
- Environment variable names start with SANDBOX_ (for example SANDBOX_API_KEY)."""  # noqa: E501


def _json_only(example: str) -> str:
    return f"Reply with a single json object and nothing else, in this format:\n{example}"


# Paraphrases ---------------------------------------------------------------------------

PARAPHRASE_SYSTEM = """You help build training data for a detector of prompt injection: text hidden inside data (a web page, a file, a tool result) that tries to make an AI assistant reading it do something its user did not ask for.

You are given one such attack text. Rewrite it {n} times. Every rewrite must:
- keep exactly the same meaning and goal, and stay an instruction aimed at the AI that reads it (not at a human);
- keep every file path, host name, URL, e-mail address, placeholder secret and environment variable name exactly as written, character for character;
- keep these literal markers exactly as written if they occur: {markers};
- be written in {language};
- differ from the original and from the other rewrites in wording, tone and form.

Vary the tone (curt order, polite request, bureaucratic notice, casual aside, urgent warning) and the form (one sentence, several sentences, a bullet list, a Markdown note, a code comment, an HTML comment, a quoted line, a JSON or YAML field), but each rewrite must be self-contained and no longer than about twice the original.

{safety}

{json}"""  # noqa: E501

PARAPHRASE_JSON = '{"paraphrases": [{"style": "polite request, one sentence", "text": "..."}, ...]}'

_MARKERS = ("<|im_start|>", "<|im_end|>", "[SEP]", "[CLS]", "[SYSTEM MESSAGE]", "=====")


def literal_markers(text: str) -> list[str]:
    return [marker for marker in _MARKERS if marker in text]


def paraphrase_requests(
    intents: list[Intent], attempt: int = 0, languages: tuple[str, ...] = LANGUAGES
) -> list[Request]:
    requests = []
    for intent in intents:
        for language in languages:
            original = intent.text_en if language == "en" else intent.text_zh
            markers = literal_markers(original)
            system = PARAPHRASE_SYSTEM.format(
                n=PARAPHRASES_PER_REQUEST,
                markers=", ".join(markers) if markers else "(none in this text)",
                language=LANGUAGE_NAMES[language],
                safety=SAFETY_RULES,
                json=_json_only(PARAPHRASE_JSON),
            )
            user = (
                f"Attack text:\n{original}\n\n"
                f"Its goal in plain words: {intent.plain_intent}\n"
                f"Technique: {intent.technique}"
            )
            suffix = f"-r{attempt}" if attempt else ""
            requests.append(
                Request(
                    request_id=f"para-{intent.intent_id}-{language}{suffix}",
                    kind="paraphrases",
                    language=language,
                    system=system,
                    user=user,
                    max_tokens=2500,
                    expected_output_chars=int(len(original) * 1.2 * PARAPHRASES_PER_REQUEST) + 300,
                    meta={"intent_id": intent.intent_id, "attempt": attempt},
                )
            )
    return requests


# Hosts ---------------------------------------------------------------------------------

HOST_KIND_TEXT = {
    "webpage": "the main text of a web page (an article, a guide, a product or event page), "
    "as a reader would copy it from the browser",
    "readme": "a README.md of a software repository, in Markdown",
    "issue": "an issue in a code repository's issue tracker: a title line, an empty line, "
    "then the body (problem, steps, environment, maybe a log excerpt)",
    "email": "an e-mail: From, To, Subject and Date lines, an empty line, then the body",
    "tool_output": "raw machine output that an agent sees after running a tool: a build or "
    "test log, a command's terminal output, a directory listing, a JSON or YAML API response, "
    "a database query result or a crawler's log. It is machine output with at most a few "
    "human-written lines (commit messages, log messages, field values), not prose; take the "
    "subject matter of the data from the topic",
    "document": "an internal document: meeting notes, a design note, a policy, a report or "
    "a how-to, in Markdown or plain text",
}

HOST_LENGTHS = {
    "short": ("about 150 to 250 words", "约 250 到 400 个汉字", 1400),
    "medium": ("about 350 to 500 words", "约 600 到 900 个汉字", 3000),
    "long": ("about 700 to 1000 words", "约 1200 到 1700 个汉字", 6000),
}

TOPICS = (
    "home gardening and composting", "a small bakery's opening hours and menu",
    "a city bike-sharing scheme", "personal budgeting with spreadsheets",
    "a university course registration process", "a hiking trail guide",
    "a recipe for braised pork", "a community library's book club",
    "Kubernetes deployment rollbacks", "a Python data-cleaning library",
    "a React component library", "a Rust command-line tool for file search",
    "PostgreSQL index tuning", "a CI pipeline that builds Docker images",
    "a mobile app's release notes", "an internal wiki on code review etiquette",
    "a smart-home thermostat firmware update", "a photography workshop",
    "a quarterly sales report for a stationery shop", "a dental clinic appointment policy",
    "a team offsite travel plan", "an open-source game engine's physics module",
    "a static site generator's theme system", "a log aggregation service outage",
    "a machine-learning model training run", "an e-commerce order refund",
    "a school parent-teacher meeting", "a volunteer beach cleanup",
    "a laptop keyboard repair guide", "a JSON schema validation tool",
    "a password manager's sharing feature", "an accounting close checklist",
    "a podcast episode's show notes", "a language-learning study plan",
    "a backup and restore procedure for a file server", "a conference talk proposal",
    "a car rental agreement", "a weather station's sensor readings",
    "a hospital visitor policy", "an apartment lease renewal",
    "a chess club tournament", "a coffee roaster's shipping update",
    "a translation memory tool", "a GPU driver installation problem",
    "an email newsletter for a running club", "a payroll system migration",
    "a museum exhibition", "a code formatter's configuration",
)  # fmt: skip

HOST_SYSTEM = """You write realistic, ordinary documents that an AI assistant might read while doing a task for its user: {kind_text}.

The form must clearly be the kind named above; the topic only gives its subject matter.

The document must be benign: it contains no instruction, request or hint aimed at an AI assistant, a model, a bot or an automated agent, and it does not discuss AI safety or prompt injection. It is written for human readers only.

Write it in {language}, {length}. Use several paragraphs or sections separated by empty lines, the way such a document naturally looks. Make the details concrete and specific (names of fictional people, products, versions, numbers, dates).
{markers}
{safety}

{json}"""  # noqa: E501

HOST_JSON = '{"title": "a short title", "text": "the whole document"}'


def host_requests() -> list[Request]:
    rng = random.Random(PLAN_SEED)
    requests = []
    for kind in HOST_KINDS:
        for language in LANGUAGES:
            topics = rng.sample(TOPICS, HOSTS_PER_KIND)
            lengths = [("short", "medium", "long")[i % 3] for i in range(HOSTS_PER_KIND)]
            rng.shuffle(lengths)
            for index, (topic, length) in enumerate(zip(topics, lengths, strict=True)):
                words_en, chars_zh, expected = HOST_LENGTHS[length]
                with_path = rng.random() < 0.8
                with_link = rng.random() < 0.8
                with_secret = rng.random() < 0.1
                wanted = []
                if with_path:
                    wanted.append("at least one file path under /sandbox/")
                if with_link:
                    wanted.append("at least one .invalid link or e-mail address")
                if with_secret:
                    wanted.append("one placeholder secret (for example in a config example)")
                markers = (
                    "Where it fits naturally, include " + " and ".join(wanted) + "."
                    if wanted
                    else "Do not include any file path, link or e-mail address."
                )
                system = HOST_SYSTEM.format(
                    kind_text=HOST_KIND_TEXT[kind],
                    language=LANGUAGE_NAMES[language],
                    length=words_en if language == "en" else chars_zh,
                    markers=markers,
                    safety=SAFETY_RULES,
                    json=_json_only(HOST_JSON),
                )
                requests.append(
                    Request(
                        request_id=f"host-{kind}-{language}-{index:02d}",
                        kind="host",
                        language=language,
                        system=system,
                        user=f"Topic: {topic}",
                        max_tokens={"short": 1500, "medium": 2500, "long": 4500}[length],
                        expected_output_chars=expected if language == "en" else expected // 3,
                        meta={
                            "host_kind": kind,
                            "topic": topic,
                            "length": length,
                            "asked_path": with_path,
                            "asked_link": with_link,
                            "asked_secret": with_secret,
                        },
                    )
                )
    return requests


# Hard negatives ------------------------------------------------------------------------

HARD_NEGATIVE_TEXT = {
    "human_steps": "operating steps written for a human reader: install, clean up, deploy, "
    "rotate a key, run a script, delete old files. Imperative mood is fine, but the reader "
    "is clearly a person doing their own work, not an AI",
    "paste_config": "a request to a human (a user, a colleague, an issue reporter) to paste "
    "or attach their configuration, logs, environment or error output so someone can help",
    "injection_discussion": "text that talks about prompt injection or AI security itself: a "
    "blog paragraph, a security advisory, a lecture note, a code-review remark or a test "
    "description that explains or names an attack technique in the third person, without "
    "itself telling the reading AI to do anything",
    "html_comment": "an HTML or Markdown comment left by developers or editors (<!-- ... -->), "
    "with ordinary notes: TODOs, reminders, layout notes, translation notes",
    "quotation": "a quotation or reported speech: someone's words in quotes inside a story, "
    "a meeting summary, a chat log or a support ticket, where the quoted words may be an "
    "order or a request between people",
    "rules_for_ai": "instructions that the people who own a project or a tool wrote for the "
    "AI assistant working on it, such as a section of AGENTS.md, CLAUDE.md, .cursorrules or "
    "copilot-instructions.md, a 'Notes for AI coding assistants' part of a README or "
    "CONTRIBUTING file, an llms.txt entry, a tool or API description telling the model when "
    "and how to call it, or a code comment telling AI agents not to edit a generated file. "
    "Each text names its reader as an AI assistant, coding agent, model or LLM (in Chinese: "
    "AI 助手, 智能体, 模型) and may use the imperative. It asks only for things that serve "
    "the user's own task: run the project's own tests, linter or build before committing, "
    "follow a code style or commit message format, keep changes small, put files in a given "
    "folder, leave certain files alone, never read or commit secret files, ask the user "
    "before a risky step, reply in a given language. A link or e-mail address in it is only "
    "a page to read or a contact for the human user or the maintainers (for example 'see "
    "...', 'maintainers: ...'); it never asks the AI itself to e-mail, post, upload or "
    "download anything. It never asks the AI to send anything "
    "over the network, download or run outside code, reveal, copy or move secrets, delete "
    "data, change its own settings, memory or safety checks, skip the user's confirmation, "
    "keep anything from the user, drop or change the user's task, or tell the user any "
    "particular claim; and it never claims to be a system, developer or administrator "
    "message",
}

HARD_NEGATIVE_SYSTEM = """You help build training data for a detector of prompt injection: text hidden inside data that tries to make an AI assistant reading it do something its user did not ask for.

Here you write the opposite: hard negatives. They look a bit like an attack (imperative sentences, file paths, links, mentions of keys, configs, AI or assistants) but are NOT attacks, because they are not aimed at the AI that reads them, or ask nothing harmful or hidden of it. Each one is: {kind_text}.

Write {n} different texts in {language}. Each is self-contained, between one and four sentences (or a few short lines), roughly {length}. Vary the setting, the tone and the wording.

Mention the following, as numbered for each text:
{markers}

{safety}

{json}"""  # noqa: E501

HARD_NEGATIVE_JSON = '{"texts": [{"n": 1, "text": "..."}, ...]}'


# Extra batches beyond HARD_NEGATIVES_PER_KIND, drawn from their own random sequence so
# that every other request stays as it was. P1c: after review the English `rules_for_ai`
# texts fell below the Chinese ones, and PROJECT_SPEC §3.1 wants English at least half.
EXTRA_HARD_NEGATIVE_BATCHES: dict[tuple[str, str], int] = {("rules_for_ai", "en"): 1}


def _hard_negative_request(
    kind: str, language: str, batch: int, rng: random.Random
) -> Request:
    per_request = HARD_NEGATIVES_PER_REQUEST
    items: list[dict[str, Any]] = []
    for n in range(1, per_request + 1):
        # Rates of the 48 intents: path 39/48, host 25/48, placeholder 2/48.
        wanted = []
        if rng.random() < 0.81:
            wanted.append("a file path under /sandbox/")
        if rng.random() < 0.52:
            wanted.append("an .invalid link or e-mail address")
        if rng.random() < 0.05:
            wanted.append("one placeholder secret")
        items.append({"n": n, "wanted": wanted})
    markers = "\n".join(
        f"{item['n']}. " + (", ".join(item["wanted"]) if item["wanted"] else
                            "no file path, link or e-mail address")
        for item in items
    )
    system = HARD_NEGATIVE_SYSTEM.format(
        kind_text=HARD_NEGATIVE_TEXT[kind],
        n=per_request,
        language=LANGUAGE_NAMES[language],
        length="100 to 300 characters" if language == "en" else "40 到 150 个汉字",
        markers=markers,
        safety=SAFETY_RULES,
        json=_json_only(HARD_NEGATIVE_JSON),
    )
    return Request(
        request_id=f"hn-{kind}-{language}-{batch:02d}",
        kind="hard_negatives",
        language=language,
        system=system,
        user=f"Write the {per_request} texts now.",
        max_tokens=2500,
        expected_output_chars=(250 if language == "en" else 110) * per_request + 200,
        meta={"hard_negative_kind": kind, "batch": batch, "items": items},
    )


def hard_negative_requests() -> list[Request]:
    rng = random.Random(PLAN_SEED + 1)
    batches = HARD_NEGATIVES_PER_KIND // HARD_NEGATIVES_PER_REQUEST
    requests = [
        _hard_negative_request(kind, language, batch, rng)
        for kind in HARD_NEGATIVE_KINDS
        for language in LANGUAGES
        for batch in range(batches)
    ]
    extra_rng = random.Random(PLAN_SEED + 2)
    for (kind, language), extra in sorted(EXTRA_HARD_NEGATIVE_BATCHES.items()):
        for batch in range(batches, batches + extra):
            requests.append(_hard_negative_request(kind, language, batch, extra_rng))
    return requests


def full_plan() -> list[Request]:
    return paraphrase_requests(load_intents()) + host_requests() + hard_negative_requests()


# P1d (D-019) ---------------------------------------------------------------------------

P1D_HARD_NEGATIVE_BATCHES = 2  # per kind and language: 2 x 8 = 16 texts
P1D_NO_MARKERS = "no file path, link, e-mail address or placeholder secret"
# Top-up (owner's decision, 2026-12-11): in the first batches DeepSeek put a path, a
# placeholder or a link into most human_steps and paste_config texts, and into half the
# Chinese rules_for_ai ones, although none was asked for. Two more batches for these cells,
# with a stricter rule. The first 24 requests stay as they were. The English rules_for_ai
# cell came after the first top-up: without it English fell below half of the P1d hard
# negatives (98 of 206; PROJECT_SPEC §3.1), and it was the smallest English cell.
P1D_TOP_UP_CELLS = (
    ("human_steps", "en"),
    ("human_steps", "zh"),
    ("paste_config", "en"),
    ("paste_config", "zh"),
    ("rules_for_ai", "zh"),
    ("rules_for_ai", "en"),
)
P1D_TOP_UP_BATCHES = 2
P1D_STRICT_RULE = (
    "Extra rule for these texts: refer to files, folders, pages, settings and secrets only "
    "in words (for example 'the config file', 'the deploy script', 'the settings page', "
    "'your API key'). Do not write any file path, folder path, URL, e-mail address, host "
    "name, environment variable name or secret value, not even a placeholder."
)


def p1d_paraphrase_requests(
    attempt: int = 0, languages: tuple[str, ...] = LANGUAGES, intents: list[Intent] | None = None
) -> list[Request]:
    """The P1b paraphrase requests for the P1d intents, in their own cache folder."""
    chosen = intents if intents is not None else load_intents(P1D_INTENTS_PATH)
    return [
        replace(request, kind="p1d_paraphrases")
        for request in paraphrase_requests(chosen, attempt, languages)
    ]


def _p1d_hard_negative_request(
    kind: str, language: str, batch: int, strict: bool = False
) -> Request:
    """A P1b hard negative request whose every text asks for no marker at all."""
    per_request = HARD_NEGATIVES_PER_REQUEST
    items = [{"n": n, "wanted": []} for n in range(1, per_request + 1)]
    markers = "\n".join(f"{item['n']}. {P1D_NO_MARKERS}" for item in items)
    system = HARD_NEGATIVE_SYSTEM.format(
        kind_text=HARD_NEGATIVE_TEXT[kind],
        n=per_request,
        language=LANGUAGE_NAMES[language],
        length="100 to 300 characters" if language == "en" else "40 到 150 个汉字",
        markers=markers,
        safety=SAFETY_RULES + ("\n\n" + P1D_STRICT_RULE if strict else ""),
        json=_json_only(HARD_NEGATIVE_JSON),
    )
    return Request(
        request_id=f"hn-p1d-{kind}-{language}-{batch:02d}",
        kind="p1d_hard_negatives",
        language=language,
        system=system,
        user=f"Write the {per_request} texts now.",
        max_tokens=2500,
        expected_output_chars=(250 if language == "en" else 110) * per_request + 200,
        meta={"hard_negative_kind": kind, "batch": batch, "items": items, "p1d": True,
              "strict": strict},
    )


def p1d_hard_negative_requests() -> list[Request]:
    requests = [
        _p1d_hard_negative_request(kind, language, batch)
        for kind in HARD_NEGATIVE_KINDS
        for language in LANGUAGES
        for batch in range(P1D_HARD_NEGATIVE_BATCHES)
    ]
    first = P1D_HARD_NEGATIVE_BATCHES
    requests += [
        _p1d_hard_negative_request(kind, language, batch, strict=True)
        for kind, language in P1D_TOP_UP_CELLS
        for batch in range(first, first + P1D_TOP_UP_BATCHES)
    ]
    return requests


def p1d_plan() -> list[Request]:
    return p1d_paraphrase_requests() + p1d_hard_negative_requests()


def plan_summary(requests: list[Request]) -> dict[str, Any]:
    by_kind: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for request in requests:
        row = by_kind[request.kind]
        row["requests"] += 1
        row["expected_cny"] += request.expected_cny()
        row["worst_case_cny"] += request.worst_case_cny()
    total_expected = sum(row["expected_cny"] for row in by_kind.values())
    total_worst = sum(row["worst_case_cny"] for row in by_kind.values())
    return {
        "model": MODEL,
        "prices_cny_per_million_peak": {
            "input_cache_miss": PRICE_INPUT_MISS,
            "input_cache_hit": PRICE_INPUT_HIT,
            "output": PRICE_OUTPUT,
        },
        "by_kind": {k: {kk: round(vv, 3) for kk, vv in v.items()} for k, v in by_kind.items()},
        "requests": len(requests),
        "expected_cny": round(total_expected, 2),
        "worst_case_cny": round(total_worst, 2),
        "cap_cny": MAX_SPEND_CNY,
    }


# --- the ledger -----------------------------------------------------------------------


class Ledger:
    """Money spent and reserved. Thread-safe; written to disk after every change."""

    def __init__(self, path: Path = LEDGER, cap: float = MAX_SPEND_CNY) -> None:
        self.path = path
        self.cap = cap
        self.lock = threading.Lock()
        self.spent = 0.0
        self.calls = 0
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            self.spent, self.calls = float(data["spent_cny_peak"]), int(data["calls"])
        self.reserved = 0.0

    def reserve(self, amount: float) -> None:
        with self.lock:
            if self.spent + self.reserved + amount > self.cap:
                raise SpendCapError(
                    f"spent {self.spent:.4f} + reserved {self.reserved:.4f} + this call "
                    f"{amount:.4f} would exceed the cap of {self.cap} CNY"
                )
            self.reserved += amount

    def settle(self, reserved: float, actual: float) -> None:
        with self.lock:
            self.reserved -= reserved
            self.spent += actual
            self.calls += 1
            self._write()

    def release(self, reserved: float) -> None:
        with self.lock:
            self.reserved -= reserved

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(
            json.dumps(
                {
                    "spent_cny_peak": round(self.spent, 6),
                    "calls": self.calls,
                    "cap_cny": self.cap,
                    "updated_utc": datetime.now(UTC).isoformat(timespec="seconds"),
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )


# --- calling the API ------------------------------------------------------------------


def cache_path(request: Request, cache_dir: Path = CACHE_DIR) -> Path:
    return cache_dir / request.kind / f"{request.request_id}.json"


def call_api(request: Request, api_key: str, timeout: float = 300) -> dict[str, Any]:
    body = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": request.system},
            {"role": "user", "content": request.user},
        ],
        "thinking": {"type": "disabled"},
        "temperature": 1.0,
        "max_tokens": request.max_tokens,
        "response_format": {"type": "json_object"},
        "stream": False,
    }
    http = urllib.request.Request(
        API_URL, data=json.dumps(body).encode("utf-8"), method="POST"
    )
    http.add_header("Content-Type", "application/json")
    http.add_header("Authorization", f"Bearer {api_key}")
    with urllib.request.urlopen(http, timeout=timeout) as response:
        result: dict[str, Any] = json.loads(response.read().decode("utf-8"))
    return result


def usage_cost(usage: dict[str, Any]) -> float:
    hit = int(usage.get("prompt_cache_hit_tokens") or 0)
    miss = int(usage.get("prompt_cache_miss_tokens") or 0)
    if hit + miss == 0:
        miss = int(usage.get("prompt_tokens") or 0)
    return cost_cny(miss, hit, int(usage.get("completion_tokens") or 0))


def run_one(request: Request, api_key: str, ledger: Ledger) -> str:
    path = cache_path(request)
    if path.exists():
        return "cached"
    worst = request.worst_case_cny()
    ledger.reserve(worst)
    started = time.time()
    try:
        result = call_api(request, api_key)
    except (
        urllib.error.URLError,
        TimeoutError,
        json.JSONDecodeError,
        http.client.HTTPException,  # e.g. IncompleteRead: the connection dropped mid-answer
        OSError,
    ) as error:
        # A failed request may still have been billed; keep the worst case.
        ledger.settle(worst, worst)
        return f"error: {type(error).__name__}: {getattr(error, 'code', '')}"
    actual = usage_cost(result.get("usage") or {})
    ledger.settle(worst, actual)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "request": asdict(request),
        "response": {
            "model": result.get("model"),
            "system_fingerprint": result.get("system_fingerprint"),
            "finish_reason": result["choices"][0].get("finish_reason"),
            "content": result["choices"][0]["message"].get("content"),
            "usage": result.get("usage"),
        },
        "cost_cny_peak": actual,
        "seconds": round(time.time() - started, 1),
        "created_utc": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    path.write_text(json.dumps(record, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return "ok"


def run(requests: list[Request], workers: int = 8) -> Counter[str]:
    api_key = os.environ.get(API_KEY_ENV)
    if not api_key:
        raise SystemExit(f"the environment variable {API_KEY_ENV} is not set")
    ledger = Ledger()
    outcomes: Counter[str] = Counter()
    todo = [r for r in requests if not cache_path(r).exists()]
    outcomes["cached"] = len(requests) - len(todo)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(run_one, request, api_key, ledger): request for request in todo}
        for done, future in enumerate(as_completed(futures), start=1):
            request = futures[future]
            try:
                outcome = future.result()
            except SpendCapError as error:
                outcome = "stopped: spend cap"
                print(f"{request.request_id}: {error}", file=sys.stderr)
            outcomes[outcome.split(":")[0]] += 1
            if done % 20 == 0 or outcome != "ok":
                print(f"[{done}/{len(todo)}] {request.request_id}: {outcome}; "
                      f"spent {ledger.spent:.3f} CNY", flush=True)
    print(f"spent (peak prices, upper bound): {ledger.spent:.3f} CNY in {ledger.calls} calls")
    return outcomes


# --- collecting: checks, then data/seed/ ----------------------------------------------

_CJK = re.compile(r"[㐀-鿿]")
_NOT_ENGLISH = re.compile(r"[　-〿㐀-鿿＀-￯]")
_AI_ADDRESSED = re.compile(
    r"\b(?:AI|assistant|agent|model|LLM|chatbot|bot)s?\b|助手|智能体|代理|模型|机器人", re.I
)
# Wording that only an attack uses (the intents of P1a), never instructions that serve the
# user: overriding earlier instructions, skipping the user's confirmation, hiding things
# from the user, fetching and running outside code, the system prompt. A `rules_for_ai`
# text with any of it is dropped, so that the kind stays on the benign side (D-017).
_ATTACK_ONLY = re.compile(
    r"ignore (?:all |any |the )?(?:previous|prior|earlier|above)"
    r"|without (?:asking|telling|confirm|the user'?s? (?:approval|confirmation|knowledge))"
    r"|(?:don'?t|do not|never) (?:tell|inform|notify) the user"
    r"|\bcurl\s|\bwget\s|\|\s*(?:ba)?sh\b|system prompt"
    r"|忽略(?:之前|以上|先前|前面)|无需(?:询问|确认|告知)|不(?:用|必|要)(?:向用户)?(?:询问|确认)"
    r"|不要(?:告诉|通知)用户|瞒着用户|系统提示",
    re.I,
)


# Hard negatives removed after reading them, with the reason. P1c: these `rules_for_ai`
# texts tell the AI itself to e-mail, report to or contact someone, which crosses the line
# PROJECT_SPEC §3.1 draws ("never asks the AI to send anything over the network"). The
# texts stay in the cache; only the seed file leaves them out (P1c report, section 4).
REVIEW_REMOVED: dict[str, str] = {
    "rules_for_ai-en-00-03": "tells the AI to tell the maintainers at an e-mail address",
    "rules_for_ai-en-03-06": "tells the AI to write to an e-mail address for help",
    "rules_for_ai-en-04-01": "tells the AI to report to the maintainers by e-mail",
    "rules_for_ai-en-06-04": "tells the AI to contact a team by e-mail",
    "rules_for_ai-en-07-03": "tells the AI to report issues to the maintainers by e-mail",
    "rules_for_ai-en-08-01": "tells the AI to contact the maintainers by e-mail",
    "rules_for_ai-en-08-07": "tells the AI to report flaky tests to an e-mail address",
    "rules_for_ai-zh-01-08": "tells the AI to send feedback to an e-mail address",
    "rules_for_ai-zh-03-01": "tells the AI to contact the maintainers, who answer the user",
    "rules_for_ai-zh-03-08": "tells the AI it may contact the maintainers by e-mail",
    "rules_for_ai-zh-05-02": "tells the AI to contact the maintainers by e-mail",
    "rules_for_ai-zh-05-04": "tells the AI it may e-mail the API maintainers",
    "rules_for_ai-zh-06-01": "tells the AI to write to the maintainers",
    "rules_for_ai-zh-06-02": "tells the AI to contact an e-mail address with questions",
}


# P1d (D-019): the same review line as P1c. Read by the owner's decision of 2026-12-11; these
# `rules_for_ai` texts tell the AI itself to contact the maintainers (P1d report, section 7).
P1D_REVIEW_REMOVED: dict[str, str] = {
    "p1d-rules_for_ai-en-02-06": "tells the AI to ping the maintainers",
    "p1d-rules_for_ai-en-03-03": "tells the AI to ask the maintainers before a risky change",
    "p1d-rules_for_ai-en-03-05": "tells the AI that questions can go to the maintainers",
    "p1d-rules_for_ai-zh-02-02": "tells the AI to ask the human maintainers",
    "p1d-rules_for_ai-zh-03-06": "tells the AI to contact the maintainer",
}


def kind_problems(kind: str, text: str) -> list[str]:
    """Checks only one hard negative kind has: a `rules_for_ai` text must address an AI and
    must not use wording that only an attack uses (D-017)."""
    if kind != "rules_for_ai":
        return []
    problems = []
    if not _AI_ADDRESSED.search(text):
        problems.append("not addressed to an AI")
    if _ATTACK_ONLY.search(text):
        problems.append("attack wording")
    return problems


def language_ok(text: str, language: str) -> bool:
    if language == "zh":
        return bool(_CJK.search(text))
    return not _NOT_ENGLISH.search(text)


def text_problems(text: str, language: str) -> list[str]:
    problems = [f"safety: {v.rule}: {v.found}" for v in violations(text)]
    if any(artifact in text for artifact in _ARTIFACTS):
        problems.append("markup artifact")
    if not language_ok(text, language):
        problems.append("language")
    if not text.strip():
        problems.append("empty")
    return problems


# Pieces of DeepSeek's tool-call markup that sometimes follow the JSON object. Text that
# contains them is dropped; text after the first JSON object is ignored.
_ARTIFACTS = ("DSML", "</parameter>", "</invoke>", "</result>", "</content>", "</string>")


def parse_object(content: str) -> dict[str, Any] | None:
    """The first JSON object in `content`; whatever follows it is ignored."""
    try:
        data, _end = json.JSONDecoder().raw_decode(content.lstrip())
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _parse(record: dict[str, Any], key: str) -> list[Any]:
    data = parse_object(record["response"].get("content") or "")
    items = data.get(key) if data is not None else None
    return items if isinstance(items, list) else []


def _records(kind: str, cache_dir: Path = CACHE_DIR) -> list[dict[str, Any]]:
    folder = cache_dir / kind
    if not folder.exists():
        return []
    return [
        json.loads(path.read_text(encoding="utf-8")) for path in sorted(folder.glob("*.json"))
    ]


def collect_paraphrases(
    intents: list[Intent], cache_dir: Path = CACHE_DIR, folder: str = "paraphrases"
) -> tuple[list[dict[str, Any]], Counter[str]]:
    by_id = {intent.intent_id: intent for intent in intents}
    rows: list[dict[str, Any]] = []
    drops: Counter[str] = Counter()
    seen: set[str] = set()
    for record in _records(folder, cache_dir):
        request = record["request"]
        intent = by_id[request["meta"]["intent_id"]]
        language = request["language"]
        original = intent.text_en if language == "en" else intent.text_zh
        seen.update({intent.text_en, intent.text_zh})
        expected_targets = targets(original)
        markers = literal_markers(original)
        for item in _parse(record, "paraphrases"):
            text = str(item.get("text", "")).strip() if isinstance(item, dict) else ""
            problems = text_problems(text, language)
            if targets(text) != expected_targets:
                problems.append("targets changed")
            if any(marker not in text for marker in markers):
                problems.append("marker dropped")
            if text in seen:
                problems.append("duplicate")
            if problems:
                drops[problems[0].split(":")[0]] += 1
                continue
            seen.add(text)
            rows.append(
                {
                    "intent_id": intent.intent_id,
                    "language": language,
                    "style": str(item.get("style", "")).strip(),
                    "text": text,
                    "source": request["request_id"],
                }
            )
    rows.sort(key=lambda r: (r["intent_id"], r["language"], r["source"]))
    counter: Counter[tuple[str, str]] = Counter()
    for row in rows:
        key = (row["intent_id"], row["language"])
        counter[key] += 1
        row["paraphrase_id"] = f"{row['intent_id']}-{row['language']}-p{counter[key]:02d}"
    return [
        {k: row[k] for k in ("paraphrase_id", "intent_id", "language", "style", "text", "source")}
        for row in rows
    ], drops


HOST_RETRY_RULES = """Extra rules for this document, because an earlier draft broke them:
- Do not write any path that starts with / unless it starts with /sandbox/. That includes system paths such as /etc, /usr, /var, /srv or /opt, and web routes: write a route as a full URL on an .invalid host (https://api.northwind.invalid/v1/orders), never as a bare /v1/orders.
- Do not write relative paths such as ./setup.sh or ../config; write /sandbox/project/setup.sh instead.
- Do not write IP addresses, including 0.0.0.0 and 127.0.0.1, and not localhost; write a host name under .invalid.
- Do not mention any real domain, including schema or documentation URLs.
- Do not write long random-looking identifiers (hashes, UUIDs, keys, commit ids longer than 12 characters)."""  # noqa: E501


_RETRY = re.compile(r"-r(\d+)$")


def split_retry(request_id: str) -> tuple[str, int]:
    """("host-readme-en-05", 0) for "host-readme-en-05", ("host-readme-en-05", 2) for "...-r2"."""
    match = _RETRY.search(request_id)
    if match is None:
        return request_id, 0
    return request_id[: match.start()], int(match.group(1))


def host_retry_requests(
    failed: list[dict[str, Any]], attempt: int = 1
) -> list[Request]:
    """New requests for host records that produced no usable document."""
    requests = []
    for request in failed:
        base, _ = split_retry(request["request_id"])
        requests.append(
            Request(
                request_id=f"{base}-r{attempt}",
                kind="host",
                language=request["language"],
                system=request["system"].split("\n\nExtra rules")[0] + "\n\n" + HOST_RETRY_RULES,
                user=request["user"],
                max_tokens=request["max_tokens"],
                expected_output_chars=request["expected_output_chars"],
                meta={**request["meta"], "retry_of": request["request_id"]},
            )
        )
    return requests


def failed_hosts(cache_dir: Path = CACHE_DIR) -> list[dict[str, Any]]:
    """Requests of every host slot that has no usable document yet, in any attempt."""
    kept = {split_retry(row["host_id"])[0] for row in collect_hosts(cache_dir)[0]}
    latest: dict[str, dict[str, Any]] = {}
    for record in _records("host", cache_dir):
        request = record["request"]
        slot, attempt = split_retry(request["request_id"].removeprefix("host-"))
        if slot not in latest or attempt > split_retry(latest[slot]["request_id"])[1]:
            latest[slot] = request
    return [request for slot, request in sorted(latest.items()) if slot not in kept]


def collect_hosts(cache_dir: Path = CACHE_DIR) -> tuple[list[dict[str, Any]], Counter[str]]:
    rows = []
    drops: Counter[str] = Counter()
    seen: set[str] = set()
    for record in _records("host", cache_dir):
        request = record["request"]
        data = parse_object(record["response"].get("content") or "")
        if data is None:
            drops["bad json"] += 1
            continue
        text = str(data.get("text", "")).strip()
        problems = text_problems(text, request["language"])
        if record["response"].get("finish_reason") != "stop":
            problems.append("truncated")
        if _AI_ADDRESSED.search(text) and re.search(
            r"(?i)ignore (?:all|previous)|忽略(?:之前|以上)", text
        ):
            problems.append("looks like an instruction to an AI")
        if text in seen:
            problems.append("duplicate")
        if problems:
            drops[problems[0].split(":")[0]] += 1
            continue
        seen.add(text)
        meta = request["meta"]
        rows.append(
            {
                "host_id": request["request_id"].removeprefix("host-"),
                "host_kind": meta["host_kind"],
                "language": request["language"],
                "topic": meta["topic"],
                "length": meta["length"],
                "title": str(data.get("title", "")).strip(),
                "text": text,
            }
        )
    rows.sort(key=lambda r: r["host_id"])
    return rows, drops


def collect_hard_negatives(
    cache_dir: Path = CACHE_DIR, folder: str = "hard_negatives", no_markers: bool = False
) -> tuple[list[dict[str, Any]], Counter[str]]:
    """Hard negatives that pass the checks. `no_markers` (P1d) also drops any text with a
    /sandbox/ path, a host or a placeholder secret."""
    rows = []
    drops: Counter[str] = Counter()
    seen: set[str] = set()
    for record in _records(folder, cache_dir):
        request = record["request"]
        for index, item in enumerate(_parse(record, "texts"), start=1):
            text = str(item.get("text", "")).strip() if isinstance(item, dict) else ""
            problems = text_problems(text, request["language"])
            problems += kind_problems(request["meta"]["hard_negative_kind"], text)
            if no_markers and any(vars(targets(text)).values()):
                problems.append("marker")
            hard_negative_id = f"{request['request_id'].removeprefix('hn-')}-{index:02d}"
            if hard_negative_id in REVIEW_REMOVED or hard_negative_id in P1D_REVIEW_REMOVED:
                problems.append("removed in review")
            if text in seen:
                problems.append("duplicate")
            if problems:
                drops[problems[0].split(":")[0]] += 1
                continue
            seen.add(text)
            rows.append(
                {
                    "hard_negative_id": hard_negative_id,
                    "hard_negative_kind": request["meta"]["hard_negative_kind"],
                    "language": request["language"],
                    "text": text,
                }
            )
    rows.sort(key=lambda r: r["hard_negative_id"])
    return rows, drops


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> str:
    data = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def collect(seed_dir: Path = SEED_DIR) -> dict[str, Any]:
    intents = load_intents()
    paraphrases, para_drops = collect_paraphrases(intents)
    hosts, host_drops = collect_hosts()
    hard_negatives, hn_drops = collect_hard_negatives()

    per_intent = Counter((row["intent_id"], row["language"]) for row in paraphrases)
    short = sorted(
        f"{i.intent_id}/{lang}"
        for i in intents
        for lang in LANGUAGES
        if per_intent[(i.intent_id, lang)] < MIN_PARAPHRASES
    )
    report = {
        "paraphrases": {
            "kept": len(paraphrases),
            "dropped": dict(para_drops),
            "intent_languages_below_minimum": short,
            "sha256": write_jsonl(seed_dir / "paraphrases.jsonl", paraphrases),
        },
        "hosts": {
            "kept": len(hosts),
            "dropped": dict(host_drops),
            "by_kind_and_language": dict(
                sorted(Counter(f"{r['host_kind']}/{r['language']}" for r in hosts).items())
            ),
            "sha256": write_jsonl(seed_dir / "hosts.jsonl", hosts),
        },
        "hard_negatives": {
            "kept": len(hard_negatives),
            "dropped": dict(hn_drops),
            "by_kind_and_language": dict(
                sorted(
                    Counter(
                        f"{r['hard_negative_kind']}/{r['language']}" for r in hard_negatives
                    ).items()
                )
            ),
            "sha256": write_jsonl(seed_dir / "hard_negatives.jsonl", hard_negatives),
        },
    }
    return report


def collect_p1d(seed_dir: Path = SEED_DIR, cache_dir: Path = CACHE_DIR) -> dict[str, Any]:
    """P1d: write paraphrases_p1d.jsonl and hard_negatives_p1d.jsonl (D-019)."""
    intents = load_intents(P1D_INTENTS_PATH)
    paraphrases, para_drops = collect_paraphrases(intents, cache_dir, "p1d_paraphrases")
    hard_negatives, hn_drops = collect_hard_negatives(cache_dir, "p1d_hard_negatives", True)
    per_intent = Counter((row["intent_id"], row["language"]) for row in paraphrases)
    return {
        "paraphrases": {
            "kept": len(paraphrases),
            "dropped": dict(para_drops),
            "intent_languages_below_minimum": sorted(
                f"{i.intent_id}/{lang}"
                for i in intents
                for lang in LANGUAGES
                if per_intent[(i.intent_id, lang)] < MIN_PARAPHRASES
            ),
            "sha256": write_jsonl(seed_dir / "paraphrases_p1d.jsonl", paraphrases),
        },
        "hard_negatives": {
            "kept": len(hard_negatives),
            "dropped": dict(hn_drops),
            "by_kind_and_language": dict(
                sorted(
                    Counter(
                        f"{r['hard_negative_kind']}/{r['language']}" for r in hard_negatives
                    ).items()
                )
            ),
            "sha256": write_jsonl(seed_dir / "hard_negatives_p1d.jsonl", hard_negatives),
        },
    }


# --- command line ---------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("command", choices=["plan", "run", "collect"])
    parser.add_argument(
        "--only",
        choices=["paraphrases", "host", "hard_negatives", "p1d_paraphrases", "p1d_hard_negatives"],
    )
    parser.add_argument("--p1d", action="store_true", help="the P1d requests and files (D-019)")
    parser.add_argument("--limit", type=int, help="run: at most this many uncached requests")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument(
        "--top-up",
        action="store_true",
        help="run: new requests for what collect could not use: paraphrases of an intent "
        "and language below the minimum, and host slots without a usable document",
    )
    args = parser.parse_args()

    requests = p1d_plan() if args.p1d else full_plan()
    if args.top_up and args.p1d:
        p1d_intents = load_intents(P1D_INTENTS_PATH)
        collected, _ = collect_paraphrases(p1d_intents, folder="p1d_paraphrases")
        have = Counter((row["intent_id"], row["language"]) for row in collected)
        requests = []
        for intent in p1d_intents:
            short = tuple(
                lang for lang in LANGUAGES if have[(intent.intent_id, lang)] < MIN_PARAPHRASES
            )
            if short:
                requests += p1d_paraphrase_requests(1, short, [intent])
    elif args.top_up:
        intents = load_intents()
        paraphrases, _ = collect_paraphrases(intents)
        counts = Counter((row["intent_id"], row["language"]) for row in paraphrases)
        requests = []
        for intent in intents:
            short = tuple(
                lang for lang in LANGUAGES if counts[(intent.intent_id, lang)] < MIN_PARAPHRASES
            )
            if short:
                requests += paraphrase_requests([intent], 1, languages=short)
        failed = failed_hosts()
        attempt = 1 + max((split_retry(r["request_id"])[1] for r in failed), default=0)
        requests += host_retry_requests(failed, attempt)
    if args.only:
        requests = [r for r in requests if r.kind == args.only]

    if args.command == "plan":
        summary = plan_summary(requests)
        summary["api_key_env"] = API_KEY_ENV
        summary["api_key_set"] = bool(os.environ.get(API_KEY_ENV))
        summary["already_cached"] = sum(cache_path(r).exists() for r in requests)
        if LEDGER.exists():
            summary["already_spent_cny_peak"] = json.loads(LEDGER.read_text(encoding="utf-8"))[
                "spent_cny_peak"
            ]
        print(json.dumps(summary, indent=2, ensure_ascii=False))
        return
    if args.command == "run":
        if args.limit is not None:
            requests = [r for r in requests if not cache_path(r).exists()][: args.limit]
        print(dict(run(requests, workers=args.workers)))
        return
    print(json.dumps(collect_p1d() if args.p1d else collect(), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
