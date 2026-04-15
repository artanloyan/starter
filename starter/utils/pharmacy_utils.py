"""
pharma_core/utils/pharmacy_utils.py
====================================
Central utility brain for the entire Pharma ERP.

Covers:
  - FEFO batch selection
  - Stock availability checks
  - Expiry validation
  - Drug interaction checks
  - Prescription enforcement
  - Pricing & tax helpers
  - Discount authorisation
  - Controlled substance helpers
  - Barcode / drug lookup
  - Receipt generation data
  - Cross-module shared helpers
"""

import frappe
from frappe import _
from frappe.utils import (
    nowdate, nowtime, getdate, add_days,
    flt, cint, now_datetime, date_diff
)
import json


# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

EXPIRY_LEVELS = {
    "Critical": 30,
    "Warning":  60,
    "Notice":   90,
}

CONTROLLED_SCHEDULES = ["H", "H1", "X", "G"]


# ─────────────────────────────────────────────────────────────────────────────
# FEFO BATCH SELECTION
# ─────────────────────────────────────────────────────────────────────────────

def get_fefo_batches(drug_code, warehouse, required_qty=0):
    """
    Returns batches for a drug in FEFO order (earliest expiry first).
    Only returns batches with actual stock > 0 in the given warehouse.
    Excludes expired and disabled batches.

    Returns list of dicts:
      {batch_no, expiry_date, available_qty, manufacturing_date}
    """
    batches = frappe.db.sql("""
        SELECT
            b.name             AS batch_no,
            b.expiry_date,
            b.manufacturing_date,
            SUM(sle.actual_qty) AS available_qty
        FROM `tabBatch` b
        INNER JOIN `tabStock Ledger Entry` sle
            ON sle.batch_no = b.name AND sle.item_code = %(drug_code)s
        WHERE
            b.item        = %(drug_code)s
            AND b.disabled = 0
            AND (b.expiry_date IS NULL OR b.expiry_date >= %(today)s)
            AND sle.warehouse = %(warehouse)s
        GROUP BY b.name
        HAVING available_qty > 0
        ORDER BY b.expiry_date ASC
    """, {
        "drug_code": drug_code,
        "warehouse": warehouse,
        "today":     nowdate()
    }, as_dict=True)

    return batches


def auto_select_batches(drug_code, warehouse, required_qty):
    """
    Auto-allocates batches using FEFO to fulfil required_qty.
    Returns list of {batch_no, expiry_date, qty} allocations.
    Raises frappe.ValidationError if insufficient stock.
    """
    batches   = get_fefo_batches(drug_code, warehouse)
    remaining = flt(required_qty)
    allocated = []

    for b in batches:
        if remaining <= 0:
            break
        take = min(flt(b.available_qty), remaining)
        allocated.append({
            "batch_no":    b.batch_no,
            "expiry_date": str(b.expiry_date) if b.expiry_date else "",
            "qty":         take,
        })
        remaining -= take

    if remaining > 0:
        drug_name = frappe.db.get_value("Drug Master", drug_code, "drug_name") or drug_code
        frappe.throw(
            _("Insufficient stock for {0}. Short by {1} units.").format(drug_name, remaining),
            title=_("Stock Shortage")
        )
    return allocated


# ─────────────────────────────────────────────────────────────────────────────
# STOCK AVAILABILITY
# ─────────────────────────────────────────────────────────────────────────────

def get_available_qty(drug_code, warehouse):
    """Total available (non-expired) stock for a drug in a warehouse."""
    result = frappe.db.sql("""
        SELECT COALESCE(SUM(sle.actual_qty), 0) AS qty
        FROM `tabStock Ledger Entry` sle
        INNER JOIN `tabBatch` b ON b.name = sle.batch_no
        WHERE sle.item_code  = %(drug_code)s
          AND sle.warehouse  = %(warehouse)s
          AND b.disabled     = 0
          AND (b.expiry_date IS NULL OR b.expiry_date >= %(today)s)
    """, {"drug_code": drug_code, "warehouse": warehouse, "today": nowdate()})
    return flt(result[0][0]) if result else 0.0


