"""Load the SEC-API key from the environment or a local, gitignored .env file."""
import os
from pathlib import Path


def get_api_key():
    key = os.environ.get("SEC_API_KEY")
    if key:
        return key
    env_file = Path(__file__).with_name(".env")
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            if line.strip().startswith("SEC_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    raise RuntimeError("Set SEC_API_KEY in your environment or in a .env file next to config.py")
