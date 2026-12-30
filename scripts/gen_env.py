import base64
import secrets
import sys
from pathlib import Path

GENERATED = {
    "POSTGRES_PASSWORD": lambda: secrets.token_hex(24),
    "AIRFLOW_DB_PASSWORD": lambda: secrets.token_hex(24),
    "GRAFANA_DB_PASSWORD": lambda: secrets.token_hex(24),
    "AIRFLOW_ADMIN_PASSWORD": lambda: secrets.token_urlsafe(18),
    "AIRFLOW_FERNET_KEY": lambda: base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
    "AIRFLOW_API_SECRET_KEY": lambda: secrets.token_hex(32),
    "AIRFLOW_JWT_SECRET": lambda: secrets.token_hex(32),
    "GRAFANA_ADMIN_PASSWORD": lambda: secrets.token_urlsafe(18),
    "TOKEN_KEY": lambda: base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
}


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    target = root / ".env"
    source = target if target.exists() else root / ".env.example"
    lines = []
    filled = []
    for line in source.read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep and key in GENERATED and not value.strip():
            value = GENERATED[key]()
            filled.append(key)
        lines.append(f"{key}{sep}{value}" if sep else line)
    present = {line.partition("=")[0] for line in lines}
    for line in (root / ".env.example").read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep and key not in present:
            if key in GENERATED and not value.strip():
                value = GENERATED[key]()
                filled.append(key)
            lines.append(f"{key}={value}")
    target.write_text("\n".join(lines) + "\n")
    target.chmod(0o600)
    print(f"{target}: generated {', '.join(filled) or 'nothing, all secrets already set'}", file=sys.stderr)
    if "BOT_TOKEN=\n" in target.read_text():
        print("Set BOT_TOKEN in .env before starting the stack", file=sys.stderr)


if __name__ == "__main__":
    main()
