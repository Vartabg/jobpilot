"""Run the standalone app acceptance suite against a disposable loopback fixture."""

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="jobpilot-product-") as folder:
        proc = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "tests/product/serve_fixture.py"),
                "--port",
                str(port),
                "--data-dir",
                folder,
            ],
            cwd=ROOT,
        )
        try:
            for _ in range(100):
                if proc.poll() is not None:
                    raise RuntimeError("Product fixture exited during startup")
                try:
                    if requests.get(url, timeout=0.3).status_code == 200:
                        break
                except requests.RequestException:
                    pass
                time.sleep(0.1)
            else:
                raise RuntimeError("Product fixture did not become ready")
            env = dict(os.environ, PRODUCT_TEST_URL=url)
            env.setdefault("PRODUCT_ARTIFACTS", str(Path(folder) / "screenshots"))
            subprocess.run(
                ["node", "scripts/verify-product.mjs"], cwd=ROOT, env=env, check=True
            )
        finally:
            proc.terminate()
            proc.wait(timeout=10)


if __name__ == "__main__":
    main()
