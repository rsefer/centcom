"""Gives a temp copy of backup.sh the registry it now reads its application backups from."""
from pathlib import Path
import shutil

REPO = Path(__file__).resolve().parents[1]


def copy_registry(script_dir):
    """Put services.py beside backup.sh and services.toml in the directory above it."""
    script_dir = Path(script_dir)
    shutil.copy(REPO / "scripts" / "services.py", script_dir / "services.py")
    shutil.copy(REPO / "services.toml", script_dir.parent / "services.toml")
