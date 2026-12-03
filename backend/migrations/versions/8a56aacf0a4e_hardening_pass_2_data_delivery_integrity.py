"""hardening_pass_2_data_delivery_integrity

Revision ID: 8a56aacf0a4e
Revises: a70def5a1ae9
Create Date: 2026-12-03 05:59:49.917777

"""
from datetime import UTC, date, datetime
from typing import Sequence, Union
from zoneinfo import ZoneInfo

from alembic import op
import sqlalchemy as sa
import sqlmodel


# revision identifiers, used by Alembic.
revision: str = '8a56aacf0a4e'
down_revision: Union[str, Sequence[str], None] = 'a70def5a1ae9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _reconcile_duplicate_connected_accounts(bind: sa.Connection) -> None:
    """Merge duplicate ConnectedAccount rows sharing (platform, external_account_id)."""
    accounts_t = sa.table(
        'connected_accounts',
        sa.column('id', sa.Integer()),
        sa.column('platform', sa.String()),
        sa.column('external_account_id', sa.String()),
        sa.column('status', sa.String()),
        sa.column('sync_cursor', sa.String()),
        sa.column('last_synced_at', sa.DateTime()),
    )
    events_t = sa.table(
        'unified_events',
        sa.column('id', sa.Integer()),
        sa.column('account_id', sa.Integer()),
        sa.column('external_id', sa.String()),
        sa.column('notified_user', sa.Boolean()),
        sa.column('is_read', sa.Boolean()),
        sa.column('action_required', sa.Boolean()),
    )
    jobs_t = sa.table(
        'job_listings',
        sa.column('id', sa.Integer()),
        sa.column('source_event_id', sa.Integer()),
    )

    rows = bind.execute(
        sa.select(
            accounts_t.c.id,
            accounts_t.c.platform,
            accounts_t.c.external_account_id,
            accounts_t.c.status,
            accounts_t.c.sync_cursor,
            accounts_t.c.last_synced_at,
        ).order_by(accounts_t.c.id.asc())
    ).mappings().all()

    grouped: dict[tuple[str, str], list[dict[str, object]]] = {}
    for row in rows:
        key = (str(row['platform']), str(row['external_account_id']))
        grouped.setdefault(key, []).append(dict(row))

    for group in grouped.values():
        if len(group) <= 1:
            continue

        survivor = min(
            group,
            key=lambda r: (0 if r['status'] == 'active' else 1, int(r['id'])),  # type: ignore[arg-type]
        )
        survivor_id = int(survivor['id'])  # type: ignore[arg-type]

        merged_cursor = survivor.get('sync_cursor')
        sync_times = [r['last_synced_at'] for r in group if r.get('last_synced_at') is not None]
        latest_sync = max(sync_times) if sync_times else None
        for r in group:
            if merged_cursor is None and r.get('sync_cursor') is not None:
                merged_cursor = r['sync_cursor']

        if merged_cursor != survivor.get('sync_cursor') or latest_sync != survivor.get('last_synced_at'):
            bind.execute(
                accounts_t.update()
                .where(accounts_t.c.id == survivor_id)
                .values(sync_cursor=merged_cursor, last_synced_at=latest_sync)
            )

        for dup in group:
            dup_id = int(dup['id'])  # type: ignore[arg-type]
            if dup_id == survivor_id:
                continue

            dup_events = bind.execute(
                sa.select(
                    events_t.c.id,
                    events_t.c.external_id,
                    events_t.c.notified_user,
                    events_t.c.is_read,
                    events_t.c.action_required,
                ).where(events_t.c.account_id == dup_id)
            ).mappings().all()

            for dup_ev in dup_events:
                dup_ev_id = int(dup_ev['id'])
                surv_ev = bind.execute(
                    sa.select(
                        events_t.c.id,
                        events_t.c.notified_user,
                        events_t.c.is_read,
                        events_t.c.action_required,
                    ).where(
                        events_t.c.account_id == survivor_id,
                        events_t.c.external_id == dup_ev['external_id'],
                    )
                ).mappings().first()

                if surv_ev is not None:
                    surv_ev_id = int(surv_ev['id'])
                    bind.execute(
                        events_t.update()
                        .where(events_t.c.id == surv_ev_id)
                        .values(
                            is_read=bool(surv_ev['is_read'] or dup_ev['is_read']),
                            notified_user=bool(surv_ev['notified_user'] or dup_ev['notified_user']),
                            action_required=bool(
                                surv_ev['action_required'] or dup_ev['action_required']
                            ),
                        )
                    )
                    bind.execute(
                        jobs_t.update()
                        .where(jobs_t.c.source_event_id == dup_ev_id)
                        .values(source_event_id=surv_ev_id)
                    )
                    bind.execute(events_t.delete().where(events_t.c.id == dup_ev_id))
                else:
                    bind.execute(
                        events_t.update()
                        .where(events_t.c.id == dup_ev_id)
                        .values(account_id=survivor_id)
                    )

            bind.execute(accounts_t.delete().where(accounts_t.c.id == dup_id))


