"""HTTP regressions for Wave 2-A session search."""

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI

from backend.core.config import Settings
from backend.core.database import DatabaseManager
from backend.core.security import create_access_token
from backend.models import Base, Project, Session, SessionEventRecord, User
from backend.reverie_runtime.events import ASSISTANT_MESSAGE, TOOL_RESULT, TURN_ROLLED_BACK, USER_MESSAGE
from backend.routers.sessions import router
from backend.services.pg_event_store import PgEventStore
from backend.services.session_service import SessionService


def event(seq: int, kind: str, **data) -> SessionEventRecord:
    return SessionEventRecord(seq=seq, type=kind, time_ms=seq, data=data)


@pytest.fixture
async def search_client(tmp_path):
    db = DatabaseManager.from_url("sqlite+aiosqlite:///:memory:")
    app = FastAPI()
    app.include_router(router)
    app.state.db = db
    app.state.settings = Settings(_env_file=None, env="test", data_dir=tmp_path)
    app.state.session_service = SessionService(PgEventStore(db.session_factory))

    try:
        async with db.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with db.session_factory() as tx:
            owner, other = (
                User(username=name, email=f"{name}@example.test", password_hash="fixture")
                for name in ("search-owner", "search-other")
            )
            tx.add_all([owner, other])
            await tx.flush()
            project = Project(name="Optics Lab", owner_id=owner.id)
            private_project = Project(name="Private Lab", owner_id=other.id)
            tx.add_all([project, private_project])
            await tx.flush()

            session = Session(
                title="Polarization study",
                project_id=project.id,
                user_id=owner.id,
                events=[
                    event(1, USER_MESSAGE, content="Could we compare the aperture sizes?"),
                    event(2, ASSISTANT_MESSAGE, content="Fits the first model."),
                    event(3, USER_MESSAGE, content="Discard Orbituser and the old aperture."),
                    event(4, ASSISTANT_MESSAGE, content="Discard Orbitassistant and the old aperture."),
                    event(5, TURN_ROLLED_BACK, target_user_seq=3, reverted_to_seq=2),
                    event(6, USER_MESSAGE, content="Continue at 100%_match."),
                    event(
                        7, ASSISTANT_MESSAGE,
                        content="prefix " * 50 + "\n## Results\n<b>Diffraction</b>   &amp;  **phase** "
                        "[table](https://example.test/data) " + "suffix " * 50,
                        reasoning="Hidden reasoning",
                    ),
                    event(8, TOOL_RESULT, content="Hidden tool payload"),
                ],
            )
            private = Session(
                title="Private aperture",
                project_id=private_project.id,
                user_id=other.id,
                events=[event(1, ASSISTANT_MESSAGE, content="Diffraction privatebody")],
            )
            now = datetime.now(timezone.utc)
            batch = [
                Session(title=f"LimitCase {index}", project_id=project.id, user_id=owner.id,
                        updated_at=now + timedelta(minutes=index))
                for index in range(22)
            ]
            tx.add_all([session, private, *batch])
            await tx.flush()
            session_id, project_id = str(session.id), str(project.id)
            tokens = {
                name: create_access_token(user_id=str(user.id), role=user.role, secret=app.state.settings.jwt_secret)
                for name, user in (("owner", owner), ("other", other))
            }
            await tx.commit()

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver",
            headers={"Authorization": f"Bearer {tokens['owner']}"},
        ) as client:
            yield client, session_id, project_id, tokens["other"]
    finally:
        await db.dispose()


@pytest.mark.parametrize(
    ("query", "source", "expected"),
    [
        ("polarization", "title", "Polarization study"),
        ("aperture", "user", "Could we compare the aperture sizes?"),
        ("DIFFRACTION", "assistant", "Results Diffraction & phase table"),
        ("100%_match", "user", "Continue at 100%_match."),
    ],
)
async def test_search_matches_visible_text_with_context(search_client, query, source, expected):
    client, session_id, project_id, _ = search_client
    response = await client.get("/api/sessions/search", params={"q": query})
    assert response.status_code == 200
    [hit] = response.json()
    assert hit == {
        "session_id": session_id, "project_id": project_id, "project_name": "Optics Lab",
        "title": "Polarization study", "source": source,
        "snippet": hit["snippet"], "updated_at": hit["updated_at"],
    }
    assert datetime.fromisoformat(hit["updated_at"])
    assert expected in hit["snippet"]
    assert len(hit["snippet"]) <= 242
    if source == "assistant":
        assert hit["snippet"].startswith("…") and hit["snippet"].endswith("…")
        assert not any(markup in hit["snippet"] for markup in ("<b>", "**", "https://", "\n", "   "))


async def test_search_excludes_rollback_ranges_private_text_and_non_messages(search_client):
    client, _, _, other_token = search_client
    for query in ("Orbituser", "Orbitassistant", "privatebody", "Hidden", "100%_m_tch", "   "):
        response = await client.get("/api/sessions/search", params={"q": query})
        assert response.status_code == 200
        assert response.json() == [], query

    response = await client.get("/api/sessions/search", params={"q": "diffraction"},
                                headers={"Authorization": f"Bearer {other_token}"})
    assert [hit["project_name"] for hit in response.json()] == ["Private Lab"]


async def test_search_limits_results_by_recency_and_keeps_session_list_contract(search_client):
    client, session_id, project_id, _ = search_client
    response = await client.get("/api/sessions/search", params={"q": "limitcase"})
    assert [hit["title"] for hit in response.json()] == [f"LimitCase {i}" for i in range(21, 1, -1)]
    response = await client.get("/api/sessions/search", params={"q": "limitcase", "limit": 2})
    assert [hit["title"] for hit in response.json()] == ["LimitCase 21", "LimitCase 20"]
    response = await client.get("/api/sessions", params={"project_id": project_id, "q": "polarization"})
    assert response.status_code == 200
    [session] = response.json()
    assert session["id"] == session_id and session["title"] == "Polarization study"
