"""Start the Dota 2 draft tool: python app.py [--port 8742] [--no-browser]"""

import argparse
import threading
import webbrowser

from dota.server import Api, Server


def main() -> None:
    parser = argparse.ArgumentParser(description="Dota 2 patch tracker and item recommender")
    parser.add_argument("--port", type=int, default=8742)
    parser.add_argument("--no-browser", action="store_true", help="do not open the page")
    args = parser.parse_args()

    api = Api()
    try:
        server = Server(args.port, api)
    except OSError:
        parser.exit(1, f"Port {args.port} is in use. The tool may already be running at "
                       f"http://127.0.0.1:{args.port}/ - otherwise try --port {args.port + 1}.\n")

    stop = threading.Event()
    threading.Thread(target=api.keep_fresh, args=(stop,), daemon=True).start()
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Dota 2 draft tool: {url}\nPress Ctrl+C to stop.", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()


if __name__ == "__main__":
    main()