def check_stock_availability(drug_code, warehouse, qty):
    """
    Raises ValidationError if stock is insufficient.
    Returns available qty if sufficient.
    """
    available = get_available_qty(drug_code, warehouse)
    if available < flt(qty):
        drug_name = frappe.db.get_value("Drug Master", drug_code, "drug_name") or drug_code
        frappe.throw(
            _("{0}: Required {1}, available {2} in {3}.").format(
                drug_name, qty, available, warehouse
            ),
            title=_("Insufficient Stock")
        )
    return available


# ─────────────────────────────────────────────────────────────────────────────
# DRUG LOOKUP (POS search / barcode)
# ─────────────────────────────────────────────────────────────────────────────

def search_drug(query, warehouse=None):
    """
    Searches Drug Master by drug_name, brand_name, or drug_code.
    Used by POS search bar and barcode scanner.
    Returns list of dicts with stock info.
    """
    warehouse = warehouse or get_pos_setting("default_warehouse")
    like = f"%{query}%"

    drugs = frappe.db.sql("""
        SELECT
            dm.name            AS drug_code,
            dm.drug_name,
            dm.brand_name,
            dm.dosage_form,
            dm.strength,
            dm.uom,
            dm.standard_rate   AS rate,
            dm.mrp,
            dm.requires_prescription,
            dm.is_controlled,
            dm.schedule_class,
            dm.is_batch_tracked,
            dm.tax_template
        FROM `tabDrug Master` dm
        WHERE dm.disabled = 0
          AND dm.is_active = 1
          AND (
              dm.drug_name  LIKE %(like)s
           OR dm.brand_name LIKE %(like)s
           OR dm.drug_code  LIKE %(like)s
           OR dm.name       LIKE %(like)s
          )
        LIMIT 20
    """, {"like": like}, as_dict=True)

    if warehouse:
        for d in drugs:
            d["available_qty"] = get_available_qty(d["drug_code"], warehouse)

    return drugs


def get_drug_by_barcode(barcode, warehouse=None):
    """Exact barcode / drug_code lookup for scanner input."""
    drug = frappe.db.get_value(
        "Drug Master",
        {"drug_code": barcode, "disabled": 0},
        ["name", "drug_name", "brand_name", "standard_rate", "mrp",
         "requires_prescription", "is_controlled", "uom", "tax_template"],
        as_dict=True
    )
    if not drug:
        frappe.throw(_("No drug found for barcode: {0}").format(barcode))
    if warehouse:
        drug["available_qty"] = get_available_qty(drug["name"], warehouse)
    return drug


# ─────────────────────────────────────────────────────────────────────────────
# PRESCRIPTION ENFORCEMENT
# ─────────────────────────────────────────────────────────────────────────────

def validate_prescription(rx_ref, drug_code=None):
    """
    Checks:
      1. Prescription exists and is not expired/cancelled.
      2. If drug_code given, the drug is on the prescription.
      3. Prescription is not fully dispensed.
    Returns the Prescription doc.
    """
    if not rx_ref:
        frappe.throw(_("Prescription reference is required for this drug."))

    rx = frappe.get_doc("Prescription", rx_ref)

    if rx.status in ("Expired", "Cancelled"):
        frappe.throw(
            _("Prescription {0} is {1} and cannot be used.").format(rx_ref, rx.status)
        )
    if rx.valid_until and getdate(rx.valid_until) < getdate(nowdate()):
        frappe.throw(
            _("Prescription {0} expired on {1}.").format(rx_ref, rx.valid_until)
        )
    if rx.status == "Dispensed":
        frappe.throw(_("Prescription {0} has already been fully dispensed.").format(rx_ref))

    if drug_code:
        drug_codes = [item.drug_name for item in rx.items]  # drug_name is the Link field
        if drug_code not in drug_codes:
            frappe.throw(
                _("Drug {0} is not on Prescription {1}.").format(drug_code, rx_ref)
            )
    return rx


