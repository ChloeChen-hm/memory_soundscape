"""Publish only CSS/JS; user photos must never enter public/."""

from pathlib import Path
import shutil

root = Path(__file__).resolve().parents[1]
shutil.copytree(root / "app" / "static", root / "public" / "assets", dirs_exist_ok=True)
