"""Создать локальный .env, сохраняя уже заданные значения."""
from pathlib import Path
import os
import secrets

NAMES = ("DB_A_PASSWORD", "DB_B_PASSWORD", "MEDROUTE_TOKEN_A", "MEDROUTE_TOKEN_B",
         "MEDROUTE_TOKEN_C", "MEDROUTE_TOKEN_D", "DEMO_A_PASSWORD", "DEMO_B_PASSWORD")

def main():
    path = Path(__file__).resolve().parents[1] / ".env"
    if path.is_symlink():
        raise SystemExit("Отказ: .env является символической ссылкой.")
    if not path.exists():
        fd=os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
    current=path.read_text(encoding="utf-8")
    keys={line.split("=",1)[0].strip():line.split("=",1)[1].strip()
          for line in current.splitlines() if "=" in line and not line.startswith("#")}
    if any(k in keys and not keys[k] for k in NAMES):
        raise SystemExit("В .env есть пустые секреты. Заполните их или уберите пустые строки параметров и повторите.")
    missing=[name for name in NAMES if name not in keys]
    if not missing:
        print(".env уже настроен; оставлен без изменений.")
        return
    with path.open("a",encoding="utf-8") as file:
        if current and not current.endswith("\n"):
            file.write("\n")
        for name in missing:
            file.write(f"{name}={secrets.token_hex(32)}\n")
    print("Локальная конфигурация дополнена. Секреты остаются в .env.")

if __name__=="__main__":
    main()
