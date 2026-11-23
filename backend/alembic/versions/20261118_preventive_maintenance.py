"""Add preventive maintenance plans, scheduling, checklists, and work orders

Revision ID: 20261118_preventive_maintenance
Revises: 20261112_company_ref_number
Create Date: 2026-11-18 10:30:00
"""

from uuid import uuid4
from alembic import op
import sqlalchemy as sa


revision = '20261118_preventive_maintenance'
down_revision = '20261112_company_ref_number'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Create preventive_maintenance_plans table
    op.create_table(
        'preventive_maintenance_plans',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('company_id', sa.Uuid(), sa.ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('plan_reference', sa.String(length=32), nullable=False),
        sa.Column('title', sa.String(length=200), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('maintenance_type', sa.String(length=32), nullable=False, server_default='preventive_service'),
        sa.Column('recurrence_type', sa.String(length=32), nullable=False),
        sa.Column('interval_days', sa.Integer(), nullable=True),
        sa.Column('priority', sa.String(length=16), nullable=False, server_default='normal'),
        sa.Column('estimated_duration_minutes', sa.Integer(), nullable=True),
        sa.Column('effective_start_date', sa.Date(), nullable=False),
        sa.Column('effective_end_date', sa.Date(), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='active'),
        sa.Column('default_assignee_id', sa.Uuid(), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('created_by_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("status IN ('active', 'inactive', 'archived')", name='ck_pm_plans_status'),
        sa.CheckConstraint(
            "recurrence_type IN ('daily', 'weekly', 'monthly', 'quarterly', 'semi_annually', 'yearly', 'custom')",
            name='ck_pm_plans_recurrence',
        ),
        sa.CheckConstraint("priority IN ('low', 'normal', 'high', 'urgent')", name='ck_pm_plans_priority'),
        sa.CheckConstraint(
            'effective_end_date IS NULL OR effective_end_date >= effective_start_date',
            name='ck_pm_plans_effective_dates',
        ),
        sa.CheckConstraint(
            "recurrence_type != 'custom' OR (interval_days IS NOT NULL AND interval_days > 0)",
            name='ck_pm_plans_interval_days',
        ),
        sa.CheckConstraint(
            'estimated_duration_minutes IS NULL OR estimated_duration_minutes > 0',
            name='ck_pm_plans_duration',
        ),
        sa.UniqueConstraint('company_id', 'plan_reference', name='uq_pm_plans_company_ref'),
        sa.UniqueConstraint('company_id', 'id', name='uq_pm_plans_company_id'),
    )
    op.create_index('ix_pm_plans_company_status', 'preventive_maintenance_plans', ['company_id', 'status'])

    # 2. Create preventive_plan_assets junction table
    op.create_table(
        'preventive_plan_assets',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('company_id', sa.Uuid(), sa.ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('plan_id', sa.Uuid(), nullable=False),
        sa.Column('asset_id', sa.Uuid(), nullable=False),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ['company_id', 'plan_id'],
            ['preventive_maintenance_plans.company_id', 'preventive_maintenance_plans.id'],
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='CASCADE',
        ),
        sa.UniqueConstraint('company_id', 'plan_id', 'asset_id', name='uq_pm_plan_assets'),
    )
    op.create_index('ix_pm_plan_assets_plan', 'preventive_plan_assets', ['company_id', 'plan_id'])
    op.create_index('ix_pm_plan_assets_asset', 'preventive_plan_assets', ['company_id', 'asset_id'])

    # 3. Create preventive_plan_checklists template table
    op.create_table(
        'preventive_plan_checklists',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('company_id', sa.Uuid(), sa.ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('plan_id', sa.Uuid(), nullable=False),
        sa.Column('item_description', sa.String(length=500), nullable=False),
        sa.Column('response_type', sa.String(length=32), nullable=False, server_default='pass_fail'),
        sa.Column('is_critical', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('display_order', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "response_type IN ('pass_fail', 'completed', 'numeric', 'text')",
            name='ck_pm_plan_checklist_type',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'plan_id'],
            ['preventive_maintenance_plans.company_id', 'preventive_maintenance_plans.id'],
            ondelete='CASCADE',
        ),
        sa.UniqueConstraint('company_id', 'id', name='uq_pm_plan_checklists_company_id'),
    )
    op.create_index('ix_pm_plan_checklists_plan', 'preventive_plan_checklists', ['company_id', 'plan_id', 'display_order'])

    # 4. Create preventive_maintenance_schedules occurrence table
    op.create_table(
        'preventive_maintenance_schedules',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('company_id', sa.Uuid(), sa.ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('plan_id', sa.Uuid(), nullable=False),
        sa.Column('asset_id', sa.Uuid(), nullable=False),
        sa.Column('scheduled_date', sa.Date(), nullable=False),
        sa.Column('due_date', sa.Date(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='scheduled'),
        sa.Column('work_order_id', sa.Uuid(), nullable=True),
        sa.Column('generated_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "status IN ('scheduled', 'generated', 'skipped', 'completed')",
            name='ck_pm_schedules_status',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'plan_id'],
            ['preventive_maintenance_plans.company_id', 'preventive_maintenance_plans.id'],
            ondelete='CASCADE',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='CASCADE',
        ),
        sa.UniqueConstraint('company_id', 'plan_id', 'asset_id', 'scheduled_date', name='uq_pm_schedule_occurrence'),
        sa.UniqueConstraint('company_id', 'id', name='uq_pm_schedules_company_id'),
    )
    op.create_index('ix_pm_schedules_date', 'preventive_maintenance_schedules', ['company_id', 'scheduled_date'])
    op.create_index('ix_pm_schedules_status', 'preventive_maintenance_schedules', ['company_id', 'status'])

    # 5. Extend maintenance_requests table with work order fields
    op.add_column('maintenance_requests', sa.Column('work_order_number', sa.String(length=32), nullable=True))
    op.add_column('maintenance_requests', sa.Column('origin', sa.String(length=16), nullable=False, server_default='corrective'))
    op.add_column('maintenance_requests', sa.Column('preventive_plan_id', sa.Uuid(), nullable=True))
    op.add_column('maintenance_requests', sa.Column('schedule_occurrence_id', sa.Uuid(), nullable=True))

    op.create_check_constraint(
        'ck_maintenance_requests_origin',
        'maintenance_requests',
        "origin IN ('corrective', 'preventive')",
    )
    op.create_foreign_key(
        'fk_maintenance_requests_plan',
        'maintenance_requests',
        'preventive_maintenance_plans',
        ['preventive_plan_id'],
        ['id'],
        ondelete='SET NULL',
    )
    op.create_foreign_key(
        'fk_maintenance_requests_schedule',
        'maintenance_requests',
        'preventive_maintenance_schedules',
        ['schedule_occurrence_id'],
        ['id'],
        ondelete='SET NULL',
    )
    op.create_unique_constraint(
        'uq_maintenance_requests_work_order_number',
        'maintenance_requests',
        ['company_id', 'work_order_number'],
    )
    op.create_index('ix_maintenance_requests_plan', 'maintenance_requests', ['company_id', 'preventive_plan_id'])
    op.create_index(
        'uq_maint_requests_schedule_occurrence',
        'maintenance_requests',
        ['company_id', 'schedule_occurrence_id'],
        unique=True,
        postgresql_where=sa.text('schedule_occurrence_id IS NOT NULL'),
    )

    # 6. Create maintenance_checklist_items operational table
    op.create_table(
        'maintenance_checklist_items',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('company_id', sa.Uuid(), sa.ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('work_order_id', sa.Uuid(), nullable=False),
        sa.Column('template_item_id', sa.Uuid(), nullable=True),
        sa.Column('item_description', sa.String(length=500), nullable=False),
        sa.Column('response_type', sa.String(length=32), nullable=False, server_default='pass_fail'),
        sa.Column('is_critical', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('display_order', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('response_value', sa.String(length=255), nullable=True),
        sa.Column('remarks', sa.Text(), nullable=True),
        sa.Column('is_completed', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('completed_by_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('completed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "response_type IN ('pass_fail', 'completed', 'numeric', 'text')",
            name='ck_maint_checklist_resp_type',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'work_order_id'],
            ['maintenance_requests.company_id', 'maintenance_requests.id'],
            ondelete='CASCADE',
        ),
        sa.UniqueConstraint('company_id', 'id', name='uq_maint_checklist_items_company_id'),
    )
    op.create_index('ix_maint_checklists_wo', 'maintenance_checklist_items', ['company_id', 'work_order_id', 'display_order'])


def downgrade() -> None:
    op.drop_table('maintenance_checklist_items')
    op.drop_index('uq_maint_requests_schedule_occurrence', table_name='maintenance_requests')
    op.drop_constraint('uq_maintenance_requests_work_order_number', 'maintenance_requests', type_='unique')
    op.drop_constraint('fk_maintenance_requests_schedule', 'maintenance_requests', type_='foreignkey')
    op.drop_constraint('fk_maintenance_requests_plan', 'maintenance_requests', type_='foreignkey')
    op.drop_constraint('ck_maintenance_requests_origin', 'maintenance_requests', type_='check')
    op.drop_index('ix_maintenance_requests_plan', table_name='maintenance_requests')
    op.drop_column('maintenance_requests', 'schedule_occurrence_id')
    op.drop_column('maintenance_requests', 'preventive_plan_id')
    op.drop_column('maintenance_requests', 'origin')
    op.drop_column('maintenance_requests', 'work_order_number')

    op.drop_table('preventive_maintenance_schedules')
    op.drop_table('preventive_plan_checklists')
    op.drop_table('preventive_plan_assets')
    op.drop_table('preventive_maintenance_plans')
