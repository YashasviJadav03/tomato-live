import re
from pathlib import Path
from secrets import token_urlsafe

from dotenv import dotenv_values


def initialize_local_env(path: Path) -> None:
    exists = path.exists()
    source = path if exists else path.with_name(".env.example")
    original = source.read_bytes()
    configured = dotenv_values(source, interpolate=False)
    newline = b"\r\n" if b"\r\n" in original else b"\n"
    updated = original
    for key in ("POSTGRES_PASSWORD", "JWT_SECRET", "PAYMENT_WEBHOOK_SECRET"):
        if configured.get(key):
            continue
        line = f"{key}={token_urlsafe(48)}".encode()
        pattern = rb"(?m)^" + key.encode() + rb"=(?=\r?$)"
        updated, replacements = re.subn(pattern, line, updated)
        if not replacements:
            if updated and not updated.endswith(b"\n"):
                updated += newline
            updated += line + newline
    if updated != original or not exists:
        path.write_bytes(updated)


if __name__ == "__main__":
    initialize_local_env(Path("../.env"))
    print("Local settings are ready in ../.env.")
