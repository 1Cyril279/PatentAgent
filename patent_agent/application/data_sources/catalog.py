"""Deployment-owned, digest-pinned MCP container catalog. No browser-supplied commands."""

import asyncio
import base64
import hashlib
import json
import os
import re
import shutil
from pathlib import Path


def catalog():
    path = os.getenv("PATENTAGENT_MCP_CATALOG")
    if not path:
        return {}
    data = Path(path).read_bytes()
    public = os.getenv("PATENTAGENT_MCP_CATALOG_PUBLIC_KEY")
    if public:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        signer = Ed25519PublicKey.from_public_bytes(
            base64.b64decode(public, validate=True)
        )
        try:
            signer.verify(Path(path + ".sig").read_bytes(), data)
        except InvalidSignature:
            raise ValueError("invalid_catalog_signature") from None
    elif hashlib.sha256(data).hexdigest() != os.getenv(
        "PATENTAGENT_MCP_CATALOG_SHA256"
    ):
        raise ValueError("catalog_digest_mismatch")
    result = {}
    for row in json.loads(data):
        key, image = row["id"], row["image"]
        if (
            not re.fullmatch(r"[a-z0-9_.-]{1,80}", key)
            or key in result
            or not re.fullmatch(r"[a-z0-9][a-z0-9./_-]+@sha256:[a-f0-9]{64}", image)
            or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", row.get("network", "none"))
            or row.get("network") in ("host", "bridge", "default")
        ):
            raise ValueError("invalid_catalog")
        if not row.get("revoked"):
            result[key] = {
                "id": key,
                "image": image,
                "network": row.get("network", "none"),
            }
    return result


def docker():
    binary = shutil.which("docker")
    if not binary or Path(binary).suffix.lower() in (".cmd", ".bat"):
        raise ValueError("docker_required")
    return binary


async def install(key):
    row = catalog().get(key)
    if not row:
        raise ValueError("release_not_trusted")
    process = await asyncio.create_subprocess_exec(
        docker(),
        "pull",
        row["image"],
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        if await asyncio.wait_for(process.wait(), timeout=180):
            raise ValueError("image_pull_failed")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    return row["image"]


def launch(key, installed, token):
    from mcp import StdioServerParameters

    row = catalog().get(key)
    if not row or row["image"] != installed:
        raise ValueError("release_not_installed")
    args = [
        "run",
        "--rm",
        "-i",
        "--pull=never",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=65534:65534",
        "--pids-limit=64",
        "--memory=512m",
        "--cpus=1",
        "--network=" + row["network"],
    ]
    if token:
        args.extend(["--env", "PATENT_API_KEY"])
    return StdioServerParameters(
        command=docker(),
        args=args + [installed],
        env={"PATENT_API_KEY": token} if token else {},
    )
