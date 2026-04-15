"""
starter_erp/controllers/stock_controller.py

Handles stock movements for every document that affects inventory.
Called from hooks.py doc_events — not from doctype controllers directly.

Pattern:
  1. Document is submitted → hook fires → stock_controller posts SLEs
  2. Document is cancelled → hook fires → stock_controller cancels SLEs

This keeps all SLE logic in one place.
"""

import frappe
from frappe import _
from frappe.utils import flt, today, nowtime

from starter.utils.stock import (
    post_sle,
    cancel_sle,
    validate_stock_available,
    validate_batch_expiry,
    validate_batch_belongs_to_drug,
)
from starter.utils.validators import validate_warehouse_active


# ── Stock Entry ───────────────────────────────────────────────────────────────

def on_stock_entry_submit(doc, method=None):
    """
    Stock Entry types:
      Material Receipt  → positive SLE (stock comes IN to t_warehouse)
      Material Issue    → negative SLE (stock goes OUT of s_warehouse)
      Material Transfer → negative from s_warehouse, positive to t_warehouse
    """
    for item in doc.items:
        _validate_item(item, doc.stock_entry_type)

        if doc.stock_entry_type == "Material Receipt":
            _assert_warehouse(item.t_warehouse)
            post_sle(
                drug_code    = item.drug_code,
                warehouse    = item.t_warehouse,
                batch_no     = item.batch_no,
                qty_change   = flt(item.qty),
                voucher_type = "Stock Entry",
                voucher_no   = doc.name,
                valuation_rate = flt(item.get("valuation_rate", 0)),
                remarks      = doc.get("remarks", ""),
            )

        elif doc.stock_entry_type == "Material Issue":
            _assert_warehouse(item.s_warehouse)
            validate_stock_available(item.drug_code, item.s_warehouse, item.batch_no, item.qty)
            post_sle(
                drug_code    = item.drug_code,
                warehouse    = item.s_warehouse,
                batch_no     = item.batch_no,
                qty_change   = -flt(item.qty),
                voucher_type = "Stock Entry",
                voucher_no   = doc.name,
                remarks      = doc.get("remarks", ""),
            )

        elif doc.stock_entry_type == "Material Transfer":
            _assert_warehouse(item.s_warehouse)
            _assert_warehouse(item.t_warehouse)
            validate_stock_available(item.drug_code, item.s_warehouse, item.batch_no, item.qty)
            # Out of source
            post_sle(
                drug_code    = item.drug_code,
                warehouse    = item.s_warehouse,
                batch_no     = item.batch_no,
                qty_change   = -flt(item.qty),
                voucher_type = "Stock Entry",
                voucher_no   = doc.name,
            )
            # Into target
            post_sle(
                drug_code    = item.drug_code,
                warehouse    = item.t_warehouse,
                batch_no     = item.batch_no,
                qty_change   = flt(item.qty),
                voucher_type = "Stock Entry",
                voucher_no   = doc.name,
                valuation_rate = flt(item.get("valuation_rate", 0)),
            )


def on_stock_entry_cancel(doc, method=None):
    cancel_sle("Stock Entry", doc.name)


# ── Purchase Receipt ──────────────────────────────────────────────────────────

def on_purchase_receipt_submit(doc, method=None):
    """
    Receiving goods: post positive SLEs for each item into the receiving warehouse.
    Also creates Batch records if they don't exist yet.
    """
    for item in doc.items:
        _ensure_batch_exists(
            drug_code        = item.drug_code,
            batch_no         = item.batch_no,
            expiry_date      = item.expiry_date,
            manufacturing_date = item.get("manufacturing_date"),
        )
        _assert_warehouse(item.warehouse or doc.warehouse)
        post_sle(
            drug_code      = item.drug_code,
            warehouse      = item.warehouse or doc.warehouse,
            batch_no       = item.batch_no,
            qty_change     = flt(item.qty),
            voucher_type   = "Purchase Receipt",
            voucher_no     = doc.name,
            valuation_rate = flt(item.rate),
            posting_date   = doc.posting_date,
        )


def on_purchase_receipt_cancel(doc, method=None):
    cancel_sle("Purchase Receipt", doc.name)


# ── POS Sale ──────────────────────────────────────────────────────────────────

