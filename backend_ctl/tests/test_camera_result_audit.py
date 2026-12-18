"""Offline reconciliation only. The capped replay contains source observations;
all consumer decisions in these tests are synthetic and prove no live inspection.
"""

from __future__ import annotations

import csv
import gzip
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from backend_ctl.probes.camera_result_audit import (
    FrameInput,
    FrameKey,
    FrameResult,
    ProductInput,
    ProductResult,
    audit_results,
)


A = FrameKey("camera_a", "first", 1)
B = FrameKey("camera_b", "first", 1)
REQUIRED = {"camera_a": {"inspection", "archive"}, "camera_b": {"inspection"}}


def _frames():
    return [FrameInput(A, sdk_frame_num=17), FrameInput(B, sdk_frame_num=17)]


def _results():
    return [
        FrameResult(B, "inspection", "no_code"),
        FrameResult(A, "archive", "ok"),
        FrameResult(A, "inspection", "ok"),
    ]


def _audit(inputs, results, **kwargs):
    return audit_results(inputs, results, required_consumers=REQUIRED, drained=True, **kwargs)


def test_source_and_epoch_disambiguate_repeated_and_reordered_sdk_numbers():
    next_epoch = FrameKey("camera_a", "second", 1)
    reordered = FrameKey("camera_a", "second", 2)
    inputs = [
        *_frames(),
        FrameInput(next_epoch, sdk_frame_num=17),
        FrameInput(reordered, sdk_frame_num=16),
    ]
    results = [
        *_results(),
        FrameResult(reordered, "inspection", "bad_code"),
        FrameResult(next_epoch, "archive", "ok"),
        FrameResult(reordered, "archive", "ok"),
        FrameResult(next_epoch, "inspection", "ok"),
    ]
    report = _audit(iter(inputs), reversed(results))
    assert report.ok
    assert report.input_count == 4 and report.result_count == 7


def test_missing_consumer_is_detected_even_if_another_consumers_count_matches():
    inputs = _frames()
    results = _results()
    results[-1] = replace(results[-1], consumer="archive")
    report = _audit(inputs, results)
    assert report.input_count == 2 and report.result_count == 3
    assert report.issues == {"duplicate_result": 1, "missing_result": 1}


def test_missing_source_and_empty_observations_fail_closed():
    report = _audit([], [])
    assert not report.ok
    assert report.issues == {"empty_inputs": 1, "missing_source": 2}
    report = _audit(_frames()[:1], _results()[1:])
    assert report.issues == {"missing_source": 1}
    assert not audit_results([], [], required_consumers={}, drained=True).ok


def test_duplicate_accepted_inputs_fail_even_if_counts_of_results_are_correct():
    report = _audit([*_frames(), FrameInput(A)], _results())
    assert report.issues == {"duplicate_input": 1}


def test_wrong_epoch_and_wrong_source_are_foreign_even_with_same_seq_id():
    original = _results()
    for key in (FrameKey("camera_a", "wrong_epoch", 1), FrameKey("camera_c", "first", 1)):
        changed = [*original[:-1], replace(original[-1], key=key)]
        report = _audit(_frames(), changed)
        assert report.result_count == len(original)
        assert report.issues == {"foreign_result": 1, "missing_result": 1}


def test_unexpected_source_and_unexpected_consumer_are_errors():
    extra = FrameInput(FrameKey("camera_c", "first", 1))
    report = _audit([*_frames(), extra], [*_results(), FrameResult(B, "preview", "ok")])
    assert report.issues == {"unexpected_source": 1, "unexpected_consumer": 1}


@pytest.mark.parametrize("status", ["not_inspected", "timeout", "suspect", "paused", "", "unexpected"])
def test_incomplete_or_unknown_frame_status_fails_despite_correct_identity(status):
    results = _results()
    results[-1] = replace(results[-1], status=status)
    report = _audit(_frames(), results)
    assert report.issues == {"invalid_result_status": 1}


def test_completed_results_without_drain_confirmation_fail():
    report = audit_results(_frames(), _results(), required_consumers=REQUIRED, drained=False)
    assert report.issues == {"not_drained": 1}


@pytest.mark.parametrize(
    "source,epoch,seq",
    [("", "first", 1), ("camera_a", "", 1), ("camera_a", "first", 0), ("camera_a", "first", True)],
)
def test_malformed_key_is_rejected(source, epoch, seq):
    with pytest.raises(ValueError):
        FrameKey(source, epoch, seq)


def _products():
    inputs = [
        replace(_frames()[0], product_id="product_1", view_id="left"),
        replace(_frames()[1], product_id="product_1", view_id="right"),
        FrameInput(FrameKey("camera_a", "second", 1), sdk_frame_num=17, product_id="product_2", view_id="left"),
        FrameInput(FrameKey("camera_b", "second", 1), sdk_frame_num=17, product_id="product_2", view_id="right"),
    ]
    results = [FrameResult(frame.key, consumer, "ok") for frame in inputs for consumer in REQUIRED[frame.key.source]]
    specs = [ProductInput(f"product_{n}", {"left", "right"}, {"decision"}) for n in (1, 2)]
    decisions = [
        ProductResult("product_1", "decision", "accepted", (inputs[1].key, inputs[0].key)),
        ProductResult("product_2", "decision", "rejected", (inputs[3].key, inputs[2].key)),
    ]
    return inputs, results, specs, decisions


