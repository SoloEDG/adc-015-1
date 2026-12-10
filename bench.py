import json
import statistics
import time
import tracemalloc
from adc015.diagnose import compare
from adc015.snapshots import Snapshot, samples


def main():
    rows = tuple(Snapshot(f"{rep}:{row.node}", row.window, row.requests,
                          row.latency_total_ms, row.cumulative)
                 for rep in range(1000) for row in samples())
    timings = []
    tracemalloc.start()
    for _ in range(7):
        start = time.perf_counter()
        aggregate, _ = compare(rows)
        timings.append((time.perf_counter() - start) * 1000)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    print(json.dumps({"rows": len(rows), "requests": aggregate.requests,
                      "median_ms": statistics.median(timings[1:]),
                      "peak_traced_bytes": peak, "runs_ms": timings}, indent=2))


if __name__ == "__main__":
    main()
