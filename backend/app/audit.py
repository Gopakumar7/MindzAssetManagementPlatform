from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
import json
import logging
import time
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from app.core.config import Settings, settings
from app.core.security_metrics import security_metrics

logger = logging.getLogger(__name__)
audit_stream_logger = logging.getLogger('mindzen.audit')

_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    'password',
    'passwd',
    'secret',
    'token',
    'csrf',
    'cookie',
    'authorization',
    'api_key',
    'apikey',
    'private_key',
    'access_key',
)

from app.models import (
    Asset,
    AssetAssignment,
    AssetBook,
    AssetCategory,
    AssetDepartmentUsage,
    AssetHistory,
    AssetNumberRule,
    AssetServiceContract,
    AuditEvent,
    Company,
    CompanyMembership,
    CostCenter,
    CurrencyRegistry,
    Department,
    GoodsReceipt,
    GoodsReceiptLine,
    Location,
    LocalizationPack,
    MaintenanceRequest,
    PurchaseOrder,
    PurchaseOrderLine,
    Role,
    Site,
    Supplier,
    SystemRoleAssignment,
    User,
    UserInvitation,
    VerificationCampaign,
    VerificationDiscrepancy,
    VerificationExpectedAsset,
    VerificationObservation,
    VerificationUnregisteredAsset,
    AssetFinancial,
    AssetFinancialBasisCorrectionApproval,
    AssetDepreciationEntry,
    AssetDisposal,
    AccountingPeriod,
    AssetCategoryFinancialPolicy,
    AssetAlert,
    AssetTransfer,
    CompanyMembershipBookScope,
    CompanyMembershipScope,
    DepreciationRun,
    DepreciationRunItem,
    FinanceIdempotencyKey,
    GoodsReceiptReversal,
    GoodsReturn,
    LegalReopeningAuthorization,
    LegalReopeningAuthorizationItem,
    PasswordResetToken,
    PreventiveMaintenancePlan,
    PreventiveMaintenanceSchedule,
    StagedAssetImport,
)

