"""Same-origin desktop server, started by the native macOS launcher."""
import os
from pathlib import Path
import socket
import sys
import threading
import time
import webbrowser


def main():
    os.umask(0o077)
    app_root = Path(__file__).resolve().parent
    home = Path.home() / "Library/Application Support/PatentAgent"
    data = home / "my_patents"
    data.mkdir(parents=True, exist_ok=True)
    os.chdir(home)
    sys.path.insert(0, str(app_root))
    smoke = sys.argv[1:] == ["--smoke"]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        os.environ.update(
            PATENT_DATA_ROOT=str(data), MCP_INPUT_DIR=str(data),
            PATENTAGENT_SESSION_DB=str(home / ".patentagent/sessions.db"),
            PATENTAGENT_MONITOR_DB=str(home / ".patentagent/monitor.db"),
            PATENTAGENT_CORS_ORIGINS=url,
        )
        import uvicorn
        from fastapi.staticfiles import StaticFiles
        from server import app
        app.mount("/", StaticFiles(directory=app_root / "frontend/dist", html=True))
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))

        def ready():
            while not server.started and not server.should_exit:
                time.sleep(.05)
            if server.started:
                if smoke:
                    (home / "url").write_text(url)
                else:
                    webbrowser.open(url)

        threading.Thread(target=ready, daemon=True).start()
        server.run(sockets=[sock])


if __name__ == "__main__":
    main()
