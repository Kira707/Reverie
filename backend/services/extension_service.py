"""Unified extension service for Skills, MCP servers, Presets/Characters, and Lorebooks."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from typing import Any

import httpx
from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.config import Settings
from backend.core.errors import AuthError, NotFoundError, PermissionDeniedError, ValidationError
from backend.core.paths import PathContainmentError, contained_path
from backend.core.security import decrypt_api_key, encrypt_secret
from backend.models import RuntimeConfig
from backend.reverie_runtime.context_engine import (
    DEFAULT_SKILLS_DIR,
    LorebookEntry,
    SkillRecord,
    parse_lorebook_entries,
    scan_skills,
)
from backend.reverie_runtime.session.projection import estimate_tokens
from backend.reverie_runtime.tools.mcp_bridge import (
    MCPBridge,
    MCPServerConfig,
    mcp_error_code,
    mcp_origin,
    normalize_mcp_command,
)
from backend.schemas.extensions import (
    ExtensionsOverviewOut,
    ExtensionTokenEstimateOut,
    LorebookExtensionCreate,
    LorebookExtensionOut,
    LorebookExtensionUpdate,
    MCP_SECRET_MASK,
    McpConnectionTestOut,
    McpExtensionCreate,
    McpExtensionOut,
    McpExtensionUpdate,
    PresetExtensionCreate,
    PresetExtensionOut,
    PresetExtensionUpdate,
    SkillExtensionCreate,
    SkillExtensionOut,
    SkillExtensionUpdate,
    TokenBudgetItemOut,
)

_BUILTIN_PREFIX = "builtin:"
_logger = logging.getLogger(__name__)
_MCP_ENCRYPTED_CREDENTIALS = "encrypted_credentials"
_MCP_GROUPS = ("headers", "env")
_MCP_FIELDS = {"sse": ("url",), "streamable_http": ("url",), "stdio": ("command", "args", "cwd")}
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_FORBIDDEN_HEADERS = {"host", "connection", "content-length", "transfer-encoding", "upgrade",
                      "proxy-authorization", "proxy-connection", "expect", "trailer"}


def _mcp_aad(rec: RuntimeConfig, group: str, key: str) -> bytes:
    return json.dumps(["mcp", str(rec.owner_id), str(rec.id), group, key]).encode("utf-8")


def _credential_map(payload: dict[str, Any], group: str) -> dict[str, str]:
    values = payload.get(group)
    if not isinstance(values, dict):
        return {}
    return dict(values)


def _sealed_values(payload: dict[str, Any], group: str) -> dict[str, str]:
    return _credential_map(_credential_map(payload, _MCP_ENCRYPTED_CREDENTIALS), group)


def _validate_mcp_credentials(group: str, values: dict[str, str]) -> None:
    if group == "headers":
        seen = set()
        for key, value in values.items():
            lower = key.lower()
            if (not _HEADER_NAME.fullmatch(key) or lower in _FORBIDDEN_HEADERS or lower in seen
                    or value != value.strip() or any(not 32 <= ord(c) <= 126 for c in value)):
                raise ValidationError("Invalid MCP HTTP headers")
            seen.add(lower)
    elif any(not key or "=" in key or "\x00" in key or "\x00" in value for key, value in values.items()):
        raise ValidationError("Invalid MCP environment variables")


def _clean_str_list(items: list[str] | tuple[str, ...] | None) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in items or ():
        val = str(raw or "").strip()
        if val and val not in seen:
            seen.add(val)
            out.append(val)
    return out


class ExtensionService:
    """Fine-grained per-item CRUD and runtime resolution for all extension categories."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @property
    def skills_dir(self):
        return self._settings.skills_dir or DEFAULT_SKILLS_DIR

    async def _scan_builtin_skills(self) -> list[SkillRecord]:
        scan = await asyncio.to_thread(scan_skills, self.skills_dir)
        return list(scan.skills)

    async def _load_user_configs(
        self, db: AsyncSession, user_id: uuid.UUID, *, kinds: tuple[str, ...] | None = None
    ) -> list[RuntimeConfig]:
        stmt = select(RuntimeConfig).where(
            or_(RuntimeConfig.owner_id == user_id, RuntimeConfig.is_public.is_(True))
        )
        if kinds:
            stmt = stmt.where(RuntimeConfig.kind.in_(kinds))
        stmt = stmt.order_by(RuntimeConfig.updated_at.desc())
        return list((await db.execute(stmt)).scalars().all())

    async def _get_owned_config(
        self, db: AsyncSession, user_id: uuid.UUID, config_id: uuid.UUID, expected_kinds: tuple[str, ...]
    ) -> RuntimeConfig:
        rec = await db.get(RuntimeConfig, config_id)
        if rec is None or rec.owner_id != user_id or rec.kind not in expected_kinds:
            raise NotFoundError("Extension item not found")
        return rec

    # ------------------------------------------------------------------
    # Skills (builtin + per-user override + user custom)
    # ------------------------------------------------------------------
    async def list_skills(
        self, db: AsyncSession, user_id: uuid.UUID
    ) -> list[SkillExtensionOut]:
        builtins = await self._scan_builtin_skills()
        rows = await self._load_user_configs(db, user_id, kinds=("skill",))
        override_by_builtin: dict[str, RuntimeConfig] = {}
        custom_rows: list[RuntimeConfig] = []
        for row in rows:
            bname = str((row.payload or {}).get("builtin_name") or "").strip()
            if bname:
                if row.owner_id == user_id or bname not in override_by_builtin:
                    override_by_builtin[bname] = row
            else:
                custom_rows.append(row)

        items: list[SkillExtensionOut] = []
        for b in builtins:
            ov = override_by_builtin.get(b.name)
            if ov is not None:
                p = ov.payload or {}
                mode = str(p.get("injection_mode") or b.mode).strip().lower()
                if mode not in ("pull", "auto"):
                    mode = b.mode
                body = str(p.get("content") if p.get("content") is not None else b.body)
                desc = str(p.get("description") if p.get("description") is not None else b.description)
                triggers = (
                    _clean_str_list(p.get("triggers"))
                    if "triggers" in p
                    else list(b.triggers)
                )
                items.append(
                    SkillExtensionOut(
                        id=f"{_BUILTIN_PREFIX}{b.name}",
                        name=ov.name or b.name,
                        description=desc,
                        content=body,
                        enabled=bool(ov.enabled),
                        injection_mode=mode,  # type: ignore[arg-type]
                        triggers=triggers,
                        is_builtin=True,
                        is_overridden=True,
                        scripts=list(b.scripts),
                        references=list(b.references),
                        estimated_tokens=estimate_tokens(body),
                        updated_at=ov.updated_at,
                    )
                )
            else:
                items.append(
                    SkillExtensionOut(
                        id=f"{_BUILTIN_PREFIX}{b.name}",
                        name=b.name,
                        description=b.description,
                        content=b.body,
                        enabled=True,
                        injection_mode=b.mode if b.mode in ("pull", "auto") else "pull",  # type: ignore[arg-type]
                        triggers=list(b.triggers),
                        is_builtin=True,
                        is_overridden=False,
                        scripts=list(b.scripts),
                        references=list(b.references),
                        estimated_tokens=estimate_tokens(b.body),
                        updated_at=None,
                    )
                )

        for row in custom_rows:
            p = row.payload or {}
            body = str(p.get("content") or "")
            mode = str(p.get("injection_mode") or "pull").strip().lower()
            if mode not in ("pull", "auto"):
                mode = "pull"
            items.append(
                SkillExtensionOut(
                    id=str(row.id),
                    name=row.name,
                    description=str(p.get("description") or ""),
                    content=body,
                    enabled=bool(row.enabled),
                    injection_mode=mode,  # type: ignore[arg-type]
                    triggers=_clean_str_list(p.get("triggers")),
                    is_builtin=False,
                    is_overridden=False,
                    scripts=[],
                    references=[],
                    estimated_tokens=estimate_tokens(body),
                    updated_at=row.updated_at,
                )
            )
        return items

    async def resolve_enabled_runtime_skills(
        self, db: AsyncSession, user_id: uuid.UUID
    ) -> list[SkillRecord]:
        """Return effective enabled SkillRecords strictly matching each item's latest settings."""
        builtins_map = {b.name: b for b in await self._scan_builtin_skills()}
        all_skills = await self.list_skills(db, user_id)
        active: list[SkillRecord] = []
        for s in all_skills:
            if not s.enabled:
                continue
            base = builtins_map.get(s.id.removeprefix(_BUILTIN_PREFIX)) if s.is_builtin else None
            active.append(
                SkillRecord(
                    name=s.name,
                    description=s.description,
                    mode=s.injection_mode,
                    triggers=tuple(s.triggers),
                    body=s.content,
                    source_path=base.source_path if base is not None else f"custom:{s.id}",
                    skill_dir=base.skill_dir if base is not None else None,
                    scripts=base.scripts if base is not None else (),
                    references=base.references if base is not None else (),
                )
            )
        active.sort(key=lambda r: r.name)
        return active

    async def create_skill(
        self, db: AsyncSession, user_id: uuid.UUID, payload: SkillExtensionCreate
    ) -> SkillExtensionOut:
        name = payload.name.strip()
        rec = RuntimeConfig(
            owner_id=user_id,
            kind="skill",
            name=name,
            is_public=False,
            enabled=payload.enabled,
            payload={
                "description": payload.description.strip(),
                "content": payload.content,
                "injection_mode": payload.injection_mode,
                "triggers": _clean_str_list(payload.triggers),
            },
        )
        db.add(rec)
        await db.commit()
        await db.refresh(rec)
        return SkillExtensionOut(
            id=str(rec.id),
            name=rec.name,
            description=payload.description.strip(),
            content=payload.content,
            enabled=rec.enabled,
            injection_mode=payload.injection_mode,
            triggers=_clean_str_list(payload.triggers),
            is_builtin=False,
            is_overridden=False,
            estimated_tokens=estimate_tokens(payload.content),
            updated_at=rec.updated_at,
        )

    async def update_skill(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        skill_id: str,
        payload: SkillExtensionUpdate,
    ) -> SkillExtensionOut:
        if skill_id.startswith(_BUILTIN_PREFIX):
            builtin_name = skill_id.removeprefix(_BUILTIN_PREFIX).strip()
            builtins = {b.name: b for b in await self._scan_builtin_skills()}
            base = builtins.get(builtin_name)
            if base is None:
                raise NotFoundError(f"Builtin skill '{builtin_name}' not found")

            rows = await self._load_user_configs(db, user_id, kinds=("skill",))
            rec = next(
                (
                    r
                    for r in rows
                    if r.owner_id == user_id
                    and str((r.payload or {}).get("builtin_name") or "") == builtin_name
                ),
                None,
            )
            if rec is None:
                rec = RuntimeConfig(
                    owner_id=user_id,
                    kind="skill",
                    name=base.name,
                    is_public=False,
                    enabled=True,
                    payload={
                        "builtin_name": base.name,
                        "description": base.description,
                        "content": base.body,
                        "injection_mode": base.mode,
                        "triggers": list(base.triggers),
                    },
                )
                db.add(rec)

            merged = dict(rec.payload or {})
            merged["builtin_name"] = base.name
            if payload.name is not None:
                rec.name = payload.name.strip()
            if payload.enabled is not None:
                rec.enabled = payload.enabled
            if payload.description is not None:
                merged["description"] = payload.description.strip()
            if payload.content is not None:
                merged["content"] = payload.content
            if payload.injection_mode is not None:
                merged["injection_mode"] = payload.injection_mode
            if payload.triggers is not None:
                merged["triggers"] = _clean_str_list(payload.triggers)
            rec.payload = merged
            await db.commit()
            await db.refresh(rec)
            return next(s for s in await self.list_skills(db, user_id) if s.id == skill_id)

        try:
            uid = uuid.UUID(skill_id)
        except ValueError as exc:
            raise ValidationError("Invalid skill id") from exc
        rec = await self._get_owned_config(db, user_id, uid, ("skill",))
        merged = dict(rec.payload or {})
        if payload.name is not None:
            rec.name = payload.name.strip()
        if payload.enabled is not None:
            rec.enabled = payload.enabled
        if payload.description is not None:
            merged["description"] = payload.description.strip()
        if payload.content is not None:
            merged["content"] = payload.content
        if payload.injection_mode is not None:
            merged["injection_mode"] = payload.injection_mode
        if payload.triggers is not None:
            merged["triggers"] = _clean_str_list(payload.triggers)
        rec.payload = merged
        await db.commit()
        await db.refresh(rec)
        return next(s for s in await self.list_skills(db, user_id) if s.id == str(rec.id))

    async def delete_skill(self, db: AsyncSession, user_id: uuid.UUID, skill_id: str) -> None:
        if skill_id.startswith(_BUILTIN_PREFIX):
            builtin_name = skill_id.removeprefix(_BUILTIN_PREFIX).strip()
            rows = await self._load_user_configs(db, user_id, kinds=("skill",))
            rec = next(
                (
                    r
                    for r in rows
                    if r.owner_id == user_id
                    and str((r.payload or {}).get("builtin_name") or "") == builtin_name
                ),
                None,
            )
            if rec is None:
                raise NotFoundError("Builtin skill cannot be deleted (no user override to reset)")
            await db.delete(rec)
            await db.commit()
            return

        try:
            uid = uuid.UUID(skill_id)
        except ValueError as exc:
            raise ValidationError("Invalid skill id") from exc
        rec = await self._get_owned_config(db, user_id, uid, ("skill",))
        await db.delete(rec)
        await db.commit()

    # ------------------------------------------------------------------
    # MCP Servers
    # ------------------------------------------------------------------
    def _seal_mcp_value(self, rec: RuntimeConfig, group: str, key: str, value: str) -> str:
        return encrypt_secret(
            value, self._settings.byok_master_key, aad=_mcp_aad(rec, group, key),
        ).hex()

    def _sealed_mcp_payload(self, rec: RuntimeConfig) -> dict[str, Any]:
        payload = normalize_mcp_command(rec.payload or {})
        groups = {}
        for group in _MCP_GROUPS:
            groups[group] = {
                **_sealed_values(payload, group),
                **{
                    key: self._seal_mcp_value(rec, group, key, str(value))
                    for key, value in _credential_map(payload, group).items()
                },
            }
        return {
            **{key: value for key, value in payload.items() if key in ("transport", "url", "command", "args", "cwd")},
            _MCP_ENCRYPTED_CREDENTIALS: {group: values for group, values in groups.items() if values},
        }

    async def migrate_mcp_credentials(self, db: AsyncSession) -> None:
        rows = await db.scalars(
            select(RuntimeConfig).where(RuntimeConfig.kind == "mcp_server").with_for_update()
        )
        for rec in rows:
            payload = self._sealed_mcp_payload(rec)
            if rec.payload != payload:
                rec.payload = payload
            if rec.is_public:
                rec.is_public = False

    @staticmethod
    def _to_mcp_out(rec: RuntimeConfig) -> McpExtensionOut:
        p = normalize_mcp_command(rec.payload or {})
        transport = p.get("transport") or "sse"
        if not isinstance(transport, str) or transport not in _MCP_FIELDS:
            transport = "sse"
        stdio = transport == "stdio"
        return McpExtensionOut(
            id=rec.id,
            name=rec.name,
            enabled=bool(rec.enabled),
            transport=transport,
            url=p.get("url") if not stdio else None,
            command=p.get("command") if stdio else None,
            args=(p.get("args") or []) if stdio else [],
            cwd=p.get("cwd") if stdio else None,
            headers={key: MCP_SECRET_MASK for key in
                     _sealed_values(p, "headers") | _credential_map(p, "headers")} if not stdio else {},
            env={key: MCP_SECRET_MASK for key in
                 _sealed_values(p, "env") | _credential_map(p, "env")} if stdio else {},
            created_at=rec.created_at,
            updated_at=rec.updated_at,
        )

    def _validate_mcp_target(self, payload: dict[str, Any]) -> str | None:
        transport = payload.get("transport") or "sse"
        if transport == "stdio":
            if self._settings.env == "prod":
                raise PermissionDeniedError("User-configured MCP stdio is disabled in production")
            command = payload.get("command")
            args = payload.get("args") or []
            if (not isinstance(command, str) or not command.strip() or "\x00" in command
                    or not isinstance(args, list)
                    or any(not isinstance(arg, str) or "\x00" in arg for arg in args)):
                raise ValidationError("Invalid MCP stdio command or arguments")
            cwd = payload.get("cwd")
            if cwd is None:
                return None
            try:
                path = contained_path(self._settings.data_dir, cwd)
                if path.is_dir():
                    return str(path)
            except (PathContainmentError, OSError, RuntimeError):
                pass
            raise ValidationError("MCP cwd must be an existing directory relative to the workspace root")
        if not isinstance(transport, str) or transport not in _MCP_FIELDS:
            raise ValidationError("Unsupported MCP transport")
        try:
            url = httpx.URL(payload.get("url") or "")
        except (httpx.InvalidURL, TypeError):
            raise ValidationError("Invalid MCP URL") from None
        if url.scheme not in ("http", "https") or not url.host or url.userinfo or url.fragment:
            raise ValidationError("MCP requires an HTTP(S) URL without userinfo or a fragment")
        return None

    def _resolve_mcp_config(self, rec: RuntimeConfig) -> MCPServerConfig:
        payload = normalize_mcp_command(rec.payload or {})
        cwd = self._validate_mcp_target(payload)
        group = "env" if payload.get("transport") == "stdio" else "headers"
        stored = _sealed_values(payload, group)
        if _credential_map(payload, group):
            raise ValidationError("MCP credentials require migration")
        try:
            values = {
                key: decrypt_api_key(bytes.fromhex(value), self._settings.byok_master_key,
                                     aad=_mcp_aad(rec, group, key))
                for key, value in stored.items()
            }
        except (AuthError, ValidationError, TypeError, ValueError):
            raise ValidationError("MCP credentials could not be decrypted") from None
        _validate_mcp_credentials(group, values)
        fields = _MCP_FIELDS[payload.get("transport") or "sse"]
        config = {field: payload.get(field) for field in fields}
        return MCPServerConfig.from_dict(
            rec.name, {**config, "transport": payload.get("transport"), group: values, "cwd": cwd},
        )

    async def _mcp_rows(
        self, db: AsyncSession, user_id: uuid.UUID, *, enabled_only: bool = False,
    ) -> list[RuntimeConfig]:
        stmt = select(RuntimeConfig).where(RuntimeConfig.owner_id == user_id, RuntimeConfig.kind == "mcp_server")
        if enabled_only:
            stmt = stmt.where(RuntimeConfig.enabled.is_(True))
        return list(await db.scalars(stmt.order_by(RuntimeConfig.updated_at.desc(), RuntimeConfig.id)))

    async def resolve_enabled_mcp_configs(self, db: AsyncSession, user_id: uuid.UUID) -> list[MCPServerConfig]:
        configs = []
        for rec in await self._mcp_rows(db, user_id, enabled_only=True):
            try:
                configs.append(self._resolve_mcp_config(rec))
            except (ValidationError, PermissionDeniedError) as exc:
                _logger.warning("MCP configuration skipped: id=%s code=%s", rec.id, exc.code)
        return configs

    async def list_mcps(self, db: AsyncSession, user_id: uuid.UUID) -> list[McpExtensionOut]:
        return [self._to_mcp_out(rec) for rec in await self._mcp_rows(db, user_id)]

    async def get_mcp(self, db: AsyncSession, user_id: uuid.UUID, mcp_id: uuid.UUID) -> McpExtensionOut:
        return self._to_mcp_out(await self._get_owned_config(db, user_id, mcp_id, ("mcp_server",)))

    async def create_mcp(
        self, db: AsyncSession, user_id: uuid.UUID, payload: McpExtensionCreate
    ) -> McpExtensionOut:
        data = payload.model_dump(exclude={"name", "enabled"})
        self._validate_mcp_target(data)
        group = "env" if payload.transport == "stdio" else "headers"
        values = data.pop(group)
        _validate_mcp_credentials(group, values)
        if MCP_SECRET_MASK in values.values():
            raise ValidationError("MCP credential masks require an existing key")
        rec = RuntimeConfig(
            id=uuid.uuid4(),
            owner_id=user_id,
            kind="mcp_server",
            name=payload.name.strip(),
            is_public=False,
            enabled=payload.enabled,
            payload=data,
        )
        rec.payload = {
            **data,
            _MCP_ENCRYPTED_CREDENTIALS: {
                group: {key: self._seal_mcp_value(rec, group, key, value) for key, value in values.items()},
            } if values else {},
        }
        db.add(rec)
        await db.commit()
        await db.refresh(rec)
        return self._to_mcp_out(rec)

    async def update_mcp(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        mcp_id: uuid.UUID,
        payload: McpExtensionUpdate,
    ) -> McpExtensionOut:
        criteria = (RuntimeConfig.id == mcp_id, RuntimeConfig.owner_id == user_id,
                    RuntimeConfig.kind == "mcp_server")
        if db.get_bind().dialect.name == "sqlite":
            await db.execute(update(RuntimeConfig).where(*criteria).values(updated_at=RuntimeConfig.updated_at))
        rec = await db.scalar(select(RuntimeConfig).where(*criteria).with_for_update())
        if rec is None:
            raise NotFoundError("Extension item not found")
        old = self._sealed_mcp_payload(rec)
        previous_transport = old.get("transport") or "sse"
        transport = payload.transport or previous_transport
        if not isinstance(transport, str) or transport not in _MCP_FIELDS:
            raise ValidationError("Unsupported MCP transport")
        group = "env" if transport == "stdio" else "headers"
        allowed_fields = (*_MCP_FIELDS[transport], group)
        changes = payload.model_dump(exclude={"name", "enabled", "transport", "confirm_header_reuse"},
                                     exclude_unset=True)
        if any(field not in allowed_fields for field in changes):
            raise ValidationError("MCP fields do not match the selected transport")
        merged = {"transport": transport}
        for field in _MCP_FIELDS[transport]:
            merged[field] = changes.get(field, old.get(field))
        self._validate_mcp_target(merged)
        updates = changes.get(group) or {}
        replacements = {key: value for key, value in updates.items() if value not in (None, MCP_SECRET_MASK)}
        _validate_mcp_credentials(group, dict.fromkeys(updates, ""))
        _validate_mcp_credentials(group, replacements)
        existing = _sealed_values(old, group)
        if (previous_transport == "stdio") != (transport == "stdio"):
            existing = {}
        remaining = dict(existing)
        key_names = {key.lower(): key for key in existing} if group == "headers" else {}
        for key, value in updates.items():
            stored_key = key_names.get(key.lower(), key) if group == "headers" else key
            if value == MCP_SECRET_MASK:
                if stored_key not in existing:
                    raise ValidationError("MCP credential masks require an existing key")
                continue
            remaining.pop(stored_key, None)
        if group == "headers" and remaining and not payload.confirm_header_reuse:
            try:
                same_origin = mcp_origin(old.get("url") or "") == mcp_origin(merged["url"])
            except (httpx.InvalidURL, TypeError):
                same_origin = False
            if not same_origin:
                raise ValidationError("Changing the MCP origin requires replacing, removing, or confirming stored headers")
        sealed = {
            **remaining,
            **{key: self._seal_mcp_value(rec, group, key, value) for key, value in replacements.items()},
        }
        merged[_MCP_ENCRYPTED_CREDENTIALS] = {group: sealed} if sealed else {}
        if payload.name is not None:
            rec.name = payload.name.strip()
        if payload.enabled is not None:
            rec.enabled = payload.enabled
        rec.is_public = False
        rec.payload = merged
        await db.commit()
        await db.refresh(rec)
        return self._to_mcp_out(rec)

    async def test_mcp(
        self, db: AsyncSession, user_id: uuid.UUID, mcp_id: uuid.UUID,
    ) -> McpConnectionTestOut:
        rec = await self._get_owned_config(db, user_id, mcp_id, ("mcp_server",))
        transport = self._to_mcp_out(rec).transport
        started = time.monotonic()
        try:
            config = self._resolve_mcp_config(rec)
        except ValidationError:
            return McpConnectionTestOut(
                status="failed", transport=transport, elapsed_ms=0, stage="configuration",
                error_code="invalid_configuration", message="MCP configuration is invalid.",
            )

        async def probe() -> McpConnectionTestOut:
            bridge = MCPBridge()
            tools = []
            stage = error_code = None
            cancelled = None
            try:
                session = await bridge.connect(config)
                listed = await bridge.discover_tools(session)
                secrets = tuple(value for value in (*config.headers.values(), *config.env.values()) if value)
                for tool in listed:
                    name = str(getattr(tool, "name", ""))
                    if name and not any(secret in name for secret in secrets):
                        tools.append(name[:128])
            except Exception as exc:
                stage, error_code = bridge.stage, mcp_error_code(exc)
            except asyncio.CancelledError as exc:
                cancelled = exc
            finally:
                closed = await bridge.close_safely()
            if cancelled is not None:
                # AnyIO can cancel the host Task to surface a transport child failure.
                # Unwinding the SDK scopes clears that cancellation before we classify it.
                if closed or asyncio.current_task().cancelling():
                    raise cancelled
                stage, error_code = bridge.stage, bridge.close_error_code
            elif not closed and stage is None:
                stage, error_code = "close", "mcp_cleanup_failed"
            return McpConnectionTestOut(
                status="failed" if stage else "ok", transport=config.transport,
                elapsed_ms=int((time.monotonic() - started) * 1000),
                tools=tools if stage is None else [], stage=stage, error_code=error_code,
                message="MCP connection test failed." if stage else None,
            )

        return await asyncio.create_task(probe(), name="mcp-connection-test")

    async def delete_mcp(self, db: AsyncSession, user_id: uuid.UUID, mcp_id: uuid.UUID) -> None:
        rec = await self._get_owned_config(db, user_id, mcp_id, ("mcp_server",))
        await db.delete(rec)
        await db.commit()

    # ------------------------------------------------------------------
    # Presets & Character Cards
    # ------------------------------------------------------------------
    @staticmethod
    def _to_preset_out(rec: RuntimeConfig) -> PresetExtensionOut:
        p = rec.payload or {}
        data = p.get("data") if isinstance(p.get("data"), dict) else p
        sys_prompt = str(data.get("system_prompt") or data.get("system_prefix") or "")
        desc = str(data.get("description") or "")
        personality = str(data.get("personality") or "")
        scenario = str(data.get("scenario") or "")
        first_msg = str(data.get("first_message") or data.get("first_mes") or "")
        est = estimate_tokens("\n".join(x for x in (sys_prompt, desc, personality, scenario) if x))
        kind = "character" if rec.kind == "character" else "preset"
        return PresetExtensionOut(
            id=rec.id,
            name=rec.name,
            kind=kind,
            enabled=bool(rec.enabled),
            system_prompt=sys_prompt,
            description=desc,
            personality=personality,
            scenario=scenario,
            first_message=first_msg,
            estimated_tokens=est,
            created_at=rec.created_at,
            updated_at=rec.updated_at,
        )

    async def list_presets(self, db: AsyncSession, user_id: uuid.UUID) -> list[PresetExtensionOut]:
        rows = await self._load_user_configs(db, user_id, kinds=("preset", "character"))
        return [self._to_preset_out(r) for r in rows]

    async def create_preset(
        self, db: AsyncSession, user_id: uuid.UUID, payload: PresetExtensionCreate
    ) -> PresetExtensionOut:
        body: dict[str, Any] = {
            "name": payload.name.strip(),
            "system_prompt": payload.system_prompt,
            "system_prefix": payload.system_prompt,
            "description": payload.description,
            "personality": payload.personality,
            "scenario": payload.scenario,
            "first_message": payload.first_message,
            **payload.extra,
        }
        rec = RuntimeConfig(
            owner_id=user_id,
            kind=payload.kind,
            name=payload.name.strip(),
            is_public=False,
            enabled=payload.enabled,
            payload=body,
        )
        db.add(rec)
        await db.commit()
        await db.refresh(rec)
        return self._to_preset_out(rec)

    async def update_preset(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        preset_id: uuid.UUID,
        payload: PresetExtensionUpdate,
    ) -> PresetExtensionOut:
        rec = await self._get_owned_config(db, user_id, preset_id, ("preset", "character"))
        merged = dict(rec.payload or {})
        if payload.name is not None:
            rec.name = payload.name.strip()
            merged["name"] = rec.name
        if payload.enabled is not None:
            rec.enabled = payload.enabled
        if payload.system_prompt is not None:
            merged["system_prompt"] = payload.system_prompt
            merged["system_prefix"] = payload.system_prompt
        for field_name in ("description", "personality", "scenario", "first_message"):
            val = getattr(payload, field_name)
            if val is not None:
                merged[field_name] = val
        if payload.extra:
            merged.update(payload.extra)
        rec.payload = merged
        await db.commit()
        await db.refresh(rec)
        return self._to_preset_out(rec)

    async def delete_preset(
        self, db: AsyncSession, user_id: uuid.UUID, preset_id: uuid.UUID
    ) -> None:
        rec = await self._get_owned_config(db, user_id, preset_id, ("preset", "character"))
        await db.delete(rec)
        await db.commit()

    # ------------------------------------------------------------------
    # Lorebooks (fine-grained per-entry control)
    # ------------------------------------------------------------------
    @staticmethod
    def _to_lorebook_out(rec: RuntimeConfig) -> LorebookExtensionOut:
        p = rec.payload or {}
        if "content" in p:
            content = str(p.get("content") or "")
            keywords = _clean_str_list(p.get("keywords") or p.get("keys") or [])
            mode = str(p.get("injection_mode") or "auto").strip().lower()
            always = bool(p.get("always_inject", False))
            priority = int(p.get("priority") or 0)
            cs = bool(p.get("case_sensitive", False))
            is_rx = bool(p.get("is_regex", False))
        else:
            parsed = parse_lorebook_entries(p)
            content = "\n\n".join(e.content for e in parsed)
            keywords = _clean_str_list([k for e in parsed for k in e.keywords])
            mode = parsed[0].injection_mode if parsed else "auto"
            always = parsed[0].always_inject if parsed else False
            priority = parsed[0].priority if parsed else 0
            cs = parsed[0].case_sensitive if parsed else False
            is_rx = parsed[0].is_regex if parsed else False

        if mode not in ("pull", "auto"):
            mode = "auto"
        return LorebookExtensionOut(
            id=rec.id,
            name=rec.name,
            content=content,
            enabled=bool(rec.enabled),
            injection_mode=mode,  # type: ignore[arg-type]
            always_inject=always,
            keywords=keywords,
            priority=priority,
            case_sensitive=cs,
            is_regex=is_rx,
            estimated_tokens=estimate_tokens(content),
            created_at=rec.created_at,
            updated_at=rec.updated_at,
        )

    async def list_lorebooks(
        self, db: AsyncSession, user_id: uuid.UUID
    ) -> list[LorebookExtensionOut]:
        rows = await self._load_user_configs(db, user_id, kinds=("lorebook",))
        return [self._to_lorebook_out(r) for r in rows]

    async def create_lorebook(
        self, db: AsyncSession, user_id: uuid.UUID, payload: LorebookExtensionCreate
    ) -> LorebookExtensionOut:
        rec = RuntimeConfig(
            owner_id=user_id,
            kind="lorebook",
            name=payload.name.strip(),
            is_public=False,
            enabled=payload.enabled,
            payload={
                "name": payload.name.strip(),
                "content": payload.content,
                "injection_mode": payload.injection_mode,
                "always_inject": payload.always_inject,
                "keywords": _clean_str_list(payload.keywords),
                "priority": payload.priority,
                "case_sensitive": payload.case_sensitive,
                "is_regex": payload.is_regex,
            },
        )
        db.add(rec)
        await db.commit()
        await db.refresh(rec)
        return self._to_lorebook_out(rec)

    async def update_lorebook(
        self,
        db: AsyncSession,
        user_id: uuid.UUID,
        lorebook_id: uuid.UUID,
        payload: LorebookExtensionUpdate,
    ) -> LorebookExtensionOut:
        rec = await self._get_owned_config(db, user_id, lorebook_id, ("lorebook",))
        merged = dict(rec.payload or {})
        if payload.name is not None:
            rec.name = payload.name.strip()
            merged["name"] = rec.name
        if payload.enabled is not None:
            rec.enabled = payload.enabled
        if payload.content is not None:
            merged["content"] = payload.content
        if payload.injection_mode is not None:
            merged["injection_mode"] = payload.injection_mode
        if payload.always_inject is not None:
            merged["always_inject"] = payload.always_inject
        if payload.keywords is not None:
            merged["keywords"] = _clean_str_list(payload.keywords)
        if payload.priority is not None:
            merged["priority"] = payload.priority
        if payload.case_sensitive is not None:
            merged["case_sensitive"] = payload.case_sensitive
        if payload.is_regex is not None:
            merged["is_regex"] = payload.is_regex
        rec.payload = merged
        await db.commit()
        await db.refresh(rec)
        return self._to_lorebook_out(rec)

    async def delete_lorebook(
        self, db: AsyncSession, user_id: uuid.UUID, lorebook_id: uuid.UUID
    ) -> None:
        rec = await self._get_owned_config(db, user_id, lorebook_id, ("lorebook",))
        await db.delete(rec)
        await db.commit()

    async def resolve_enabled_lorebook_entries(
        self, db: AsyncSession, user_id: uuid.UUID
    ) -> list[LorebookEntry]:
        rows = await self._load_user_configs(db, user_id, kinds=("lorebook",))
        entries: list[LorebookEntry] = []
        for r in rows:
            if not r.enabled:
                continue
            entries.extend(parse_lorebook_entries(r.payload or {}))
        return entries

    # ------------------------------------------------------------------
    # Token budget estimation & unified overview
    # ------------------------------------------------------------------
    async def estimate_auto_injection_tokens(
        self, db: AsyncSession, user_id: uuid.UUID
    ) -> ExtensionTokenEstimateOut:
        skills = await self.list_skills(db, user_id)
        lorebooks = await self.list_lorebooks(db, user_id)
        items: list[TokenBudgetItemOut] = []
        skill_total = 0
        lore_total = 0

        for s in skills:
            if s.enabled and s.injection_mode == "auto":
                skill_total += s.estimated_tokens
                items.append(
                    TokenBudgetItemOut(
                        id=s.id,
                        category="skill",
                        name=s.name,
                        injection_mode=s.injection_mode,
                        estimated_tokens=s.estimated_tokens,
                    )
                )

        for lb in lorebooks:
            if lb.enabled and lb.injection_mode == "auto":
                lore_total += lb.estimated_tokens
                items.append(
                    TokenBudgetItemOut(
                        id=str(lb.id),
                        category="lorebook",
                        name=lb.name,
                        injection_mode=lb.injection_mode,
                        estimated_tokens=lb.estimated_tokens,
                    )
                )

        return ExtensionTokenEstimateOut(
            total_auto_injected_tokens=skill_total + lore_total,
            skill_auto_tokens=skill_total,
            lorebook_auto_tokens=lore_total,
            items=items,
        )

    async def get_overview(
        self, db: AsyncSession, user_id: uuid.UUID
    ) -> ExtensionsOverviewOut:
        skills = await self.list_skills(db, user_id)
        mcps = await self.list_mcps(db, user_id)
        presets = await self.list_presets(db, user_id)
        lorebooks = await self.list_lorebooks(db, user_id)
        estimate = await self.estimate_auto_injection_tokens(db, user_id)
        return ExtensionsOverviewOut(
            skills=skills,
            mcps=mcps,
            presets=presets,
            lorebooks=lorebooks,
            token_estimate=estimate,
        )
