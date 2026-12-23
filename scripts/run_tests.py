"""Запустить тесты на двух отдельных Compose test БД, не на БД приложения."""
from pathlib import Path
from urllib.parse import quote
import argparse
import os
import subprocess
import sys

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--browser",action="store_true",help="Включить Chromium")
    args,pytest_args=parser.parse_known_args()
    root=Path(__file__).resolve().parents[1]
    path=root/".env"
    if not path.exists():
        raise SystemExit("Сначала выполните python scripts/init_env.py")
    values={line.split("=",1)[0].strip():line.split("=",1)[1].strip()
            for line in path.read_text(encoding="utf-8").splitlines() if "=" in line and not line.startswith("#")}
    env=os.environ.copy()
    for mis,port in (("A",55431),("B",55432)):
        key=f"DB_{mis}_PASSWORD"
        if not values.get(key):
            raise SystemExit("Локальная конфигурация неполна")
        password=quote(values[key],safe="")
        env[f"TEST_DATABASE_{mis}"]=f"postgresql+psycopg://medroute:{password}@127.0.0.1:{port}/medroute_test_{mis.lower()}"
    env["MEDROUTE_BROWSER_TEST"]="1" if args.browser else "0"
    raise SystemExit(subprocess.run([sys.executable,"-m","pytest","-q",*pytest_args],cwd=root,env=env).returncode)

if __name__=="__main__":
    main()