_AUDITED_FIELDS: dict[type, tuple[str, ...]] = {
    CurrencyRegistry: ('code', 'name', 'minor_unit_scale', 'rounding_mode', 'is_active'),
    LocalizationPack: (
        'code', 'version', 'country_code', 'name', 'default_currency',
        'default_fy_start_month', 'default_accounting_framework',
        'default_proration_mode', 'default_residual_percent', 'is_active',
    ),
    Company: (
        'reference_number', 'code', 'name', 'is_active',
        'fiscal_year_start_month', 'depreciation_proration_mode', 'require_disposal_approval',
        'country_code', 'tax_jurisdiction', 'functional_currency', 'local_reporting_currency',
        'primary_accounting_framework', 'timezone', 'localization_pack_code', 'organization_group_id',
    ),
    Department: ('company_id', 'code', 'name', 'is_active'),
    Site: ('company_id', 'code', 'name', 'country_code', 'region_state', 'timezone', 'is_active'),
    Location: ('company_id', 'site_id', 'code', 'name', 'is_active'),
    CostCenter: ('company_id', 'code', 'name', 'is_active'),
    AssetCategory: ('company_id', 'code', 'name', 'description', 'is_active'),
    AssetNumberRule: ('company_id', 'category_id', 'prefix', 'separator', 'padding'),
    Asset: (
        'company_id', 'category_id', 'asset_number', 'serial_number', 'manufacturer',
        'model', 'acquisition_date', 'acquisition_cost', 'status', 'site_id',
        'location_id', 'responsible_department_id', 'cost_center_id', 'warranty_start',
        'warranty_end', 'goods_receipt_line_id',
    ),
    Supplier: ('company_id', 'code', 'name', 'email', 'phone', 'notes', 'is_active'),
    PurchaseOrder: (
        'company_id', 'supplier_id', 'order_number', 'origin', 'source_system',
        'source_instance_id', 'external_reference', 'status', 'ordered_date',
        'expected_date', 'notes',
    ),
    PurchaseOrderLine: (
        'company_id', 'purchase_order_id', 'category_id', 'description',
        'quantity_ordered', 'unit_cost', 'external_line_id', 'line_number',
    ),
    GoodsReceipt: (
        'company_id', 'purchase_order_id', 'receipt_number', 'received_date',
        'delivery_reference', 'notes',
    ),
    GoodsReceiptLine: (
        'company_id', 'goods_receipt_id', 'purchase_order_id',
        'purchase_order_line_id', 'quantity_received', 'quantity_rejected',
        'discrepancy_notes',
    ),
    AssetServiceContract: (
        'company_id', 'asset_id', 'supplier_id', 'contract_type', 'provider_name',
        'reference_number', 'start_date', 'end_date', 'coverage_description',
        'support_contact', 'status',
    ),
    MaintenanceRequest: (
        'company_id', 'asset_id', 'requester_id', 'assignee_id', 'title',
        'priority', 'status', 'reported_date', 'diagnosis', 'work_performed',
        'resolution_notes', 'completed_date', 'cost',
    ),
    AssetDepartmentUsage: ('company_id', 'asset_id', 'department_id', 'purpose', 'started_at', 'ended_at'),
    AssetHistory: ('company_id', 'asset_id', 'event_type', 'field_name', 'old_value', 'new_value'),
    AssetAssignment: (
        'company_id', 'asset_id', 'recipient_id', 'responsible_department_id', 'location_id',
        'effective_date', 'status', 'notes', 'reference', 'handover_date', 'handover_condition',
        'included_items', 'acknowledgement', 'handover_notes', 'ended_at', 'return_date',
        'return_condition', 'return_notes', 'issue_details', 'next_asset_status', 'transfer_reason',
        'previous_assignment_id',
    ),
    User: ('email', 'is_active'),
    CompanyMembership: ('company_id', 'user_id', 'role_id', 'status'),
    CompanyMembershipScope: ('company_id', 'membership_id', 'site_id'),
    AssetTransfer: (
        'company_id', 'transfer_number', 'asset_id', 'transfer_type', 'status',
        'source_site_id', 'source_location_id', 'source_department_id',
        'destination_site_id', 'destination_location_id', 'destination_department_id',
        'created_by_id', 'approved_by_id', 'dispatched_by_id', 'received_by_id', 'cancelled_by_id',
    ),
    PreventiveMaintenancePlan: (
        'company_id', 'plan_reference', 'title', 'maintenance_type', 'status',
        'recurrence_type', 'interval_days', 'effective_start_date', 'effective_end_date',
    ),
    PreventiveMaintenanceSchedule: (
        'company_id', 'plan_id', 'asset_id', 'scheduled_date', 'status', 'work_order_id',
    ),
    GoodsReceiptReversal: (
        'company_id', 'goods_receipt_id', 'purchase_order_id', 'reversal_reference', 'reason', 'reversed_by_id',
    ),
    GoodsReturn: (
        'company_id', 'return_number', 'original_goods_receipt_id', 'purchase_order_id', 'supplier_id', 'status', 'return_reason',
    ),
    SystemRoleAssignment: ('user_id', 'role_id'),
    Role: ('code', 'name', 'scope'),
    UserInvitation: ('membership_id', 'expires_at', 'accepted_at', 'revoked_at'),
    VerificationCampaign: (
        'company_id', 'campaign_reference', 'name', 'status', 'start_date', 'end_date',
        'started_at', 'completed_at', 'closed_by_id',
    ),
    VerificationExpectedAsset: (
        'company_id', 'campaign_id', 'asset_id', 'expected_site_id', 'expected_location_id',
        'expected_department_id', 'expected_custodian_id', 'expected_condition', 'expected_status',
    ),
    VerificationObservation: (
        'company_id', 'campaign_id', 'expected_asset_id', 'asset_id', 'is_found',
        'actual_site_id', 'actual_location_id', 'actual_department_id', 'actual_custodian_id',
        'observed_condition', 'verification_date', 'verified_by_id', 'remarks',
    ),
    VerificationDiscrepancy: (
        'company_id', 'campaign_id', 'observation_id', 'expected_asset_id', 'asset_id',
        'discrepancy_type', 'status', 'resolution_action', 'resolution_notes', 'resolved_by_id',
        'resolved_at',
    ),
    VerificationUnregisteredAsset: (
        'company_id', 'campaign_id', 'serial_number', 'description', 'category_id',
        'site_id', 'location_id', 'custodian_id', 'observed_condition', 'status',
        'registered_asset_id',
    ),
    CompanyMembershipBookScope: ('company_id', 'membership_id', 'book_id', 'is_active'),
    AssetBook: (
        'company_id', 'book_code', 'name', 'book_type', 'accounting_framework',
        'currency', 'fiscal_year_start_month', 'proration_mode',
        'localization_pack_code', 'is_primary', 'status', 'effective_from', 'effective_to',
    ),
    AssetFinancial: (
        'company_id', 'book_id', 'asset_id', 'capitalised_cost', 'currency',
        'transaction_currency', 'transaction_cost', 'historical_fx_rate',
        'fx_rate_date', 'fx_rate_source',
        'depreciation_method', 'useful_life_months', 'residual_value',
        'depreciation_start_date', 'available_for_use_date', 'commissioning_reference',
        'wdv_annual_rate', 'policy_version_id', 'hfs_depreciation_suspended',
        'hfs_classification_date', 'hfs_suspended_by_id', 'hfs_suspended_at', 'hfs_reason',
        'accumulated_depreciation', 'current_book_value',
        'financial_status',
    ),
    AssetDepreciationEntry: (
        'company_id', 'book_id', 'asset_id', 'accounting_period_id', 'run_id',
        'ledger_sequence', 'entry_type', 'period', 'period_start_date', 'period_end_date',
        'attributed_from_date', 'attributed_to_date',
        'depreciation_amount', 'accumulated_depreciation_after', 'book_value_after',
        'method', 'reverses_entry_id', 'reversal_reason', 'legal_authorization_item_id',
        'posted_by_id',
    ),
    AssetDisposal: (
        'company_id', 'book_id', 'asset_id', 'disposal_date', 'disposal_reason', 'disposal_method',
        'sale_proceeds', 'transaction_currency', 'transaction_proceeds', 'disposal_fx_rate',
        'net_book_value_at_disposal', 'gain_loss', 'notes', 'disposed_by_id',
        'approval_status', 'requested_by_id', 'approved_by_id', 'approved_at',
    ),
    AccountingPeriod: (
        'company_id', 'book_id', 'fiscal_year_label', 'period', 'period_type',
        'start_date', 'end_date', 'status', 'closed_by_id', 'closed_at',
        'reopened_by_id', 'reopened_at', 'reopen_reason',
        'hard_lock_requested_by_id', 'hard_lock_approved_by_id', 'hard_locked_at',
        'hard_lock_reason', 'audit_issue_reference',
    ),
    AssetCategoryFinancialPolicy: (
        'company_id', 'book_id', 'category_id', 'version_number', 'effective_from',
        'effective_to', 'status', 'is_fixed_asset_class', 'depreciation_method',
        'useful_life_months', 'residual_value_percent', 'capitalization_threshold',
        'wdv_annual_rate', 'asset_gl_code', 'accum_depr_gl_code', 'depr_expense_gl_code',
        'created_by_id', 'approved_by_id', 'approved_at', 'change_reason',
    ),
    DepreciationRun: (
        'company_id', 'book_id', 'accounting_period_id', 'period', 'run_number', 'status',
        'currency', 'total_assets_evaluated', 'eligible_count', 'posted_count',
        'skipped_count', 'error_count', 'total_depreciation_amount',
        'created_by_id', 'approved_by_id', 'approved_at', 'posted_by_id', 'posted_at',
        'exception_acknowledged_by_id', 'exception_acknowledged_at', 'exception_acknowledgement_reason',
        'failure_reason',
    ),
    DepreciationRunItem: (
        'company_id', 'book_id', 'run_id', 'asset_id', 'asset_financial_id', 'status',
        'skip_or_error_reason', 'depreciation_method', 'opening_book_value',
        'depreciation_amount', 'catch_up_amount', 'accumulated_depreciation_after',
        'closing_book_value', 'terminal_true_up_review_required', 'posted_entry_id', 'catch_up_entry_id',
    ),
    FinanceIdempotencyKey: (
        'company_id', 'book_id', 'operation', 'idempotency_key', 'request_payload_hash',
        'resource_id', 'response_status', 'created_by_id',
    ),
    LegalReopeningAuthorization: (
        'company_id', 'book_id', 'statutory_section', 'tribunal_or_court_name',
        'order_reference_number', 'order_date', 'board_resolution_reference',
        'statutory_auditor_acknowledgement_ref', 'lookback_fy_count',
        'requested_by_id', 'approved_by_id', 'approved_at', 'expires_at', 'status', 'consumed_at', 'execution_fy',
    ),
    LegalReopeningAuthorizationItem: (
        'authorization_id', 'company_id', 'book_id', 'asset_id', 'accounting_period_id',
        'delta_amount', 'consumed_at',
    ),
    AssetFinancialBasisCorrectionApproval: (
        'company_id', 'book_id', 'asset_id', 'asset_financial_id',
        'requested_by_id', 'approved_by_id', 'approved_at', 'correction_reason',
        'target_capitalised_cost', 'target_residual_value', 'target_useful_life_months',
        'target_depreciation_method', 'target_available_for_use_date', 'target_wdv_annual_rate',
        'target_transaction_currency', 'target_transaction_cost', 'target_historical_fx_rate',
        'target_fx_rate_date', 'target_fx_rate_source',
        'status', 'expires_at', 'consumed_at',
    ),
    AssetAlert: (
        'company_id', 'alert_type', 'severity', 'status', 'title', 'entity_type', 'entity_id',
        'responsible_user_id', 'resolution_reason', 'resolution_notes',
    ),
    PasswordResetToken: ('user_id', 'requested_by_id', 'expires_at', 'used_at', 'revoked_at'),
    StagedAssetImport: ('company_id', 'actor_id', 'status', 'row_count', 'idempotency_key', 'expires_at'),
}