def enforce_rx_for_cart(items, rx_ref):
    """
    For each item in the POS cart, if the drug requires_prescription,
    check that rx_ref is provided and the drug is on the prescription.
    """
    settings = get_pos_settings()
    if not cint(settings.get("enable_rx_enforcement")):
        return  # Enforcement disabled globally

    for item in items:
        requires_rx = frappe.db.get_value(
            "Drug Master", item.get("drug_code"), "requires_prescription"
        )
        if requires_rx:
            validate_prescription(rx_ref, item.get("drug_code"))


# ─────────────────────────────────────────────────────────────────────────────
# DRUG INTERACTIONS
# ─────────────────────────────────────────────────────────────────────────────

def check_drug_interactions(drug_codes):
    """
    Given a list of drug_codes in the cart,
    returns a list of interaction warnings between any pair.
    Each warning: {drug1, drug2, interaction_type, clinical_notes}
    """
    warnings = []
    if len(drug_codes) < 2:
        return warnings

    for i, drug_a in enumerate(drug_codes):
        interactions = frappe.db.get_all(
            "Drug Interaction",
            filters={"parent": drug_a},
            fields=["interacting_drug", "interaction_type", "clinical_notes"]
        )
        for interaction in interactions:
            if interaction.interacting_drug in drug_codes:
                if interaction.interaction_type == "Contraindicated":
                    warnings.append({
                        "drug1":             drug_a,
                        "drug2":             interaction.interacting_drug,
                        "interaction_type":  interaction.interaction_type,
                        "clinical_notes":    interaction.clinical_notes,
                        "severity":          "danger",
                    })
                else:
                    warnings.append({
                        "drug1":             drug_a,
                        "drug2":             interaction.interacting_drug,
                        "interaction_type":  interaction.interaction_type,
                        "clinical_notes":    interaction.clinical_notes,
                        "severity":          "warning",
                    })
    return warnings


# ─────────────────────────────────────────────────────────────────────────────
# PRICING & TAX
# ─────────────────────────────────────────────────────────────────────────────

def calculate_item_tax(rate, qty, tax_template=None):
    """
    Calculates tax amount for a POS line item.
    Falls back to global tax_rate from Pharma POS Settings.
    """
    tax_rate = 0.0
    if tax_template:
        tax_row = frappe.db.get_value(
            "Sales Taxes and Charges",
            {"parent": tax_template},
            "rate"
        )
        if tax_row:
            tax_rate = flt(tax_row)

    if not tax_rate:
        tax_rate = flt(get_pos_setting("tax_rate"))

    return flt(rate * qty * tax_rate / 100, 2)


def enforce_mrp(drug_code, rate):
    """Raises error if selling rate exceeds MRP."""
    mrp = flt(frappe.db.get_value("Drug Master", drug_code, "mrp"))
    if mrp and flt(rate) > mrp:
        drug_name = frappe.db.get_value("Drug Master", drug_code, "drug_name") or drug_code
        frappe.throw(
            _("Selling rate {0} exceeds MRP {1} for {2}.").format(rate, mrp, drug_name),
            title=_("MRP Violation")
        )


def validate_discount(discount_pct, user=None):
    """
    Validates discount percentage against Pharma POS Settings.
    Raises error if discount not allowed or exceeds max.
    """
    settings = get_pos_settings()
    if not cint(settings.get("allow_discount")):
        frappe.throw(_("Discounts are not enabled. Contact your manager."))

    max_pct = flt(settings.get("max_discount_pct"))
    if max_pct and flt(discount_pct) > max_pct:
        frappe.throw(
            _("Discount {0}% exceeds the maximum allowed {1}%.").format(
                discount_pct, max_pct
            ),
            title=_("Discount Limit Exceeded")
        )


