"""Exercise a real, temporary Uvicorn server with concurrent health and readiness probes."""

import argparse
import json
import math
import socket
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep

import httpx
import uvicorn

from app.main import app


def verify(requests: int, workers: int) -> dict:
    with TemporaryDirectory(prefix="compliance-verify-") as directory, chdir(directory):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
            thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
            thread.start()
            try:
                with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5, trust_env=False) as client:
                    deadline = monotonic() + 10
                    while not server.started and thread.is_alive() and monotonic() < deadline:
                        sleep(0.02)
                    if not server.started:
                        raise RuntimeError("Temporary API server did not start.")
                    client.get("/ready").raise_for_status()

                    def probe(index: int) -> float:
                        start = monotonic()
                        client.get("/ready" if index % 2 else "/health").raise_for_status()
                        return (monotonic() - start) * 1000

                    start = monotonic()
                    with ThreadPoolExecutor(max_workers=workers) as pool:
                        latencies = sorted(pool.map(probe, range(requests)))
                    return {
                        "requests": requests, "workers": workers, "errors": 0,
                        "duration_seconds": round(monotonic() - start, 3),
                        "p95_ms": round(latencies[math.ceil(requests * 0.95) - 1], 2),
                    }
            finally:
                server.should_exit = True
                thread.join(timeout=10)
                if thread.is_alive():
                    raise RuntimeError("Temporary API server did not shut down.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--workers", type=int, default=8)
    args = parser.parse_args()
    if args.requests < 1 or args.workers < 1:
        parser.error("requests and workers must be positive")
    print(json.dumps(verify(args.requests, args.workers)))
