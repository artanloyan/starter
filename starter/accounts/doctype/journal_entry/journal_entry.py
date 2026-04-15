# Copyright (c) 2026, Alool Technologies and contributors
# For license information, please see license.txt

"""pharma_erp/doctype/journal_entry/journal_entry.py"""
import frappe
from frappe import _
from frappe.utils import flt
from starter.controllers.transaction_controller import TransactionController


class JournalEntry(TransactionController):

    def validate(self):
        self._set_posting_date()
        self._validate_accounts()
        self._validate_balance()

    def before_submit(self):
        self._validate_balance()

    def _validate_accounts(self):
        if not self.accounts:
            frappe.throw(_("Journal Entry must have at least two account rows."))
        if len(self.accounts) < 2:
            frappe.throw(_("Journal Entry requires at least two rows for double-entry."))
        for i, row in enumerate(self.accounts, 1):
            if not row.account:
                frappe.throw(_(f"Row {i}: Account is required."))
            if flt(row.debit) == 0 and flt(row.credit) == 0:
                frappe.throw(_(f"Row {i}: Either debit or credit must be non-zero."))
            if flt(row.debit) > 0 and flt(row.credit) > 0:
                frappe.throw(_(f"Row {i}: Cannot have both debit and credit in one row."))

    def _validate_balance(self):
        total_dr = round(sum(flt(r.debit)  for r in self.accounts), 2)
        total_cr = round(sum(flt(r.credit) for r in self.accounts), 2)
        if total_dr != total_cr:
            frappe.throw(
                _(f"Journal Entry is not balanced. "
                  f"Total Debit: {total_dr}, Total Credit: {total_cr}.")
            )
        self.total_debit  = total_dr
        self.total_credit = total_cr
