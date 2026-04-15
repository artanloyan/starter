"""
clinix/api/pos_api.py
===========================
Whitelisted API endpoints consumed by:
  - POS page (pharma_pos)
  - Doctype JS controllers
  - Reports

All functions are decorated with @frappe.whitelist().
Heavy logic is delegated to pharmacy_utils.py.
"""

import frappe
from frappe import _
from frappe.utils import nowdate, nowtime, flt, cint
from clinix.utils.pharmacy_utils import (
    search_drug as _search_drug,
    get_drug_by_barcode,
    get_fefo_batches,
    auto_select_batches,
    get_available_qty,
    check_drug_interactions as _check_interactions,
    validate_prescription as _validate_prescription,
    compute_cart_totals,
    calculate_item_tax,
    enforce_mrp,
    validate_discount,
    get_pos_settings,
    get_substitutes,
    build_receipt_data,
    create_stock_issue_for_sale,
    create_controlled_substance_log,
    is_controlled_drug,
    check_reorder_levels,
    enforce_rx_for_cart,
)
import json


# ─────────────────────────────────────────────────────────────────────────────
# DRUG SEARCH & LOOKUP
# ─────────────────────────────────────────────────────────────────────────────

@frappe.whitelist()
def search_drug(query, warehouse=None):
    """POS drug search — by name, brand, or code."""
    return _search_drug(query, warehouse)


@frappe.whitelist()
def get_drug_details(drug_code, warehouse=None):
    """
    Returns full drug info + FEFO batch + availability.
    Called when user selects a drug in POS.
    """
    drug = frappe.get_doc("Drug Master", drug_code)
    settings = get_pos_settings()
    wh = warehouse or settings.get("default_warehouse")

    batches = get_fefo_batches(drug_code, wh)
    available_qty = sum(flt(b.get("available_qty", 0)) for b in batches)

    return {
        "drug_code":             drug.name,
        "drug_name":             drug.drug_name,
        "brand_name":            drug.brand_name,
        "dosage_form":           drug.dosage_form,
        "strength":              drug.strength,
        "uom":                   drug.uom,
        "rate":                  drug.standard_rate,
        "mrp":                   drug.mrp,
        "tax_template":          drug.tax_template,
        "requires_prescription": drug.requires_prescription,
        "is_controlled":         drug.is_controlled,
        "schedule_class":        drug.schedule_class,
        "is_batch_tracked":      drug.is_batch_tracked,
        "storage_condition":     drug.storage_condition,
        "available_qty":         available_qty,
        "batches":               batches,
    }


@frappe.whitelist()
def get_fefo_batches(drug_code, warehouse):
    """Returns FEFO-ordered batches for a drug in a warehouse."""
    from clinix.utils.pharmacy_utils import get_fefo_batches as _fefo
    return _fefo(drug_code, warehouse)


@frappe.whitelist()
def get_drug_substitutes(drug_code, warehouse=None):
    """Returns substitutes with availability info."""
    settings = get_pos_settings()
    wh = warehouse or settings.get("default_warehouse")
    return get_substitutes(drug_code, wh)


# ─────────────────────────────────────────────────────────────────────────────
# INTERACTIONS & PRESCRIPTION
# ─────────────────────────────────────────────────────────────────────────────

@frappe.whitelist()
def check_drug_interactions(drug_codes):
    """Checks interactions between drugs in cart. Called before every add-to-cart."""
    if isinstance(drug_codes, str):
        drug_codes = json.loads(drug_codes)
    return _check_interactions(drug_codes)


@frappe.whitelist()
def validate_prescription(rx_ref, drug_code=None):
    """Validates prescription and returns its details."""
    rx = _validate_prescription(rx_ref, drug_code)
    return {
        "name":          rx.name,
        "patient_name":  rx.patient_name,
        "doctor_name":   rx.doctor_name,
        "status":        rx.status,
        "valid_until":   str(rx.valid_until) if rx.valid_until else "",
        "items":         [
            {
                "drug_name":       i.drug_name,
                "qty_prescribed":  i.qty_prescribed,
                "qty_dispensed":   i.qty_dispensed,
                "is_dispensed":    i.is_dispensed,
            }
            for i in rx.items
        ],
    }


# ─────────────────────────────────────────────────────────────────────────────
# CART & PRICING
# ─────────────────────────────────────────────────────────────────────────────

@frappe.whitelist()
def calculate_item_details(drug_code, qty, rate=None, warehouse=None):
    """
    For a single cart item: resolves rate, tax, amount, FEFO batch.
    Called each time qty or drug changes in POS.
    """
    drug = frappe.get_doc("Drug Master", drug_code)
    settings = get_pos_settings()
    wh = warehouse or settings.get("default_warehouse")

    selling_rate = flt(rate) if rate else flt(drug.standard_rate)
    enforce_mrp(drug_code, selling_rate)

    batches = get_fefo_batches(drug_code, wh)
    best_batch = batches[0] if batches else {}

    tax_amount = calculate_item_tax(selling_rate, flt(qty), drug.tax_template)
    amount     = flt(selling_rate * flt(qty), 2)

    return {
        "rate":        selling_rate,
        "amount":      amount,
        "tax_amount":  tax_amount,
        "batch_no":    best_batch.get("batch_no", ""),
        "expiry_date": str(best_batch.get("expiry_date", "")) if best_batch.get("expiry_date") else "",
        "available_qty": flt(best_batch.get("available_qty", 0)),
    }


