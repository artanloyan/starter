# Copyright (c) 2026, Alool Technologies and contributors
# For license information, please see license.txt

"""pharma_erp/doctype/payment_entry_reference/payment_entry_reference.py

Child table for Payment Entry.
Each row links a payment to a specific invoice and records how much
of the payment is allocated against that invoice.
"""
import frappe
from frappe.utils import flt
from frappe.model.document import Document


class PaymentEntryReference(Document):

    def validate(self):
        if flt(self.allocated_amount) <= 0:
            frappe.throw(frappe._("Allocated amount must be greater than zero."))
        outstanding = frappe.db.get_value(
            self.reference_doctype, self.reference_name, "outstanding_amount"
        )
        if outstanding and flt(self.allocated_amount) > flt(outstanding):
            frappe.throw(
                frappe._(f"Allocated amount {self.allocated_amount} exceeds "
                         f"outstanding {outstanding} on {self.reference_name}.")
            )
