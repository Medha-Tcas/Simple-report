"""Turns log lines into records. All parsing stays on this PC."""
import csv
import hashlib
import re
from datetime import datetime, timedelta

FIELDS = ("code", "event", "signal", "value", "state")
_FRACTION = re.compile(r"(:\d\d)[.,](\d{1,6})\d*")
_FILE_DATE = re.compile(r"(?<!\d)(20\d\d)[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])(?!\d)")
_NUMBER = re.compile(r"[-+]?\d{1,15}(\.\d+)?")


class RuleError(ValueError):
    pass


class Rules:
    def __init__(self, config):
        self.encoding = config.get("encoding", "utf-8")
        self.time_formats = config.get("time_formats") or ["%Y-%m-%d %H:%M:%S"]
        self.formats = []
        for f in config.get("formats", []):
            if "pattern" in f:
                pattern = _compile(f["pattern"])
                unknown = set(pattern.groupindex) - {"time", *FIELDS}
                if "time" not in pattern.groupindex or unknown:
                    raise RuleError(f"A pattern needs a (?P<time>...) group and may use only: {', '.join(FIELDS)}")
                self.formats.append((pattern, None, None))
            elif "columns" in f:
                if "time" not in f["columns"] or set(f["columns"]) - {"time", "", *FIELDS}:
                    raise RuleError(f'"columns" needs "time" and may use only: {", ".join(FIELDS)}, or "" to skip one')
                delimiter = f.get("delimiter", ",")
                if len(delimiter) != 1:
                    raise RuleError('"delimiter" must be one character, for example "," or "|"')
                self.formats.append((None, f["columns"], delimiter))
        if not self.formats:
            raise RuleError('"formats" needs at least one entry with "pattern" or "columns"')
        self.keep = [_filter(f) for f in config.get("keep", [])]
        self.drop = [_filter(f) for f in config.get("drop", [])]
        try:
            "".encode(self.encoding)
        except LookupError:
            raise RuleError(f"Unknown encoding: {self.encoding}") from None

    def parse(self, raw, machine, file, offset, modified):
        """Return a record, "filtered" when the rules leave it out, or None when the line is not recognised."""
        line = raw.decode(self.encoding, errors="replace").strip().lstrip("\ufeff")
        for pattern, columns, delimiter in self.formats:
            if pattern:
                match = pattern.search(line)
                found = match.groupdict() if match else None
            else:
                cells = next(csv.reader([line], delimiter=delimiter), [])
                found = dict(zip(columns, cells)) if len(cells) >= len(columns) else None
            when = found and self._time(found["time"], file, modified)
            if when:
                break
        else:
            return None
        record = {name: (found.get(name) or "").strip() for name in FIELDS}
        if (self.keep and not any(_passes(f, record) for f in self.keep)) or any(_passes(f, record) for f in self.drop):
            return "filtered"
        if _NUMBER.fullmatch(record["value"]):
            record["value"] = float(record["value"])
        record["time"] = when.isoformat(" ")
        identity = "\0".join((machine, file, str(offset), record["time"], line))
        record["id"] = hashlib.sha256(identity.encode()).hexdigest()[:20]
        return record

    def _time(self, text, file, modified):
        text = _FRACTION.sub(r"\1.\2", (text or "").strip(), count=1)
        written = datetime.fromtimestamp(modified)
        for fmt in self.time_formats:
            try:
                if fmt in ("epoch", "epoch_ms"):
                    return datetime.fromtimestamp(float(text) / (1000 if fmt == "epoch_ms" else 1))
                if "%d" in fmt and "%y" not in fmt.lower():
                    when = datetime.strptime(f"{written.year} {text}", "%Y " + fmt)
                    return when if when <= written + timedelta(days=1) else when.replace(year=when.year - 1)
                when = datetime.strptime(text, fmt)
            except (ValueError, OverflowError, OSError):
                continue
            if when.tzinfo:
                return when.astimezone().replace(tzinfo=None)
            if "%d" in fmt:
                return when
            # Time of day only: take the date from the file name, else from when the file was last written.
            named = _FILE_DATE.search(file)
            if named:
                try:
                    return datetime.combine(datetime(*map(int, named.groups())), when.time())
                except ValueError:
                    pass
            when = datetime.combine(written, when.time())
            return when if when <= written + timedelta(minutes=5) else when - timedelta(days=1)
        return None


def _compile(pattern):
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as e:
        raise RuleError(f"Pattern has a mistake ({e}): {pattern}") from None


def _filter(fields):
    if not fields or set(fields) - set(FIELDS):
        raise RuleError(f'"keep" and "drop" entries may use only: {", ".join(FIELDS)}')
    return {name: _compile(pattern) for name, pattern in fields.items()}


def _passes(patterns, record):
    return all(p.fullmatch(record[name]) for name, p in patterns.items())
