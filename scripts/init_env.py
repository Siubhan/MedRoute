"""Создать локальный .env, не перезаписывая существующий файл."""
from pathlib import Path
import os
import secrets

def main():
    path = Path(__file__).resolve().parents[1] / ".env"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        print(".env уже существует; оставлен без изменений.")
        return
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        for name in ("DB_A_PASSWORD", "DB_B_PASSWORD"):
            file.write(f"{name}={secrets.token_hex(32)}\n")
    print(".env создан. Секреты остаются в локальном файле.")

if __name__ == "__main__":
    main()
