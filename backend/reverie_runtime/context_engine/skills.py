"""Hot-reloading SKILL.md scanner (L1-L3 progressive disclosure) with line-accurate diagnostics."""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ..sandbox.workspace import contained_path

DEFAULT_SKILLS_DIR = Path(__file__).resolve().parent.parent / "data" / "skills"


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
    if not lines or lines[0].strip() != "---":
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
    if not sub.exists() or not sub.is_dir():
        return ()
    files = [
        p.relative_to(base).as_posix()
        for p in sorted(sub.rglob("*"))
        if p.is_file() and not p.is_symlink()
    ]
    return tuple(files)


def scan_skills(skills_dir: Path | str = DEFAULT_SKILLS_DIR) -> SkillScanResult:
    """Hot-scan single-file `.md` skills and directory packages (`SKILL.md + scripts/ + references/`)."""
    root = Path(skills_dir)
    if not root.exists():
        return SkillScanResult()

    candidates: list[tuple[Path, Path | None]] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if entry.is_file() and entry.suffix.lower() == ".md":
            candidates.append((entry, None))
        elif entry.is_dir():
            skill_md = entry / "SKILL.md"
            if skill_md.exists() and skill_md.is_file():
                candidates.append((skill_md, entry))

    skills: list[SkillRecord] = []
    diagnostics: list[SkillDiagnostic] = []
    seen_names: set[str] = set()

    for md_path, pkg_dir in candidates:
        rel_path = md_path.relative_to(root).as_posix()
        try:
            raw = md_path.read_text(encoding="utf-8")
        except OSError as exc:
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


def sync_skill_assets(skill: SkillRecord, workspace_root: Path) -> list[str]:
    """Mount skill package `scripts/` and `references/` safely into workspace `.skills/{name}/`."""
    if skill.skill_dir is None:
        return []
    synced: list[str] = []
    for rel in (*skill.scripts, *skill.references):
        src = (skill.skill_dir / rel).resolve()
        if not src.is_relative_to(skill.skill_dir.resolve()) or not src.is_file():
            continue
        dst_rel = f".skills/{skill.name}/{rel}"
        dst = contained_path(workspace_root, dst_rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        synced.append(dst_rel)
    return synced
