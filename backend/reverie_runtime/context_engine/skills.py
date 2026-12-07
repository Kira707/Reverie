"""Hot-reloading SKILL.md scanner (L1-L3 progressive disclosure) with line-accurate diagnostics."""

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
from itertools import islice
from pathlib import Path
import re
from typing import Any

import yaml

from ..sandbox.workspace import PathContainmentError, contained_path, open_contained_file

DEFAULT_SKILLS_DIR = Path(__file__).resolve().parent.parent / "data" / "skills"
PROJECT_SKILL_PATHS = (".agents/skills", ".reverie/skills")
PROJECT_SKILL_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*", re.ASCII)
_MAX_PROJECT_SKILL_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class SkillDiagnostic:
    path: str
    line_no: int
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "line_no": self.line_no, "message": self.message}


@dataclass(frozen=True, slots=True)
class SkillRecord:
    name: str
    description: str
    mode: str  # "pull" | "auto"
    triggers: tuple[str, ...]
    body: str
    source_path: str
    skill_dir: Path | None = None
    scripts: tuple[str, ...] = ()
    references: tuple[str, ...] = ()
    status: str = "active"
    revision: str = ""
    document_sha256: str = ""
    resource_hashes: tuple[tuple[str, str], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "mode": self.mode,
            "triggers": list(self.triggers),
            "source_path": self.source_path,
            "scripts": list(self.scripts),
            "references": list(self.references),
        }


@dataclass(frozen=True, slots=True)
class SkillScanResult:
    skills: tuple[SkillRecord, ...] = ()
    diagnostics: tuple[SkillDiagnostic, ...] = ()


