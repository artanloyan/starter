"""
pharma_erp/utils/common.py

Shared utility functions used across controllers, doctypes, and APIs.
Import as: from pharma_erp.utils.common import get_settings, flt, ...
"""

import frappe
from frappe import _
from frappe.utils import flt, cint, cstr, now_datetime, today, date_diff, add_days
from datetime import date


# ── Settings ──────────────────────────────────────────────────────────────────

_settings_cache = None

def get_settings():
    """Return Pharma POS Settings (cached per request)."""
    global _settings_cache
    if not _settings_cache:
        _settings_cache = frappe.get_single("Pharma POS Settings")
    return _settings_cache

@frappe.whitelist()
def get_pos_settings():
    """
    Return Pharma POS Settings as a plain dict so the React app
    can load them in one call via useFrappePostCall / call.post().
    
    Whitelisted so frappe-react-sdk can call it without authentication tricks.
    """
    settings = frappe.get_single("Pharma POS Settings")
    return {
        "default_warehouse":      settings.default_warehouse or "",
        "tax_rate":               float(settings.tax_rate or 16),
        "enable_rx_enforcement":  bool(settings.enable_rx_enforcement),
        "allow_discount":         bool(settings.allow_discount),
        "max_discount_pct":       float(settings.max_discount_pct or 100),
        "scanner_threshold_ms":   int(settings.scanner_threshold_ms or 300),
        "receipt_header":         settings.receipt_header or "Pharmacy Receipt",
        "receipt_footer":         settings.receipt_footer or "Thank you",
        "currency":               frappe.defaults.get_global_default("currency") or "ETB",
    }


def get_default_warehouse():
    return get_settings().default_warehouse


def get_tax_rate():
    return flt(get_settings().tax_rate) / 100


def clear_settings_cache():
    global _settings_cache
    _settings_cache = None


# ── Naming ────────────────────────────────────────────────────────────────────

def make_naming_series(prefix):
    """
    Generate a naming series value for use in DocType autoname.
    e.g. make_naming_series("POS") → "POS-.YYYY.-.MM.-.####"
    """
    return f"{prefix}-.YYYY.-.MM.-.####"


# ── Type coercion (safe) ──────────────────────────────────────────────────────

def safe_flt(val, precision=2):
    """Convert to float safely, rounded to precision."""
    return round(flt(val), precision)


def safe_int(val):
    return cint(val)


# ── Date helpers ──────────────────────────────────────────────────────────────

def days_until(target_date):
    """Days from today until target_date. Negative = already past."""
    if not target_date:
        return None
    if isinstance(target_date, str):
        target_date = frappe.utils.getdate(target_date)
    return date_diff(target_date, today())


def is_expired(expiry_date):
    if not expiry_date:
        return False
    return days_until(expiry_date) < 0


def is_near_expiry(expiry_date, threshold_days=None):
    if not expiry_date:
        return False
    if threshold_days is None:
        threshold_days = cint(get_settings().expiry_alert_days) or 90
    d = days_until(expiry_date)
    return 0 <= d <= threshold_days


# ── Money ─────────────────────────────────────────────────────────────────────

def round_currency(val):
    return round(flt(val), 2)


def compute_tax(amount, rate_pct):
    """Return tax amount given base amount and rate as percentage."""
    return round_currency(flt(amount) * flt(rate_pct) / 100)


def compute_total_with_tax(amount, rate_pct):
    tax = compute_tax(amount, rate_pct)
    return round_currency(flt(amount) + tax), tax


# ── Validation helpers ────────────────────────────────────────────────────────

def require(value, field_label, doc_name=""):
    """Raise a clear validation error if value is falsy."""
    if not value:
        where = f" on {doc_name}" if doc_name else ""
        frappe.throw(_(f"{field_label} is required{where}."))


def require_role(*roles):
    """Throw if the current user does not have at least one of the given roles."""
    user_roles = frappe.get_roles(frappe.session.user)
    if not any(r in user_roles for r in roles):
        frappe.throw(
            _(f"This action requires one of the following roles: {', '.join(roles)}")
        )


def validate_positive(val, field_label):
    if flt(val) <= 0:
        frappe.throw(_(f"{field_label} must be greater than zero."))


def validate_date_order(start, end, start_label="Start date", end_label="End date"):
    if start and end and frappe.utils.getdate(start) > frappe.utils.getdate(end):
        frappe.throw(_(f"{end_label} cannot be before {start_label}."))


# ── DocType helpers ───────────────────────────────────────────────────────────

def get_value(doctype, name, field):
    """Safe single-field fetch. Returns None if doc doesn't exist."""
    return frappe.db.get_value(doctype, name, field)


def set_value(doctype, name, field, value):
    frappe.db.set_value(doctype, name, field, value)


def doc_exists(doctype, name):
    return frappe.db.exists(doctype, name)


def get_link_value(doc, link_field, target_doctype, target_field):
    """Fetch a field from a linked document. Useful in form controllers."""
    linked_name = doc.get(link_field)
    if not linked_name:
        return None
    return frappe.db.get_value(target_doctype, linked_name, target_field)


# ── Notification helpers ──────────────────────────────────────────────────────

def notify_user(user, subject, message, doc_type=None, doc_name=None):
    """Create a Frappe system notification for a user."""
    frappe.get_doc({
        "doctype": "Notification Log",
        "subject": subject,
        "for_user": user,
        "type": "Alert",
        "message": message,
        "document_type": doc_type or "",
        "document_name": doc_name or "",
    }).insert(ignore_permissions=True)


def notify_role(role, subject, message, doc_type=None, doc_name=None):
    """Send notification to all users with a given role."""
    users = frappe.get_all(
        "Has Role",
        filters={"role": role, "parenttype": "User"},
        fields=["parent"],
    )
    for u in users:
        notify_user(u.parent, subject, message, doc_type, doc_name)


# ── Audit ─────────────────────────────────────────────────────────────────────

def log_action(event, doctype, docname, detail=""):
    """
    Write a lightweight audit event. Useful for tracking critical actions
    (controlled drug dispensing, discount approvals, etc.).
    """
    frappe.get_doc({
        "doctype": "Activity Log",
        "subject": f"{event}: {doctype} {docname}",
        "content": detail,
        "reference_doctype": doctype,
        "reference_name": docname,
        "user": frappe.session.user,
    }).insert(ignore_permissions=True)