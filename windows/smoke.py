"""Smoke-test an extracted installer using its isolated Python runtime."""
import json
from pathlib import Path
import queue
import sys
import threading
import time
import tkinter
import urllib.request

sys.path.insert(0, str(Path(sys.executable).parents[1]))
import desktop

assert tkinter.Tcl().eval("info patchlevel")
events = queue.Queue()
thread = threading.Thread(target=desktop.serve, args=(events,), daemon=True)
thread.start()
server, url = events.get(timeout=60)[1]
try:
    for _ in range(600):
        if server.started or not thread.is_alive():
            break
        time.sleep(0.1)
    assert server.started
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    assert b"assets/" in client.open(url, timeout=10).read()
    assert json.load(client.open(url + "api/health", timeout=10))["application"] == "PatentAgent"
finally:
    server.should_exit = True
    thread.join(10)
assert not thread.is_alive()
print("Windows runtime OK")
