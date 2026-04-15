# Copyright (c) 2026, Alool Technologies and contributors
# For license information, please see license.txt

"""pharma_erp/doctype/payment_entry/payment_entry.py"""
import frappe
from frappe import _
from frappe.utils import flt
from starter.controllers.transaction_controller import TransactionController


class PaymentEntry(TransactionController):

    def validate(self):
        self._set_posting_date()
        self._validate_fields()
        self._validate_references()
        self._compute_totals()

    def _validate_fields(self):
        if not self.payment_type:
            frappe.throw(_("Payment type is required."))
        if not self.mode_of_payment:
            frappe.throw(_("Mode of payment is required."))
        if flt(self.paid_amount) <= 0:
            frappe.throw(_("Paid amount must be greater than zero."))
        if self.payment_type in ("Receive", "Pay") and not self.party:
            frappe.throw(_("Party is required for customer/supplier payments."))

    def _validate_references(self):
        total_allocated = sum(flt(r.allocated_amount) for r in (self.references or []))
        if total_allocated > flt(self.paid_amount):
            frappe.throw(
                _(f"Total allocated ({total_allocated}) exceeds paid amount ({self.paid_amount}).")
            )

    def _compute_totals(self):
        self.total_allocated = round(
            sum(flt(r.allocated_amount) for r in (self.references or [])), 2
        )
        self.unallocated_amount = round(flt(self.paid_amount) - flt(self.total_allocated), 2)