def _parse_frontmatter(text: str, rel_path: str) -> tuple[dict[str, Any] | None, str, SkillDiagnostic | None]:
    lines = text.splitlines()
    if not lines or lines[0].removeprefix("\ufeff").strip() != "---":
        return (
            None,
            "",
            SkillDiagnostic(
                path=rel_path,
                line_no=1,
                message="Missing YAML frontmatter opening '---' on line 1",
            ),
        )

    closing_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            closing_idx = idx
            break

    if closing_idx is None:
        return (
            None,
            "",
            SkillDiagnostic(
                path=rel_path,
                line_no=1,
                message="Unterminated YAML frontmatter (missing closing '---')",
            ),
        )

    fm_text = "\n".join(lines[1:closing_idx])
    try:
        parsed = yaml.safe_load(fm_text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        # Offset by +2 because frontmatter starts on line 2 (1-based).
        err_line = (mark.line + 2) if mark is not None else 2
        return (
            None,
            "",
            SkillDiagnostic(
                path=rel_path,
                line_no=err_line,
                message=f"Invalid YAML frontmatter: {getattr(exc, 'problem', str(exc))}",
            ),
        )

    if not isinstance(parsed, dict):
        return (
            None,
            "",
            SkillDiagnostic(
                path=rel_path,
                line_no=2,
                message="YAML frontmatter must decode to a mapping object",
            ),
        )

    body = "\n".join(lines[closing_idx + 1 :]).strip()
    return parsed, body, None


def _list_subdir_files(base: Path, subdir_name: str) -> tuple[str, ...]:
    sub = base / subdir_name
    if sub.is_symlink() or sub.is_junction() or not sub.is_dir():
        return ()
    root = base.resolve()
    files = []
    for directory, dirs, names in sub.walk():
        dirs[:] = [name for name in dirs if not (directory / name).is_junction()]
        for name in names:
            path = directory / name
            if not path.is_symlink() and not path.is_junction() and path.is_file() and path.resolve().is_relative_to(root):
                files.append(path.relative_to(base).as_posix())
    return tuple(sorted(files))


def _bounded_bytes(root: Path, path: str) -> bytes:
    if contained_path(root, path) != root / path:
        raise ValueError("Project skill files cannot be redirected")
    with open_contained_file(root, path) as stream:
        data = stream.read(_MAX_PROJECT_SKILL_BYTES + 1)
    if len(data) > _MAX_PROJECT_SKILL_BYTES:
        raise ValueError("Project skill file exceeds 2 MiB")
    return data


def scan_project_skills(workspace_root: Path) -> SkillScanResult:
    workspace_root = workspace_root.resolve()
    skills: dict[str, SkillRecord] = {}
    diagnostics: list[SkillDiagnostic] = []
    for prefix in PROJECT_SKILL_PATHS:
        try:
            root = contained_path(workspace_root, prefix)
        except (PathContainmentError, OSError, RuntimeError):
            continue
        if root != workspace_root / prefix:
            continue
        scan = scan_skills(root, project=True)
        for skill in scan.skills:
            skills.setdefault(skill.name, replace(skill, source_path=f"{prefix}/{skill.source_path}"))
        diagnostics.extend(replace(item, path=f"{prefix}/{item.path}") for item in scan.diagnostics)
    return SkillScanResult(tuple(sorted(skills.values(), key=lambda skill: skill.name)), tuple(diagnostics))


def project_skill_with_status(workspace_root: Path, skill: SkillRecord, status: str) -> bytes:
    path = skill.source_path
    data = _bounded_bytes(workspace_root.resolve(), path)
    if hashlib.sha256(data).hexdigest() != skill.document_sha256:
        raise ValueError("Skill document changed while updating its status")
    raw = data.decode("utf-8")
    meta, _, diagnostic = _parse_frontmatter(raw, path)
    if diagnostic is not None or meta is None:
        raise ValueError("Invalid skill frontmatter")
    meta["status"] = status
    lines = raw.splitlines(keepends=True)
    end = next(index for index, line in enumerate(lines[1:], 1) if line.strip() == "---")
    return ("---\n" + yaml.safe_dump(meta, sort_keys=False, allow_unicode=True)
            + "---\n" + "".join(lines[end + 1:])).encode("utf-8")


def project_skill_revision(data: bytes, resources: tuple[tuple[str, str], ...]) -> str:
    digest = hashlib.sha256(data)
    for path, file_hash in resources:
        digest.update(path.encode("utf-8") + b"\0" + file_hash.encode("ascii"))
    return digest.hexdigest()


def project_skill_document_path(path: str) -> bool:
    directory, _, filename = path.rpartition("/")
    prefix, _, slug = directory.rpartition("/")
    return filename == "SKILL.md" and prefix in PROJECT_SKILL_PATHS and bool(PROJECT_SKILL_SLUG.fullmatch(slug))


def project_skill_versions(skills: list[SkillRecord]) -> dict[str, str]:
    """Index loaded revisions by name and downloaded skill documents by workspace path."""
    return {
        key: version
        for skill in skills
        for key, version in ((skill.name, skill.revision), (skill.source_path, skill.document_sha256))
    }


def scan_skills(skills_dir: Path | str = DEFAULT_SKILLS_DIR, *, project: bool = False) -> SkillScanResult:
    """Hot-scan single-file `.md` skills and directory packages (`SKILL.md + scripts/ + references/`)."""
    root = Path(skills_dir)
    if not root.is_dir():
        return SkillScanResult()

    candidates: list[tuple[Path, Path | None]] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if entry.is_symlink() or (project and entry.is_junction()):
            continue
        if not project and entry.is_file() and entry.suffix.lower() == ".md":
            candidates.append((entry, None))
        elif entry.is_dir():
            if project and (not PROJECT_SKILL_SLUG.fullmatch(entry.name) or len(entry.name) > 64):
                continue
            skill_md = entry / "SKILL.md"
            if not skill_md.is_symlink() and not (project and skill_md.is_junction()) and skill_md.is_file():
                candidates.append((skill_md, entry))

    skills: list[SkillRecord] = []
    diagnostics: list[SkillDiagnostic] = []
    seen_names: set[str] = set()

    for md_path, pkg_dir in candidates:
        rel_path = md_path.relative_to(root).as_posix()
        try:
            if project:
                raw_bytes = _bounded_bytes(root, rel_path)
                raw = raw_bytes.decode("utf-8")
            else:
                raw = contained_path(root, rel_path).read_text(encoding="utf-8")
        except (OSError, ValueError) as exc:
            diagnostics.append(SkillDiagnostic(path=rel_path, line_no=1, message=f"Read error: {exc}"))
            continue

        meta, body, diag = _parse_frontmatter(raw, rel_path)
        if diag is not None:
            diagnostics.append(diag)
            continue
        assert meta is not None

        name = str(meta.get("name") or "").strip()
        desc = str(meta.get("description") or "").strip()
        if not name:
            diagnostics.append(
                SkillDiagnostic(path=rel_path, line_no=2, message="Frontmatter missing required 'name'")
            )
            continue
        if not desc:
            diagnostics.append(
                SkillDiagnostic(
                    path=rel_path, line_no=2, message=f"Skill '{name}' missing required 'description'"
                )
            )
            continue
        if name in seen_names:
            diagnostics.append(
                SkillDiagnostic(path=rel_path, line_no=2, message=f"Duplicate skill name '{name}'")
            )
            continue
        seen_names.add(name)

        mode = str(meta.get("mode") or "pull").strip().lower()
        status = "disabled" if project and meta.get("status") == "disabled" else "active"
        if project and (pkg_dir is None or name != pkg_dir.name):
            diagnostics.append(SkillDiagnostic(rel_path, 2, "Name must match the folder"))
            continue
        if project and not body:
            diagnostics.append(SkillDiagnostic(rel_path, 2, "Skill instructions are empty"))
            continue
        if mode not in ("pull", "auto"):
            diagnostics.append(
                SkillDiagnostic(
                    path=rel_path,
                    line_no=2,
                    message=f"Skill '{name}' has invalid mode '{mode}' (expected 'pull' or 'auto')",
                )
            )
            continue

        raw_triggers = meta.get("triggers") or []
        if isinstance(raw_triggers, str):
            triggers = (raw_triggers.strip(),) if raw_triggers.strip() else ()
        elif isinstance(raw_triggers, list):
            triggers = tuple(str(t).strip() for t in raw_triggers if str(t).strip())
        else:
            triggers = ()

        scripts = _list_subdir_files(pkg_dir, "scripts") if pkg_dir is not None else ()
        references = _list_subdir_files(pkg_dir, "references") if pkg_dir is not None else ()
        revision = ""
        document_sha256 = ""
        resource_hashes = ()
        if project:
            try:
                resource_hashes = tuple(
                    (path, hashlib.sha256(_bounded_bytes(root, f"{name}/{path}")).hexdigest())
                    for path in (*scripts, *references)
                )
                revision = project_skill_revision(raw_bytes, resource_hashes)
                document_sha256 = hashlib.sha256(raw_bytes).hexdigest()
            except (OSError, ValueError) as exc:
                diagnostics.append(SkillDiagnostic(rel_path, 1, f"Resource read error: {exc}"))
                continue
        skills.append(
            SkillRecord(
                name=name,
                description=desc,
                mode=mode,
                triggers=triggers,
                body=body,
                source_path=rel_path,
                skill_dir=pkg_dir,
                scripts=scripts,
                references=references,
                status=status,
                revision=revision,
                document_sha256=document_sha256,
                resource_hashes=resource_hashes,
            )
        )

    skills.sort(key=lambda s: s.name)
    return SkillScanResult(skills=tuple(skills), diagnostics=tuple(diagnostics))


def build_l1_catalogue(skills: tuple[SkillRecord, ...] | list[SkillRecord]) -> str:
    """Compact deterministic L1 skill index for the static prefix (or Inspector view)."""
    if not skills:
        return ""
    lines = ["## Available Skills (call `load_skill(name)` when needed)"]
    for s in sorted(skills, key=lambda x: x.name):
        lines.append(f"- **{s.name}** ({s.mode}): {s.description}")
    return "\n".join(lines)


def read_skill_resource(
    skill: SkillRecord, resource_path: str, start_line: int = 1, max_lines: int = 200,
) -> tuple[str, int | None]:
    """Return a page of a listed UTF-8 resource and the next line, if any."""
    if skill.skill_dir is None:
        raise ValueError("This skill has no packaged resources")
    path = contained_path(skill.skill_dir, resource_path)
    if resource_path not in (*skill.scripts, *skill.references) or not path.is_file():
        raise ValueError("Resource is missing from the skill package index")
    if skill.revision:
        data = _bounded_bytes(skill.skill_dir, resource_path)
        expected = dict(skill.resource_hashes).get(resource_path)
        if hashlib.sha256(data).hexdigest() != expected:
            raise ValueError("Skill resource changed after scanning")
        text = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        lines = list(islice(text.splitlines(keepends=True), start_line - 1, start_line + max_lines))
        return "".join(lines[:max_lines]), start_line + max_lines if len(lines) > max_lines else None
    with path.open(encoding="utf-8") as stream:
        lines = list(islice(stream, start_line - 1, start_line + max_lines))
    return "".join(lines[:max_lines]), start_line + max_lines if len(lines) > max_lines else None