@frappe.whitelist()
def apply_discount(discount_pct):
    """Validates discount and returns approved value."""
    validate_discount(flt(discount_pct), frappe.session.user)
    return {"approved": True, "discount_pct": flt(discount_pct)}


@frappe.whitelist()
def get_cart_totals(items, discount_pct=0):
    """Computes totals for the full cart."""
    if isinstance(items, str):
        items = json.loads(items)
    return compute_cart_totals(items, flt(discount_pct))


# ─────────────────────────────────────────────────────────────────────────────
# POS SALE SUBMISSION
# ─────────────────────────────────────────────────────────────────────────────

@frappe.whitelist()
def submit_pos_sale(payload):
    """
    Main POS checkout endpoint.
    Creates POS Sale, deducts stock, logs controlled substances.
    Enqueues Sales Invoice creation in background.

    payload (JSON string): {
      warehouse, payment_mode, items: [...],
      discount_pct, rx_ref, tendered_amt,
      mpesa_code, insurance_ref, notes
    }
    """
    if isinstance(payload, str):
        payload = json.loads(payload)

    settings = get_pos_settings()
    warehouse = payload.get("warehouse") or settings.get("default_warehouse")

    # ── Prescription enforcement ──────────────────────────────────────────
    if cint(settings.get("enable_rx_enforcement")):
        enforce_rx_for_cart(payload.get("items", []), payload.get("rx_ref"))

    # ── Build POS Sale doc ────────────────────────────────────────────────
    pos = frappe.new_doc("POS Sale")
    pos.cashier        = frappe.session.user
    pos.warehouse      = warehouse
    pos.posting_date   = nowdate()
    pos.posting_time   = nowtime().strftime("%H:%M:%S")
    pos.payment_mode   = payload.get("payment_mode")
    pos.rx_ref         = payload.get("rx_ref", "")
    pos.discount_pct   = flt(payload.get("discount_pct", 0))
    pos.tendered_amt   = flt(payload.get("tendered_amt", 0))
    pos.mpesa_code     = payload.get("mpesa_code", "")
    pos.insurance_ref  = payload.get("insurance_ref", "")
    pos.notes          = payload.get("notes", "")
    pos.branch         = settings.get("default_branch", "")
    pos.status         = "Completed"

    # ── Append items with FEFO batch resolution ───────────────────────────
    for item_data in payload.get("items", []):
        drug_code = item_data["drug_code"]
        qty       = flt(item_data["qty"])
        rate      = flt(item_data.get("rate", 0))

        # Resolve batch if not provided
        batch_no    = item_data.get("batch_no")
        expiry_date = item_data.get("expiry_date", "")

        if not batch_no:
            allocs = auto_select_batches(drug_code, warehouse, qty)
            batch_no    = allocs[0]["batch_no"]
            expiry_date = allocs[0]["expiry_date"]

        amount     = flt(rate * qty, 2)
        tax_amount = calculate_item_tax(rate, qty, item_data.get("tax_template"))

        pos.append("items", {
            "drug_code":   drug_code,
            "drug_name":   item_data.get("drug_name", ""),
            "batch_no":    batch_no,
            "expiry_date": expiry_date,
            "qty":         qty,
            "rate":        rate,
            "amount":      amount,
            "tax_amount":  tax_amount,
        })

    # ── Compute totals ────────────────────────────────────────────────────
    totals = compute_cart_totals(
        [{"amount": i.amount, "tax_amount": i.tax_amount} for i in pos.items],
        pos.discount_pct
    )
    pos.subtotal     = totals["subtotal"]
    pos.discount_amt = totals["discount_amt"]
    pos.total_tax    = totals["total_tax"]
    pos.grand_total  = totals["grand_total"]
    pos.change_amt   = max(0, flt(pos.tendered_amt) - pos.grand_total)

    pos.insert(ignore_permissions=True)

    # ── Stock deduction ───────────────────────────────────────────────────
    se_name = create_stock_issue_for_sale(pos)
    frappe.db.set_value("POS Sale", pos.name, "stock_entry", se_name)

    # ── Controlled substance logging ──────────────────────────────────────
    for item in pos.items:
        if is_controlled_drug(item.drug_code):
            create_controlled_substance_log(pos, item)

    # ── Update prescription status ────────────────────────────────────────
    if pos.rx_ref:
        _update_prescription_dispensed(pos.rx_ref, pos.items)

    # ── Background: create Sales Invoice ──────────────────────────────────
    frappe.enqueue(
        "clinix.utils.pharmacy_utils.create_sales_invoice_for_pos",
        pos_sale_name=pos.name,
        queue="short",
        now=False,
    )

    frappe.db.commit()

    return {
        "pos_sale": pos.name,
        "grand_total": pos.grand_total,
        "change_amt":  pos.change_amt,
        "status":      "success",
    }


