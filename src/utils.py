"""
src/utils.py
Helper functions for time and configuration management.
"""

import yaml
from pathlib import Path
from skyfield.api import load


def load_settings(config_path: str = "config/settings.yaml"):
    """Loads YAML configuration settings."""
    with open(config_path, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f)


def get_timescale():
    """Returns the standard Skyfield timescale object."""
    return load.timescale()


def ensure_dir(path: str) -> None:
    """Create parent directories for *path* if they don't exist."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)