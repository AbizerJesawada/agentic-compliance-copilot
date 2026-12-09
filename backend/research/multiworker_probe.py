"""Probe one-host multi-worker HTTP behaviour with shared SQLite state.

This is an operational probe, not a quality benchmark and not a multi-host
deployment test. It starts a disposable Uvicorn deployment with several worker
processes, logs in distinct users, uploads synthetic documents, runs concurrent
searches and health checks, and records one reviewer decision through the shared
database. No provider credentials or user data are used.

Default 4 workers and 4 analysts is the stable measured configuration on the
development host. Set COMPLIANCE_PROBE_ANALYSTS=6 to stress simultaneous cold
uploads; that case passed twice and timed out twice on the same host.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = Path(tempfile.mkdtemp(prefix="compliance-multiworker-"))
PASSWORD = "multiworker-probe-password"
ANALYSTS = [f"probe-{index}" for index in range(int(os.environ.get("COMPLIANCE_PROBE_ANALYSTS", "4")))]
REVIEWER = "probe-reviewer"
ORIGIN = "http://127.0.0.1:3019"

os.environ.update({
    "COMPLIANCE_DATA_DIR": str(DATA_DIR),
    "TOKEN_SECRET": "multiworker-probe-secret-not-for-production",
    "COMPLIANCE_ENV": "test",
    "COMPLIANCE_DEMO_ACCOUNTS": "0",
    "COMPLIANCE_CORS_ORIGINS": ORIGIN,
    "HF_HUB_OFFLINE": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "COMPLIANCE_LOG_LEVEL": "WARNING",
})
sys.path.insert(0, str(ROOT))

from app.services.auth import create_user  # noqa: E402


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    position = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return round(ordered[position], 2)


def summary(values: list[float], failures: int) -> dict:
    return {
        "ok": len(values),
        "failed": failures,
        "p50_ms": percentile(values, 0.50),
        "p95_ms": percentile(values, 0.95),
        "max_ms": round(max(values), 2) if values else 0.0,
        "mean_ms": round(statistics.fmean(values), 2) if values else 0.0,
    }


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def stop(process: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True, check=False,
        )
    else:
        process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()


def main() -> int:
    workers = int(os.environ.get("COMPLIANCE_PROBE_WORKERS", "4"))
    for name in ANALYSTS:
        create_user(name, PASSWORD, "analyst")
    create_user(REVIEWER, PASSWORD, "reviewer")

    port = free_port()
    base = f"http://127.0.0.1:{port}"
    log_path = DATA_DIR / "uvicorn.log"
    log_file = log_path.open("w", encoding="utf-8")
    command = [
        sys.executable, "-m", "uvicorn", "app.main:app",
        "--host", "127.0.0.1", "--port", str(port),
        "--workers", str(workers), "--log-level", "warning",
    ]
    process = subprocess.Popen(
        command, cwd=ROOT, env=dict(os.environ),
        stdout=log_file, stderr=subprocess.STDOUT,
    )
    started = time.monotonic()
    startup_seconds = 0.0
    try:
        with httpx.Client(base_url=base, timeout=30, trust_env=False) as health_client:
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                try:
                    if health_client.get("/health").status_code == 200 and \
                            health_client.get("/ready").status_code == 200:
                        startup_seconds = round(time.monotonic() - started, 2)
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("workers did not become ready within 180 seconds")

        clients: dict[str, httpx.Client] = {}
        tokens: dict[str, str] = {}
        for name in ANALYSTS + [REVIEWER]:
            client = httpx.Client(base_url=base, timeout=120, trust_env=False)
            response = client.post(
                "/documents/auth/login",
                json={"username": name, "password": PASSWORD},
                headers={"Origin": ORIGIN},
            )
            response.raise_for_status()
            clients[name] = client
            tokens[name] = response.json()["token"]

        def auth(name: str) -> dict[str, str]:
            return {"Authorization": "Bearer " + tokens[name]}

        def upload(name: str) -> tuple[str, float, str | None]:
            text = (
                f"Synthetic probe document for {name}.\n"
                "The supplier must report a data breach within 72 hours.\n"
                "The supplier must delete customer data within 30 days of termination.\n"
            )
            started_at = time.perf_counter()
            response = clients[name].post(
                "/documents/upload",
                headers=auth(name),
                files={"file": (f"probe-{name}.txt", text, "text/plain")},
                timeout=300,
            )
            elapsed = (time.perf_counter() - started_at) * 1000
            return name, elapsed, None if response.status_code == 200 else response.text[:200]

        upload_times: list[float] = []
        upload_failures = 0
        with ThreadPoolExecutor(max_workers=len(ANALYSTS)) as pool:
            for name, elapsed, error in pool.map(upload, ANALYSTS):
                if error:
                    upload_failures += 1
                    print(f"upload failed for {name}: {error}", file=sys.stderr)
                else:
                    upload_times.append(elapsed)

        documents = clients[ANALYSTS[0]].get("/documents", headers=auth(ANALYSTS[0])).json()["documents"]
        document_ids = [document["id"] for document in documents]
        report_response = clients[ANALYSTS[0]].post(
            "/obligations/analyze",
            headers=auth(ANALYSTS[0]),
            json={"document_ids": document_ids[:12], "use_nli": False},
        )
        report_response.raise_for_status()
        report_id = report_response.json()["id"]
        review_response = clients[REVIEWER].post(
            f"/obligations/{report_id}/review",
            headers=auth(REVIEWER),
            json={"decision": "accepted", "note": "Multi-worker probe review."},
        )
        review_response.raise_for_status()

        search_times: list[float] = []
        search_failures = 0
        errors: list[str] = []

        def search(name: str) -> list[tuple[float, str | None]]:
            results = []
            for _ in range(10):
                started_at = time.perf_counter()
                response = clients[name].post(
                    "/documents/search",
                    headers=auth(name),
                    json={"query": "data breach notification", "top_k": 3},
                )
                elapsed = (time.perf_counter() - started_at) * 1000
                results.append((elapsed, None if response.status_code == 200 else response.text[:160]))
            return results

        with ThreadPoolExecutor(max_workers=len(ANALYSTS)) as pool:
            for results in pool.map(search, ANALYSTS):
                for elapsed, error in results:
                    if error:
                        search_failures += 1
                        errors.append(error)
                    else:
                        search_times.append(elapsed)

        health_times: list[float] = []
        health_failures = 0

        def health_check(_: int) -> tuple[float, str | None]:
            with httpx.Client(base_url=base, timeout=15, trust_env=False) as client:
                started_at = time.perf_counter()
                response = client.get("/health")
                elapsed = (time.perf_counter() - started_at) * 1000
                return elapsed, None if response.status_code == 200 else str(response.status_code)

        with ThreadPoolExecutor(max_workers=8) as pool:
            for elapsed, error in pool.map(health_check, range(100)):
                if error:
                    health_failures += 1
                else:
                    health_times.append(elapsed)

        report = {
            "workers": workers,
            "analysts": len(ANALYSTS),
            "synthetic_only": True,
            "shared_state": "SQLite WAL on one host",
            "startup_seconds": startup_seconds,
            "elapsed_seconds": round(time.monotonic() - started, 2),
            "uploads": summary(upload_times, upload_failures),
            "searches": summary(search_times, search_failures),
            "health": summary(health_times, health_failures),
            "review": {"status": "accepted", "report_id": report_id},
            "status": "passed" if not (upload_failures or search_failures or health_failures) else "failed",
            "errors": errors[:5],
        }
        log_file.flush()
        warnings = [
            line for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            if any(marker in line for marker in ("ERROR", "Traceback", "TimeoutError", "busy"))
        ]
        report["warnings"] = warnings[-5:]
        print(json.dumps(report, indent=2))
        return 0 if report["status"] == "passed" else 1
    finally:
        stop(process)
        log_file.close()
        try:
            tail = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-30:]
            if tail:
                print("--- uvicorn log tail ---", file=sys.stderr)
                print("\n".join(tail), file=sys.stderr)
        except FileNotFoundError:
            pass
        shutil.rmtree(DATA_DIR, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