def test_multiview_product_identity_is_independent_of_arrival_order():
    inputs, results, specs, decisions = _products()
    report = _audit(reversed(inputs), reversed(results), products=specs, product_results=reversed(decisions))
    assert report.ok and report.product_count == report.product_result_count == 2


def test_requested_product_audit_without_admission_fails():
    report = _audit(_frames(), _results(), require_products=True)
    assert not report.ok
    assert report.issues["empty_products"] == 1


def test_product_without_expected_view_fails_even_with_terminal_decision():
    inputs, results, specs, decisions = _products()
    removed = inputs.pop(1)
    results = [r for r in results if r.key != removed.key]
    decisions[0] = replace(decisions[0], frames=(inputs[0].key,))
    report = _audit(inputs, results, products=specs, product_results=decisions)
    assert report.issues == {"missing_view": 1}


def test_product_decision_with_foreign_provenance_fails_even_when_all_counts_match():
    inputs, results, specs, decisions = _products()
    decisions[0] = replace(decisions[0], frames=(inputs[1].key, inputs[2].key))
    report = _audit(inputs, results, products=specs, product_results=decisions)
    assert report.product_count == report.product_result_count == 2
    assert report.issues == {"invalid_product_provenance": 1}


def test_duplicate_product_decision_cannot_replace_missing_one():
    inputs, results, specs, decisions = _products()
    report = _audit(inputs, results, products=specs, product_results=[decisions[0], decisions[0]])
    assert report.issues == {"duplicate_product_result": 1, "missing_product_result": 1}


def test_duplicate_and_foreign_view_assignment_is_detected():
    inputs, results, specs, decisions = _products()
    inputs[1] = replace(inputs[1], view_id="left")
    inputs[3] = replace(inputs[3], product_id="unadmitted")
    report = _audit(inputs, results, products=specs, product_results=decisions)
    assert report.issues["duplicate_view"] == report.issues["foreign_product_frame"] == 1
    assert report.issues["missing_view"] == 2


def test_product_decision_not_inspected_is_not_terminal():
    inputs, results, specs, decisions = _products()
    decisions[0] = replace(decisions[0], status="not_inspected")
    report = _audit(inputs, results, products=specs, product_results=decisions)
    assert report.issues == {"invalid_product_status": 1}


def test_observers_of_one_product_decision_must_report_the_same_action():
    inputs, results, specs, decisions = _products()
    specs[0] = replace(specs[0], required_consumers={"decision", "journal"})
    observed = replace(decisions[0], consumer="journal", status="reject")
    report = _audit(inputs, results, products=specs, product_results=[*decisions, observed])
    assert report.issues == {"conflicting_product_decision": 1}

    observed = replace(observed, status="pass")
    report = _audit(inputs, results, products=specs, product_results=[*decisions, observed])
    assert report.ok


def test_diagnostic_examples_are_bounded_but_counts_are_complete():
    inputs = [FrameInput(FrameKey("camera_a", "first", n)) for n in range(1, 101)]
    report = audit_results(inputs, [], required_consumers={"camera_a": {"inspection"}}, drained=True)
    assert report.issues["missing_result"] == 100
    assert len(report.examples["missing_result"]) == 8


@pytest.fixture(scope="module")
def capped_recording():
    path = Path(__file__).resolve().parents[2] / "docs/reports/2026-12-18_camera-h12-capped.csv.gz"
    with gzip.open(path, "rt", encoding="utf-8", newline="") as file:
        rows = list(csv.DictReader(file))
    assert Counter(row["source"] for row in rows) == {
        "camera_0": 2803,
        "camera_1": 2803,
        "reader_1": 3915,
        "reader_2": 3504,
    }
    inputs = [
        FrameInput(
            FrameKey(row["source"], "capped-recording", int(row["seq_id"])),
            sdk_frame_num=int(row["frame_num"]),
        )
        for row in rows
    ]
    # This is deliberately synthetic. The recorded status is source-side;
    # using it here tests the comparison algorithm without inventing evidence
    # that an inspector or final consumer actually processed the live capture.
    synthetic_results = [
        FrameResult(frame.key, "synthetic_consumer", row["status"] or "ok")
        for frame, row in zip(inputs, rows, strict=True)
    ]
    return inputs, synthetic_results


def test_real_capped_source_metadata_with_synthetic_results_in_reverse_order(capped_recording):
    inputs, synthetic_results = capped_recording
    required = {source: {"synthetic_consumer"} for source in ("camera_0", "camera_1", "reader_1", "reader_2")}
    report = audit_results(inputs, reversed(synthetic_results), required_consumers=required, drained=True)
    assert report.ok and report.input_count == report.result_count == 13025


def test_real_capped_metadata_detects_substituted_key_when_totals_match(capped_recording):
    inputs, synthetic_results = capped_recording
    substituted = list(synthetic_results)
    old_key = substituted[0].key
    substituted[0] = replace(substituted[0], key=FrameKey(old_key.source, "foreign-epoch", old_key.seq_id))
    required = {source: {"synthetic_consumer"} for source in ("camera_0", "camera_1", "reader_1", "reader_2")}
    report = audit_results(inputs, reversed(substituted), required_consumers=required, drained=True)
    assert report.input_count == report.result_count == 13025
    assert not report.ok
    assert report.issues == {"foreign_result": 1, "missing_result": 1}
