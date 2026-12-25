"""Follows appending log files by byte offset.

For each file two things are remembered: the offset read so far, and the few
bytes just before it (the "mark"). If those bytes are no longer there, the file
was replaced, and the mark shows whether the old content moved to another name.
"""
import time

MARK = 64
CHUNK = 1024 * 1024
IDLE_SECONDS = 300  # after this long, a last line without a line break counts as finished
START = (0, b"")


class Tailer:
    def __init__(self, source, store, machine, start="end"):
        self.source = source
        self.store = store
        self.machine = machine
        self.start = start
        self.unfinished = {}  # name -> (size, since)
        self.problems = {}  # name -> text

    def poll(self, on_lines, keep_going=lambda: True):
        """Read everything new. on_lines(name, modified, lines) returns the records to queue."""
        self.problems = {}
        files = sorted(self.source.list(), key=lambda f: f[2])
        sizes = {name: size for name, size, _ in files}
        states = self.store.files(self.machine)

        if not self.store.started(self.machine):
            if self.start == "end":
                states = {name: self._last_line_end(name, size) for name, size, _ in files}
            self.store.set_files(self.machine, states, started=True)
        else:
            states = self._follow_renames(sizes, states)

        for name, size, modified in files:
            if name in self.problems:
                continue
            try:
                if not self._read(name, size, modified, states.get(name, START), on_lines, keep_going):
                    return
            except OSError as e:
                self.problems[name] = str(e)
        if files and len(self.problems) == len(files):
            raise OSError(next(iter(self.problems.values())))

    def _last_line_end(self, name, size):
        begin = max(0, size - CHUNK)
        tail = self.source.read(name, begin, size - begin)
        end = tail.rfind(b"\n") + 1
        return begin + end, tail[max(0, end - MARK):end]

    def _holds(self, name, size, state):
        offset, mark = state
        return size >= offset and self.source.read(name, offset - len(mark), len(mark)) == mark

    def _follow_renames(self, sizes, states):
        kept, lost = {}, {}
        for name, state in states.items():
            try:
                intact = name in sizes and (sizes[name] == state[0] or self._holds(name, sizes[name], state))
            except OSError as e:
                self.problems[name] = str(e)
                intact = True
            (kept if intact else lost)[name] = state

        moved = set()
        for name in sizes.keys() - kept.keys():
            kept[name] = START
            for old, state in sorted(lost.items(), key=lambda item: -item[1][0]):
                try:
                    if old not in moved and state[0] and self._holds(name, sizes[name], state):
                        kept[name] = state
                        moved.add(old)
                        break
                except OSError as e:
                    # Decide on a later poll, when the file can be read.
                    self.problems[name] = str(e)
                    del kept[name]
                    if name in lost:
                        kept[name] = lost[name]
                    break
        # A file that is only missing keeps its place, in case it comes back.
        for name, state in lost.items():
            if name not in sizes and name not in moved:
                kept[name] = state
        if kept != states:
            self.store.set_files(self.machine, kept)
        return kept

    def _read(self, name, size, modified, state, on_lines, keep_going):
        offset, mark = state
        while offset < size:
            if not keep_going():
                return False
            data = self.source.read(name, offset - len(mark), len(mark) + min(CHUNK, size - offset))
            if not data.startswith(mark):
                return True  # replaced a moment ago; the next poll sorts it out
            body = data[len(mark):]
            zero = body.find(b"\0")
            if zero >= 0:
                body = body[:zero]
            end = body.rfind(b"\n") + 1
            if not end:
                if zero >= 0:
                    self.problems[name] = "Not a plain text log"
                    return True
                if len(body) < CHUNK and not self._idle(name, size):
                    return True
                end = len(body)
                if not end:
                    return True
            lines, at = [], offset
            for raw in body[:end].split(b"\n"):
                lines.append((at, raw))
                at += len(raw) + 1
            offset += end
            mark = (mark + body[:end])[-MARK:]
            self.store.add(self.machine, name, offset, mark, on_lines(name, modified, lines))
        self.unfinished.pop(name, None)
        return True

    def _idle(self, name, size):
        seen, since = self.unfinished.get(name, (None, 0))
        if seen != size:
            self.unfinished[name] = (size, time.monotonic())
            return False
        return time.monotonic() - since >= IDLE_SECONDS
