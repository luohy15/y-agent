"""Read-only inventory of the agent configuration zones.

Both the kernel zone and the user zone may hold ``skills/`` and ``commands/``
directories. This module enumerates them without writing anything. Front
matter parsing is lenient: a missing or malformed block yields null
description and version so the inventory never fails on style issues; static
validation stays in ``check-zones``.
"""
from pathlib import Path
import re

import yaml


_FRONT_MATTER = re.compile(
    r"\A---[ \t]*\r?\n(?P<body>.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL
)


def parse_front_matter(text):
    """Return the YAML front matter mapping, or an empty dict when absent/invalid."""
    match = _FRONT_MATTER.match(text.lstrip("\ufeff"))
    if not match:
        return {}
    try:
        data = yaml.safe_load(match.group("body"))
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def _description(value):
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def _version(values):
    metadata = values.get("metadata")
    if not isinstance(metadata, dict):
        return None
    raw = metadata.get("version")
    if raw is None or isinstance(raw, (dict, list)):
        return None
    text = str(raw).strip()
    return text or None


def _read_text(path):
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def _entry(zone, kind, name, path):
    values = parse_front_matter(_read_text(path))
    return {
        "zone": zone,
        "kind": kind,
        "name": name,
        "description": _description(values.get("description")),
        "version": _version(values),
        "path": str(path),
    }


def zone_entries(zone, root):
    """Inventory one zone's skills and commands under ``root``."""
    root = Path(root).expanduser().absolute()
    entries = []
    skills_root = root / "skills"
    if skills_root.is_dir():
        for child in sorted(skills_root.iterdir(), key=lambda path: path.name):
            if child.name.startswith(".") or not child.is_dir():
                continue
            skill_file = child / "SKILL.md"
            if not skill_file.is_file():
                continue
            entries.append(_entry(zone, "skill", child.name, skill_file))
    commands_root = root / "commands"
    if commands_root.is_dir():
        for child in sorted(commands_root.iterdir(), key=lambda path: path.name):
            if child.name.startswith(".") or not child.is_file() or child.suffix != ".md":
                continue
            entries.append(_entry(zone, "command", child.stem, child))
    entries.sort(key=lambda item: (item["zone"], item["kind"], item["name"]))
    return entries


def list_entries(source=None, user=None):
    """Return sorted inventory entries for the requested zones.

    A missing kernel ``source`` is an error; a missing user zone is treated as
    empty because the user zone may not exist yet on a fresh host.
    """
    if source is None and user is None:
        raise ValueError("at least one zone path is required")
    entries = []
    if source is not None:
        source_path = Path(source).expanduser().absolute()
        if not source_path.is_dir():
            raise ValueError(f"kernel source directory not found: {source_path}")
        entries.extend(zone_entries("kernel", source_path))
    if user is not None:
        entries.extend(zone_entries("user", Path(user)))
    entries.sort(key=lambda item: (item["zone"], item["kind"], item["name"]))
    return entries
