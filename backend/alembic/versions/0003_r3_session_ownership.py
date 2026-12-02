"""Persist delegated execution ownership and restore legacy approval inheritance."""

from alembic import context, op
from sqlalchemy import BigInteger, Column, String, case, column, exists, inspect, select, table

from backend.models.types import GUID, JSONBType

revision = "0003_r3_session_ownership"
down_revision = "0002_b1_1_schema"
branch_labels = None
depends_on = None

_OWNERSHIP = (
    ("parent_turn_id", String(64)),
    ("parent_lease_epoch", BigInteger()),
    ("parent_lease_token", String(64)),
)


def upgrade() -> None:
    offline = context.is_offline_mode()
    columns = {} if offline else {
        col["name"]: col for col in inspect(op.get_bind()).get_columns("sessions")
    }
    old_mode = columns.get("approval_mode")
    if offline or (old_mode and (not old_mode["nullable"] or old_mode["default"] is not None)):
        sessions = table("sessions", column("id", GUID()), column("approval_mode", String(24)))
        events = table(
            "session_events", column("session_id", GUID()), column("type", String()),
            column("data", JSONBType),
        )
        # Creation snapshots identify sessions created with an explicit session policy.
        # For ambiguous auto_edit rows, recover the original project/user inheritance.
        has_policy_snapshot = exists(select(1).where(
            events.c.session_id == sessions.c.id, events.c.type == "session/start",
            events.c.data["session"]["approval_mode"].as_string().in_(
                ("confirm_mutations", "auto_edit", "auto_all"),
            ),
        ))
        if op.get_context().dialect.name == "sqlite":
            # A batch table rebuild would trigger the session foreign-key cascades.
            previous_mode = column("approval_mode_before_r3", String(24))
            op.alter_column("sessions", "approval_mode", new_column_name=previous_mode.name)
            op.add_column("sessions", Column("approval_mode", String(24)))
            op.execute(sessions.update().values(approval_mode=case(
                (previous_mode == "auto_edit", case((has_policy_snapshot, previous_mode))),
                else_=previous_mode,
            )))
            op.drop_column("sessions", previous_mode.name)
        else:
            op.alter_column("sessions", "approval_mode", existing_type=String(24), nullable=True, server_default=None)
            op.execute(sessions.update().where(
                sessions.c.approval_mode == "auto_edit", ~has_policy_snapshot,
            ).values(approval_mode=None))

    for name, type_ in _OWNERSHIP:
        if name not in columns:
            op.add_column("sessions", Column(name, type_))


def downgrade() -> None:
    for name, _ in reversed(_OWNERSHIP):
        op.drop_column("sessions", name)
