#!/usr/bin/env python3
"""Offline Fernet re-encryption of Yesterbox OAuth credentials.

Run only with API and worker stopped. Requires original key via environment.
Writes fresh key to a private file OUTSIDE the repository. Prints no secrets.
"""
import argparse
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import sys
from datetime import datetime, timezone
from cryptography.fernet import Fernet, InvalidToken


def rotate(db: Path, key_file: Path):
    old_string = os.environ.get('YESTERBOX_TOKEN_ENCRYPTION_KEY')
    if not old_string:
        raise RuntimeError('Original YESTERBOX_TOKEN_ENCRYPTION_KEY is missing')
    old = Fernet(old_string.encode('ascii'))
    if not db.is_file() or db.is_symlink():
        raise RuntimeError(f'Account DB missing or a symlink: {db}')
    if key_file.exists() or key_file.is_symlink():
        raise RuntimeError(f'Refusing to overwrite key file: {key_file}')
    key_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(key_file.parent, 0o700)
    # Avoid shell-level old/new key exposure and refuse concurrent writer via exclusive transaction.
    new_key = Fernet.generate_key()
    new = Fernet(new_key)
    tmp_key_file = key_file.with_name(key_file.name + '.pending')
    if tmp_key_file.exists() or tmp_key_file.is_symlink():
        raise RuntimeError(f'Pending file already exists: {tmp_key_file}')

    with sqlite3.connect(f'file:{db}?mode=rw', uri=True, timeout=5, isolation_level=None) as conn:
        conn.execute('PRAGMA busy_timeout=5000')
        conn.execute('BEGIN IMMEDIATE')
        try:
            rows = conn.execute('SELECT user_id, encrypted_json FROM google_credentials').fetchall()
            if not rows:
                raise RuntimeError('No credential rows found. Rotation stopped.')
            plaintexts = []
            for user_id, value in rows:
                try:
                    plaintexts.append((user_id, old.decrypt(value)))
                except InvalidToken as exc:
                    raise RuntimeError('Original key cannot decrypt ALL credential rows; nothing changed') from exc
            # Create online SQLite backup of the OLD data before any writes; backup may contain secrets.
            # SQLite backup cannot be invoked on same writer connection with a pending transaction.
            # Instead use VACUUM INTO before BEGIN IMMEDIATE in calling workflow? See below.
            stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
            backup = db.with_name(f'{db.stem}.pre-rotation-{stamp}.sqlite3')
            # Dump account rows to backup using SQLite backup on a separate read conn while holding reserved lock.
            with sqlite3.connect(f'file:{db}?mode=ro', uri=True, timeout=5) as src:
                with sqlite3.connect(backup) as dst:
                    src.backup(dst)
            os.chmod(backup, stat.S_IRUSR | stat.S_IWUSR)
            fd = os.open(tmp_key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as f:
                f.write(new_key + b'\n')
                f.flush()
                os.fsync(f.fileno())
            for user_id, payload in plaintexts:
                ciphertext = new.encrypt(payload)
                if new.decrypt(ciphertext) != payload:
                    raise RuntimeError('Encryption round-trip failure')
                conn.execute('UPDATE google_credentials SET encrypted_json=? WHERE user_id=?', (ciphertext, user_id))
            conn.execute('COMMIT')
        except Exception:
            conn.execute('ROLLBACK')
            if tmp_key_file.exists():
                tmp_key_file.unlink()
            raise
    # Crash between commit and rename: .pending contains correct key (mode 0600).
    os.replace(tmp_key_file, key_file)
    print(f'Rotated {len(rows)} stored credential record(s).')
    print(f'New key file (private): {key_file}')
    print(f'Encrypted DB backup (OLD key required): {backup}')
    print('Do not delete the old key or backup until the API and worker verify successfully.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=Path.cwd() / '.yesterbox_cache' / 'accounts.sqlite3', help='Path to existing account DB')
    parser.add_argument('--key-file', type=Path, required=True, help='Path to NEW private key file, not inside repository')
    args = parser.parse_args()
    rotate(args.db.expanduser().resolve(), args.key_file.expanduser().absolute())


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'Rotation stopped: {type(exc).__name__}: {exc}', file=sys.stderr)
        sys.exit(1)