def _is_sensitive_key(key: str) -> bool:
    normalized = key.strip().casefold()
    return any(token in normalized for token in _SENSITIVE_KEY_TOKENS)


def redact_sensitive(value: Any) -> Any:
    """Recursively scrub sensitive fields from audit payloads before DB storage or forwarding."""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if _is_sensitive_key(key_str):
                sanitized[key_str] = '[REDACTED]'
            else:
                sanitized[key_str] = redact_sensitive(item)
        return sanitized
    if isinstance(value, (list, tuple)):
        return [redact_sensitive(item) for item in value]
    return value


def _json_value(value):
    if isinstance(value, (UUID, date, datetime, Decimal, Enum)):
        return str(value.value if isinstance(value, Enum) else value)
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return value


def _serialize_audit_event(event_row: AuditEvent) -> dict[str, Any]:
    return {
        'id': str(event_row.id) if event_row.id is not None else None,
        'occurred_at': event_row.occurred_at.isoformat() if event_row.occurred_at else None,
        'actor_id': str(event_row.actor_id) if event_row.actor_id is not None else None,
        'company_id': str(event_row.company_id) if event_row.company_id is not None else None,
        'action': event_row.action,
        'entity_type': event_row.entity_type,
        'entity_id': event_row.entity_id,
        'outcome': event_row.outcome,
        'request_id': event_row.request_id,
        'changes': redact_sensitive(_json_value(event_row.changes)) if event_row.changes is not None else None,
    }


