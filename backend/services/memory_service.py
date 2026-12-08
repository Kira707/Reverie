"""Owner-scoped persistence for approved memory and the separate proposal queue."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.errors import ConflictError, NotFoundError, ValidationError
from backend.models import MemoryEntry, MemoryProposal, MemoryRevision, Project, User
from backend.reverie_runtime.context_engine.memory_signals import fingerprint, safe_memory
from backend.reverie_runtime.memory_feedback import MemoryProposalStatus
from backend.schemas.memory import MemoryEntryOut, MemoryOut, MemoryProposalOut, MemoryUpdate

PROPOSAL_COOLDOWN = timedelta(minutes=2)


async def _lock_owner(db: AsyncSession, owner_id: uuid.UUID) -> User:
    # SQLite has no SELECT FOR UPDATE. Acquire its write reservation before reading.
    if db.get_bind().dialect.name == "sqlite":
        await db.execute(update(User).where(User.id == owner_id).values(status=User.status)
                         .execution_options(synchronize_session=False))
    owner = await db.get(User, owner_id, populate_existing=True, with_for_update=True)
    if owner is None:
        raise NotFoundError("Account not found")
    return owner


def _scope_filter(model, owner_id: uuid.UUID, project_id: uuid.UUID | None):
    user = (model.scope == "user") & model.project_id.is_(None)
    scope = user if project_id is None else or_(user, (model.scope == "project") & (model.project_id == project_id))
    return (model.owner_id == owner_id) & scope


async def _owned_project(db: AsyncSession, owner_id: uuid.UUID, project_id: uuid.UUID) -> None:
    row = await db.get(Project, project_id)
    if row is None or row.owner_id != owner_id or row.lifecycle != "active":
        raise NotFoundError("Project not found")


def _entry_out(entry: MemoryEntry, revision: MemoryRevision) -> MemoryEntryOut:
    return MemoryEntryOut(
        id=entry.id, project_id=entry.project_id, scope=entry.scope, status=entry.status,
        version=entry.version, content=revision.content or "", created_at=entry.created_at,
        updated_at=revision.created_at,
    )


async def memory_entries(
    db: AsyncSession, owner_id: uuid.UUID, project_id: uuid.UUID | None, *, active_only: bool = False,
) -> list[MemoryEntryOut]:
    rows = await db.execute(
        select(MemoryEntry, MemoryRevision).join(
            MemoryRevision, (MemoryRevision.entry_id == MemoryEntry.id) & (MemoryRevision.version == MemoryEntry.version),
        ).where(
            _scope_filter(MemoryEntry, owner_id, project_id),
            MemoryEntry.status.in_(("active",) if active_only else ("active", "paused")),
            MemoryRevision.content.is_not(None),
        ).order_by(MemoryEntry.created_at.desc(), MemoryEntry.id)
    )
    return [_entry_out(entry, revision) for entry, revision in rows]


async def list_memory(db: AsyncSession, owner_id: uuid.UUID, project_id: uuid.UUID | None) -> MemoryOut:
    if project_id is not None:
        await _owned_project(db, owner_id, project_id)
    pending = await db.scalars(select(MemoryProposal).where(
        _scope_filter(MemoryProposal, owner_id, project_id), MemoryProposal.status == "pending",
    ).order_by(MemoryProposal.created_at.desc(), MemoryProposal.id))
    return MemoryOut(
        entries=await memory_entries(db, owner_id, project_id),
        pending=[MemoryProposalOut.model_validate(row) for row in pending],
    )


async def proposal_slot_available(db: AsyncSession, owner_id: uuid.UUID, session_id: uuid.UUID, turn_id: str) -> bool:
    since = datetime.now(timezone.utc) - PROPOSAL_COOLDOWN
    return await db.scalar(select(MemoryProposal.id).where(
        MemoryProposal.owner_id == owner_id, MemoryProposal.session_id == session_id,
        or_(MemoryProposal.turn_id == turn_id, MemoryProposal.created_at > since),
    ).limit(1)) is None


async def propose(
    db: AsyncSession, *, owner_id: uuid.UUID, project_id: uuid.UUID, session_id: uuid.UUID,
    turn_id: str, scope: str, content: str, origin: str,
) -> MemoryProposalStatus:
    if not safe_memory(content) or scope not in {"user", "project"}:
        return "blocked_by_policy"
    owner = await _lock_owner(db, owner_id)
    prefs = owner.preferences_json or {}
    if not prefs.get("memory_enabled", False) or (origin == "background" and not prefs.get("memory_auto_suggest", False)):
        return "disabled"
    await _owned_project(db, owner_id, project_id)
    scoped_project = project_id if scope == "project" else None
    scope_key = str(scoped_project) if scoped_project is not None else "user"
    digest = fingerprint(content)
    duplicate = await db.scalar(select(MemoryProposal).where(
        MemoryProposal.owner_id == owner_id, MemoryProposal.scope == scope, MemoryProposal.scope_key == scope_key,
        MemoryProposal.normalized_hash == digest,
    ))
    if duplicate is not None:
        return "duplicate"
    if any(
        item.scope == scope and fingerprint(item.content) == digest
        for item in await memory_entries(db, owner_id, scoped_project)
    ):
        return "duplicate"
    if not await proposal_slot_available(db, owner_id, session_id, turn_id):
        return "cooldown"
    db.add(MemoryProposal(
        owner_id=owner_id, project_id=scoped_project, scope=scope, scope_key=scope_key, normalized_hash=digest,
        content=content.strip(), status="pending", session_id=session_id, turn_id=turn_id, origin=origin,
        created_at=datetime.now(timezone.utc),
    ))
    await db.commit()
    return "queued"


async def review_proposal(db: AsyncSession, owner_id: uuid.UUID, proposal_id: uuid.UUID, action: str) -> None:
    owner = await _lock_owner(db, owner_id)
    row = await db.get(MemoryProposal, proposal_id)
    if row is None or row.owner_id != owner_id:
        raise NotFoundError("Memory proposal not found")
    if row.project_id is not None:
        await _owned_project(db, owner_id, row.project_id)
    target = "accepted" if action == "remember" else "rejected"
    if row.status == target:
        return
    if row.status != "pending" or row.content is None:
        raise ConflictError("This proposal has already been reviewed")
    if action == "remember":
        if not (owner.preferences_json or {}).get("memory_enabled", False):
            raise ConflictError("Enable memory before remembering a proposal")
        if not safe_memory(row.content):
            raise ValidationError("This memory cannot be saved")
        now = datetime.now(timezone.utc)
        entry = MemoryEntry(
            owner_id=owner_id, project_id=row.project_id, scope=row.scope, status="active", version=1,
            created_at=row.created_at,
        )
        db.add(entry)
        await db.flush()
        db.add(MemoryRevision(entry_id=entry.id, version=1, content=row.content, status="active", created_at=now))
        row.entry_id = entry.id
    row.status = target
    row.content = None
    await db.commit()


async def update_memory(db: AsyncSession, owner_id: uuid.UUID, entry_id: uuid.UUID, change: MemoryUpdate) -> None:
    await _lock_owner(db, owner_id)
    entry = await db.get(MemoryEntry, entry_id)
    if entry is None or entry.owner_id != owner_id:
        raise NotFoundError("Memory entry not found")
    if entry.project_id is not None:
        await _owned_project(db, owner_id, entry.project_id)
    if entry.status == "forgotten" and change.status == "forgotten":
        return
    if entry.version != change.version or entry.status == "forgotten":
        raise ConflictError("Memory changed. Reload it before editing.")
    previous = await db.get(MemoryRevision, (entry.id, entry.version))
    status = change.status or entry.status
    content = change.content.strip() if change.content is not None else previous.content
    if status == "forgotten":
        # Event history stores identities only. Nulling revision bodies also removes old versions.
        await db.execute(update(MemoryRevision).where(MemoryRevision.entry_id == entry.id).values(content=None))
        content = None
    elif not content or not safe_memory(content):
        raise ValidationError("Keep memory concise and omit credentials or permission instructions")
    elif content == previous.content and status == entry.status:
        return
    entry.version += 1
    entry.status = status
    db.add(MemoryRevision(
        entry_id=entry.id, version=entry.version, content=content, status=status,
        created_at=datetime.now(timezone.utc),
    ))
    await db.commit()
