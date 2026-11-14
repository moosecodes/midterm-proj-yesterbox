"""Deployment contract tests for the independent deletion registry."""
from pathlib import Path
import os
import subprocess
import sys


def test_backup_container_top_level_import(tmp_path):
    # Scheduled backups mount repository tools/ as /tools and insert that path
    # into sys.path, then import backup_sqlite at the top level.
    tools_dir = Path(__file__).resolve().parents[1] / "tools"
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    result = subprocess.run(
        [sys.executable, "-c",
         "import sys; sys.path.insert(0, sys.argv[1]); "
         "import backup_sqlite; "
         "assert callable(backup_sqlite.create_backup)",
         str(tools_dir)],
        cwd=tmp_path, env=env, capture_output=True, text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_dockerfile_copies_registry_used_by_api():
    dockerfile = (Path(__file__).resolve().parents[1] / "deploy" / "Dockerfile").read_text()
    assert "COPY tools/deletion_registry.py ./tools/deletion_registry.py" in dockerfile


def test_dockerfile_copies_offsite_registry_and_installs_s3_client():
    root = Path(__file__).resolve().parents[1]
    dockerfile = (root / 'deploy' / 'Dockerfile').read_text()
    assert 'COPY tools/offsite_deletion_registry.py ./tools/offsite_deletion_registry.py' in dockerfile
    # The image installs the lockfile, which must carry the S3 client pin.
    assert 'requirements.lock' in dockerfile
    assert '\nboto3==' in (root / 'requirements.lock').read_text()
    assert 'boto3' in (root / 'requirements-offsite-registry.txt').read_text()


def test_backup_container_top_level_offsite_import(tmp_path):
    tools_dir = Path(__file__).resolve().parents[1] / 'tools'
    result = subprocess.run(
        [sys.executable, '-c',
         'import sys; sys.path.insert(0, sys.argv[1]); '
         'import offsite_deletion_registry; '
         'assert callable(offsite_deletion_registry.reconcile_local_registry)',
         str(tools_dir)],
        cwd=tmp_path, capture_output=True, text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_dockerfile_copies_checkpoint_gate_and_offline_verifier():
    dockerfile = (Path(__file__).resolve().parents[1] / 'deploy' / 'Dockerfile').read_text()
    assert 'COPY tools/offline_deletion_checkpoint.py ./tools/offline_deletion_checkpoint.py' in dockerfile
    assert 'COPY tools/deletion_approval.py ./tools/deletion_approval.py' in dockerfile
    assert 'checkpoint-private.pem' not in dockerfile
