import asyncio
from time import monotonic_ns

import pytest

from benchmarks.clock import monotonic_offset_ns, require_shared_clock
from scripts import benchmark_gateway as bench


def identity(namespace="time:[1]", boot="boot-a", offset=0):
    return {"boot_id": boot, "time_namespace": namespace, "monotonic_offset_ns": offset}


@pytest.mark.parametrize(
    ("offsets", "expected"),
    [
        ("monotonic 0 0\nboottime 0 0\n", 0),
        ("monotonic 2 500000000\nboottime 0 0\n", 2_500_000_000),
        ("boottime 4 0\nmonotonic -1 500000000\n", -500_000_000),
    ],
)
def test_monotonic_offset(offsets, expected):
    assert monotonic_offset_ns(offsets) == expected


@pytest.mark.parametrize(
    "offsets",
    [
        "",
        "boottime 0 0",
        "monotonic 0 -1",
        "monotonic 0 1000000000",
        "monotonic 0 0\nmonotonic 0 0",
    ],
)
def test_invalid_monotonic_offset(offsets):
    with pytest.raises(ValueError):
        monotonic_offset_ns(offsets)


def test_same_clock_different_namespaces():
    mock, gateway = identity(), identity(namespace="time:[2]")
    assert require_shared_clock(mock, gateway) == {"mock": mock, "gateway": gateway}


@pytest.mark.parametrize(
    "gateway",
    [
        identity(boot="different"),
        identity(offset=1),
        identity(offset=True),
        {"boot_id": "boot-a", "time_namespace": "time:[1]"},
        identity(boot=""),
    ],
)
def test_incompatible_or_unknown_clock_fails(gateway):
    with pytest.raises(RuntimeError):
        require_shared_clock(identity(), gateway)


def test_default_workload_and_opt_in():
    assert bench.parse_args([]).arrival_pattern == "closed-loop"
    args = bench.parse_args(["--arrival-pattern", "staggered", "--arrival-interval-ms", "80"])
    assert args.arrival_pattern == "staggered"
    assert args.arrival_interval_ms == 80


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "1001"])
def test_invalid_arrival_interval(value):
    with pytest.raises(SystemExit):
        bench.parse_args(["--arrival-interval-ms", value])


async def test_paced_arrivals_do_not_wait_for_previous_stream(monkeypatch):
    entered = []
    all_entered = asyncio.Event()

    async def mock_stream(client, key, mode):
        assert mode == "sustain"
        entered.append(key)
        if len(entered) == 4:
            all_entered.set()
        # A closed-loop worker waiting on an earlier response would deadlock.
        await asyncio.wait_for(all_entered.wait(), timeout=2)
        return bench.Stream(key, monotonic_ns())

    monkeypatch.setattr(bench, "stream", mock_stream)
    rows, duration, arrival = await bench.staggered(None, 4, ["first", "second"], interval_ms=10)
    assert entered == ["first", "second", "first", "second"]
    assert len(rows) == 4
    assert duration >= 0.025
    assert arrival["scheduled_requests"] == 4
    assert arrival["arrival_interval_ms"] == 10
    assert arrival["scheduled_requests_per_second"] == 100
    assert arrival["hard_concurrency_cap"] is None
    assert arrival["schedule_lateness_ms"]["p95"] >= 0


@pytest.mark.parametrize(
    ("peers", "expected"),
    [
        ([["mock-peer", 1234], ["mock-peer", 1234]], 1),
        ([["mock-peer", 1234], ["mock-peer", 5678]], 2),
        ([["mock-peer", 1234], None], None),
    ],
)
def test_distinct_upstream_connections_do_not_change_timing(peers, expected):
    rows = [
        bench.Stream(str(i), 0, first=200, done=500, end=600, status=200, request_id=str(i))
        for i in range(2)
    ]
    mock = {
        "spans": {
            f"{i}:{bench.PRIMARY}": {
                "start": 100,
                "contents": [150, 200, 250],
                "done": 300,
                "peer": peer,
            }
            for i, peer in enumerate(peers)
        }
    }
    report = bench.metrics("direct", rows, 1.0, 2, mock, None)
    assert report["successful"] == 2
    assert report["upstream_distinct_connections"] == expected
    assert report["upstream_connection_observations"] == sum(peer is not None for peer in peers)
    assert not report["invalid_timings"]
    assert report["samples_per_metric"]["client_eof"] == 2
