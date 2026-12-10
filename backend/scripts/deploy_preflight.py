"""Preflight checks for a real-host deployment."""

from __future__ import annotations

import argparse
import json
import socket
import subprocess


def dns_check(domain: str, expected_ip: str | None) -> dict:
    try:
        addresses = sorted({
            item[4][0] for item in socket.getaddrinfo(domain, None, proto=socket.IPPROTO_TCP)
        })
    except OSError as error:
        return {"ok": False, "error": str(error), "addresses": []}
    ok = bool(addresses) and (expected_ip is None or expected_ip in addresses)
    return {"ok": ok, "addresses": addresses}


def tcp_check(host: str, port: int, timeout: float = 5.0) -> dict:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return {"ok": True}
    except OSError as error:
        return {"ok": False, "error": str(error)}


def ssh_check(host: str, user: str, key: str | None) -> dict:
    command = [
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
        "-o", "StrictHostKeyChecking=accept-new",
    ]
    if key:
        command += ["-i", key]
    command += [
        f"{user}@{host}",
        "docker --version && docker compose version && nproc && "
        "free -m | awk '/Mem:/{print $2}' && df -Pm / | tail -1 | awk '{print $4}' && "
        "test -w /var/run/docker.sock && echo docker_socket_writable",
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=25)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"ok": False, "error": str(error)}
    return {
        "ok": result.returncode == 0,
        "stdout": result.stdout.strip(),
        "stderr": result.stderr.strip(),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True, help="SSH host or IP")
    parser.add_argument("--domain", required=True)
    parser.add_argument("--expected-ip")
    parser.add_argument("--ssh-user")
    parser.add_argument("--ssh-key")
    args = parser.parse_args()

    report = {
        "host": args.host,
        "domain": args.domain,
        "dns": dns_check(args.domain, args.expected_ip),
        "tcp": {
            "22": tcp_check(args.host, 22),
            "80": tcp_check(args.host, 80),
            "443": tcp_check(args.host, 443),
        },
    }
    if args.ssh_user:
        report["ssh"] = ssh_check(args.host, args.ssh_user, args.ssh_key)
        if report["ssh"].get("ok"):
            lines = report["ssh"]["stdout"].splitlines()
            report["capacity"] = {
                "docker": lines[0] if len(lines) > 0 else "",
                "compose": lines[1] if len(lines) > 1 else "",
                "cpus": int(lines[2]) if len(lines) > 2 and lines[2].isdigit() else None,
                "memory_mb": int(lines[3]) if len(lines) > 3 and lines[3].isdigit() else None,
                "disk_free_mb": int(lines[4]) if len(lines) > 4 and lines[4].isdigit() else None,
                "docker_socket_writable": "docker_socket_writable" in lines,
            }

    print(json.dumps(report, indent=2, sort_keys=True))
    checks = [report["dns"]["ok"], all(item["ok"] for item in report["tcp"].values())]
    if "ssh" in report:
        checks.append(report["ssh"]["ok"])
    return 0 if all(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
