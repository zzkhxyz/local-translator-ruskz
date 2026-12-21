"""Open or start the local translation service."""

import argparse
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep
import webbrowser


def service_ready(port):
    connection = HTTPConnection("127.0.0.1", port, timeout=.35)
    try:
        connection.request("GET", "/health?activate=1")
        response = connection.getresponse()
        return response.status == 200 and json.load(response).get("service") == "local-translator-ruskz"
    except (OSError, HTTPException, ValueError, AttributeError):
        return False
    finally:
        connection.close()


def start_background(port):
    options = {}
    if os.name == "nt":
        options["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    return subprocess.Popen(
        [sys.executable, "-B", str(Path(__file__).resolve()), "--serve", "--port", str(port)],
        cwd=Path(__file__).resolve().parent, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options,
    )


def serve(port):
    from threading import Event, Thread
    import logging

    import uvicorn

    import app as service
    from translation import ready_engine, runtime_limit

    os.environ.setdefault("TRANSLATOR_CACHE_SIZE", "2048")
    os.environ.setdefault("TRANSLATOR_THREADS", "4")
    os.environ.setdefault("TRANSLATOR_BATCH_SIZE", "16")
    idle = runtime_limit("TRANSLATOR_IDLE_SECONDS", 45 * 60, 24 * 60 * 60)
    server = uvicorn.Server(uvicorn.Config(service.app, host="127.0.0.1", port=port, access_log=False))
    finished = Event()

    def manage_model():
        while not finished.wait(.05):
            if server.started:
                break
        if finished.is_set():
            return
        try:
            ready_engine()
        except Exception:
            logging.getLogger(__name__).warning("Model warm-up failed. The first translation will retry.")
        service.last_activity = monotonic()
        while not finished.wait(min(1, idle / 2)):
            if monotonic() - service.last_activity >= idle and service.job.acquire(blocking=False):
                if monotonic() - service.last_activity >= idle:
                    server.should_exit = True
                    return
                service.job.release()

    Thread(target=manage_model, daemon=True).start()
    try:
        server.run()
    finally:
        finished.set()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true", help="Run the local service in the foreground.")
    parser.add_argument("--no-browser", action="store_true", help="Start the service without opening the browser.")
    parser.add_argument("--port", type=int, default=8092)
    parser.add_argument("--page", choices=("translate", "pdf"), default="translate")
    args = parser.parse_args()
    if args.serve:
        serve(args.port)
        return
    url = f"http://127.0.0.1:{args.port}"
    if not service_ready(args.port):
        start_background(args.port)
        deadline = monotonic() + 12
        while not service_ready(args.port):
            if monotonic() >= deadline:
                raise SystemExit(f"Сервис переводчика не запустился на {url}.")
            sleep(.08)
    if not args.no_browser:
        webbrowser.open(url + ("/pdf/" if args.page == "pdf" else "/"))


if __name__ == "__main__":
    main()
