"""Запуск локального стенда после миграции и seed."""
import subprocess
import sys
import os

def main():
    subprocess.run([sys.executable,"-m","alembic","upgrade","head"],check=True)
    subprocess.run([sys.executable,"-m","medroute.seed"],check=True)
    os.execvp(sys.executable,[sys.executable,"-m","uvicorn","medroute.app:create_app",
              "--factory","--host","0.0.0.0","--port","8000","--no-access-log"])

if __name__=="__main__":
    main()
