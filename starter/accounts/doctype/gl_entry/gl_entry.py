# Copyright (c) 2026, Alool Technologies and contributors
# For license information, please see license.txt

"""pharma_erp/doctype/gl_entry/gl_entry.py

Immutable double-entry ledger. Created only by utils/finance.post_gl_entries().
"""
import frappe
from frappe import _
from frappe.utils import flt
from frappe.model.document import Document


class GLEntry(Document):
    
    def validate(self):
        if not frappe.flags.in_import and not frappe.flags.in_patch:
            if not self.get("__islocal"):
                frappe.throw(_("GL Entries are system-managed and cannot be edited."))
        self._validate_fields()
        self._validate_not_both_debit_credit()

    def _validate_fields(self):
        for f in ("account", "voucher_type", "voucher_no", "posting_date"):
            if not self.get(f):
                frappe.throw(_(f"GL Entry: '{f}' is required."))

    def _validate_not_both_debit_credit(self):
        if flt(self.debit) > 0 and flt(self.credit) > 0:
            frappe.throw(_("A GL Entry row cannot have both debit and credit amounts."))

    def _validate_party(self):
        if self.party_type and not self.party:
            frappe.throw(_("GL Entry: 'party' is required when party_type is set."))