def _update_prescription_dispensed(rx_ref, pos_items):
    """Updates qty_dispensed on each prescription item after a POS sale."""
    rx = frappe.get_doc("Prescription", rx_ref)
    for rx_item in rx.items:
        for pos_item in pos_items:
            if rx_item.drug_name == pos_item.drug_code:
                rx_item.qty_dispensed = flt(rx_item.qty_dispensed) + flt(pos_item.qty)
                if flt(rx_item.qty_dispensed) >= flt(rx_item.qty_prescribed):
                    rx_item.is_dispensed = 1

    # Update prescription status
    all_dispensed = all(i.is_dispensed for i in rx.items)
    any_dispensed = any(flt(i.qty_dispensed) > 0 for i in rx.items)
    if all_dispensed:
        rx.status = "Dispensed"
    elif any_dispensed:
        rx.status = "Partially Dispensed"

    rx.save(ignore_permissions=True)


# ─────────────────────────────────────────────────────────────────────────────
# HELD SALES
# ─────────────────────────────────────────────────────────────────────────────

@frappe.whitelist()
def hold_sale(items, note=""):
    """Saves cart state as a Held Sale so cashier can attend another customer."""
    if isinstance(items, str):
        items = json.loads(items)

    settings = get_pos_settings()
    held = frappe.new_doc("Held Sale")
    held.cashier  = frappe.session.user
    held.branch   = settings.get("default_branch", "")
    held.held_at  = nowtime()
    held.status   = "Held"
    held.note     = note

    for item in items:
        held.append("items", {
            "drug_code":   item["drug_code"],
            "drug_name":   item.get("drug_name", ""),
            "batch_no":    item.get("batch_no", ""),
            "expiry_date": item.get("expiry_date", ""),
            "qty":         item["qty"],
            "rate":        item["rate"],
            "tax_amount":  item.get("tax_amount", 0),
            "amount":      item.get("amount", 0),
        })

    held.insert(ignore_permissions=True)
    frappe.db.commit()
    return held.name


@frappe.whitelist()
def get_held_sales():
    """Returns all Held sales for the current cashier."""
    return frappe.db.get_all(
        "Held Sale",
        filters={"cashier": frappe.session.user, "status": "Held"},
        fields=["name", "held_at", "note", "branch"],
        order_by="held_at desc"
    )


@frappe.whitelist()
def restore_held_sale(held_name):
    """Restores a held sale and returns its items."""
    held = frappe.get_doc("Held Sale", held_name)
    if held.status != "Held":
        frappe.throw(_("This sale is no longer held."))

    items = [{
        "drug_code":   i.drug_code,
        "drug_name":   i.drug_name,
        "batch_no":    i.batch_no,
        "expiry_date": str(i.expiry_date) if i.expiry_date else "",
        "qty":         i.qty,
        "rate":        i.rate,
        "tax_amount":  i.tax_amount,
        "amount":      i.amount,
    } for i in held.items]

    held.status = "Restored"
    held.save(ignore_permissions=True)
    frappe.db.commit()
    return items


@frappe.whitelist()
def cancel_held_sale(held_name):
    """Cancels a held sale."""
    frappe.db.set_value("Held Sale", held_name, "status", "Cancelled")
    frappe.db.commit()
    return True


# ─────────────────────────────────────────────────────────────────────────────
# RECEIPT
# ─────────────────────────────────────────────────────────────────────────────

@frappe.whitelist()
def get_receipt_data(pos_sale_name):
    """Returns structured receipt data for printing."""
    return build_receipt_data(pos_sale_name)


# ─────────────────────────────────────────────────────────────────────────────
# POS SETTINGS
# ─────────────────────────────────────────────────────────────────────────────

@frappe.whitelist()
def get_pos_config():
    """Returns all POS settings for the frontend."""
    return get_pos_settings()


# ─────────────────────────────────────────────────────────────────────────────
# DASHBOARD / WIDGETS
# ─────────────────────────────────────────────────────────────────────────────

@frappe.whitelist()
def get_dashboard_data():
    """Returns summary data for the pharmacy dashboard."""
    from clinix.utils.pharmacy_utils import check_reorder_levels
    today = nowdate()
    settings = get_pos_settings()

    # Today's sales
    today_sales = frappe.db.sql("""
        SELECT COUNT(*) as count, SUM(grand_total) as total
        FROM `tabPOS Sale`
        WHERE posting_date = %s AND status = 'Completed'
    """, today, as_dict=True)[0]

    # Expiry alerts
    active_alerts = frappe.db.count("Expiry Alert", {"status": "Active"})

    # Low stock
    low_stock = check_reorder_levels(settings.get("default_warehouse"))

    # Pending prescriptions
    pending_rx = frappe.db.count(
        "Prescription",
        {"status": ["in", ["Active", "Partially Dispensed"]]}
    )

    return {
        "today_sales_count": today_sales.get("count") or 0,
        "today_sales_total": flt(today_sales.get("total") or 0),
        "active_expiry_alerts": active_alerts,
        "low_stock_items": len(low_stock),
        "pending_prescriptions": pending_rx,
    }