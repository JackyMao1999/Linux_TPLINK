import json
from pathlib import Path
import sqlite3
import threading
import time




class Store:
    def __init__(self, directory):
        self.root = Path(directory).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.exports = self.root / 'exports'
        self.exports.mkdir(exist_ok=True)
        self.lock = threading.RLock()
        # Use an existing installation's database in place to retain device accounts and exports.
        legacy = self.root / 'luma.sqlite3'
        database = legacy if legacy.exists() else self.root / 'camera.sqlite3'
        self.db = sqlite3.connect(database, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS exports (
                id TEXT PRIMARY KEY, date TEXT NOT NULL, start REAL NOT NULL, end REAL NOT NULL,
                created REAL NOT NULL, filename TEXT NOT NULL, status TEXT NOT NULL,
                progress INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '');
        ''')
        self.db.execute("UPDATE exports SET status='failed', error='服务已重启，请重新导出' WHERE status IN ('queued', 'processing')")
        self.db.commit()

    def get_setting(self, key):
        with self.lock:
            row = self.db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
            return json.loads(row['value']) if row else {}

    def save_setting(self, key, value):
        with self.lock, self.db:
            self.db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)', (key, json.dumps(value)))
        return value

    def create_job(self, task):
        with self.lock, self.db:
            self.db.execute('INSERT INTO exports(id,date,start,end,created,filename,status) VALUES (?,?,?,?,?,?,?)',
                            (task['id'], task['date'], task['start'], task['end'], time.time(), task['filename'], 'queued'))

    def update_job(self, identifier, status, progress=0, error=''):
        with self.lock, self.db:
            self.db.execute('UPDATE exports SET status=?,progress=?,error=? WHERE id=?', (status, progress, error, identifier))

    def jobs(self):
        with self.lock:
            rows = [dict(row) for row in self.db.execute("SELECT * FROM exports WHERE filename GLOB 'rtsp-[1-4]_*_clip.mp4' ORDER BY created DESC")]
        return [{**row, 'createdAt': row['created'] * 1000, 
                 'downloadUrl': f'/api/exports/{row["id"]}/download' if row['status'] == 'completed' else None} for row in rows]

    def close(self):
        with self.lock:
            self.db.close()
