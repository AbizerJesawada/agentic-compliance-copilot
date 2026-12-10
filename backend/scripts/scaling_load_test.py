"""Concurrent HTTP load probe for a deployed backend."""

from __future__ import annotations

import argparse
import json
import ssl
import statistics
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor


def probe(url: str, timeout: float, insecure: bool) -> tuple[int, float]:
    context = ssl._create_unverified_context() if insecure else None
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=timeout, context=context) as response:
            response.read()
            status = response.status
    except Exception:
        status = 0
    return status, (time.perf_counter() - started) * 1000


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--timeout", type=float, default=10)
    parser.add_argument("--insecure", action="store_true")
    args = parser.parse_args()

    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        results = list(pool.map(
            lambda _: probe(args.url, args.timeout, args.insecure),
            range(args.requests),
        ))
    latencies = sorted(ms for _, ms in results)
    errors = sum(1 for status, _ in results if status != 200)
    percentile = lambda p: latencies[min(len(latencies) - 1, int(len(latencies) * p) - 1)]
    report = {
        "url": args.url,
        "requests": args.requests,
        "concurrency": args.concurrency,
        "errors": errors,
        "error_rate": errors / args.requests,
        "p50_ms": round(statistics.median(latencies), 2),
        "p95_ms": round(percentile(0.95), 2),
        "max_ms": round(max(latencies), 2),
    }
    print(json.dumps(report, sort_keys=True))
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
