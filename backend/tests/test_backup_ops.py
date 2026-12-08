"""Provider-free backup primitive regressions; no config/application import required."""
import base64
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import struct
import tempfile
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.ops import backup


class BackupOpsTests(unittest.TestCase):
    def setUp(self):
        # Keep all test data beneath the workspace, including decrypted scratch.
        parent = Path(__file__).resolve().parents[2] / ".backup-test-tmp"
        parent.mkdir(exist_ok=True)
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory(dir=parent)))
        self.enterContext(patch.object(tempfile, "tempdir", str(self.directory)))
        self.data = self.directory / "data"
        self.data.mkdir()
        self.key = self.directory / "key"
        self.raw_key = bytes(range(32))
        self.key.write_bytes(base64.urlsafe_b64encode(self.raw_key))
        self.archive = self.directory / "snapshot.enc"
        self.destination = self.directory / "restored"
        self.logical_root = "/workspace/data"
        for directory in ("chroma", "uploads", "chunks", "empty"):
            (self.data / directory).mkdir()
        (self.data / "chroma" / "index.bin").write_bytes(b"synthetic-vector\x00" * 200)
        (self.data / "uploads" / "synthetic-private-name.txt").write_bytes(b"SECRET-SYNTHETIC-CONTENT")
        (self.data / "chunks" / "doc.json").write_text(json.dumps({"path": "/workspace/data/uploads/synthetic-private-name.txt"}))
        (self.data / "users.json").write_text('{"synthetic": "SYNTHETIC-PASSWORD-HASH"}')
        self.connection = sqlite3.connect(self.data / "state.sqlite3")
        self.addCleanup(self.connection.close)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("PRAGMA wal_autocheckpoint=0")
        self.connection.execute("CREATE TABLE jobs(id INTEGER, state TEXT)")
        self.connection.execute("INSERT INTO jobs VALUES(1, 'pending')")
        self.connection.commit()

    def create(self, **kwargs):
        return backup.create_backup(self.data, self.archive, self.key, offline_confirmed=True,
                                    logical_root=self.logical_root, **kwargs)

    def restore(self, **kwargs):
        return backup.restore_backup(self.archive, self.destination, self.key,
                                     offline_confirmed=True, logical_root=self.logical_root, **kwargs)

    def write_payload(self, manifest, payload=b"", *, key=None):
        encoded = json.dumps(manifest, separators=(",", ":")).encode()
        nonce = b"n" * 12
        header = backup.HEADER.pack(backup.MAGIC, backup.VERSION, nonce)
        cipher = Cipher(algorithms.AES(key or self.raw_key), modes.GCM(nonce)).encryptor()
        cipher.authenticate_additional_data(header)
        content = struct.pack(">Q", len(encoded)) + encoded + payload
        self.archive.write_bytes(header + cipher.update(content) + cipher.finalize() + cipher.tag)

    def manifest(self, members):
        return {"version": 1, "logical_root": self.logical_root, "members": members,
                "excluded_paths": ["model_cache"]}

    def test_roundtrip_wal_complete_tree_and_private_metadata(self):
        self.assertTrue((self.data / "state.sqlite3-wal").stat().st_size)
        before = {p.relative_to(self.data).as_posix(): p.read_bytes() for p in self.data.rglob("*") if p.is_file()}
        result = self.create()
        self.assertEqual(result, backup.inspect_backup(self.archive, self.key))
        self.assertEqual(result["logical_root"], self.logical_root)
        public = self.archive.read_bytes()
        for secret in (b"synthetic-private-name", b"SECRET-SYNTHETIC", b"SYNTHETIC-PASSWORD-HASH", b"/workspace/data", self.raw_key):
            self.assertNotIn(secret, public)
        self.assertNotIn("members", result)
        self.assertNotIn("users.json", json.dumps(result))
        self.assertEqual(self.restore(), result)
        after = {p.relative_to(self.destination).as_posix(): p.read_bytes() for p in self.destination.rglob("*") if p.is_file()}
        self.assertEqual(before, after)
        self.assertTrue((self.destination / "empty").is_dir())
        restored = sqlite3.connect(self.destination / "state.sqlite3")
        try:
            self.assertEqual(restored.execute("SELECT * FROM jobs").fetchall(), [(1, "pending")])
        finally:
            restored.close()
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.archive.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE((self.destination / "users.json").stat().st_mode), 0o600)

    def test_existing_empty_volume_copy(self):
        self.create()
        self.destination.mkdir()
        with patch.object(backup.tempfile, "TemporaryDirectory", wraps=tempfile.TemporaryDirectory) as staging:
            self.restore()
        self.assertIsNone(staging.call_args_list[0].kwargs["dir"])
        self.assertTrue((self.destination / "users.json").exists())

    def test_offline_confirmation_required(self):
        with self.assertRaises(backup.BackupError):
            backup.create_backup(self.data, self.archive, self.key, offline_confirmed=False)
        self.create()
        with self.assertRaises(backup.BackupError):
            backup.restore_backup(self.archive, self.destination, self.key,
                                  offline_confirmed=False, logical_root=self.logical_root)
        self.assertFalse(self.destination.exists())

    def test_archive_and_destination_never_overwritten(self):
        self.create()
        original = self.archive.read_bytes()
        with self.assertRaises(backup.BackupError):
            self.create()
        self.assertEqual(original, self.archive.read_bytes())
        self.destination.mkdir()
        sentinel = self.destination / "valuable"
        sentinel.write_text("retain")
        with self.assertRaises(backup.BackupError):
            self.restore()
        self.assertEqual(sentinel.read_text(), "retain")
        self.assertEqual(list(self.destination.iterdir()), [sentinel])

    def test_logical_root_mismatch_no_rebase(self):
        self.create()
        with self.assertRaisesRegex(backup.BackupError, "Logical root mismatch"):
            backup.restore_backup(self.archive, self.destination, self.key,
                                  offline_confirmed=True, logical_root="/other/data")
        self.assertFalse(self.destination.exists())

    def test_wrong_key_corruption_and_header_tamper(self):
        self.create()
        original = self.archive.read_bytes()
        self.key.write_bytes(base64.urlsafe_b64encode(b"z" * 32))
        with self.assertRaisesRegex(backup.BackupError, "authentication"):
            self.restore()
        self.assertFalse(self.destination.exists())
        self.key.write_bytes(base64.urlsafe_b64encode(self.raw_key))
        for offset in (0, backup.HEADER.size - 1, backup.HEADER.size + 5, len(original) - 1):
            corrupted = bytearray(original)
            corrupted[offset] ^= 1
            self.archive.write_bytes(corrupted)
            with self.assertRaises(backup.BackupError):
                self.restore()
            self.assertFalse(self.destination.exists())

    def test_unsafe_manifest_paths_types_duplicates_and_parent_collisions(self):
        cases = [
            [{"path": p, "type": "dir"}] for p in
            ("../escape", "/escape", "C:/escape", "a\\b", "a//b", "a/../b", "a.", "CON", "COM¹", "CONIN$", "CON .txt", "x:ads")
        ] + [
            [{"path": "a", "type": "symlink"}],
            [{"path": "a", "type": "hardlink"}],
            [{"path": "a", "type": "device"}],
            [{"path": "a", "type": "dir"}, {"path": "a", "type": "dir"}],
            [{"path": "A", "type": "dir"}, {"path": "a", "type": "dir"}],
            [{"path": "A", "type": "dir"}, {"path": "a/b", "type": "dir"}],
            [{"path": "missing/child", "type": "dir"}],
        ]
        for members in cases:
            with self.subTest(members=members):
                self.write_payload(self.manifest(members))
                with self.assertRaises(backup.BackupError):
                    self.restore()
                self.assertFalse(self.destination.exists())

    def test_size_member_count_manifest_caps_and_hash_strictness(self):
        member = {"path": "a", "type": "file", "size": 5, "sha256": hashlib.sha256(b"hello").hexdigest()}
        self.write_payload(self.manifest([member]), b"hello")
        for name, cap in (("MAX_TOTAL_BYTES", 4), ("MAX_MEMBERS", 0), ("MAX_MANIFEST_BYTES", 1)):
            with self.subTest(cap=name), patch.object(backup, name, cap):
                with self.assertRaises(backup.BackupError):
                    self.restore()
                self.assertFalse(self.destination.exists())
        for content in (b"hELLo", b"hell", b"helloextra"):
            self.write_payload(self.manifest([member]), content)
            with self.assertRaises(backup.BackupError):
                self.restore()
            self.assertFalse(self.destination.exists())
        for size in (-1, True, "5"):
            self.write_payload(self.manifest([{**member, "size": size}]), b"hello")
            with self.assertRaises(backup.BackupError):
                self.restore()

    def test_invalid_sqlite_refused_before_publication(self):
        content = b"SQLite format 3\x00" + b"garbage" * 100
        (self.data / "broken.sqlite3").write_bytes(content)
        with self.assertRaisesRegex(backup.BackupError, "SQLite"):
            self.create()
        self.assertFalse(self.archive.exists())
        (self.data / "broken.sqlite3").write_bytes(b"corrupted-header" + b"garbage" * 100)
        with self.assertRaisesRegex(backup.BackupError, "SQLite"):
            self.create()
        self.assertFalse(self.archive.exists())
        entry = {"path": "broken.sqlite3", "type": "file", "size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
        self.write_payload(self.manifest([entry]), content)
        with self.assertRaisesRegex(backup.BackupError, "SQLite"):
            self.restore()
        self.assertFalse(self.destination.exists())

    def test_only_fixed_top_level_model_cache_is_excluded(self):
        cache = self.data / "model_cache"
        cache.mkdir()
        (cache / "regenerable.bin").write_bytes(b"not archived")
        # A hardlinked HF artifact in this specific cache must not block recovery.
        os.link(cache / "regenerable.bin", cache / "artifact")
        (self.data / "uploads" / "model_cache").mkdir()
        (self.data / "uploads" / "model_cache" / "document.txt").write_text("must retain")
        result = self.create()
        self.assertEqual(result["excluded_paths"], ["model_cache"])
        self.restore()
        self.assertFalse((self.destination / "model_cache").exists())
        self.assertTrue((self.destination / "uploads" / "model_cache" / "document.txt").exists())
        self.archive.unlink()
        self.write_payload(self.manifest([{"path": "model_cache", "type": "dir"}]))
        other = self.directory / "other"
        with self.assertRaises(backup.BackupError):
            backup.restore_backup(self.archive, other, self.key, offline_confirmed=True, logical_root=self.logical_root)
        self.assertFalse(other.exists())

    def test_source_hardlinks_rejected(self):
        try:
            os.link(self.data / "users.json", self.data / "users-copy.json")
        except OSError:
            self.skipTest("Hardlink creation unavailable")
        with self.assertRaisesRegex(backup.BackupError, "Hardlinked"):
            self.create()

    def test_symlink_source_and_destination_rejected(self):
        try:
            (self.data / "linked").symlink_to(self.data / "uploads", target_is_directory=True)
        except OSError:
            self.skipTest("Symlink privilege unavailable")
        with self.assertRaises(backup.BackupError):
            self.create()
        (self.data / "linked").unlink()
        self.create()
        self.destination.symlink_to(self.data / "empty", target_is_directory=True)
        with self.assertRaises(backup.BackupError):
            self.restore()

    def test_copy_failure_rolls_back_only_owned_files(self):
        self.create()
        self.destination.mkdir()
        original = backup.shutil.copyfileobj
        calls = 0

        def fail_copy(source, output, length):
            nonlocal calls
            calls += 1
            if calls == 2:
                output.write(source.read(3))
                raise OSError("simulated failed copy")
            return original(source, output, length)

        with patch.object(backup.shutil, "copyfileobj", fail_copy):
            with self.assertRaisesRegex(OSError, "simulated"):
                self.restore()
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_access_reset_marker_is_atomic_with_absent_destination(self):
        self.create()
        original = backup.os.rename

        def checked_rename(source, destination):
            self.assertFalse(self.destination.exists())
            self.assertTrue((Path(source) / backup.ACCESS_RESET_PENDING).is_file())
            return original(source, destination)

        with patch.object(backup.os, "rename", checked_rename):
            self.restore(require_access_reset=True)
        self.assertTrue((self.destination / backup.ACCESS_RESET_PENDING).is_file())

    def test_access_reset_marker_precedes_first_mounted_volume_payload_copy(self):
        self.create()
        self.destination.mkdir()
        original = backup.shutil.copyfileobj
        copies = []

        def checked_copy(source, output, length):
            marker = self.destination / backup.ACCESS_RESET_PENDING
            self.assertTrue(marker.is_file())
            self.assertTrue(marker.read_bytes())
            copies.append(Path(output.name))
            return original(source, output, length)

        with patch.object(backup.shutil, "copyfileobj", checked_copy):
            self.restore(require_access_reset=True)
        self.assertTrue(copies)
        self.assertTrue((self.destination / backup.ACCESS_RESET_PENDING).is_file())

    def test_access_reset_marker_survives_failed_copy_and_unsupported_schema(self):
        self.create()
        self.destination.mkdir()

        def failed_copy(source, output, length):
            self.assertTrue((self.destination / backup.ACCESS_RESET_PENDING).is_file())
            output.write(source.read(3))
            raise OSError("simulated protected restore failure")

        with patch.object(backup.shutil, "copyfileobj", failed_copy):
            with self.assertRaisesRegex(OSError, "simulated protected"):
                self.restore(require_access_reset=True)
        self.assertEqual([p.name for p in self.destination.iterdir()], [backup.ACCESS_RESET_PENDING])
        other = self.directory / "unsupported-schema"
        backup.restore_backup(self.archive, other, self.key, offline_confirmed=True,
                              logical_root=self.logical_root, require_access_reset=True)
        from app.ops.access_reset import reset_restored_access
        with self.assertRaisesRegex(ValueError, "schema"):
            reset_restored_access(other, offline_confirmed=True)
        self.assertTrue((other / backup.ACCESS_RESET_PENDING).is_file())

    def test_reserved_access_reset_marker_collisions_rejected_before_publication(self):
        for name, kind in ((backup.ACCESS_RESET_PENDING, "file"),
                           (backup.ACCESS_RESET_PENDING, "dir"),
                           (backup.ACCESS_RESET_PENDING.upper(), "dir")):
            entry = {"path": name, "type": kind}
            if kind == "file":
                entry.update(size=0, sha256=hashlib.sha256(b"").hexdigest())
            self.write_payload(self.manifest([entry]))
            with self.assertRaisesRegex(backup.BackupError, "reserved"):
                self.restore(require_access_reset=True)
            self.assertFalse(self.destination.exists())

    def test_malformed_key_and_key_inside_tree_rejected(self):
        for key in (b"plain secret", base64.urlsafe_b64encode(b"short"), b"!" * 500):
            self.key.write_bytes(key)
            with self.assertRaises(backup.BackupError):
                self.create()
        inside = self.data / "key"
        inside.write_bytes(base64.urlsafe_b64encode(self.raw_key))
        with self.assertRaisesRegex(backup.BackupError, "outside"):
            backup.create_backup(self.data, self.archive, inside, offline_confirmed=True)


if __name__ == "__main__":
    unittest.main()
