"""Explicit offline operator commands. No providers, implicit deletion or schedules."""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys

from app.ops import backup, retention
from app.ops.access_reset import PENDING, reset_restored_access


def _json(path: str) -> dict:
    with Path(path).open("r", encoding="utf-8") as source:
        value = json.load(source)
    if not isinstance(value, dict):
        raise ValueError("An object JSON file is required")
    return value


def _new_json(path: str, value: dict):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8") as output:
        json.dump(value, output, indent=2, ensure_ascii=False, allow_nan=False)
        output.write("\n")
    target.chmod(0o600)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    keygen = commands.add_parser("keygen")
    keygen.add_argument("--output", required=True)
    create = commands.add_parser("backup-create")
    create.add_argument("--data-dir", required=True)
    create.add_argument("--archive", required=True)
    create.add_argument("--key-file", required=True)
    create.add_argument("--logical-root", default=None)
    create.add_argument("--offline-confirmed", action="store_true")
    inspect = commands.add_parser("backup-inspect")
    inspect.add_argument("--archive", required=True)
    inspect.add_argument("--key-file", required=True)
    restore = commands.add_parser("backup-restore")
    restore.add_argument("--archive", required=True)
    restore.add_argument("--destination", required=True)
    restore.add_argument("--key-file", required=True)
    restore.add_argument("--logical-root", required=True)
    restore.add_argument("--offline-confirmed", action="store_true")
    reset = commands.add_parser("access-reset")
    reset.add_argument("--data-dir", required=True)
    reset.add_argument("--offline-confirmed", action="store_true")
    plan = commands.add_parser("retention-plan")
    plan.add_argument("--data-dir", required=True)
    plan.add_argument("--policy", required=True)
    plan.add_argument("--output", required=True)
    apply = commands.add_parser("retention-apply")
    apply.add_argument("--data-dir", required=True)
    apply.add_argument("--policy", required=True)
    apply.add_argument("--plan", required=True)
    apply.add_argument("--confirm-sha256", required=True)
    apply.add_argument("--offline-confirmed", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "keygen":
            path = Path(args.output)
            path.parent.mkdir(parents=True, exist_ok=True)
            # O_EXCL rejects existing files/symlinks; keys never appear in argv/stdout.
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="ascii") as output:
                output.write(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii") + "\n")
            result = {"status": "key_created", "key_bytes": 32}
        elif args.command == "backup-create":
            result = backup.create_backup(Path(args.data_dir), Path(args.archive), Path(args.key_file),
                offline_confirmed=args.offline_confirmed, logical_root=args.logical_root)
        elif args.command == "backup-inspect":
            result = backup.inspect_backup(Path(args.archive), Path(args.key_file))
        elif args.command in {"backup-restore", "access-reset"}:
            if not args.offline_confirmed:
                raise ValueError("Stop every application writer and confirm offline operation")
            root = Path(args.destination if args.command == "backup-restore" else args.data_dir)
            result = {}
            if args.command == "backup-restore":
                result["backup"] = backup.restore_backup(Path(args.archive), root, Path(args.key_file),
                    offline_confirmed=True, logical_root=args.logical_root, require_access_reset=True)
            # Application SQLite operations refuse this marker until access reset
            # commits. On any failure leave it in place; never start the writers.
            root, _ = retention._root(root)  # Validate all parents/SQLite sidecars before writing a marker.
            marker = root / PENDING
            if retention._is_link(marker):
                raise ValueError("Unsafe restore marker")
            if not marker.exists():
                with marker.open("x", encoding="ascii") as output:
                    output.write("Keep application writers stopped until operator access reset succeeds.\n")
            result["access_reset"] = reset_restored_access(root, offline_confirmed=True)
            marker.unlink()
            result["status"] = "restore_ready_for_controlled_restart" if args.command == "backup-restore" else "access_reset_complete"
        elif args.command == "retention-plan":
            value = retention.create_plan(Path(args.data_dir), _json(args.policy))
            _new_json(args.output, value)
            result = {"status": "dry_run_only", "plan_id": value["plan_id"],
                      "plan_sha256": retention.plan_sha256(value), "counts": value["counts"]}
        else:
            result = retention.apply_plan(Path(args.data_dir), _json(args.plan), _json(args.policy),
                confirm_sha256=args.confirm_sha256, offline_confirmed=args.offline_confirmed)
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        return 0
    except (ValueError, OSError, sqlite3.Error):
        # Do not emit decrypted metadata, key material or arbitrary DB values.
        print(json.dumps({"status": "failed", "message": "Operator action refused or failed. Keep writers stopped; verify inputs, permissions and the runbook."}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