class AuditForwarder:
    """Resilient, observable, retry-capable external audit event forwarder.

    Database audit persistence remains atomic with the business transaction.
    External forwarding executes post-commit and never silently swallows errors:
    every retry and terminal failure is logged and counted in Prometheus metrics.
    """

    def __init__(self, cfg: Settings | None = None, http_client: httpx.Client | None = None) -> None:
        self._cfg = cfg
        self._http_client = http_client

    @property
    def cfg(self) -> Settings:
        return self._cfg or settings

    def forward_batch(self, events: list[dict[str, Any]]) -> bool:
        if not events:
            return True
        mode = self.cfg.effective_audit_forwarding_mode
        if mode == 'none':
            for _ in events:
                security_metrics.record_audit_forward('none', 'skipped')
            return True

        all_ok = True
        for payload in events:
            if not self._forward_single(mode, payload):
                all_ok = False
        return all_ok

    def _forward_single(self, mode: str, payload: dict[str, Any]) -> bool:
        sanitized_payload = redact_sensitive(payload)
        if mode == 'stdout_json':
            try:
                audit_stream_logger.info(
                    json.dumps(sanitized_payload, default=str, separators=(',', ':')),
                    extra={'audit_event': sanitized_payload},
                )
                security_metrics.record_audit_forward('stdout_json', 'success')
                return True
            except Exception as exc:
                err_msg = f'stdout_json audit forwarding failed: {exc}'
                security_metrics.record_audit_forward('stdout_json', 'failure', err_msg)
                logger.error(err_msg)
                return False

        if mode == 'webhook':
            return self._forward_webhook(sanitized_payload)

        err_msg = f'Unsupported audit forwarding mode: {mode}'
        security_metrics.record_audit_forward(mode, 'failure', err_msg)
        logger.error(err_msg)
        return False

    def _forward_webhook(self, payload: dict[str, Any]) -> bool:
        url = (self.cfg.audit_forwarding_webhook_url or '').strip()
        if not url:
            err_msg = 'Webhook audit forwarding failed: AUDIT_FORWARDING_WEBHOOK_URL is not configured'
            security_metrics.record_audit_forward('webhook', 'failure', err_msg)
            logger.error(err_msg)
            return False

        headers = {'Content-Type': 'application/json'}
        if self.cfg.audit_forwarding_webhook_token:
            headers['Authorization'] = f'Bearer {self.cfg.audit_forwarding_webhook_token}'

        max_retries = self.cfg.audit_forwarding_max_retries
        backoff = self.cfg.audit_forwarding_retry_backoff_seconds
        timeout = self.cfg.audit_forwarding_timeout_seconds
        last_error = 'unknown_error'

        for attempt in range(max_retries + 1):
            try:
                if self._http_client is not None:
                    response = self._http_client.post(url, json=payload, headers=headers, timeout=timeout)
                else:
                    with httpx.Client(timeout=timeout) as client:
                        response = client.post(url, json=payload, headers=headers)
                if 200 <= response.status_code < 300:
                    security_metrics.record_audit_forward('webhook', 'success')
                    return True
                last_error = f'HTTP {response.status_code}'
            except Exception as exc:
                last_error = f'{type(exc).__name__}: {exc}'

            if attempt < max_retries:
                security_metrics.record_audit_forward_retry('webhook')
                logger.warning(
                    'Audit webhook forwarding attempt %d/%d failed (%s); retrying',
                    attempt + 1,
                    max_retries + 1,
                    last_error,
                )
                if backoff > 0:
                    time.sleep(backoff * (2 ** attempt))

        err_msg = f'Audit webhook forwarding exhausted {max_retries + 1} attempts: {last_error}'
        security_metrics.record_audit_forward('webhook', 'failure', err_msg)
        logger.error(err_msg)
        return False


