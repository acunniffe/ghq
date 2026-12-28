"""Terminal and local browser views of the same replay-derived Elo history."""
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import time

from . import elo, status
from .storage import write


def add_elo_parser(commands, positive):
    parser = commands.add_parser("elo", help="Track policy Elo across generations and individual games")
    parser.add_argument("run_dir", nargs="?", type=Path, help="Experiment directory (default latest run)")
    parser.add_argument("--generation", type=positive, help="Generation to display in the terminal or browser (default latest)")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--watch", action="store_true", help="Refresh terminal ratings every five seconds")
    modes.add_argument("--json", action="store_true", help="Print the full per-game rating history as JSON")
    modes.add_argument("--html", action="store_true", help="Save a standalone interactive snapshot to RUN/elo.html")
    modes.add_argument("--serve", type=positive, nargs="?", const=8787, metavar="PORT",
                       help="Serve a live report locally (port 8787 by default)")
    parser.set_defaults(handler=show)


def _payload(report, generation, live):
    data = dict(report, selected=generation, live=live,
                updated=datetime.now().astimezone().isoformat(timespec="seconds"))
    # Data lives in a script element in standalone reports. Never allow a closing tag.
    return json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")


def html(report, generation=None, live=False):
    page = Path(__file__).with_name("elo.html").read_text(encoding="utf-8")
    return page.replace("__GHQ_DATA__", _payload(report, generation, live))


def serve(root, generation, port):
    """Expose two read-only routes on loopback, never a directory of run files."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in ("/", "/elo.json"):
                return self.send_error(404)
            try:
                report = elo.snapshot(root)
                if self.path == "/":
                    content, mime = html(report, generation, True), "text/html"
                else:
                    content, mime = _payload(report, generation, True), "application/json"
            except (OSError, ValueError, KeyError):
                return self.send_error(503, "Rating history unavailable")
            body = content.encode()
            self.send_response(200)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def log_request(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"GHQ Elo · http://127.0.0.1:{port}/ · Ctrl-C stops this viewer", flush=True)
        server.serve_forever()


def show(args):
    try:
        root = status.run_directory(args.run_dir)
        report = elo.snapshot(root)
        if args.generation and args.generation > len(report["generations"]):
            raise ValueError(f"Generation {args.generation} has not started yet")
        if args.serve:
            if args.serve > 65535:
                raise ValueError("Port must be in the range 1–65535")
            serve(root, args.generation, args.serve)
        elif args.html:
            destination = root / "elo.html"
            write(destination, html(report, args.generation))
            print(destination)
        elif args.json:
            print(json.dumps(report, allow_nan=False))
        else:
            while True:
                if args.watch and sys.stdout.isatty():
                    print("\033[2J\033[H", end="")
                print(elo.table(report, args.generation), flush=True)
                if not args.watch or report["status"] != "running":
                    break
                time.sleep(5)
                report = elo.snapshot(root)
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"Could not load Elo. {exc}", file=sys.stderr)
        return 1
    return 0
