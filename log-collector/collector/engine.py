"""Runs one thread per PC, so a PC that is switched off never holds up the others, and one for sending."""
import threading
import time
from collections import Counter, deque
from datetime import datetime

from . import publish
from .tail import Tailer

BATCH = 500
HEARTBEAT = 300
MAX_BACKOFF = 600


def now():
    return datetime.now().isoformat(" ", "seconds")


class Worker(threading.Thread):
    def __init__(self, engine, machine):
        super().__init__(daemon=True, name=machine.name)
        self.engine = engine
        self.machine = machine
        self.wake = threading.Event()
        self.sync = False
        self.counts = Counter()
        self.unrecognised = deque(maxlen=5)
        self.error = ""
        self.checked = self.new_data = None
        engine.store.add_machine(machine.name)
        self.paused = engine.store.paused(machine.name)
        self.tailer = Tailer(machine.source, engine.store, machine.name, machine.start)

    def run(self):
        while not self.engine.stopping.is_set():
            self.wake.clear()
            sync, self.sync = self.sync, False
            if not self.paused:
                self.poll()
            if sync:
                self.engine.publisher.sync()
            self.wake.wait(self.engine.config.poll_seconds)

    def poll(self):
        try:
            self.tailer.poll(self.take, lambda: not self.paused and not self.engine.stopping.is_set())
            self.error = ""
        except OSError as e:
            self.error = str(e)
        except Exception as e:  # keep the thread alive and show the reason on the dashboard
            self.error = f"Unexpected error: {e!r}"
        self.checked = now()

    def take(self, file, modified, lines):
        records = []
        for offset, raw in lines:
            if not raw.strip():
                continue
            record = self.machine.rules.parse(raw, self.machine.name, file, offset, modified)
            if record is None:
                self.counts["unrecognised"] += 1
                self.unrecognised.append(raw[:300].decode(self.machine.rules.encoding, errors="replace").strip())
            elif record == "filtered":
                self.counts["filtered"] += 1
            else:
                self.counts["kept"] += 1
                records.append(record)
        self.new_data = now()
        return records

    def state(self):
        if self.paused:
            return "Paused"
        if self.error:
            return "Not reachable"
        if not self.checked:
            return "Starting"
        return "Some files unreadable" if self.tailer.problems else "Collecting"


class Publisher(threading.Thread):
    def __init__(self, engine):
        super().__init__(daemon=True, name="publisher")
        self.engine = engine
        self.wake = threading.Event()
        self.forced = False
        self.error = ""
        self.last_sent = None
        self.failures = 0
        self.sent_status = None
        self.sent_at = float("-inf")

    def sync(self):
        self.forced = True
        self.wake.set()

    def run(self):
        while not self.engine.stopping.is_set():
            wait = self.engine.config.publish_seconds
            if self.failures:
                wait = min(MAX_BACKOFF, wait * 2 ** min(self.failures - 1, 10))
            self.wake.wait(wait)
            self.wake.clear()
            if self.engine.stopping.is_set():
                return
            forced, self.forced = self.forced, False
            self.publish(forced)

    def publish(self, forced=False):
        engine = self.engine
        if not engine.config.sheet_url:
            return
        try:
            while not engine.stopping.is_set():
                records = engine.store.waiting(BATCH)
                status = engine.sheet_status()
                if not (records or forced or status != self.sent_status or time.monotonic() - self.sent_at > HEARTBEAT):
                    return
                publish.send(engine.config.sheet_url, engine.config.sheet_key, records,
                             {"updated": publish.serial(now()), "machines": status})
                engine.store.mark_sent([r["seq"] for r in records])
                self.sent_status, self.sent_at, self.last_sent = status, time.monotonic(), now()
                self.error, self.failures, forced = "", 0, False
                if len(records) < BATCH:
                    return
        except publish.PublishError as e:
            self.error = str(e)
            self.failures += 1
        except Exception as e:
            self.error = f"Unexpected error: {e!r}"
            self.failures += 1


class Engine:
    def __init__(self, config, store):
        self.config = config
        self.store = store
        self.stopping = threading.Event()
        self.publisher = Publisher(self)
        self.workers = [Worker(self, m) for m in config.machines]

    def start(self):
        for thread in [*self.workers, self.publisher]:
            thread.start()

    def stop(self):
        self.stopping.set()
        for thread in [*self.workers, self.publisher]:
            thread.wake.set()

    def sync(self):
        """Read every PC now; each one triggers a send as soon as it has been read."""
        for worker in self.workers:
            worker.sync = True
            worker.wake.set()
        self.publisher.sync()

    def set_paused(self, name, paused):
        workers = [w for w in self.workers if name in (None, w.machine.name)]
        for worker in workers:
            self.store.set_paused(worker.machine.name, paused)
            worker.paused = paused
            worker.wake.set()
        return bool(workers)

    def sheet_status(self):
        rows = []
        for w in self.workers:
            info = self.store.summary(w.machine.name)
            last = info["last"] or {}
            text = " ".join(filter(None, (last.get("code"), last.get("event"), last.get("state"))))
            rows.append([w.machine.name, w.state(), publish.serial(last["time"]) if last else "", text, info["today"],
                         publish.serial(w.new_data) if w.new_data else ""])
        return rows

    def view(self):
        p = self.publisher
        return {
            "now": now(),
            "sheet": {"connected": bool(self.config.sheet_url), "error": p.error, "last_sent": p.last_sent,
                      "waiting": self.store.count_waiting()},
            "machines": [{
                "name": w.machine.name, "state": w.state(), "paused": w.paused, "error": w.error, "checked": w.checked,
                "new_data": w.new_data, "problems": w.tailer.problems, "unrecognised_lines": list(w.unrecognised),
                "counts": {k: w.counts[k] for k in ("kept", "filtered", "unrecognised")},
                **self.store.summary(w.machine.name)} for w in self.workers],
            "records": self.store.recent(),
        }