_default_audit_forwarder = AuditForwarder()


def record_security_event(
    db: Session,
    *,
    action: str,
    entity_type: str,
    entity_id: str | None = None,
    actor_id: UUID | None = None,
    company_id: UUID | None = None,
    outcome: str = 'success',
    changes: dict | None = None,
) -> None:
    sanitized_changes = redact_sensitive(_json_value(changes)) if changes is not None else None
    occurred_at = datetime.now(timezone.utc)
    resolved_actor_id = actor_id if actor_id is not None else db.info.get('audit_actor_id')
    resolved_request_id = db.info.get('audit_request_id')
    event_row = AuditEvent(
        occurred_at=occurred_at,
        actor_id=resolved_actor_id,
        company_id=company_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        outcome=outcome,
        request_id=resolved_request_id,
        changes=sanitized_changes,
    )
    db.add(event_row)
    pending: list[dict[str, Any]] = db.info.setdefault('_pending_audit_forward', [])
    pending.append({
        'occurred_at': occurred_at.isoformat(),
        'actor_id': str(resolved_actor_id) if resolved_actor_id is not None else None,
        'company_id': str(company_id) if company_id is not None else None,
        'action': action,
        'entity_type': entity_type,
        'entity_id': entity_id,
        'outcome': outcome,
        'request_id': resolved_request_id,
        'changes': sanitized_changes,
    })
    security_metrics.record_security_event(action, outcome)


