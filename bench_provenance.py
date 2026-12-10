import json
import statistics
import time
import tracemalloc
from dataclasses import replace

from adc015.provenance import materialize, reconcile, sample_records


def main():
    source = sample_records()
    records = tuple(replace(row, request_id=f"{rep}:{row.request_id}",
                            node=f"{rep}:{row.node}")
                    for rep in range(1000) for row in source)
    published = materialize(records)
    timings = []
    tracemalloc.start()
    for _ in range(7):
        start = time.perf_counter()
        result = reconcile(published, records)
        timings.append((time.perf_counter() - start) * 1000)
        assert not result["differences"] and not result["duplicate_request_ids"]
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    print(json.dumps({"records": len(records), "reports": len(published),
                      "median_ms": statistics.median(timings[1:]),
                      "peak_traced_bytes": peak, "runs_ms": timings}, indent=2))


if __name__ == "__main__":
    main()