def compute_cart_totals(items, discount_pct=0):
    """
    Computes subtotal, discount_amt, total_tax, grand_total for a cart.
    items: list of dicts with keys: rate, qty, tax_amount, amount
    """
    subtotal   = sum(flt(i.get("amount", 0)) for i in items)
    total_tax  = sum(flt(i.get("tax_amount", 0)) for i in items)
    disc_amt   = flt(subtotal * flt(discount_pct) / 100, 2)
    grand_total = flt(subtotal - disc_amt + total_tax, 2)
    return {
        "subtotal":      round(subtotal, 2),
        "discount_amt":  disc_amt,
        "total_tax":     round(total_tax, 2),
        "grand_total":   grand_total,
    }


# ─────────────────────────────────────────────────────────────────────────────
# POS SETTINGS HELPERS
# ─────────────────────────────────────────────────────────────────────────────

_pos_settings_cache = {}

def get_pos_settings():
    """Returns Pharma POS Settings as dict (cached per request)."""
    if not _pos_settings_cache:
        doc = frappe.get_single("Pharma POS Settings")
        _pos_settings_cache.update(doc.as_dict())
    return _pos_settings_cache


def get_pos_setting(fieldname):
    """Shortcut to get a single setting value."""
    return get_pos_settings().get(fieldname)


# ─────────────────────────────────────────────────────────────────────────────
# CONTROLLED SUBSTANCES
# ─────────────────────────────────────────────────────────────────────────────

def is_controlled_drug(drug_code):
    """Returns True if the drug is a controlled substance."""
    return cint(frappe.db.get_value("Drug Master", drug_code, "is_controlled")) == 1


def create_controlled_substance_log(pos_sale_doc, item):
    """
    Creates an immutable Controlled Substance Log entry.
    Called automatically on POS Sale submission for controlled drugs.
    """
    log = frappe.new_doc("Controlled Substance Log")
    log.drug_code      = item.drug_code
    log.drug_name      = item.drug_name
    log.batch_no       = item.batch_no
    log.qty_dispensed  = item.qty
    log.pos_sale       = pos_sale_doc.name
    log.dispensed_by   = frappe.session.user
    log.dispensed_at   = now_datetime()
    log.patient_name   = getattr(pos_sale_doc, "patient_name", "")
    log.rx_ref         = getattr(pos_sale_doc, "rx_ref", "")
    log.insert(ignore_permissions=True)
    # Immediately submit to make it immutable
    log.submit()
    return log.name


# ─────────────────────────────────────────────────────────────────────────────
# EXPIRY ALERTS
# ─────────────────────────────────────────────────────────────────────────────

def get_expiry_level(expiry_date):
    """Returns alert level string based on days to expiry."""
    days = date_diff(expiry_date, nowdate())
    if days <= EXPIRY_LEVELS["Critical"]:
        return "Critical"
    elif days <= EXPIRY_LEVELS["Warning"]:
        return "Warning"
    elif days <= EXPIRY_LEVELS["Notice"]:
        return "Notice"
    return None


