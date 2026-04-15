"""
starter_erp/controllers/transaction_controller.py

Base class for all transactional documents (POS Sale, Purchase Order,
Purchase Invoice, Sales Invoice, etc.).

Provides:
  - Common validate() hooks
  - Naming series helpers
  - Status management
  - Child table helpers
"""

import frappe
from frappe.model.document import Document
from frappe.utils import flt, today, now_datetime
from starter.utils.common import round_currency, safe_flt
from starter.utils.validators import validate_posting_date


class TransactionController(Document):
    """
    Inherit from this instead of frappe.model.document.Document
    for any document that represents a business transaction.

    Usage:
        class PurchaseOrder(TransactionController):
            def validate(self):
                super().validate()
                # your extra validation
    """

    # ── Frappe lifecycle hooks ──────────────────────────────────────────────

    def validate(self):
        self._set_posting_date()
        self._validate_posting_date()
        self._set_status()
        self._calculate_totals()

    def before_submit(self):
        self._validate_mandatory_before_submit()

    def on_submit(self):
        self._set_status("Submitted")

    def on_cancel(self):
        self._set_status("Cancelled")

    # ── Status ─────────────────────────────────────────────────────────────

    def _set_status(self, status=None):
        if status:
            self.status = status
        elif not self.get("status"):
            self.status = "Draft"

    # ── Date ───────────────────────────────────────────────────────────────

    def _set_posting_date(self):
        if not self.get("posting_date"):
            self.posting_date = today()
        if not self.get("posting_time") and hasattr(self, "posting_time"):
            self.posting_time = now_datetime().strftime("%H:%M:%S")

    def _validate_posting_date(self):
        if self.get("posting_date"):
            validate_posting_date(self.posting_date)

    # ── Totals ─────────────────────────────────────────────────────────────

    def _calculate_totals(self):
        """
        Re-compute subtotal, tax, discount, and grand_total from child table.
        Subclasses with no items table can override with pass.
        """
        if not hasattr(self, "items") or not self.items:
            return

        subtotal = sum(
            flt(item.get("amount") or flt(item.get("rate", 0)) * flt(item.get("qty", 0)))
            for item in self.items
        )
        self.subtotal = round_currency(subtotal)

        discount_amt = round_currency(
            flt(self.subtotal) * flt(self.get("discount_pct", 0)) / 100
        )
        self.discount_amt = discount_amt

        taxable = flt(self.subtotal) - discount_amt
        total_tax = sum(flt(item.get("tax_amount", 0)) for item in self.items)
        self.total_tax   = round_currency(total_tax)
        self.grand_total = round_currency(taxable + total_tax)

    # ── Mandatory check ────────────────────────────────────────────────────

    def _validate_mandatory_before_submit(self):
        """Override in subclass to add pre-submit mandatory field checks."""
        pass

    # ── Child table helpers ────────────────────────────────────────────────

    def get_items_total(self, field="amount"):
        return round_currency(sum(flt(row.get(field, 0)) for row in (self.items or [])))

    def clear_items(self):
        self.items = []

    def remove_item(self, drug_code):
        self.items = [i for i in self.items if i.drug_code != drug_code]

    # ── Utility ────────────────────────────────────────────────────────────

    def as_display_dict(self):
        """Return a simplified dict for POS display / API responses."""
        return {
            "name":        self.name,
            "posting_date": self.posting_date,
            "grand_total": self.grand_total,
            "status":      self.status,
        }