import base64
import hashlib
import io
import json
import os
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app.ops.__main__ import main
from app.ops.access_reset import PENDING, reset_restored_access
from app.core import workspace_store


class OperatorAccessTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.data = self.root / 'data'
        self.data.mkdir()
        self.database = self.data / 'state.sqlite3'
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript('''
            CREATE TABLE auth_sessions (session_hash TEXT PRIMARY KEY,username TEXT,role TEXT,expires_at REAL);
            CREATE TABLE audit_events (sequence INTEGER PRIMARY KEY AUTOINCREMENT,id TEXT,timestamp TEXT,action TEXT,username TEXT,details TEXT);
            CREATE TABLE assurance_records (id TEXT PRIMARY KEY,kind TEXT,owner TEXT,created_at TEXT,updated_at TEXT,revision INTEGER,data TEXT);
            CREATE TABLE assurance_events (sequence INTEGER PRIMARY KEY AUTOINCREMENT,record_id TEXT,kind TEXT,owner TEXT,recorded_at TEXT,revision INTEGER,action TEXT,actor TEXT,data TEXT);
            CREATE TABLE auditor_room_access (room_id TEXT PRIMARY KEY,token_sha256 TEXT,snapshot TEXT,expires_at REAL,max_views INTEGER,views INTEGER,revoked INTEGER);
            ''')
            db.execute('INSERT INTO auth_sessions VALUES (?,?,?,?)', ('session-hash','alice','analyst',99999999999))
            data = json.dumps({'status':'published','items':[{'original_text':'private@example.test','redacted_text':'[REDACTED]'}]})
            db.execute('INSERT INTO assurance_records VALUES (?,?,?,?,?,?,?)', ('room','audit_room','alice','2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00',2,data))
            db.execute('INSERT INTO assurance_events (record_id,kind,owner,recorded_at,revision,action,actor,data) VALUES (?,?,?,?,?,?,?,?)',
                       ('room','audit_room','alice','2026-01-01T00:00:00+00:00',2,'auditor_room.published','reviewer',data))
            db.execute('INSERT INTO auditor_room_access VALUES (?,?,?,?,?,?,?)', ('room',hashlib.sha256(b'guest-secret').hexdigest(),'{}',99999999999,100,1,0))

    def invoke(self, arguments):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(arguments)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_access_reset_revokes_sessions_and_grants_preserving_history(self):
        result = reset_restored_access(self.data, offline_confirmed=True)
        self.assertEqual(result['sessions_revoked'],1)
        self.assertEqual(result['public_grants_revoked'],1)
        with closing(sqlite3.connect(self.database)) as db, db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM auth_sessions').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT revoked FROM auditor_room_access').fetchone()[0],1)
            row = db.execute('SELECT revision,data FROM assurance_records').fetchone()
            self.assertEqual(row[0],3)
            self.assertEqual(json.loads(row[1])['status'],'revoked')
            events = db.execute('SELECT revision,action,data FROM assurance_events ORDER BY sequence').fetchall()
            self.assertEqual(len(events),2)
            self.assertEqual(json.loads(events[0][2])['status'],'published')
            self.assertEqual(events[1][1],'auditor_room.restore_revoked')
            audit = db.execute('SELECT details FROM audit_events').fetchone()[0]
            self.assertNotIn('private@example.test',audit)
            self.assertNotIn('guest-secret',audit)

    def test_no_confirmation_makes_no_changes(self):
        with self.assertRaises(ValueError):
            reset_restored_access(self.data,offline_confirmed=False)
        with closing(sqlite3.connect(self.database)) as db, db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM auth_sessions').fetchone()[0],1)

    def test_cli_marker_blocks_application_until_successful_reset(self):
        marker = self.data / PENDING
        marker.write_text('pending',encoding='ascii')
        with patch.object(workspace_store,'DATABASE_PATH',self.database):
            with self.assertRaisesRegex(RuntimeError,'incomplete'):
                with workspace_store.transaction():
                    pass
        code, output, errors = self.invoke(['access-reset','--data-dir',str(self.data),'--offline-confirmed'])
        self.assertEqual(code,0,errors)
        self.assertFalse(marker.exists())
        self.assertEqual(json.loads(output)['status'],'access_reset_complete')
        with patch.object(workspace_store,'DATABASE_PATH',self.database):
            with workspace_store.transaction() as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM auth_sessions').fetchone()[0],0)

    def test_bad_schema_keeps_marker_and_rolls_back(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('ALTER TABLE assurance_events ADD COLUMN unexpected TEXT')
        code, output, errors = self.invoke(['access-reset','--data-dir',str(self.data),'--offline-confirmed'])
        self.assertEqual(code,2)
        self.assertTrue((self.data/PENDING).exists())
        self.assertNotIn('private@example.test',output+errors)
        with closing(sqlite3.connect(self.database)) as db, db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM auth_sessions').fetchone()[0],1)
            self.assertEqual(db.execute('SELECT revoked FROM auditor_room_access').fetchone()[0],0)

    def test_keygen_is_exclusive_and_does_not_disclose_key(self):
        key = self.root/'backup.key'
        code, output, errors = self.invoke(['keygen','--output',str(key)])
        self.assertEqual(code,0,errors)
        content = key.read_text(encoding='ascii').strip()
        self.assertEqual(len(base64.urlsafe_b64decode(content)),32)
        self.assertNotIn(content,output+errors)
        code, _, _ = self.invoke(['keygen','--output',str(key)])
        self.assertEqual(code,2)
        self.assertEqual(key.read_text(encoding='ascii').strip(),content)

    def test_failed_schema_validation_after_restore_is_already_guarded(self):
        source = self.root/'generic-source'
        source.mkdir()
        (source/'note.txt').write_text('synthetic non-application tree',encoding='utf-8')
        key, archive, target = self.root/'restore.key', self.root/'test.cbackup', self.root/'restored'
        self.assertEqual(self.invoke(['keygen','--output',str(key)])[0],0)
        code, _, errors = self.invoke(['backup-create','--data-dir',str(source),'--archive',str(archive),
            '--key-file',str(key),'--logical-root','/workspace/data','--offline-confirmed'])
        self.assertEqual(code,0,errors)
        target.mkdir()
        code, _, _ = self.invoke(['backup-restore','--archive',str(archive),'--destination',str(target),
            '--key-file',str(key),'--logical-root','/workspace/data','--offline-confirmed'])
        self.assertEqual(code,2)
        self.assertTrue((target/PENDING).is_file())
        with patch.object(workspace_store,'DATABASE_PATH',target/'state.sqlite3'):
            with self.assertRaisesRegex(RuntimeError,'incomplete'):
                with workspace_store.transaction():
                    pass
        self.assertFalse((target/'state.sqlite3').exists())

    def test_hardlinked_database_is_refused_before_reset_or_marker(self):
        alias = self.root/'another-workspace.sqlite3'
        os.link(self.database,alias)
        with self.assertRaisesRegex(ValueError,'single-link'):
            reset_restored_access(self.data,offline_confirmed=True)
        code, _, _ = self.invoke(['access-reset','--data-dir',str(self.data),'--offline-confirmed'])
        self.assertEqual(code,2)
        self.assertFalse((self.data/PENDING).exists())
        with closing(sqlite3.connect(alias)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM auth_sessions').fetchone()[0],1)
        from app.ops.retention import create_plan
        with self.assertRaisesRegex(ValueError,'single-link'):
            create_plan(self.data,{'synthetic_only':True})

    def test_special_sidecar_is_refused(self):
        (self.data/'state.sqlite3-wal').mkdir()
        with self.assertRaisesRegex(ValueError,'single-link'):
            reset_restored_access(self.data,offline_confirmed=True)

    def test_retention_cli_defaults_to_plan_only(self):
        policy = self.root/'policy.json'
        policy.write_text(json.dumps({'synthetic_only':True}),encoding='utf-8')
        # Our minimal fixture intentionally lacks rate_limit_events: refuse rather
        # than create/migrate a database or infer an unsupported schema.
        plan = self.root/'plan.json'
        code, _, _ = self.invoke(['retention-plan','--data-dir',str(self.data),'--policy',str(policy),'--output',str(plan)])
        self.assertEqual(code,2)
        self.assertFalse(plan.exists())


if __name__ == '__main__':
    unittest.main()
