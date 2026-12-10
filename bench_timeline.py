import json
import statistics
import time
import tracemalloc

from adc015.ledger import ReportEvent
from adc015.provenance import RequestRecord
from adc015.timeline import RequestEvent, Timeline


def main():
    records = tuple(RequestRecord(f"r{i}", f"n{i % 20}", "unused",
                                  i * 17, i * 17 + 3, (i % 90) + 1)
                    for i in range(57000))
    timings = []
    tracemalloc.start()
    for _ in range(7):
        start = time.perf_counter()
        timeline = Timeline(300_000)
        for i, record in enumerate(records):
            timeline.ingest_request(RequestEvent(record, 1, i))
        for i, row in enumerate(timeline.expected_rows()):
            timeline.ingest_report(ReportEvent(row, 1, i))
        result = timeline.differences()
        assert not result["differences"]
        timings.append((time.perf_counter() - start) * 1000)
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    print(json.dumps({"records": len(records), "reports": len(timeline.reports.rows()),
                      "median_ms": statistics.median(timings[1:]),
                      "peak_traced_bytes": peak, "runs_ms": timings}, indent=2))


if __name__ == "__main__":
    main()
