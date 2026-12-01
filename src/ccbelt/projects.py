"""Short, unique labels for project folders.

A project is identified by its full cwd. The label is the folder name, extended with just enough
parent folders to tell same-named folders apart (`a/Core`, `b/Core`), as ChatBrain does.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import PurePosixPath


def project_labels(cwds: Iterable[str]) -> dict[str, str]:
    unique = sorted(set(cwds))
    parts = {cwd: PurePosixPath(cwd).parts for cwd in unique}
    depth = dict.fromkeys(unique, 1)
    while True:
        labels = {cwd: _label(parts[cwd], depth[cwd]) for cwd in unique}
        by_label: dict[str, list[str]] = {}
        for cwd, label in labels.items():
            by_label.setdefault(label, []).append(cwd)
        clashes = [cwd for group in by_label.values() if len(group) > 1 for cwd in group]
        growable = [cwd for cwd in clashes if depth[cwd] < len(parts[cwd]) - 1]
        if not growable:
            return labels
        for cwd in growable:
            depth[cwd] += 1


def _label(parts: tuple[str, ...], depth: int) -> str:
    tail = [p for p in parts[-depth:] if p != "/"]
    return "/".join(tail) or "/"
