"""fortio result parsing and metric derivation (fixtures captured from fortio 1.77.0)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kuberep.errors import ExperimentError
from kuberep.scenarios.network import (
    ACCESS_LOG_MARKER,
    fortio_metrics,
    parse_access_log,
    parse_fortio_json,
    requested_qps,
    split_report,
    strip_result,
)

FIX = Path(__file__).resolve().parents[1] / "fixtures"
RESULT_TEXT = (FIX / "fortio-1.77.0-load.json").read_text()
ACCESS_TEXT = (FIX / "fortio-1.77.0-access.log").read_text()
STDERR_TEXT = (FIX / "fortio-1.77.0-stderr.txt").read_text()


def by_name(metrics):
    return {m.name: m for m in metrics}


def test_parse_plain_file():
    res = parse_fortio_json(RESULT_TEXT)
    assert res["Version"] == "1.77.0"
    assert res["RetCodes"] == {"200": 8, "503": 2}


def test_parse_with_surrounding_noise_and_json_log_lines():
    noise = '{"ts":1796370926.99,"level":"info","msg":"Starting"}\n' + STDERR_TEXT
    res = parse_fortio_json(noise + RESULT_TEXT + "\nSuccessfully wrote 4286 bytes of Json data\n")
    assert res["DurationHistogram"]["Count"] == 10


def test_parse_with_stderr_line_interleaved_inside_the_json():
    lines = RESULT_TEXT.splitlines()
    mixed = "\n".join(lines[:5] + ["Code 200 : 8 (80.0 %)", '{"ts":1.0,"level":"info","msg":"x"}'] + lines[5:])
    res = parse_fortio_json("Fortio 1.77.0 running at 10 queries per second\n" + mixed)
    assert res["RetCodes"]["503"] == 2


def test_parse_failure_is_explicit():
    with pytest.raises(ExperimentError):
        parse_fortio_json("Error: connection refused\n")
    with pytest.raises(ExperimentError):
        parse_fortio_json('{"not": "fortio"}\n')


def test_split_report_and_access_log():
    report = RESULT_TEXT + "\n" + ACCESS_LOG_MARKER + "\n" + ACCESS_TEXT
    head, tail = split_report(report)
    assert parse_fortio_json(head)["ActualQPS"] > 0
    rows = parse_access_log(tail + "\ngarbage line\n{broken\n")
    assert len(rows) == 10
    assert sum(not r["ok"] for r in rows) == 2
    assert rows == sorted(rows, key=lambda r: r["timestamp"])
    assert split_report(RESULT_TEXT) == (RESULT_TEXT, "")


def test_metrics_from_result():
    res = parse_fortio_json(RESULT_TEXT)
    m = by_name(fortio_metrics(res))
    assert m["requests_total"].value == 10
    assert m["requests_successful"].value == 8
    assert m["requests_failed"].value == 2
    assert m["error_codes"].value == {"503": 2}
    assert m["success_ratio"].value == pytest.approx(0.8)
    assert m["request_rate_actual_rps"].value == pytest.approx(9.978, abs=1e-3)
    assert m["latency_p50_ms"].value == pytest.approx(0.584063, abs=1e-4)
    assert m["latency_p99_ms"].value == pytest.approx(1.0213813, abs=1e-4)
    assert m["latency_p999_ms"].provenance == "measured"
    # p95 was not requested in this capture -> explicitly unavailable, never invented
    assert m["latency_p95_ms"].provenance == "unavailable" and m["latency_p95_ms"].value is None
    assert m["latency_max_ms"].value == pytest.approx(res["DurationHistogram"]["Max"] * 1000, abs=1e-4)
    dur = res["ActualDuration"] / 1e9
    assert m["throughput_success_rps"].value == pytest.approx(8 / dur, abs=1e-3)
    assert m["throughput_success_rps"].provenance == "derived"
    assert m["throughput_response_bytes_per_s"].value == pytest.approx(res["Sizes"]["Sum"] / dur, abs=0.1)
    for name in ("requests_total", "latency_p50_ms", "request_rate_actual_rps"):
        assert m[name].provenance == "measured"


def test_socket_errors_and_prefix():
    res = {"Version": "1.77.0", "ActualQPS": 5.0, "ActualDuration": 2_000_000_000, "RequestedQPS": "max",
           "RetCodes": {"-1": 3, "200": 7},
           "DurationHistogram": {"Count": 10, "Min": 0.001, "Max": 0.01, "Avg": 0.002,
                                 "Percentiles": [{"Percentile": 50, "Value": 0.002}]}}
    m = by_name(fortio_metrics(res, prefix="faulted_", payload_bytes=100))
    assert m["faulted_requests_failed"].value == 3
    assert m["faulted_error_codes"].value == {"-1": 3}
    assert m["faulted_throughput_request_bytes_per_s"].value == pytest.approx(100 * 10 / 2)
    assert requested_qps(res) is None
    assert requested_qps({"RequestedQPS": "50"}) == 50.0


def test_zero_requests():
    m = by_name(fortio_metrics({"DurationHistogram": {"Count": 0}, "RetCodes": {}, "ActualDuration": 0}))
    assert m["requests_total"].value == 0
    assert m["success_ratio"].value is None


def test_strip_result_drops_payload():
    res = json.loads(RESULT_TEXT)
    res["Payload"] = "QUFB" * 1000
    assert "Payload" not in strip_result(res)
