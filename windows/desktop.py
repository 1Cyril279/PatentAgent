"""Local Windows launcher. Update actions are never exposed through HTTP."""
import ctypes
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import socket
import subprocess
import sys
import tempfile
import threading
import traceback
import urllib.request
import webbrowser

APP = Path(__file__).resolve().parent
HOME = APP.parent
REPO = "1Cyril279/PatentAgent"
API = f"https://api.github.com/repos/{REPO}/releases/latest"


def candidate(release, version):
    tag = release["tag_name"]
    if release.get("draft") or release.get("prerelease"):
        return None
    if not re.fullmatch(r"V[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError("无法识别版本号")
    if tuple(map(int, tag[1:].split("."))) <= tuple(map(int, version.split("."))):
        return None
    name = f"PatentAgent-{tag}-win-x64.exe"
    url = f"https://github.com/{REPO}/releases/download/{tag}/{name}"
    for asset in release["assets"]:
        if asset["name"] == name and asset["browser_download_url"] == url:
            digest = asset.get("digest") or ""
            if re.fullmatch("sha256:[a-f0-9]{64}", digest) and 0 < asset["size"] < 2**31:
                return tag, url, digest[7:], asset["size"]
    raise ValueError("新版 Windows 安装包或校验信息尚未就绪")


def download(update, folder, progress):
    tag, url, digest, size = update
    sha = hashlib.sha256()
    count = 0
    with tempfile.NamedTemporaryFile(dir=folder, suffix=".exe", prefix=tag+"-", delete=False) as out:
        path = Path(out.name)
    try:
        with urllib.request.urlopen(url, timeout=45) as response, path.open("wb") as output:
            while chunk := response.read(1024 * 1024):
                count += len(chunk)
                if count > size:
                    raise ValueError("安装包大小异常")
                output.write(chunk)
                sha.update(chunk)
                progress(count * 100 // size)
        if count != size or sha.hexdigest() != digest:
            raise ValueError("安装包校验失败")
        return path
    except Exception:
        path.unlink(missing_ok=True)
        raise


def serve(events):
    sys.path.insert(0, str(APP))
    os.chdir(HOME)
    data = HOME / "my_patents"
    data.mkdir(exist_ok=True)
    os.environ.update(PATENT_DATA_ROOT=str(data), MCP_INPUT_DIR=str(data),
                      PATENTAGENT_SESSION_DB=str(HOME / ".patentagent/sessions.db"))
    import uvicorn
    from fastapi.staticfiles import StaticFiles
    from server import app

    app.mount("/", StaticFiles(directory=APP / "frontend/dist", html=True))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
        events.put(("server", (server, f"http://127.0.0.1:{sock.getsockname()[1]}/")))
        server.run(sockets=[sock])


def main():
    import tkinter as tk
    from tkinter import messagebox, ttk

    root = tk.Tk()
    ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\PatentAgent.Desktop")
    if ctypes.windll.kernel32.GetLastError() == 183:
        root.withdraw()
        messagebox.showinfo("PatentAgent", "已启动，请在任务栏打开 PatentAgent。")
        return
    version = (APP / "version.txt").read_text().strip()
    root.title("PatentAgent  V" + version)
    root.resizable(False, False)
    panel = ttk.Frame(root, padding=24)
    panel.pack()
    status = tk.StringVar(value="正在启动本地服务…")
    info = tk.StringVar()
    ttk.Label(panel, text="PatentAgent", font=("Segoe UI", 18, "bold")).pack(anchor="w")
    ttk.Label(panel, textvariable=status, width=55).pack(anchor="w", pady=8)
    launch = ttk.Button(panel, text="打开工作台", state="disabled", command=lambda: webbrowser.open(url))
    launch.pack(fill="x")
    ttk.Separator(panel).pack(fill="x", pady=14)
    ttk.Label(panel, textvariable=info, wraplength=380).pack(anchor="w")
    events = queue.Queue()
    server = update = installer = None
    closing = opened = False
    cache = HOME / "updates"
    cache.mkdir(exist_ok=True)
    for file in cache.glob("V*-*.exe"):
        try:
            file.unlink()
        except OSError:
            pass

    def worker(action):
        try:
            if action == "check":
                with urllib.request.urlopen(API, timeout=12) as response:
                    events.put(("result", candidate(json.load(response), version)))
            else:
                events.put(("install", download(update, cache, lambda p: events.put(("progress", p)))))
        except Exception as exc:
            events.put(("error", str(exc)))

    def start(action="check"):
        check.configure(state="disabled")
        upgrade.configure(state="disabled")
        info.set("正在检查更新…" if action == "check" else "正在下载安装包…")
        threading.Thread(target=worker, args=(action,), daemon=True).start()

    check = ttk.Button(panel, text="检查更新", command=start)
    check.pack(side="left", pady=10)
    upgrade = ttk.Button(panel, text="一键更新并重启", state="disabled", command=lambda: start("download"))
    upgrade.pack(side="right", pady=10)

    def close():
        nonlocal closing
        closing = True
        status.set("正在停止服务，请稍候…")
        for button in (check, launch, upgrade):
            button.configure(state="disabled")

    def poll():
        nonlocal server, url, opened, update, installer
        while not events.empty():
            kind, value = events.get()
            if kind == "server":
                server, url = value
            elif closing:
                continue
            elif kind == "progress":
                info.set(f"正在下载更新 · {value}%")
            elif kind == "install":
                installer = value
                close()
            else:
                check.configure(state="normal")
                update = value if kind == "result" else None
                if update:
                    info.set(f"发现 {update[0]}（{update[3] // 1048576} MB），更新前请保存工作。")
                    upgrade.configure(state="normal")
                else:
                    info.set("已是最新版本" if kind == "result" else "更新失败：" + value[:100])
        if closing and server:
            server.should_exit = True
        if not thread.is_alive():
            if installer:
                subprocess.Popen([str(installer), "/update", str(os.getpid())], cwd=HOME)
            elif not closing:
                messagebox.showerror("PatentAgent", f"服务启动失败或意外停止，请查看 {HOME / 'desktop.log'}")
            root.destroy()
            return
        if server and server.started and not opened and not closing:
            opened = True
            status.set("服务运行中 · 关闭本窗口将停止服务")
            launch.configure(state="normal")
            webbrowser.open(url)
        root.after(150, poll)

    url = ""
    thread = threading.Thread(target=serve, args=(events,))
    thread.start()
    root.protocol("WM_DELETE_WINDOW", close)
    start()
    poll()
    root.mainloop()


if __name__ == "__main__":
    with (HOME / "desktop.log").open("w", encoding="utf8", buffering=1) as log:
        sys.stderr = sys.stdout = log
        try:
            main()
        except Exception:
            traceback.print_exc()
            ctypes.windll.user32.MessageBoxW(None, str(HOME / "desktop.log"), "启动失败", 16)
