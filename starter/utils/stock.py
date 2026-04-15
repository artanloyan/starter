"""
starter_erp/utils/stock.py

All stock/inventory logic lives here:
  - FEFO batch selection
  - Stock balance queries
  - Bin (stock level) updates
  - Stock Ledger Entry posting
  - Validation helpers for stock movements

Every doctype that moves stock calls into this module.
Never post stock movements from doctype controllers directly.
"""

import frappe
from frappe import _
from frappe.utils import flt, cint, now_datetime, today, nowtime
from starter.utils.common import get_default_warehouse, is_expired, days_until


# ── FEFO Batch Selection ──────────────────────────────────────────────────────

def get_fefo_batches(drug_code, warehouse, required_qty=1):
    """
    Return an ordered list of batch allocations for a drug using FEFO.
    Automatically splits across multiple batches if needed.

    Returns:
        list of dicts: [{batch_no, expiry_date, available_qty, allocated_qty}]

    Raises:
        frappe.ValidationError if total available < required_qty
    """
    warehouse = warehouse or get_default_warehouse()
    required_qty = flt(required_qty)

    batches = frappe.db.sql(
        """
        SELECT
            b.name          AS batch_no,
            b.expiry_date,
            b.manufacturing_date,
            COALESCE(SUM(sle.qty_change), 0) AS available_qty
        FROM
            `tabBatch` b
            INNER JOIN `tabStock Ledger Entry` sle
                ON sle.batch_no = b.name
                AND sle.drug_code = %(drug_code)s
                AND sle.warehouse = %(warehouse)s
                AND sle.is_cancelled = 0
        WHERE
            b.drug_code   = %(drug_code)s
            AND b.disabled  = 0
            AND (b.expiry_date IS NULL OR b.expiry_date > CURDATE())
        GROUP BY b.name, b.expiry_date, b.manufacturing_date
        HAVING COALESCE(SUM(sle.qty_change), 0) > 0
        ORDER BY
            b.expiry_date ASC NULLS LAST,
            b.name ASC
        """,
        {"drug_code": drug_code, "warehouse": warehouse},
        as_dict=True,
    )

    if not batches:
        frappe.throw(
            _(f"No stock available for {drug_code} in {warehouse}.")
        )

    allocations = []
    remaining = required_qty

    for b in batches:
        if remaining <= 0:
            break
        take = min(remaining, flt(b.available_qty))
        allocations.append({
            "batch_no":      b.batch_no,
            "expiry_date":   str(b.expiry_date) if b.expiry_date else None,
            "available_qty": flt(b.available_qty),
            "allocated_qty": take,
        })
        remaining -= take

    if remaining > 0:
        total_avail = sum(flt(b.available_qty) for b in batches)
        frappe.throw(
            _(f"Insufficient stock for {drug_code}. "
              f"Requested: {required_qty}, Available: {total_avail}.")
        )

    return allocations


def get_best_batch(drug_code, warehouse):
    """Return the single best batch (earliest expiry with stock > 0)."""
    batches = get_fefo_batches(drug_code, warehouse, required_qty=1)
    return batches[0] if batches else None


# ── Stock Balance Queries ─────────────────────────────────────────────────────

def get_stock_balance(drug_code, warehouse=None, batch_no=None):
    """
    Return current stock balance for a drug, optionally per warehouse / batch.
    Reads from Stock Ledger Entry (the source of truth).
    """
    filters = {
        "drug_code": drug_code,
        "is_cancelled": 0,
    }
    if warehouse:
        filters["warehouse"] = warehouse
    if batch_no:
        filters["batch_no"] = batch_no

    result = frappe.db.sql(
        """
        SELECT COALESCE(SUM(qty_change), 0)
        FROM   `tabStock Ledger Entry`
        WHERE  drug_code    = %(drug_code)s
          AND  is_cancelled = 0
          {wh_clause}
          {bt_clause}
        """.format(
            wh_clause="AND warehouse = %(warehouse)s" if warehouse else "",
            bt_clause="AND batch_no  = %(batch_no)s"  if batch_no  else "",
        ),
        filters,
    )
    return flt(result[0][0]) if result else 0.0