def _coerce_utc(raw_dt: object) -> datetime:
    if isinstance(raw_dt, str):
        parsed = datetime.fromisoformat(raw_dt)
    elif isinstance(raw_dt, datetime):
        parsed = raw_dt
    else:
        raise TypeError(f"Unsupported datetime value: {raw_dt!r}")
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _backfill_legacy_occurrence_dates(bind: sa.Connection) -> None:
    """Infer Asia/Dhaka occurrence_date for legacy template-backed schedule_blocks."""
    dhaka_tz = ZoneInfo('Asia/Dhaka')
    blocks_t = sa.table(
        'schedule_blocks',
        sa.column('id', sa.Integer()),
        sa.column('routine_template_id', sa.Integer()),
        sa.column('occurrence_date', sa.Date()),
        sa.column('scheduled_start', sa.DateTime()),
    )
    adj_t = sa.table(
        'schedule_adjustments',
        sa.column('id', sa.Integer()),
        sa.column('schedule_block_id', sa.Integer()),
        sa.column('old_start', sa.DateTime()),
        sa.column('created_at', sa.DateTime()),
    )

    adj_rows = bind.execute(
        sa.select(adj_t.c.schedule_block_id, adj_t.c.old_start)
        .order_by(adj_t.c.created_at.asc(), adj_t.c.id.asc())
    ).mappings().all()
    earliest_old_start: dict[int, object] = {}
    for adj in adj_rows:
        bid = int(adj['schedule_block_id'])
        if bid not in earliest_old_start:
            earliest_old_start[bid] = adj['old_start']

    block_rows = bind.execute(
        sa.select(
            blocks_t.c.id,
            blocks_t.c.routine_template_id,
            blocks_t.c.occurrence_date,
            blocks_t.c.scheduled_start,
        )
        .where(blocks_t.c.routine_template_id.is_not(None))
        .order_by(blocks_t.c.id.asc())
    ).mappings().all()

    used_pairs: set[tuple[int, date]] = set()
    for row in block_rows:
        if row['occurrence_date'] is not None:
            occ = row['occurrence_date']
            if isinstance(occ, str):
                occ = date.fromisoformat(occ)
            used_pairs.add((int(row['routine_template_id']), occ))

    for row in block_rows:
        if row['occurrence_date'] is not None:
            continue
        block_id = int(row['id'])
        tmpl_id = int(row['routine_template_id'])
        raw_origin = earliest_old_start.get(block_id, row['scheduled_start'])
        inferred_date = _coerce_utc(raw_origin).astimezone(dhaka_tz).date()
        if (tmpl_id, inferred_date) in used_pairs:
            continue
        bind.execute(
            blocks_t.update()
            .where(blocks_t.c.id == block_id)
            .values(occurrence_date=inferred_date)
        )
        used_pairs.add((tmpl_id, inferred_date))


def upgrade() -> None:
    """Upgrade schema."""
    bind = op.get_bind()

    with op.batch_alter_table('connected_accounts', schema=None) as batch_op:
        batch_op.add_column(sa.Column('sync_cursor', sqlmodel.sql.sqltypes.AutoString(length=500), nullable=True))

    _reconcile_duplicate_connected_accounts(bind)

    with op.batch_alter_table('connected_accounts', schema=None) as batch_op:
        batch_op.create_unique_constraint('uq_connected_accounts_platform_external', ['platform', 'external_account_id'])

    with op.batch_alter_table('schedule_blocks', schema=None) as batch_op:
        batch_op.add_column(sa.Column('occurrence_date', sa.Date(), nullable=True))
        batch_op.create_index(batch_op.f('ix_schedule_blocks_occurrence_date'), ['occurrence_date'], unique=False)

    _backfill_legacy_occurrence_dates(bind)

    with op.batch_alter_table('schedule_blocks', schema=None) as batch_op:
        batch_op.create_unique_constraint('uq_schedule_blocks_template_occurrence_date', ['routine_template_id', 'occurrence_date'])

    with op.batch_alter_table('unified_events', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                'notification_status',
                sqlmodel.sql.sqltypes.AutoString(length=30),
                nullable=False,
                server_default=sa.text("'not_required'"),
            )
        )
        batch_op.add_column(
            sa.Column(
                'notification_attempts',
                sa.Integer(),
                nullable=False,
                server_default=sa.text("0"),
            )
        )
        batch_op.add_column(sa.Column('notification_error', sqlmodel.sql.sqltypes.AutoString(length=500), nullable=True))
        batch_op.add_column(sa.Column('last_notification_attempt_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True))
        batch_op.create_index(batch_op.f('ix_unified_events_notification_status'), ['notification_status'], unique=False)

    unified_events = sa.table(
        'unified_events',
        sa.column('notified_user', sa.Boolean()),
        sa.column('notification_status', sa.String()),
        sa.column('notification_attempts', sa.Integer()),
    )
    op.execute(
        unified_events.update()
        .where(unified_events.c.notified_user.is_(True))
        .values(notification_status='delivered', notification_attempts=1)
    )

    # ### end Alembic commands ###


def downgrade() -> None:
    """Downgrade schema."""
    # ### commands auto generated by Alembic - please adjust! ###
    with op.batch_alter_table('unified_events', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_unified_events_notification_status'))
        batch_op.drop_column('last_notification_attempt_at')
        batch_op.drop_column('notification_error')
        batch_op.drop_column('notification_attempts')
        batch_op.drop_column('notification_status')

    with op.batch_alter_table('schedule_blocks', schema=None) as batch_op:
        batch_op.drop_constraint('uq_schedule_blocks_template_occurrence_date', type_='unique')
        batch_op.drop_index(batch_op.f('ix_schedule_blocks_occurrence_date'))
        batch_op.drop_column('occurrence_date')

    with op.batch_alter_table('connected_accounts', schema=None) as batch_op:
        batch_op.drop_constraint('uq_connected_accounts_platform_external', type_='unique')
        batch_op.drop_column('sync_cursor')

    # ### end Alembic commands ###
