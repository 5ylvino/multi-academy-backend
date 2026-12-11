"""School fees request and response models. Amounts are integer minor units (kobo, cents)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from app.presentation.http.v1.schemas import ApiModel, LevelCode, PageMeta

MAX_MINOR = 10**12

ManualMethod = Literal["cash", "bank_transfer", "pos", "cheque"]


class MoneyModel(ApiModel):
    amount_minor: int
    currency: str


class BankAccountModel(ApiModel):
    bank_name: str = Field(min_length=1, max_length=80)
    account_name: str = Field(min_length=1, max_length=120)
    account_number: str = Field(min_length=4, max_length=40)


class SettingsResponse(ApiModel):
    currency: str
    default_due_days: int
    currency_locked: bool
    online_payments_enabled: bool
    payment_proofs_enabled: bool
    payment_instructions: str | None
    bank_accounts: list[BankAccountModel]


class SettingsRequest(ApiModel):
    currency: str = Field(min_length=3, max_length=3)
    default_due_days: int = Field(ge=0, le=180)
    online_payments_enabled: bool = Field(
        default=False, description="Needs a connected payment gateway"
    )
    payment_proofs_enabled: bool = Field(
        default=True, description="Parents may upload receipts for payments made to the school"
    )
    payment_instructions: str | None = Field(default=None, max_length=1000)
    bank_accounts: list[BankAccountModel] = Field(default_factory=list, max_length=5)


class FeeItemRequest(ApiModel):
    name: str = Field(min_length=1, max_length=120)
    amount_minor: int = Field(gt=0, le=MAX_MINOR)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    grade_level: LevelCode | None = None
    class_id: UUID | None = None
    term_numbers: list[Annotated[int, Field(ge=1, le=6)]] = Field(
        default_factory=list,
        max_length=6,
        description="The terms the fee is billed in, by their place in the session (1 = first "
        "term). Empty: every term.",
    )
    mandatory: bool = True


class FeeItemResponse(ApiModel):
    id: UUID
    name: str
    amount: MoneyModel
    grade_level: str | None
    class_id: UUID | None
    term_numbers: list[int]
    mandatory: bool
    active: bool
    created_at: datetime


class ScholarshipRequest(ApiModel):
    student_id: UUID
    session_id: UUID | None = Field(default=None, description="Defaults to the current session")
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["percent", "fixed"]
    value: int = Field(
        gt=0, le=MAX_MINOR, description="Basis points for percent (5000 = 50%), else minor units"
    )


class ScholarshipResponse(ApiModel):
    id: UUID
    student_id: UUID
    session_id: UUID
    name: str
    kind: str
    value: int
    currency: str
    active: bool
    granted_by: UUID
    granted_at: datetime
    revoked_at: datetime | None


class BillingRunRequest(ApiModel):
    term_id: UUID | None = Field(default=None, description="Defaults to the current term")
    class_ids: list[UUID] | None = Field(default=None, max_length=500)
    due_on: date | None = None
    instalment_plan_id: UUID | None = Field(
        default=None, description="Split each invoice by this plan; the due date follows it."
    )


class BillingRunResponse(ApiModel):
    term_id: UUID
    invoiced: int
    already_billed: int
    nothing_to_bill: int
    total_billed: MoneyModel


class InvoiceRequest(ApiModel):
    student_id: UUID
    fee_item_ids: list[UUID] = Field(min_length=1, max_length=50)
    due_on: date | None = None


class LineModel(ApiModel):
    description: str
    amount: MoneyModel
    fee_item_id: UUID | None


class DiscountModel(ApiModel):
    description: str
    amount: MoneyModel
    scholarship_id: UUID | None


class InstalmentModel(ApiModel):
    due_on: date
    amount: MoneyModel
    paid: MoneyModel
    settled: bool


class InvoiceResponse(ApiModel):
    id: UUID
    number: str
    kind: str = Field(description="term, adhoc, balance_forward or late_fee.")
    status: str
    student_id: UUID
    class_id: UUID | None
    session_id: UUID | None
    term_id: UUID | None
    lines: list[LineModel]
    discounts: list[DiscountModel]
    subtotal: MoneyModel
    discount_total: MoneyModel
    total: MoneyModel
    amount_paid: MoneyModel
    balance: MoneyModel
    due_on: date
    issued_at: datetime
    voided_at: datetime | None
    void_reason: str | None
    instalments: list[InstalmentModel] = Field(
        description="The payment schedule; empty when everything is due on due_on."
    )
    late_fee_for: UUID | None = Field(
        default=None, description="For a late fee: the overdue invoice it was charged on."
    )


class InvoicePage(ApiModel):
    items: list[InvoiceResponse]
    page: PageMeta


class ReasonRequest(ApiModel):
    reason: str = Field(min_length=3, max_length=500)


class PaymentRequest(ApiModel):
    student_id: UUID
    amount_minor: int = Field(gt=0, le=MAX_MINOR)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    method: ManualMethod
    reference: str | None = Field(default=None, max_length=120)
    received_on: date | None = None


class AllocationModel(ApiModel):
    invoice_id: UUID
    amount: MoneyModel


class PaymentResponse(ApiModel):
    id: UUID
    receipt_number: str
    student_id: UUID
    amount: MoneyModel
    method: str
    reference: str | None
    received_on: date
    status: str
    allocated: MoneyModel
    refunded: MoneyModel
    unused_credit: MoneyModel
    recorded_by: UUID
    recorded_at: datetime
    reversed_at: datetime | None
    reversal_reason: str | None
    allocations: list[AllocationModel]


class PaymentPage(ApiModel):
    items: list[PaymentResponse]
    page: PageMeta


class RefundRequest(ApiModel):
    amount_minor: int = Field(gt=0, le=MAX_MINOR)
    method: ManualMethod
    reason: str = Field(min_length=3, max_length=500)


class DecisionRequest(ApiModel):
    note: str | None = Field(default=None, max_length=500)


class RefundResponse(ApiModel):
    id: UUID
    payment_id: UUID
    student_id: UUID
    amount: MoneyModel
    method: str
    reason: str
    status: str
    requested_by: UUID
    requested_at: datetime
    decided_by: UUID | None
    decided_at: datetime | None
    decision_note: str | None


class StatementLineModel(ApiModel):
    at: datetime
    kind: str
    reference: str
    description: str
    charge_minor: int
    credit_minor: int
    balance_minor: int


class StatementResponse(ApiModel):
    student_id: UUID
    full_name: str
    currency: str
    invoiced: MoneyModel
    paid: MoneyModel
    refunded: MoneyModel
    owed: MoneyModel
    credit: MoneyModel
    net_due: MoneyModel
    lines: list[StatementLineModel]
    online_payments: bool = Field(
        default=False,
        description="True when the school takes online payments now, so a family can pay here.",
    )
    bank_accounts: list[BankAccountModel] = Field(
        default_factory=list, description="The school's accounts for paying by bank transfer."
    )
    payment_instructions: str | None = Field(
        default=None, description="The school's own note on how to pay it."
    )
    payment_proofs: bool = Field(
        default=False, description="True when families may upload a receipt for a transfer."
    )


class TrialBalanceRowModel(ApiModel):
    account: str
    currency: str
    balance_minor: int


class TrialBalanceResponse(ApiModel):
    rows: list[TrialBalanceRowModel]
    balanced: bool


class ProofResponse(ApiModel):
    id: UUID
    student_id: UUID
    submitted_by: UUID
    submitted_at: datetime
    amount: MoneyModel
    method: str
    paid_on: date
    reference: str
    payer_name: str | None
    note: str | None
    invoice_id: UUID | None
    file_type: str
    file_size: int
    status: str
    reviewed_by: UUID | None
    reviewed_at: datetime | None
    review_note: str | None
    approved_amount: MoneyModel | None
    payment_id: UUID | None


class ProofPage(ApiModel):
    items: list[ProofResponse]
    page: PageMeta


class ApproveProofRequest(ApiModel):
    amount_minor: int | None = Field(
        default=None, gt=0, le=MAX_MINOR, description="Only if the bank shows a different amount"
    )
    note: str | None = Field(default=None, max_length=500)


class BalanceForwardRequest(ApiModel):
    student_id: UUID
    amount_minor: int = Field(gt=0, le=10**13, description="In kobo (minor units).")
    description: str = Field(min_length=3, max_length=120, examples=["Arrears from 2024/2025"])
    due_on: date | None = None


class PlanPartModel(ApiModel):
    share_bp: int = Field(ge=1, le=10_000, description="Basis points of the invoice: 6000 = 60%.")
    days_after_start: int = Field(ge=0, le=240, description="Days after the term starts.")


class PlanRequest(ApiModel):
    name: str = Field(min_length=1, max_length=60, examples=["60/40 by mid-term"])
    parts: list[PlanPartModel] = Field(min_length=2, max_length=6)


class PlanUpdateRequest(ApiModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    parts: list[PlanPartModel] | None = Field(default=None, min_length=2, max_length=6)
    active: bool | None = None


class PlanResponse(ApiModel):
    id: UUID
    name: str
    parts: list[PlanPartModel]
    active: bool


class DiscountRulesModel(ApiModel):
    second_child_bp: int = Field(ge=0, le=5_000, description="Off the second child's term fees.")
    third_child_bp: int = Field(ge=0, le=5_000, description="Off the third and later children's.")
    staff_child_bp: int = Field(ge=0, le=5_000, description="Off a staff member's child's.")


class LateFeeRulesResponse(ApiModel):
    enabled: bool = Field(description="Late fees are off until a school turns them on.")
    kind: Literal["flat", "percent"]
    flat_minor: int = Field(description="The fee for kind flat, in minor units.")
    percent_bp: int = Field(description="For kind percent: basis points of the overdue amount.")
    grace_days: int = Field(description="Days after the due date before a fee is charged.")
    cap_minor: int | None = Field(description="Most a percentage fee may come to; null: no cap.")
    currency: str
    summary: str = Field(description="The rules in one sentence, for showing to staff.")


class LateFeeRulesRequest(ApiModel):
    enabled: bool | None = None
    kind: Literal["flat", "percent"] | None = None
    flat_minor: int | None = Field(default=None, ge=0, le=10**12)
    percent_bp: int | None = Field(default=None, ge=1, le=2_500)
    grace_days: int | None = Field(default=None, ge=0, le=90)
    cap_minor: int | None = Field(
        default=None, ge=1, le=10**12, description="Set a cap; see clear_cap to remove it."
    )
    clear_cap: bool = False


class LateFeeRunResponse(ApiModel):
    charged: int = Field(description="How many late fees were charged.")
    total: MoneyModel


class DiscountRulesRequest(ApiModel):
    second_child_bp: int | None = Field(default=None, ge=0, le=5_000)
    third_child_bp: int | None = Field(default=None, ge=0, le=5_000)
    staff_child_bp: int | None = Field(default=None, ge=0, le=5_000)
