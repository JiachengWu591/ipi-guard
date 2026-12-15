"""The pilot run on guard-base (D-026): its data, its settings and the mixing of weights."""

from __future__ import annotations

import re
from typing import Any

import pytest

from ipiguard.chunking import load_tokenizer
from training import pilot
from training.build_data import iter_documents
from training.build_tokenizer import TOKENIZER_JSON
from training.train import TrainingError, labelled_examples


def test_chunks_are_labelled_by_the_function_that_built_the_data() -> None:
    """With mDeBERTa's tokenizer the labels have to come out as the committed ones."""
    if not TOKENIZER_JSON.exists():
        pytest.skip("the tokenizer file is not built here")
    tokenizer = load_tokenizer(TOKENIZER_JSON)
    rows = [r for r in iter_documents("train") if r["span"]][:150]
    rows += [r for r in iter_documents("train") if not r["span"]][:50]
    assert pilot.training_examples(tokenizer, rows) == labelled_examples(tokenizer, rows)
    chunks = pilot.evaluation_chunks(tokenizer, rows)
    assert [c.label for c in chunks] == [label for r in rows for *_, label in r["chunks"]]
    assert {c.document for c in chunks} == set(range(len(rows)))


def names_of_guard_base() -> list[str]:
    linear = [f"model.layers.{i}.{part}" for i in range(22)
              for part in ("attn.Wqkv", "attn.Wo", "mlp.Wi", "mlp.Wo")]
    return [*linear, "model.embeddings.tok_embeddings", "head.dense", "head.norm", "classifier"]


def test_lora_sits_on_the_encoder_and_not_on_the_head() -> None:
    hit = [n for n in names_of_guard_base() if re.fullmatch(pilot.TARGET, n)]
    assert len(hit) == pilot.TARGET_COUNT
    assert all(n.startswith("model.layers.") for n in hit)
    assert pilot.lora_settings()["modules_to_save"] == ["head", "classifier"]


def test_what_is_trained_is_checked() -> None:
    good = [f"base_model.model.model.layers.{i}.x.lora_{ab}.default.weight"
            for i in range(pilot.TARGET_COUNT) for ab in "AB"]
    good += [f"base_model.model.{m}.modules_to_save.default.weight"
             for m in pilot.MODULES_TO_SAVE]
    pilot.check_trainable(good)
    for wrong, message in (
        (good[2:], "LoRA on 87"), (good[:-1], "classifier is not trained"),
        ([*good, "base_model.model.model.final_norm.weight"], "unexpected"),
    ):
        with pytest.raises(TrainingError, match=message):
            pilot.check_trainable(wrong)


def test_the_settings_are_those_of_d018_but_for_the_learning_rate() -> None:
    from training.train import Hyper

    assert Hyper(lr=2e-4, max_epochs=4) == pilot.HYPER
    assert (pilot.HYPER.batch_size, pilot.HYPER.patience, pilot.HYPER.precision) == (
        16, 2, "bf16")


def test_mixing_is_exact_at_both_ends() -> None:
    torch: Any = pytest.importorskip("torch")
    generator = torch.Generator().manual_seed(0)
    original = {"w": torch.randn(50, 50, generator=generator), "b": torch.randn(7)}
    trained = {"w": original["w"] + 0.01 * torch.randn(50, 50, generator=generator),
               "b": original["b"] * 3}
    assert all(torch.equal(original[k], v) for k, v in pilot.mix(original, trained, 0).items())
    assert all(torch.equal(trained[k], v) for k, v in pilot.mix(original, trained, 1).items())
    half = pilot.mix(original, trained, 0.5)
    assert torch.allclose(half["b"], original["b"] * 2)
    with pytest.raises(ValueError, match="strength"):
        pilot.mix(original, trained, 1.5)
    with pytest.raises(TrainingError, match="different parameters"):
        pilot.mix(original, {"w": trained["w"]}, 0.5)
