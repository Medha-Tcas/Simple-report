"""Local SQLite file: how far each log was read, and the records waiting to be sent."""
import sqlite3
import threading
from datetime import datetime, timedelta

KEEP_SENT_DAYS = 7
COLUMNS = ("time", "machine", "code", "event", "signal", "value", "state", "id")


class Store:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode = WAL;
            CREATE TABLE IF NOT EXISTS files (machine TEXT, name TEXT, offset INTEGER, mark BLOB, PRIMARY KEY (machine, name));
            CREATE TABLE IF NOT EXISTS machines (name TEXT PRIMARY KEY, paused INTEGER DEFAULT 0, started INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS records (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE, time TEXT, machine TEXT,
                code TEXT, event TEXT, signal TEXT, value, state TEXT, sent TEXT);
            CREATE INDEX IF NOT EXISTS unsent ON records (seq) WHERE sent IS NULL;
            CREATE INDEX IF NOT EXISTS by_machine ON records (machine, time);
        """)

    def _all(self, sql, *args):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def add_machine(self, name):
        with self.lock, self.db:
            self.db.execute("INSERT OR IGNORE INTO machines (name) VALUES (?)", (name,))

    def started(self, machine):
        return bool(self._all("SELECT started FROM machines WHERE name = ?", machine)[0][0])

    def paused(self, machine):
        return bool(self._all("SELECT paused FROM machines WHERE name = ?", machine)[0][0])

    def set_paused(self, machine, paused):
        with self.lock, self.db:
            self.db.execute("UPDATE machines SET paused = ? WHERE name = ?", (int(paused), machine))

    def files(self, machine):
        return {r["name"]: (r["offset"], r["mark"])
                for r in self._all("SELECT name, offset, mark FROM files WHERE machine = ?", machine)}

    def set_files(self, machine, states, started=False):
        with self.lock, self.db:
            self.db.execute("DELETE FROM files WHERE machine = ?", (machine,))
            self.db.executemany("INSERT INTO files VALUES (?, ?, ?, ?)",
                                [(machine, name, offset, mark) for name, (offset, mark) in states.items()])
            if started:
                self.db.execute("UPDATE machines SET started = 1 WHERE name = ?", (machine,))

    def add(self, machine, name, offset, mark, records):
        """Queue records and move the offset in one step, so a crash neither loses nor repeats any."""
        with self.lock, self.db:
            self.db.executemany(
                "INSERT OR IGNORE INTO records (id, time, machine, code, event, signal, value, state) "
                "VALUES (:id, :time, :machine, :code, :event, :signal, :value, :state)",
                [{**r, "machine": machine} for r in records])
            self.db.execute("INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?)", (machine, name, offset, mark))

    def waiting(self, limit):
        return self._all(f"SELECT seq, {', '.join(COLUMNS)} FROM records WHERE sent IS NULL ORDER BY seq LIMIT ?", limit)

    def mark_sent(self, seqs):
        now = datetime.now()
        with self.lock, self.db:
            self.db.executemany("UPDATE records SET sent = ? WHERE seq = ?", [(now.isoformat(" ", "seconds"), s) for s in seqs])
            self.db.execute("DELETE FROM records WHERE sent < ?", ((now - timedelta(days=KEEP_SENT_DAYS)).isoformat(" "),))

    def count_waiting(self):
        return self._all("SELECT COUNT(*) FROM records WHERE sent IS NULL")[0][0]

    def summary(self, machine):
        today = datetime.now().strftime("%Y-%m-%d")
        count = self._all("SELECT COUNT(*) FROM records WHERE machine = ? AND time >= ?", machine, today)[0][0]
        last = self._all("SELECT time, code, event, state FROM records WHERE machine = ? ORDER BY time DESC LIMIT 1", machine)
        return {"today": count, "last": dict(last[0]) if last else None}

    def recent(self, limit=100):
        return [dict(r) for r in self._all(
            "SELECT time, machine, code, event, signal, value, state, sent FROM records ORDER BY seq DESC LIMIT ?", limit)]
