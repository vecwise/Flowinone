"""Canonical relative scopes for Local filesystem changes."""

from pathlib import PurePosixPath


def merge_paths(*batches: dict[str, bool]) -> dict[str, bool]:
    """Keep exact paths and recursive scopes, collapsing covered descendants."""
    paths: dict[str, bool] = {}
    for batch in batches:
        for path, recursive in batch.items():
            paths[path] = paths.get(path, False) or recursive
    result: dict[str, bool] = {}
    for path, recursive in sorted(paths.items()):
        if not any(result.get(parent.as_posix()) for parent in PurePosixPath(path).parents):
            result[path] = recursive
    return result


def validate_paths(paths: dict[str, bool]) -> dict[str, bool]:
    if not isinstance(paths, dict) or not paths:
        raise ValueError("Local changes must contain at least one affected path")
    for name, recursive in paths.items():
        path = PurePosixPath(name)
        if (not path.parts or path.is_absolute() or '..' in path.parts
                or path.as_posix() != name or '\\' in name or '\0' in name
                or not isinstance(recursive, bool)):
            raise ValueError(f"Invalid Local change path: {name!r}")
    return merge_paths(paths)
