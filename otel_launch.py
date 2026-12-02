"""Start the server under the OpenTelemetry agent, reading config from .env.

    .venv/bin/python otel_launch.py [target.py ...]

`run.sh` is the same thing in shell, and is the better choice interactively.
This exists for launchers that can only run a command and cannot set
environment variables — it keeps the license key in .env rather than in a
committed config file.

The agent has to be configured before the interpreter imports the application,
so this process loads .env into its own environment and then replaces itself
with `opentelemetry-instrument`.
"""

import os
import shlex
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE / ".env"
AGENT = HERE / ".venv" / "bin" / "opentelemetry-instrument"
PYTHON = HERE / ".venv" / "bin" / "python"


def load_env(path):
    """Read `export KEY=value` / `KEY=value` lines. Existing values win, so the
    caller can override anything from the shell."""
    loaded = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = line.removeprefix("export ").strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        # shlex.split drops surrounding quotes the way a shell would.
        parts = shlex.split(value.strip())
        loaded[key] = parts[0] if parts else ""

    for key, value in loaded.items():
        os.environ.setdefault(key, value)

    return loaded


def main():
    if not ENV_FILE.exists():
        sys.exit(
            f"No {ENV_FILE.name} found. Copy .env.example to .env and add your "
            "New Relic license key."
        )
    if not AGENT.exists():
        sys.exit(
            "opentelemetry-instrument is missing. Install it with:\n"
            '  .venv/bin/pip install "opentelemetry-distro[otlp]"\n'
            "  .venv/bin/opentelemetry-bootstrap -a install"
        )

    load_env(ENV_FILE)

    headers = os.environ.get("OTEL_EXPORTER_OTLP_HEADERS", "")
    if not headers or "YOUR_NEW_RELIC_LICENSE_KEY" in headers:
        sys.exit("OTEL_EXPORTER_OTLP_HEADERS still holds the placeholder key. Edit .env.")

    target = sys.argv[1:] or ["server.py"]

    print(f"service:  {os.environ.get('OTEL_SERVICE_NAME')}")
    print(f"endpoint: {os.environ.get('OTEL_EXPORTER_OTLP_ENDPOINT')}")
    print(f"running:  {' '.join(target)}", flush=True)

    os.chdir(HERE)
    os.execv(str(AGENT), [str(AGENT), str(PYTHON), *target])


if __name__ == "__main__":
    main()
