"""Run both MedRoute MIS locally on Windows without Docker."""
import argparse
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote

REPO = Path(__file__).resolve().parents[1]
NAMES = ("DB_A_PASSWORD", "DB_B_PASSWORD", "DEMO_A_PASSWORD", "DEMO_B_PASSWORD",
         "MEDROUTE_TOKEN_A", "MEDROUTE_TOKEN_B", "MEDROUTE_TOKEN_C", "MEDROUTE_TOKEN_D")


def run(args, *, env=None, capture=False, check=True):
    return subprocess.run([str(x) for x in args], cwd=REPO, env=env, check=check,
                          text=True, capture_output=capture)


def port_busy(port):
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-bin", required=True, type=Path,
                        help="Directory containing initdb.exe, pg_ctl.exe, psql.exe and createdb.exe")
    args = parser.parse_args()
    pg = args.pg_bin.resolve()
    for name in ("initdb", "pg_ctl", "psql", "createdb"):
        if not (pg / (name + ".exe")).is_file():
            raise SystemExit(f"PostgreSQL executable missing: {name}.exe")
    if os.name != "nt":
        raise SystemExit("This helper is intended for Windows.")
    root = Path(os.environ["LOCALAPPDATA"]) / "MedRoute"
    root.mkdir(exist_ok=True)
    run([sys.executable, REPO / "scripts/init_env.py"])
    values = {}
    for line in (REPO / ".env").read_text(encoding="utf-8-sig").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    if any(not values.get(key) for key in NAMES):
        raise SystemExit("Incomplete .env. Run scripts/init_env.py.")
    if any(port_busy(p) for p in (8801, 8802)):
        raise SystemExit("Port 8801 or 8802 is occupied. Stop the prior MedRoute app first.")
    started = []
    apps = []
    try:
        for mis, port, app_port, peer in (("A", 55441, 8801, 8802), ("B", 55442, 8802, 8801)):
            data = root / f"db-{mis}"
            password = values[f"DB_{mis}_PASSWORD"]
            db = f"medroute_{mis.lower()}"
            if not (data / "PG_VERSION").exists():
                if data.exists() and any(data.iterdir()):
                    raise SystemExit(f"Non-empty database directory without PG_VERSION: {data}")
                if port_busy(port):
                    raise SystemExit(f"Database port {port} is already occupied.")
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=root,
                                                 prefix="init-password-", delete=False) as pw:
                    pw.write(password + "\n")
                    pwpath = Path(pw.name)
                try:
                    run([pg / "initdb.exe", "-D", data, "-U", "medroute",
                         "--auth=scram-sha-256", "--encoding=UTF8", "--locale=C",
                         f"--pwfile={pwpath}"])
                finally:
                    pwpath.unlink(missing_ok=True)
            status = run([pg / "pg_ctl.exe", "status", "-D", data], capture=True, check=False)
            if status.returncode == 3:
                if port_busy(port):
                    raise SystemExit(f"Database port {port} is already occupied.")
                run([pg / "pg_ctl.exe", "start", "-D", data, "-l", root / f"postgres-{mis}.log",
                     "-o", f"-h 127.0.0.1 -p {port}", "-w"])
                started.append(data)
            elif status.returncode != 0:
                raise SystemExit(f"Cannot determine status of database {mis}: {status.returncode}")
            db_env = dict(os.environ, PGPASSWORD=password, PGCLIENTENCODING="UTF8")
            psql = [pg / "psql.exe", "-h", "127.0.0.1", "-p", port, "-U", "medroute",
                    "-d", "postgres", "-w", "-tA", "-v", "ON_ERROR_STOP=1"]
            actual = run([*psql, "-c", "SHOW data_directory"], env=db_env, capture=True).stdout.strip()
            if Path(actual).resolve() != data.resolve():
                raise SystemExit(f"Unexpected PostgreSQL instance at port {port}; no changes made there.")
            exists = run([*psql, "-c", f"SELECT 1 FROM pg_database WHERE datname='{db}'"],
                         env=db_env, capture=True).stdout.strip()
            if exists != "1":
                run([pg / "createdb.exe", "-h", "127.0.0.1", "-p", port,
                     "-U", "medroute", "-w", db], env=db_env)
            app_env = dict(os.environ)
            app_env.update({
                "MEDROUTE_MIS": mis,
                "MEDROUTE_DATABASE_URL": f"postgresql+psycopg://medroute:{quote(password, safe='')}@127.0.0.1:{port}/{db}",
                "MEDROUTE_PEER_URL": f"http://127.0.0.1:{peer}",
                "MEDROUTE_DEMO_PASSWORD": values[f"DEMO_{mis}_PASSWORD"],
            })
            app_env.update({name: values[name] for name in NAMES if name.startswith("MEDROUTE_TOKEN_")})
            run([sys.executable, "-m", "alembic", "upgrade", "head"], env=app_env)
            run([sys.executable, "-m", "medroute.seed"], env=app_env)
            proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "medroute.app:create_app",
                                     "--factory", "--host", "127.0.0.1", "--port", str(app_port),
                                     "--no-access-log"], cwd=REPO, env=app_env)
            apps.append(proc)
        print("MIS A: http://127.0.0.1:8801/ | MIS B: http://127.0.0.1:8802/", flush=True)
        print("Keep this window open; Ctrl+C stops the local services. Passwords remain in .env.", flush=True)
        while True:
            if any(proc.poll() is not None for proc in apps):
                raise SystemExit("An application exited. See the messages above.")
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nStopping MedRoute...")
    finally:
        for proc in apps:
            if proc.poll() is None:
                proc.terminate()
        for proc in apps:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        for data in reversed(started):
            run([pg / "pg_ctl.exe", "stop", "-D", data, "-m", "fast", "-w"], check=False)


if __name__ == "__main__":
    main()
