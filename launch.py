import threading
import webbrowser

import uvicorn


def main():
    server = uvicorn.Server(uvicorn.Config("app:app", host="127.0.0.1", port=8092))
    finished = threading.Event()

    def open_interface():
        while not finished.wait(0.15):
            if server.started:
                webbrowser.open("http://127.0.0.1:8092/")
                return

    print("Translator: http://127.0.0.1:8092/ | Stop: Ctrl+C", flush=True)
    threading.Thread(target=open_interface, daemon=True).start()
    try:
        server.run()
    finally:
        finished.set()


if __name__ == "__main__":
    main()
