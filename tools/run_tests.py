"""Run unittest in a fresh data directory, including subprocesses and smoke builds."""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def scratch_directory(**kwargs):
    """Retry Windows sharing violations after a subprocess exits, without hiding failures."""
    directory = tempfile.TemporaryDirectory(**kwargs)
    try:
        yield directory.name
    finally:
        for delay in (0.1, 0.2, 0.4, 0.8, 1, 1, 2, 2, 0):
            try:
                directory.cleanup()
                break
            except PermissionError as exc:
                if not delay or getattr(exc, "winerror", None) not in (32, 33):
                    raise
                time.sleep(delay)


def main() -> int:
    with scratch_directory(prefix=".check-", dir=ROOT) as scratch:
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", QT_QPA_PLATFORM="offscreen",
                   DICAR_TEST_DATA=scratch, LOCALAPPDATA=scratch, PYINSTALLER_CONFIG_DIR=scratch,
                   TEMP=scratch, TMP=scratch, TMPDIR=scratch)
        env.pop("DEEPSEEK_API_KEY", None)
        return subprocess.call(
            [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", *sys.argv[1:]],
            cwd=ROOT, env=env,
        )


if __name__ == "__main__":
    sys.exit(main())