def generate_expiry_alerts():
    """
    Scheduler job: scans all batches expiring within alert threshold.
    Creates or updates Expiry Alert records.
    Called daily via hooks.py scheduler.
    """
    settings      = get_pos_settings()
    alert_days    = cint(settings.get("expiry_alert_days")) or 90
    cutoff_date   = add_days(nowdate(), alert_days)

    expiring = frappe.db.sql("""
        SELECT
            b.name          AS batch_no,
            b.item          AS drug_code,
            b.expiry_date,
            dm.drug_name,
            SUM(sle.actual_qty) AS stock_qty,
            sle.warehouse
        FROM `tabBatch` b
        INNER JOIN `tabDrug Master` dm ON dm.name = b.item
        INNER JOIN `tabStock Ledger Entry` sle ON sle.batch_no = b.name
        WHERE b.disabled     = 0
          AND b.expiry_date IS NOT NULL
          AND b.expiry_date  <= %(cutoff)s
          AND b.expiry_date  >= %(today)s
        GROUP BY b.name, sle.warehouse
        HAVING SUM(sle.actual_qty) > 0
    """, {"cutoff": cutoff_date, "today": nowdate()}, as_dict=True)

    for row in expiring:
        level = get_expiry_level(row.expiry_date)
        if not level:
            continue

        existing = frappe.db.get_value(
            "Expiry Alert",
            {"batch_no": row.batch_no, "status": "Active"},
            "name"
        )
        if existing:
            frappe.db.set_value("Expiry Alert", existing, {
                "days_to_expiry": date_diff(row.expiry_date, nowdate()),
                "stock_qty":      row.stock_qty,
                "alert_level":    level,
            })
        else:
            alert = frappe.new_doc("Expiry Alert")
            alert.drug_code      = row.drug_code
            alert.drug_name      = row.drug_name
            alert.batch_no       = row.batch_no
            alert.expiry_date    = row.expiry_date
            alert.days_to_expiry = date_diff(row.expiry_date, nowdate())
            alert.warehouse      = row.warehouse
            alert.stock_qty      = row.stock_qty
            alert.alert_level    = level
            alert.status         = "Active"
            alert.insert(ignore_permissions=True)

    frappe.db.commit()
    return len(expiring)


# ─────────────────────────────────────────────────────────────────────────────
# STOCK ENTRY CREATION (for POS)
# ─────────────────────────────────────────────────────────────────────────────

def create_stock_issue_for_sale(pos_sale_doc):
    """
    Creates and submits a Stock Entry (Material Issue) for a POS Sale.
    Deducts stock batch-by-batch as per the POS Sale items.
    Returns the Stock Entry name.
    """
    se = frappe.new_doc("Stock Entry")
    se.stock_entry_type  = "Material Issue"
    se.posting_date      = pos_sale_doc.posting_date
    se.posting_time      = pos_sale_doc.posting_time
    se.custom_pos_ref    = pos_sale_doc.name
    se.remarks           = f"POS Sale: {pos_sale_doc.name}"

    for item in pos_sale_doc.items:
        se.append("items", {
            "item_code":   item.drug_code,
            "batch_no":    item.batch_no,
            "qty":         item.qty,
            "s_warehouse": pos_sale_doc.warehouse,
            "basic_rate":  item.rate,
        })

    se.insert(ignore_permissions=True)
    se.submit()
    return se.name


# ─────────────────────────────────────────────────────────────────────────────
# SALES INVOICE CREATION (background job)
# ─────────────────────────────────────────────────────────────────────────────

def create_sales_invoice_for_pos(pos_sale_name):
    """
    Background job triggered after POS Sale submission.
    Creates a Sales Invoice linked to the POS Sale.
    """
    pos = frappe.get_doc("POS Sale", pos_sale_name)
    if pos.sales_invoice:
        return  # Already created

    # Get or create walk-in customer
    customer = get_or_create_walk_in_customer()

    si = frappe.new_doc("Sales Invoice")
    si.customer           = customer
    si.posting_date       = pos.posting_date
    si.custom_pos_sale    = pos.name
    si.due_date           = pos.posting_date
    si.is_pos             = 0

    for item in pos.items:
        si.append("items", {
            "item_code":  item.drug_code,
            "item_name":  item.drug_name,
            "qty":        item.qty,
            "rate":       item.rate,
            "amount":     item.amount,
            "batch_no":   item.batch_no,
        })

    # Taxes
    if pos.total_tax:
        si.append("taxes", {
            "charge_type":       "Actual",
            "account_head":      get_tax_account(),
            "description":       "VAT",
            "tax_amount":        pos.total_tax,
        })

    si.insert(ignore_permissions=True)
    si.submit()

    frappe.db.set_value("POS Sale", pos_sale_name, "sales_invoice", si.name)
    return si.name


