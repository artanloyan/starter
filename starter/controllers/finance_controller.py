"""
starter/controllers/finance_controller.py

Handles GL entry posting for every financial document.
Called from hooks.py doc_events — not from doctype controllers directly.

All double-entry logic lives in utils/finance.py.
This controller is the bridge between document events and the GL engine.
"""

import frappe
from frappe import _
from frappe.utils import flt

from starter.utils.finance import (
    post_gl_entries,
    cancel_gl_entries,
    purchase_invoice_entries,
    sales_invoice_entries,
    payment_received_entries,
    payment_made_entries,
)


# ── Purchase Invoice ──────────────────────────────────────────────────────────

def on_purchase_invoice_submit(doc, method=None):
    """
    DR Inventory
    DR Input VAT (if any)
    CR Accounts Payable
    """
    entries = purchase_invoice_entries(doc)
    post_gl_entries(
        voucher_type = "Purchase Invoice",
        voucher_no   = doc.name,
        entries      = entries,
        posting_date = doc.posting_date,
    )
    # Update outstanding amount
    frappe.db.set_value("Purchase Invoice", doc.name, "outstanding_amount", flt(doc.grand_total))


def on_purchase_invoice_cancel(doc, method=None):
    cancel_gl_entries("Purchase Invoice", doc.name)
    frappe.db.set_value("Purchase Invoice", doc.name, "outstanding_amount", 0)


# ── Sales Invoice ─────────────────────────────────────────────────────────────

def on_sales_invoice_submit(doc, method=None):
    """
    DR Cash/Receivable
    CR Sales Income
    CR VAT Payable
    DR COGS (if valuation_rate was set on Purchase Receipt)
    CR Inventory
    """
    # Compute COGS — returns 0 if no valuation rates on SLEs (non-blocking)
    doc.total_cost = _compute_cogs(doc)

    entries = sales_invoice_entries(doc)
    post_gl_entries(
        voucher_type = "Sales Invoice",
        voucher_no   = doc.name,
        entries      = entries,
        posting_date = doc.posting_date,
    )

    # For Cash and M-Pesa: mark as paid immediately (payment was at the counter)
    if doc.get("payment_mode") in ("Cash", "M-Pesa"):
        frappe.db.set_value("Sales Invoice", doc.name, {
            "outstanding_amount": 0,
            "status": "Paid",
        })
    else:
        # Insurance / Credit: leave outstanding open for later Payment Entry
        frappe.db.set_value("Sales Invoice", doc.name, {
            "outstanding_amount": flt(doc.grand_total),
            "status": "Unpaid",
        })


def on_sales_invoice_cancel(doc, method=None):
    cancel_gl_entries("Sales Invoice", doc.name)
    frappe.db.set_value("Sales Invoice", doc.name, "outstanding_amount", 0)


# ── Journal Entry ─────────────────────────────────────────────────────────────

def on_journal_entry_submit(doc, method=None):
    """
    Journal entries carry their own GL lines in doc.accounts.
    Validate balance then post directly.
    """
    entries = []
    for row in doc.accounts:
        if flt(row.debit) == 0 and flt(row.credit) == 0:
            continue
        entries.append({
            "account":    row.account,
            "debit":      flt(row.debit),
            "credit":     flt(row.credit),
            "party_type": row.get("party_type", ""),
            "party":      row.get("party", ""),
            "against":    row.get("against", ""),
            "remarks":    doc.get("user_remark", ""),
        })

    post_gl_entries(
        voucher_type = "Journal Entry",
        voucher_no   = doc.name,
        entries      = entries,
        posting_date = doc.posting_date,
    )


def on_journal_entry_cancel(doc, method=None):
    cancel_gl_entries("Journal Entry", doc.name)


# ── Payment Entry ─────────────────────────────────────────────────────────────

def on_payment_entry_submit(doc, method=None):
    """
    Route to correct entry builder based on payment direction.
    Also marks the linked invoice as paid / partially paid.
    """
    if doc.payment_type == "Receive":
        entries = payment_received_entries(doc)
    elif doc.payment_type == "Pay":
        entries = payment_made_entries(doc)
    else:
        # Internal transfer — DR target account, CR source account
        entries = _internal_transfer_entries(doc)

    post_gl_entries(
        voucher_type = "Payment Entry",
        voucher_no   = doc.name,
        entries      = entries,
        posting_date = doc.posting_date,
    )

    # Reduce outstanding on linked invoices
    for ref in (doc.references or []):
        _reduce_outstanding(ref.reference_doctype, ref.reference_name, flt(ref.allocated_amount))


def on_payment_entry_cancel(doc, method=None):
    cancel_gl_entries("Payment Entry", doc.name)
    # Restore outstanding on linked invoices
    for ref in (doc.references or []):
        _restore_outstanding(ref.reference_doctype, ref.reference_name, flt(ref.allocated_amount))


# ── Internal Helpers ──────────────────────────────────────────────────────────

def _compute_cogs(sales_invoice_doc):
    """
    Look up the average valuation rate from SLEs for each line item.
    Returns 0 gracefully if no valuation rates exist (e.g. during testing
    when Purchase Receipts were submitted without a rate).
    COGS entries are skipped when total_cost == 0 — this is non-blocking.
    """
    total_cost = 0.0
    for item in sales_invoice_doc.items:
        drug_code = item.get("drug_code")
        batch_no  = item.get("batch_no") or ""
        if not drug_code:
            continue
        try:
            rate = frappe.db.sql(
                """
                SELECT AVG(valuation_rate)
                FROM `tabStock Ledger Entry`
                WHERE drug_code   = %s
                  AND is_cancelled = 0
                  AND valuation_rate > 0
                  {batch_clause}
                LIMIT 1
                """.format(batch_clause="AND batch_no = %s" if batch_no else ""),
                (drug_code, batch_no) if batch_no else (drug_code,),
            )
            avg_rate = flt(rate[0][0]) if rate and rate[0][0] else 0
            total_cost += avg_rate * flt(item.qty)
        except Exception:
            pass  # COGS = 0 for this item; don't block invoice submission
    return round(total_cost, 2)


def _internal_transfer_entries(doc):
    """DR target account, CR source account (e.g. Cash to Bank)."""
    return [
        {
            "account": doc.paid_to,
            "debit":   flt(doc.paid_amount),
            "against": doc.paid_from,
        },
        {
            "account": doc.paid_from,
            "credit":  flt(doc.paid_amount),
            "against": doc.paid_to,
        },
    ]


def _reduce_outstanding(doctype, docname, amount):
    current = flt(frappe.db.get_value(doctype, docname, "outstanding_amount"))
    new_val  = max(0, current - amount)
    frappe.db.set_value(doctype, docname, "outstanding_amount", new_val)


def _restore_outstanding(doctype, docname, amount):
    current = flt(frappe.db.get_value(doctype, docname, "outstanding_amount"))
    frappe.db.set_value(doctype, docname, "outstanding_amount", current + amount)