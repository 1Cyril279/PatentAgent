"""Run the extracted macOS client under a private HOME, with synthetic inputs only."""
import argparse
import hashlib
import shutil
from contextlib import contextmanager
import json
from pathlib import Path
import re
import signal
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

if __package__:
    from .build import check_tree, ROOT
else:
    from build import check_tree, ROOT


@contextmanager
def running(executable, home):
    marker = home / "Library/Application Support/PatentAgent/url"
    marker.unlink(missing_ok=True)
    env = dict(PATH="/usr/bin:/bin:/usr/sbin:/sbin", HOME=str(home), TMPDIR=str(home),
               XDG_CACHE_HOME=str(home / "cache"), HF_HOME=str(home / "hf"),
               HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", NO_PROXY="127.0.0.1,localhost",
               LANG="en_US.UTF-8")
    process = subprocess.Popen([executable, "--smoke"], cwd=home, env=env)
    try:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"Launcher exited early ({process.returncode})")
            if marker.exists() and re.fullmatch(r"http://127[.]0[.]0[.]1:[0-9]+", marker.read_text()):
                break
            time.sleep(.1)
        else:
            raise TimeoutError("Packaged application did not become ready")
        base = marker.read_text()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def request(path, body=None):
            data = json.dumps(body).encode() if body is not None else None
            req = urllib.request.Request(base + path, data=data, headers={"Content-Type": "application/json"})
            with opener.open(req, timeout=45) as response:
                return json.load(response) if path.startswith("/api/") else response.read()

        health = request("/api/health")
        assert health["application"] == "PatentAgent" and health["patents_loaded"] == 3
        assert health["tools"] == 26
        index = request("/")
        asset = re.search(rb'src="(/assets/[^"]+[.]js)"', index)
        assert asset and request(asset[1].decode())
        yield request
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise
    assert process.returncode in (0, -signal.SIGTERM)
    with socket.socket() as sock:
        sock.settimeout(1)
        assert sock.connect_ex(("127.0.0.1", int(base.rsplit(":", 1)[1]))) != 0


def digest(pkg):
    with pkg.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def accepted(report, package_hash):
    if (report.get("sha256") != package_hash or report.get("status") != "passed"
            or report.get("retrieval", {}).get("records") != 100000
            or report.get("runtime", {}).get("record_count") != 100000):
        return False
    stages = report["runtime"].get("benchmarks", [])
    return ([r.get("name") for r in stages] == [
        "lexical_search", "clustering", "technology_effect_matrix", "four_tool_concurrency"
    ] and all(r.get("elapsed_seconds", 0) > 0 for r in stages)
        and report["retrieval"].get("first_query_seconds", 0) > 0)


def measure(resources, home, report):
    # Expose the benchmark scripts only. Application imports must come from the payload.
    scripts = home / "scripts"
    scripts.mkdir()
    (scripts / "__init__.py").touch()
    for name in ("benchmark_metrics", "benchmark_tool_runtime", "benchmark_retrieval"):
        filename = name + ".py"
        shutil.copyfile(ROOT / "scripts" / filename, scripts / filename)
    code = ("import runpy, sys; sys.path[:0]=sys.argv[1:3]; "
            "sys.argv=sys.argv[3:]; runpy.run_module(sys.argv[0],run_name='__main__')")
    env = dict(PATH="/usr/bin:/bin", HOME=str(home), TMPDIR=str(home),
               PYTHONHASHSEED="0", OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1",
               MKL_NUM_THREADS="1", LOKY_MAX_CPU_COUNT="4", HF_HUB_OFFLINE="1",
               TRANSFORMERS_OFFLINE="1", PATENTAGENT_BENCHMARK_LOG=str(home / "phases.jsonl"))
    # A private environment and -sP keep source and user packages out while honoring PYTHONHASHSEED.
    for key, module in (("retrieval", "benchmark_retrieval"), ("runtime", "benchmark_tool_runtime")):
        output = subprocess.check_output([
            resources / "python/bin/python3.13", "-BsP", "-c", code, resources / "app", home,
            "scripts." + module, "--records", "100000",
        ], cwd=home, env=env, text=True, timeout=900)
        report[key] = json.loads(output)


def verify(pkg, performance=None):
    identity = digest(pkg)
    report = {"sha256": identity, "status": "failed"}
    if performance:
        performance.write_text(json.dumps(report))
    with tempfile.TemporaryDirectory(prefix="pa-macos-check-") as directory:
        folder = Path(directory).resolve()
        unpack = folder / "expanded"
        subprocess.run(["pkgutil", "--expand-full", pkg, unpack], check=True)
        bundles = list(unpack.rglob("PatentAgent.app"))
        assert len(bundles) == 1 and not (unpack / "Scripts").exists()
        bundle = bundles[0]
        check_tree(bundle)
        executable = bundle / "Contents/MacOS/PatentAgent"
        resources = bundle / "Contents/Resources"
        site = resources / "python/lib/python3.13/site-packages"
        assert not any(site.glob("*pytest*")) and not any(site.glob("*.pth"))
        assert not any(resources.rglob(".env")) and not any(resources.rglob(".patentagent"))
        home = folder / "isolated home"
        data = home / "Library/Application Support/PatentAgent/my_patents"
        data.mkdir(parents=True)
        source = data / "sample.jsonl"
        source.write_bytes((ROOT / "samples/offline/trend.jsonl").read_bytes())
        with running(executable, home) as request:
            session = request("/api/sessions", {"name": "Synthetic"})["id"]
            result = request("/api/tools/analyze_patent_trend", {
                "session_id": session, "params": {"chart_type": "yearly"},
            })
            assert sum(row["count"] for row in result["data"]) == 3
            ident = result["result_metadata"]["execution_id"]
            page = f"/api/executions/{ident}/records?bin=2020&limit=1&session_id={session}"
            evidence = request(page)
            assert evidence["total_units"] == 1 and evidence["groups"][0]["members"]
            assert evidence["groups"][0]["publication_numbers"] == ["US-900000001-A1"]
        with running(executable, home) as request:
            assert request(page) == evidence
        lines = source.read_text().splitlines()
        changed = json.loads(lines[0])
        changed["title_localized"][0]["text"] = "Changed title"
        lines[0] = json.dumps(changed)
        source.write_text("\n".join(lines) + "\n")
        with running(executable, home) as request:
            try:
                request(page)
            except urllib.error.HTTPError as exc:
                assert exc.code == 409, exc.code
            else:
                raise AssertionError("Stale evidence was accepted")
        if performance:
            try:
                measure(resources, home, report)
                if not accepted({**report, "status": "passed"}, digest(pkg)):
                    raise RuntimeError("Incomplete or mismatched package performance evidence")
                report["status"] = "passed"
            finally:
                log = home / "phases.jsonl"
                if log.is_file():
                    report["phases"] = [json.loads(line) for line in log.read_text().splitlines()]
                performance.write_text(json.dumps(report, indent=2))
    print("macOS package OK: UI, 26 tools, import, trend, evidence, restart, stale rejection, exit")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("package", type=Path)
    parser.add_argument("--performance", type=Path)
    args = parser.parse_args()
    if args.performance and args.package.resolve() == args.performance.resolve():
        parser.error("Performance evidence must be separate from the installer")
    verify(args.package.resolve(), args.performance)