def get_or_create_walk_in_customer():
    """Returns the default walk-in customer, creating it if needed."""
    name = "Walk-in Customer"
    if not frappe.db.exists("Customer", name):
        c = frappe.new_doc("Customer")
        c.customer_name  = name
        c.customer_type  = "Individual"
        c.customer_group = "All Customer Groups"
        c.territory      = "All Territories"
        c.insert(ignore_permissions=True)
    return name


def get_tax_account():
    """Returns the default output tax account."""
    return frappe.db.get_value(
        "Account",
        {"account_type": "Tax", "root_type": "Liability"},
        "name"
    ) or "VAT - P"


# ─────────────────────────────────────────────────────────────────────────────
# RECEIPT DATA BUILDER
# ─────────────────────────────────────────────────────────────────────────────

def build_receipt_data(pos_sale_name):
    """
    Assembles all data needed to render a POS receipt.
    Returns a dict consumed by the receipt template / printer.
    """
    pos      = frappe.get_doc("POS Sale", pos_sale_name)
    settings = get_pos_settings()

    items = []
    for item in pos.items:
        items.append({
            "drug_name":   item.drug_name,
            "batch_no":    item.batch_no,
            "expiry_date": str(item.expiry_date) if item.expiry_date else "",
            "qty":         item.qty,
            "rate":        item.rate,
            "amount":      item.amount,
            "tax_amount":  item.tax_amount,
        })

    return {
        "sale_no":       pos.name,
        "date":          str(pos.posting_date),
        "time":          str(pos.posting_time),
        "cashier":       pos.cashier,
        "payment_mode":  pos.payment_mode,
        "rx_ref":        pos.rx_ref or "",
        "items":         items,
        "subtotal":      pos.subtotal,
        "discount_pct":  pos.discount_pct,
        "discount_amt":  pos.discount_amt,
        "total_tax":     pos.total_tax,
        "grand_total":   pos.grand_total,
        "tendered_amt":  pos.tendered_amt,
        "change_amt":    pos.change_amt,
        "header":        settings.get("receipt_header", ""),
        "footer":        settings.get("receipt_footer", ""),
        "mpesa_code":    pos.mpesa_code or "",
    }


# ─────────────────────────────────────────────────────────────────────────────
# SUPPLIER LICENSE VALIDATION
# ─────────────────────────────────────────────────────────────────────────────

def validate_supplier_license(supplier):
    """
    Checks that a supplier's drug license is not expired.
    Called from Purchase Order / Purchase Receipt validation.
    """
    expiry = frappe.db.get_value("Supplier", supplier, "license_expiry_date")
    if expiry and getdate(expiry) < getdate(nowdate()):
        frappe.throw(
            _("Supplier {0}'s drug license expired on {1}. "
              "Update the license before proceeding.").format(supplier, expiry),
            title=_("Supplier License Expired")
        )


def check_expiring_licenses():
    """
    Scheduler job: flags suppliers and employees with licenses
    expiring within 30 days. Sends system notifications.
    """
    threshold = add_days(nowdate(), 30)

    # Supplier licenses
    suppliers = frappe.db.sql("""
        SELECT supplier_name, license_expiry_date
        FROM `tabSupplier`
        WHERE license_expiry_date IS NOT NULL
          AND license_expiry_date BETWEEN %(today)s AND %(threshold)s
    """, {"today": nowdate(), "threshold": threshold}, as_dict=True)

    for s in suppliers:
        frappe.publish_realtime(
            "license_expiry_warning",
            {"type": "Supplier", "name": s.supplier_name,
             "expiry": str(s.license_expiry_date)},
            user="Administrator"
        )

    # Pharmacist licenses
    employees = frappe.db.sql("""
        SELECT employee_name, pharmacist_license_no, license_expiry_date
        FROM `tabEmployee`
        WHERE license_expiry_date IS NOT NULL
          AND license_expiry_date BETWEEN %(today)s AND %(threshold)s
    """, {"today": nowdate(), "threshold": threshold}, as_dict=True)

    for e in employees:
        frappe.publish_realtime(
            "license_expiry_warning",
            {"type": "Pharmacist", "name": e.employee_name,
             "license": e.pharmacist_license_no,
             "expiry": str(e.license_expiry_date)},
            user="Administrator"
        )