def get_all_batches_for_drug(drug_code, warehouse=None, include_expired=False):
    """
    Return all batches for a drug with current qty.
    Used for stock reports and expiry management.
    """
    wh_clause = "AND sle.warehouse = %(warehouse)s" if warehouse else ""
    exp_clause = "" if include_expired else "AND (b.expiry_date IS NULL OR b.expiry_date >= CURDATE())"

    return frappe.db.sql(
        f"""
        SELECT
            b.name          AS batch_no,
            b.expiry_date,
            b.manufacturing_date,
            b.disabled,
            sle.warehouse,
            COALESCE(SUM(sle.qty_change), 0) AS qty
        FROM
            `tabBatch` b
            INNER JOIN `tabStock Ledger Entry` sle
                ON sle.batch_no  = b.name
                AND sle.drug_code = b.drug_code
                AND sle.is_cancelled = 0
        WHERE
            b.drug_code = %(drug_code)s
            {wh_clause}
            {exp_clause}
        GROUP BY b.name, b.expiry_date, b.manufacturing_date, b.disabled, sle.warehouse
        HAVING COALESCE(SUM(sle.qty_change), 0) != 0
        ORDER BY b.expiry_date ASC
        """,
        {"drug_code": drug_code, "warehouse": warehouse},
        as_dict=True,
    )


def get_near_expiry_batches(days=90, warehouse=None):
    """
    Return all batches expiring within `days` days that still have stock.
    Used by the daily scheduler.
    """
    wh_clause = "AND sle.warehouse = %(warehouse)s" if warehouse else ""
    return frappe.db.sql(
        f"""
        SELECT
            b.name          AS batch_no,
            b.drug_code,
            dm.drug_name,
            b.expiry_date,
            sle.warehouse,
            COALESCE(SUM(sle.qty_change), 0) AS qty,
            DATEDIFF(b.expiry_date, CURDATE()) AS days_to_expiry
        FROM
            `tabBatch` b
            INNER JOIN `tabStock Ledger Entry` sle
                ON sle.batch_no  = b.name
                AND sle.is_cancelled = 0
            INNER JOIN `tabDrug Master` dm
                ON dm.drug_code = b.drug_code
        WHERE
            b.disabled     = 0
            AND b.expiry_date  IS NOT NULL
            AND b.expiry_date  > CURDATE()
            AND b.expiry_date  <= DATE_ADD(CURDATE(), INTERVAL %(days)s DAY)
            {wh_clause}
        GROUP BY b.name, b.drug_code, dm.drug_name, b.expiry_date, sle.warehouse
        HAVING COALESCE(SUM(sle.qty_change), 0) > 0
        ORDER BY b.expiry_date ASC
        """,
        {"days": days, "warehouse": warehouse},
        as_dict=True,
    )


def get_drugs_below_reorder(warehouse=None):
    """Return drugs whose stock has fallen to or below reorder_level."""
    wh_clause = "AND sle.warehouse = %(warehouse)s" if warehouse else ""
    return frappe.db.sql(
        f"""
        SELECT
            dm.drug_code,
            dm.drug_name,
            dm.reorder_level,
            dm.reorder_qty,
            COALESCE(SUM(sle.qty_change), 0) AS current_stock
        FROM
            `tabDrug Master` dm
            LEFT JOIN `tabStock Ledger Entry` sle
                ON sle.drug_code   = dm.drug_code
                AND sle.is_cancelled = 0
                {wh_clause}
        WHERE
            dm.disabled       = 0
            AND dm.reorder_level > 0
        GROUP BY dm.drug_code, dm.drug_name, dm.reorder_level, dm.reorder_qty
        HAVING COALESCE(SUM(sle.qty_change), 0) <= dm.reorder_level
        ORDER BY (COALESCE(SUM(sle.qty_change), 0) - dm.reorder_level) ASC
        """,
        {"warehouse": warehouse},
        as_dict=True,
    )


# ── Stock Ledger Entry (SLE) Posting ──────────────────────────────────────────

