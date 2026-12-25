"""Log collector. Start it, then open the address it prints.

    python run.py            collect, and show the dashboard
    python run.py --check    show what would be read from each PC; nothing is stored or sent
"""
import argparse
import sys
import webbrowser
from pathlib import Path

from collector import config
from collector.engine import Engine
from collector.store import Store
from collector.web import make_server

HERE = Path(__file__).resolve().parent
CHECK_BYTES = 256 * 1024


def check(settings):
    for m in settings.machines:
        print(f"\n== {m.name}")
        try:
            files = sorted(m.source.list(), key=lambda f: f[2])
            print(f"{len(files)} matching files")
            if not files:
                continue
            name, size, modified = files[-1]
            begin = max(0, size - CHECK_BYTES)
            raw = m.source.read(name, begin, size - begin)
        except OSError as e:
            print(f"PROBLEM: {e}")
            continue
        print(f"Newest: {name}")
        if b"\0" in raw:
            print("PROBLEM: this is not a plain text log")
            continue
        lines = [line for line in raw.split(b"\n")[1 if begin else 0:] if line.strip()]
        results = [(line, m.rules.parse(line, m.name, name, 0, modified)) for line in lines]
        kept = [r for _, r in results if isinstance(r, dict)]
        unknown = [line for line, r in results if r is None]
        print(f"Last {len(lines)} lines: {len(kept)} kept, {len(lines) - len(kept) - len(unknown)} filtered out, "
              f"{len(unknown)} not recognised")
        for r in kept[-5:]:
            print("  kept:", " | ".join(str(r[k]) for k in ("time", "code", "event", "signal", "value", "state")))
        for line in unknown[-3:]:
            print("  not recognised:", line[:200].decode(m.rules.encoding, errors="replace").strip())


def main():
    p = argparse.ArgumentParser(description="Collect log events from several PCs into one Google Sheet.")
    p.add_argument("--check", action="store_true", help="show what would be read; nothing is stored or sent")
    p.add_argument("--config", default=HERE / "config.json", type=Path)
    p.add_argument("--no-browser", action="store_true")
    args = p.parse_args()

    if not args.config.exists():
        config.create(args.config, HERE / "config.example.json")
        sys.exit(f"Created {args.config}\nOpen it in Notepad, fill in your three PCs, and start again.")
    try:
        settings = config.load(args.config)
    except config.ConfigError as e:
        sys.exit(f"config.json: {e}")
    if args.check:
        return check(settings)

    data = args.config.resolve().parent / "data"
    data.mkdir(exist_ok=True)
    engine = Engine(settings, Store(data / "collector.db"))
    try:
        server = make_server(engine, settings.port)
    except OSError as e:
        sys.exit(f"Port {settings.port} is in use. Is the collector already running? ({e})")
    engine.start()
    address = f"http://localhost:{settings.port}"
    print(f"Dashboard: {address}\nKeep this window open. Press Ctrl+C to stop.")
    if not args.no_browser:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopping. Collection continues from the same place next time.")
    finally:
        engine.stop()


if __name__ == "__main__":
    main()
