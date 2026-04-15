"""
pharma_erp/utils/validators.py

Business rule validators that don't belong to a single doctype.
Also contains Frappe permission hooks (has_permission).
"""

import frappe
from frappe import _
from frappe.utils import flt, today, getdate


# ── Permission Hooks (referenced in hooks.py) ─────────────────────────────────

def controlled_log_permission(doc, ptype):
    """
    Controlled Substance Log is read-only for everyone except System Manager.
    No one can delete, amend, or cancel these records.
    """
    if ptype in ("delete", "cancel", "amend"):
        return frappe.has_role("System Manager")
    return True  # read/write for normal roles, delete/cancel for System Manager only


# ── Prescription Validators ───────────────────────────────────────────────────

def validate_prescription_validity(rx_name):
    """
    Returns the Prescription doc if valid for dispensing.
    Raises if expired, already fully dispensed, or cancelled.
    """
    rx = frappe.get_doc("Prescription", rx_name)

    if rx.status == "Cancelled":
        frappe.throw(_(f"Prescription {rx_name} is cancelled."))

    if rx.status == "Dispensed":
        frappe.throw(_(f"Prescription {rx_name} has already been fully dispensed."))

    if rx.valid_until and getdate(rx.valid_until) < getdate(today()):
        frappe.throw(
            _(f"Prescription {rx_name} expired on {rx.valid_until}. Cannot dispense.")
        )

    return rx


def validate_rx_required_for_controlled(drug_code, rx_ref):
    """
    For Schedule X / H1 drugs, a prescription reference is mandatory.
    """
    schedule = frappe.db.get_value("Drug Master", drug_code, "schedule_class")
    if schedule in ("X", "H1") and not rx_ref:
        drug_name = frappe.db.get_value("Drug Master", drug_code, "drug_name")
        frappe.throw(
            _(f"{drug_name} is a {schedule} scheduled drug. "
              f"A prescription reference is mandatory before dispensing.")
        )


# ── Supplier / Drug License Validators ────────────────────────────────────────

def validate_supplier_license(supplier_name):
    """Check that a supplier's drug license is present and not expired."""
    supplier = frappe.get_doc("Supplier", supplier_name)
    if not supplier.drug_license_no:
        frappe.throw(
            _(f"Supplier {supplier_name} has no drug license number on record.")
        )
    if supplier.license_expiry_date and getdate(supplier.license_expiry_date) < getdate(today()):
        frappe.throw(
            _(f"Drug license for {supplier_name} expired on {supplier.license_expiry_date}.")
        )


# ── Discount Validators ───────────────────────────────────────────────────────

def validate_discount_authorisation(discount_pct, authorised_by):
    """
    Check discount does not exceed max and that authoriser has the right role.
    """
    from pharma.utils.common import get_settings
    settings = get_settings()

    max_pct = flt(settings.max_discount_pct)
    if max_pct and flt(discount_pct) > max_pct:
        frappe.throw(
            _(f"Discount of {discount_pct}% exceeds the allowed maximum of {max_pct}%.")
        )

    if authorised_by and not frappe.db.get_value(
        "Has Role", {"parent": authorised_by, "role": "Pharmacy Manager"}, "name"
    ):
        frappe.throw(
            _(f"User {authorised_by} does not have the Pharmacy Manager role "
              f"required to authorise discounts.")
        )


# ── Financial Period Validators ───────────────────────────────────────────────

def validate_posting_date(posting_date):
    """
    Block posting to a closed accounting period.
    For now, simply block future dates beyond today.
    Extend this to check a Fiscal Period doctype when needed.
    """
    if getdate(posting_date) > getdate(today()):
        frappe.throw(
            _(f"Posting date {posting_date} is in the future. "
              f"Future-dated entries are not allowed.")
        )


# ── Stock Entry Validators ────────────────────────────────────────────────────

def validate_warehouse_active(warehouse_name):
    is_disabled = frappe.db.get_value("Warehouse", warehouse_name, "is_disabled")
    if is_disabled:
        frappe.throw(_(f"Warehouse '{warehouse_name}' is disabled and cannot receive stock."))


def validate_transfer_warehouses(source, target):
    if source == target:
        frappe.throw(_("Source and target warehouse cannot be the same."))