# ─────────────────────────────────────────────────────────────────────────────
# SUBSTITUTES HELPER
# ─────────────────────────────────────────────────────────────────────────────

def get_substitutes(drug_code, warehouse=None):
    """
    Returns available substitutes for a drug (e.g. when out of stock).
    Filters by availability if warehouse is provided.
    """
    subs = frappe.db.get_all(
        "Drug Substitute",
        filters={"parent": drug_code},
        fields=["substitute_drug", "is_preferred", "notes"],
        order_by="is_preferred desc"
    )

    result = []
    for s in subs:
        sub = frappe.db.get_value(
            "Drug Master",
            s.substitute_drug,
            ["drug_name", "standard_rate", "dosage_form", "strength"],
            as_dict=True
        )
        if not sub:
            continue
        entry = {**s, **sub}
        if warehouse:
            entry["available_qty"] = get_available_qty(s.substitute_drug, warehouse)
        result.append(entry)
    return result


# ─────────────────────────────────────────────────────────────────────────────
# REORDER ALERTS
# ─────────────────────────────────────────────────────────────────────────────

def check_reorder_levels(warehouse=None):
    """
    Compares current stock against reorder_level on Drug Master.
    Returns list of drugs that need reordering.
    """
    warehouse = warehouse or get_pos_setting("default_warehouse")
    drugs = frappe.db.get_all(
        "Drug Master",
        filters={"disabled": 0, "reorder_level": [">", 0]},
        fields=["name", "drug_name", "reorder_level", "reorder_qty", "uom"]
    )

    alerts = []
    for drug in drugs:
        qty = get_available_qty(drug.name, warehouse)
        if qty <= flt(drug.reorder_level):
            alerts.append({
                "drug_code":    drug.name,
                "drug_name":    drug.drug_name,
                "current_qty":  qty,
                "reorder_level": drug.reorder_level,
                "reorder_qty":  drug.reorder_qty,
                "uom":          drug.uom,
                "shortage":     drug.reorder_level - qty,
            })
    return alerts


def auto_create_material_requests(warehouse=None):
    """
    Scheduler job: auto-creates Material Request for drugs below reorder level.
    Skips drugs that already have an open Material Request.
    """
    alerts    = check_reorder_levels(warehouse)
    warehouse = warehouse or get_pos_setting("default_warehouse")
    created   = []

    for alert in alerts:
        # Skip if open MR already exists
        open_mr = frappe.db.exists("Material Request", {
            "status":   ["in", ["Draft", "Submitted"]],
            "docstatus": ["<", 2],
        })
        # Check if item already in any open MR (simplified)
        existing = frappe.db.sql("""
            SELECT mr.name FROM `tabMaterial Request` mr
            INNER JOIN `tabMaterial Request Item` mri ON mri.parent = mr.name
            WHERE mr.status != 'Cancelled'
              AND mr.docstatus < 2
              AND mri.item_code = %(drug_code)s
            LIMIT 1
        """, {"drug_code": alert["drug_code"]})

        if existing:
            continue

        mr = frappe.new_doc("Material Request")
        mr.material_request_type = "Purchase"
        mr.transaction_date      = nowdate()
        mr.append("items", {
            "item_code":       alert["drug_code"],
            "item_name":       alert["drug_name"],
            "qty":             alert["reorder_qty"] or alert["reorder_level"],
            "uom":             alert["uom"],
            "warehouse":       warehouse,
            "schedule_date":   add_days(nowdate(), 3),
        })
        mr.insert(ignore_permissions=True)
        created.append(mr.name)

    frappe.db.commit()
    return created