def _company_id(entity) -> UUID | None:
    if isinstance(entity, Company):
        return entity.id
    return getattr(entity, 'company_id', None)


@event.listens_for(Session, 'before_commit')
def audit_unit_of_work(db: Session) -> None:
    if db.info.get('audit_in_progress'):
        return

    candidates = [
        entity
        for entity in (*db.new, *db.dirty, *db.deleted)
        if type(entity) in _AUDITED_FIELDS and not isinstance(entity, AuditEvent)
    ]
    if not candidates:
        return

    snapshots = []
    for entity in candidates:
        state = inspect(entity)
        before = {}
        after = {}
        is_new = entity in db.new
        is_deleted = entity in db.deleted
        for field in _AUDITED_FIELDS[type(entity)]:
            history = state.attrs[field].history
            current = getattr(entity, field)
            if is_new:
                after[field] = _json_value(current)
            elif is_deleted:
                before[field] = _json_value(current)
            elif history.has_changes():
                old = history.deleted[0] if history.deleted else None
                before[field] = _json_value(old)
                after[field] = _json_value(current)
        if is_new or is_deleted or before or after:
            snapshots.append((entity, is_new, is_deleted, before, after))

    if not snapshots:
        return

    db.info['audit_in_progress'] = True
    try:
        db.flush()
        for entity, is_new, is_deleted, before, after in snapshots:
            action = 'created' if is_new else 'deleted' if is_deleted else 'updated'
            changes = {'before': before, 'after': after}
            record_security_event(
                db,
                action=action,
                entity_type=type(entity).__name__,
                entity_id=str(
                    getattr(entity, 'id', None)
                    or getattr(entity, 'membership_id', None)
                    or getattr(entity, 'code', '')
                ),
                company_id=_company_id(entity),
                changes=changes,
            )
    except Exception:
        security_metrics.record_audit_db_write('failure')
        logger.error('Atomic audit persistence failed before commit; aborting transaction', exc_info=True)
        raise
    finally:
        db.info.pop('audit_in_progress', None)


@event.listens_for(Session, 'after_commit')
def forward_committed_audit_events(db: Session) -> None:
    pending_payloads: list[dict[str, Any]] = db.info.pop('_pending_audit_forward', [])
    if not pending_payloads:
        return
    for _ in pending_payloads:
        security_metrics.record_audit_db_write('success')
    _default_audit_forwarder.forward_batch(pending_payloads)


@event.listens_for(Session, 'after_rollback')
def clear_pending_audit_forward(db: Session) -> None:
    pending_payloads: list[dict[str, Any]] = db.info.pop('_pending_audit_forward', [])
    if pending_payloads:
        security_metrics.record_audit_db_write('rollback')


@event.listens_for(Session, 'before_flush')
def prevent_audit_mutation(db: Session, _flush_context, _instances) -> None:
    if any(isinstance(item, AuditEvent) for item in (*db.dirty, *db.deleted)):
        raise ValueError('Audit events are append-only')
