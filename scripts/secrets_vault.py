#!/usr/bin/env python3
"""Encrypted secrets vault (Turso whole-db AES-256-GCM).

Stores credentials in an encrypted Turso database so the model can reference
secrets by NAME and inject them into subprocesses without ever seeing the value.
Every access is audited. Encryption is at rest (wrong/no key => unreadable).

Key: 64-hex chars in $CLAUDE_VAULT_KEY (generate once: `openssl rand -hex 32`).
DB:  ~/.claude/secrets.db (override with $CLAUDE_VAULT_DB; gitignored).

CLI:
    secrets_vault.py set  <name> <value> [--provider P] [--desc D]
    secrets_vault.py list                      # names + metadata, never values
    secrets_vault.py get  <name>               # prints value (audited)
    secrets_vault.py exec <n1[,n2]> -- <cmd>   # inject as env, run, scrub output
    secrets_vault.py rm   <name>
"""
from claude_home import CLAUDE_HOME
import json
import os
import subprocess
import sys
from pathlib import Path

import turso

VAULT_DB = Path(os.environ.get("CLAUDE_VAULT_DB", str(CLAUDE_HOME / "secrets.db")))
_CIPHER = "aes256gcm"


def _key() -> str:
    k = os.environ.get("CLAUDE_VAULT_KEY", "")
    try:
        int(k, 16)
    except ValueError:
        k = ""
    if len(k) != 64:
        sys.exit("CLAUDE_VAULT_KEY must be 64 hex chars. Generate once: openssl rand -hex 32")
    return k


def _conn():
    VAULT_DB.parent.mkdir(parents=True, exist_ok=True)
    con = turso.connect(str(VAULT_DB), experimental_features="encryption",
                        encryption=turso.EncryptionOpts(_CIPHER, _key()))
    con.cursor().executescript(
        """
        CREATE TABLE IF NOT EXISTS secrets (
            name TEXT PRIMARY KEY, value TEXT NOT NULL, provider TEXT, description TEXT,
            created_at TEXT DEFAULT (datetime('now')), last_used_at TEXT);
        CREATE TABLE IF NOT EXISTS audit_log (
            ts TEXT DEFAULT (datetime('now')), secret TEXT, action TEXT, cwd TEXT, outcome TEXT);
        """
    )
    return con


def _audit(con, secret, action, outcome):
    con.cursor().execute(
        "INSERT INTO audit_log (secret, action, cwd, outcome) VALUES (?, ?, ?, ?)",
        (secret, action, os.getcwd(), outcome),
    )
    con.commit()


def set_secret(name, value, provider="", description=""):
    con = _conn()
    con.cursor().execute(
        "INSERT INTO secrets (name, value, provider, description) VALUES (?, ?, ?, ?) "
        "ON CONFLICT(name) DO UPDATE SET value=excluded.value, provider=excluded.provider, "
        "description=excluded.description",
        (name, value, provider, description),
    )
    con.commit()
    _audit(con, name, "set", "ok")


def list_secrets():
    con = _conn()
    rows = con.cursor().execute(
        "SELECT name, provider, description, created_at, last_used_at FROM secrets ORDER BY name"
    ).fetchall()
    return [{"name": r[0], "provider": r[1], "description": r[2],
             "created_at": r[3], "last_used_at": r[4]} for r in rows]


def get_secret(name):
    con = _conn()
    row = con.cursor().execute("SELECT value FROM secrets WHERE name = ?", (name,)).fetchone()
    if not row:
        _audit(con, name, "get", "not_found")
        return None
    con.cursor().execute("UPDATE secrets SET last_used_at = datetime('now') WHERE name = ?", (name,))
    con.commit()
    _audit(con, name, "get", "ok")
    return row[0]


def exec_with(names, cmd):
    """Inject named secrets as env vars into `cmd`, run it, scrub values from output."""
    con = _conn()
    env = dict(os.environ)
    values = []
    for n in names:
        row = con.cursor().execute("SELECT value FROM secrets WHERE name = ?", (n,)).fetchone()
        if not row:
            _audit(con, n, "exec", "not_found")
            sys.exit(f"secret not found: {n}")
        env[n] = row[0]
        values.append(row[0])
        con.cursor().execute("UPDATE secrets SET last_used_at = datetime('now') WHERE name = ?", (n,))
    con.commit()
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True)
    out = (proc.stdout or "") + (proc.stderr or "")
    for v in values:
        if v:
            out = out.replace(v, "***")
    _audit(con, ",".join(names), "exec", f"rc={proc.returncode}")
    return proc.returncode, out


def delete_secret(name):
    con = _conn()
    con.cursor().execute("DELETE FROM secrets WHERE name = ?", (name,))
    con.commit()
    _audit(con, name, "rm", "ok")


def main():
    args = sys.argv[1:]
    cmd = args[0] if args else ""
    if cmd == "set" and len(args) >= 3:
        provider = args[args.index("--provider") + 1] if "--provider" in args else ""
        desc = args[args.index("--desc") + 1] if "--desc" in args else ""
        set_secret(args[1], args[2], provider, desc)
        print(f"stored {args[1]}")
    elif cmd == "list":
        for s in list_secrets():
            print(f"{s['name']:24} {s['provider'] or '-':12} {s['description'] or ''}")
    elif cmd == "get" and len(args) >= 2:
        v = get_secret(args[1])
        print(v if v is not None else f"not found: {args[1]}")
    elif cmd == "exec" and "--" in args:
        sep = args.index("--")
        names = args[1].split(",")
        rc, out = exec_with(names, args[sep + 1:])
        sys.stdout.write(out)
        sys.exit(rc)
    elif cmd == "rm" and len(args) >= 2:
        delete_secret(args[1])
        print(f"removed {args[1]}")
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
