"""Filesystem boundary for plaintext Canary evaluation artifacts."""

from pathlib import Path

from backend.reverie_runtime.sandbox.workspace import contained_path

_PRIVATE_ROOT = Path(__file__).resolve().parent.parent / "var" / "eval"


def require_private_output(output: Path, *, private_root: Path | None = None) -> Path:
    """Resolve an output strictly below the private root before touching its contents."""
    root = (private_root if private_root is not None else _PRIVATE_ROOT).resolve()
    if private_root is None and root != _PRIVATE_ROOT:
        raise ValueError("The Canary private root must resolve to the repository's var/eval directory")
    resolved = output.resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError("Canary plaintext output must stay strictly inside the private evaluation root")
    return contained_path(root, resolved.relative_to(root).as_posix())
