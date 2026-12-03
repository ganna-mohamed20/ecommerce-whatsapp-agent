"""Start a real FastAPI backend on a throwaway SQLite database for the tests."""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT / "backend"
sys.path.insert(0, str(ROOT))


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def backend(tmp_path_factory):
    db_path = tmp_path_factory.mktemp("db") / "test.db"
    env = {**os.environ, "ECOMMERCE_DB_PATH": str(db_path)}
    subprocess.run([sys.executable, "seed_data.py"], cwd=BACKEND_DIR, env=env, check=True,
                   capture_output=True)

    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--port", str(port)],
        cwd=BACKEND_DIR, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            requests.get(f"{url}/categories", timeout=0.5)
            break
        except requests.RequestException:
            time.sleep(0.2)
    else:
        proc.kill()
        raise RuntimeError("Backend did not start")

    import tools
    tools.BACKEND_URL = url
    yield url
    proc.terminate()
    proc.wait(timeout=5)