def post_sle(
    drug_code,
    warehouse,
    batch_no,
    qty_change,        # positive = IN, negative = OUT
    voucher_type,      # "Stock Entry", "Purchase Receipt", "POS Sale", etc.
    voucher_no,
    posting_date=None,
    posting_time=None,
    valuation_rate=0,
    remarks="",
):
    """
    Create one Stock Ledger Entry row.
    This is the ONLY place SLEs are created — all stock movement goes through here.
    Also updates the Bin (current stock level summary) after posting.
    """
    posting_date = posting_date or today()
    posting_time = posting_time or nowtime()

    qty_before = get_stock_balance(drug_code, warehouse, batch_no)
    qty_after  = flt(qty_before) + flt(qty_change)

    sle = frappe.new_doc("Stock Ledger Entry")
    sle.drug_code         = drug_code
    sle.warehouse         = warehouse
    sle.batch_no          = batch_no
    sle.qty_change        = flt(qty_change)
    sle.qty_after_transaction = qty_after
    sle.valuation_rate    = flt(valuation_rate)
    sle.voucher_type      = voucher_type
    sle.voucher_no        = voucher_no
    sle.posting_date      = posting_date
    sle.posting_time      = posting_time
    sle.is_cancelled      = 0
    sle.remarks           = remarks
    sle.insert(ignore_permissions=True)

    _update_bin(drug_code, warehouse, qty_change)

    return sle.name


def cancel_sle(voucher_type, voucher_no):
    """
    Cancel all SLEs for a voucher by marking is_cancelled=1 and reversing Bin.
    Called when a submitted document is cancelled.
    """
    sles = frappe.get_all(
        "Stock Ledger Entry",
        filters={"voucher_type": voucher_type, "voucher_no": voucher_no, "is_cancelled": 0},
        fields=["name", "drug_code", "warehouse", "qty_change"],
    )
    for sle in sles:
        frappe.db.set_value("Stock Ledger Entry", sle.name, "is_cancelled", 1)
        _update_bin(sle.drug_code, sle.warehouse, -flt(sle.qty_change))


# ── Bin Management ────────────────────────────────────────────────────────────

def _update_bin(drug_code, warehouse, qty_delta):
    """
    Update or create the Bin record for drug_code × warehouse.
    Bin is the fast-read current stock summary.
    """
    existing = frappe.db.get_value(
        "Bin", {"drug_code": drug_code, "warehouse": warehouse}, ["name", "actual_qty"], as_dict=True
    )
    if existing:
        new_qty = flt(existing.actual_qty) + flt(qty_delta)
        frappe.db.set_value("Bin", existing.name, "actual_qty", new_qty)
    else:
        frappe.get_doc({
            "doctype": "Bin",
            "drug_code": drug_code,
            "warehouse": warehouse,
            "actual_qty": flt(qty_delta),
        }).insert(ignore_permissions=True)


def get_bin_qty(drug_code, warehouse):
    """Fast read of current stock from Bin (use for display; use SLE for audit)."""
    return flt(
        frappe.db.get_value("Bin", {"drug_code": drug_code, "warehouse": warehouse}, "actual_qty")
    )


# ── Validation ────────────────────────────────────────────────────────────────

def validate_stock_available(drug_code, warehouse, batch_no, required_qty):
    """
    Pre-flight check before any stock issue.
    Raises ValidationError if balance < required_qty.
    """
    available = get_stock_balance(drug_code, warehouse, batch_no)
    if flt(available) < flt(required_qty):
        frappe.throw(
            _(f"Insufficient stock for {drug_code} "
              f"(Batch {batch_no}) in {warehouse}. "
              f"Available: {available}, Required: {required_qty}.")
        )


def validate_batch_expiry(batch_no):
    """Raise if the batch is expired or disabled."""
    batch = frappe.db.get_value("Batch", batch_no, ["expiry_date", "disabled"], as_dict=True)
    if not batch:
        frappe.throw(_(f"Batch {batch_no} not found."))
    if batch.disabled:
        frappe.throw(_(f"Batch {batch_no} is disabled / quarantined."))
    if batch.expiry_date and is_expired(batch.expiry_date):
        frappe.throw(_(f"Batch {batch_no} has expired ({batch.expiry_date}). Cannot dispense."))


def validate_batch_belongs_to_drug(batch_no, drug_code):
    actual_drug = frappe.db.get_value("Batch", batch_no, "drug_code")
    if actual_drug != drug_code:
        frappe.throw(_(f"Batch {batch_no} does not belong to drug {drug_code}."))