def on_pos_sale_submit(doc, method=None):
    """
    POS Sale: deduct stock for each item from the dispensing warehouse.
    Full validation runs before any SLE is posted (pre-flight).
    """
    # Pre-flight: validate ALL items before posting any SLE (all-or-nothing)
    for item in doc.items:
        validate_batch_expiry(item.batch_no)
        validate_batch_belongs_to_drug(item.batch_no, item.drug_code)
        validate_stock_available(item.drug_code, doc.warehouse, item.batch_no, item.qty)

    # Post SLEs
    for item in doc.items:
        post_sle(
            drug_code    = item.drug_code,
            warehouse    = doc.warehouse,
            batch_no     = item.batch_no,
            qty_change   = -flt(item.qty),
            voucher_type = "POS Sale",
            voucher_no   = doc.name,
            posting_date = doc.posting_date,
            posting_time = doc.posting_time,
            remarks      = f"POS dispensed | Cashier: {doc.cashier}",
        )

    # Mark prescription as dispensed if linked
    if doc.rx_ref:
        _mark_prescription_dispensed(doc.rx_ref, doc.name, doc.items)

    # Log controlled substances
    for item in doc.items:
        if frappe.db.get_value("Drug Master", item.drug_code, "is_controlled"):
            _create_controlled_log(item, doc)


def on_pos_sale_cancel(doc, method=None):
    """
    Cancelling a POS Sale returns stock (positive SLE reversal).
    Also re-opens the prescription if it was marked dispensed.
    """
    cancel_sle("POS Sale", doc.name)

    if doc.rx_ref:
        frappe.db.set_value("Prescription", doc.rx_ref, "status", "Active")

    frappe.db.commit()


# ── Internal Helpers ──────────────────────────────────────────────────────────

def _validate_item(item, entry_type):
    if not item.drug_code:
        frappe.throw(_("Drug code is required on all stock entry lines."))
    if flt(item.qty) <= 0:
        frappe.throw(_(f"Quantity must be greater than zero for {item.drug_code}."))
    if not item.batch_no:
        frappe.throw(_(f"Batch number is required for {item.drug_code}."))


def _assert_warehouse(warehouse):
    if not warehouse:
        frappe.throw(_("Warehouse is required on all stock entry lines."))
    from starter.utils.validators import validate_warehouse_active
    validate_warehouse_active(warehouse)


def _ensure_batch_exists(drug_code, batch_no, expiry_date=None, manufacturing_date=None):
    """Create the Batch record on GRN if it doesn't exist yet."""
    if not frappe.db.exists("Batch", batch_no):
        batch = frappe.new_doc("Batch")
        batch.name               = batch_no
        batch.drug_code          = drug_code
        batch.expiry_date        = expiry_date
        batch.manufacturing_date = manufacturing_date
        batch.disabled           = 0
        batch.insert(ignore_permissions=True)


def _mark_prescription_dispensed(rx_name, sale_name, sale_items):
    """
    Update Prescription Item qty_dispensed.
    If all items are fully dispensed, set Prescription status = Dispensed.
    """
    try:
        rx = frappe.get_doc("Prescription", rx_name)
    except Exception:
        return  # Prescription might not exist for walk-in sales

    sale_qty_map = {i.drug_code: flt(i.qty) for i in sale_items}

    for rx_item in rx.items:
        if rx_item.drug_name in sale_qty_map:
            rx_item.qty_dispensed = flt(rx_item.qty_dispensed) + sale_qty_map[rx_item.drug_name]
            if flt(rx_item.qty_dispensed) >= flt(rx_item.qty_prescribed):
                rx_item.is_dispensed = 1

    all_dispensed = all(i.is_dispensed for i in rx.items)
    any_dispensed = any(flt(i.qty_dispensed) > 0 for i in rx.items)

    rx.status       = "Dispensed" if all_dispensed else ("Partially Dispensed" if any_dispensed else rx.status)
    rx.pos_sale_ref = sale_name
    rx.save(ignore_permissions=True)


def _create_controlled_log(item, sale_doc):
    """Create an immutable Controlled Substance Log entry."""
    log = frappe.new_doc("Controlled Substance Log")
    log.drug_code     = item.drug_code
    log.drug_name     = item.drug_name
    log.batch_no      = item.batch_no
    log.qty_dispensed = flt(item.qty)
    log.pos_sale      = sale_doc.name
    log.dispensed_by  = sale_doc.cashier
    log.rx_ref        = sale_doc.rx_ref or ""
    log.insert(ignore_permissions=True)