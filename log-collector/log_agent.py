"""Read-only access to the log files of one PC.

The collector imports FolderSource to read a network share. When a PC cannot
share its log folder, copy this single file to that PC and run it there: it
then offers the same read-only access over the local network.

    python log_agent.py --folder C:/Logs --files "**/*.log"
"""
import argparse
import hmac
import json
import os
import secrets
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

MAX_READ = 4 * 1024 * 1024


def open_shared(path):
    """Open for reading without stopping the writer from appending, renaming or deleting."""
    if os.name != "nt":
        return open(path, "rb")
    # Python's open() on Windows blocks a rename or delete while the file is open.
    import ctypes
    import msvcrt
    from ctypes import wintypes

    create = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    generic_read, share_read_write_delete, open_existing = 0x80000000, 7, 3
    handle = create(str(path), generic_read, share_read_write_delete, None, open_existing, 0x80, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY), "rb")


class FolderSource:
    def __init__(self, folder, patterns):
        self.root = Path(folder)
        self.patterns = [patterns] if isinstance(patterns, str) else list(patterns)
        self.names = set()

    def list(self):
        """Return [(name, size, modified)] for every matching file."""
        if not self.root.is_dir():
            raise OSError(f"Folder not reachable: {self.root}")
        root = self.root.resolve()
        found = {}
        for pattern in self.patterns:
            for path in self.root.glob(pattern):
                try:
                    # Ask for each file: Windows folder listings show old sizes for files still being written.
                    info = path.stat()
                    if path.is_file() and path.resolve().is_relative_to(root):
                        found[path.relative_to(self.root).as_posix()] = (info.st_size, info.st_mtime)
                except OSError:
                    continue  # removed or renamed since the folder was listed
        self.names = set(found)
        return [(name, size, modified) for name, (size, modified) in found.items()]

    def read(self, name, offset, length):
        if name not in self.names:
            self.list()
            if name not in self.names:
                raise FileNotFoundError(f"No such log file: {name}")
        with open_shared(self.root / name) as f:
            f.seek(offset)
            return f.read(length)


def make_server(source, key, host, port):
    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def do_GET(self):
            if not hmac.compare_digest(self.headers.get("X-Agent-Key", "").encode(), key.encode()):
                return self.reply(403, b"Wrong agent key")
            url = urlsplit(self.path)
            try:
                if url.path == "/files":
                    return self.reply(200, json.dumps(source.list()).encode())
                if url.path == "/read":
                    q = parse_qs(url.query)
                    offset, length = int(q["offset"][0]), int(q["length"][0])
                    if offset < 0 or not 0 <= length <= MAX_READ:
                        return self.reply(400, b"Bad range")
                    return self.reply(200, source.read(q["name"][0], offset, length))
                self.reply(404, b"Not found")
            except (KeyError, ValueError):
                self.reply(400, b"Bad request")
            except OSError as e:
                self.reply(500, str(e).encode())

        def reply(self, status, body):
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer((host, port), Handler)


def main():
    p = argparse.ArgumentParser(description="Offer this PC's log files, read-only, to the log collector.")
    p.add_argument("--folder", required=True)
    p.add_argument("--files", action="append", help='file pattern, default "**/*.log"; may be repeated')
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8766)
    args = p.parse_args()

    key_file = Path(__file__).with_name("agent_key.txt")
    if not key_file.exists():
        key_file.write_text(secrets.token_hex(24))
    key = key_file.read_text().strip()
    if len(key) < 16:
        sys.exit(f"The key in {key_file} is too short. Delete the file to get a new one.")

    source = FolderSource(args.folder, args.files or "**/*.log")
    print(f"{len(source.list())} log files found in {args.folder}")
    print(f"agent_key for the collector's config.json: {key}")
    print(f"Listening on port {args.port}. Keep this window open.")
    try:
        make_server(source, key, args.host, args.port).serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
