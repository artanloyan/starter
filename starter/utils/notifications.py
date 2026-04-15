"""
starter_erp/utils/notifications.py

All scheduled notification jobs and alert creation.
Registered in hooks.py under scheduler_events.

Jobs:
  run_expiry_alerts        — daily: find near-expiry batches, create Expiry Alert docs
  run_reorder_alerts       — daily: find drugs below reorder level, notify Store Manager
  flag_expired_batches     — daily: disable batches that crossed expiry date
  send_weekly_stock_summary — weekly: email summary to manager
"""

import frappe
from frappe import _
from frappe.utils import today, add_days, flt, cint

from starter.utils.stock import get_near_expiry_batches, get_drugs_below_reorder
from starter.utils.common import notify_role, get_settings


# ── Expiry Alerts ─────────────────────────────────────────────────────────────

def run_expiry_alerts():
    """
    Daily job: check all batches nearing expiry and create/update Expiry Alert docs.
    Alert levels:
      Critical  — ≤ 30 days
      Warning   — ≤ 60 days
      Notice    — ≤ 90 days (or configured threshold)
    """
    settings  = get_settings()
    threshold = cint(settings.expiry_alert_days) or 90
    batches   = get_near_expiry_batches(days=threshold)

    for b in batches:
        days   = cint(b.days_to_expiry)
        level  = "Critical" if days <= 30 else ("Warning" if days <= 60 else "Notice")

        # Skip if an active alert already exists for this batch × warehouse
        existing = frappe.db.get_value(
            "Expiry Alert",
            {"batch_no": b.batch_no, "warehouse": b.warehouse, "status": ["in", ["Active", "Acknowledged"]]},
            "name",
        )
        if existing:
            # Update days_to_expiry and level in case they changed
            frappe.db.set_value("Expiry Alert", existing, {
                "days_to_expiry": days,
                "alert_level":    level,
                "stock_qty":      flt(b.qty),
            })
            continue

        alert = frappe.new_doc("Expiry Alert")
        alert.drug_code      = b.drug_code
        alert.drug_name      = b.drug_name
        alert.batch_no       = b.batch_no
        alert.expiry_date    = b.expiry_date
        alert.days_to_expiry = days
        alert.warehouse      = b.warehouse
        alert.stock_qty      = flt(b.qty)
        alert.alert_level    = level
        alert.status         = "Active"
        alert.insert(ignore_permissions=True)

        # Notify store manager
        notify_role(
            "Store Manager",
            subject=f"[{level}] Batch {b.batch_no} — {b.drug_name} expires in {days} days",
            message=(
                f"Drug: {b.drug_name}<br>"
                f"Batch: {b.batch_no}<br>"
                f"Warehouse: {b.warehouse}<br>"
                f"Expires: {b.expiry_date} ({days} days)<br>"
                f"Remaining stock: {b.qty} units"
            ),
            doc_type="Expiry Alert",
            doc_name=alert.name,
        )

    frappe.db.commit()


def flag_expired_batches():
    """
    Daily job: find batches whose expiry_date has passed today
    and mark them disabled = 1.
    Also mark any open Expiry Alerts for them as Expired.
    """
    expired = frappe.db.sql(
        """
        SELECT name FROM `tabBatch`
        WHERE expiry_date < CURDATE()
          AND disabled = 0
        """,
        as_dict=True,
    )

    for b in expired:
        frappe.db.set_value("Batch", b.name, "disabled", 1)
        # Close any open alerts
        frappe.db.sql(
            """
            UPDATE `tabExpiry Alert`
            SET    status = 'Expired'
            WHERE  batch_no = %s AND status IN ('Active', 'Acknowledged')
            """,
            b.name,
        )

        notify_role(
            "Store Manager",
            subject=f"Batch {b.name} has expired and been disabled",
            message=f"Batch {b.name} passed its expiry date today and has been disabled automatically.",
        )

    if expired:
        frappe.db.commit()


# ── Reorder Alerts ────────────────────────────────────────────────────────────

def run_reorder_alerts():
    """
    Daily job: find drugs at or below reorder level and notify Store Manager.
    Does NOT auto-create Purchase Orders — that remains a human decision.
    """
    drugs = get_drugs_below_reorder()
    if not drugs:
        return

    rows = "".join(
        f"<tr><td>{d.drug_name}</td><td>{d.drug_code}</td>"
        f"<td>{d.current_stock}</td><td>{d.reorder_level}</td>"
        f"<td>{d.reorder_qty}</td></tr>"
        for d in drugs
    )

    message = f"""
    <p>The following drugs are at or below their reorder level:</p>
    <table border="1" cellpadding="4" cellspacing="0">
      <thead>
        <tr>
          <th>Drug</th><th>Code</th>
          <th>Current stock</th><th>Reorder level</th><th>Reorder qty</th>
        </tr>
      </thead>
      <tbody>{rows}</tbody>
    </table>
    <p>Please raise Purchase Orders for these items.</p>
    """

    notify_role(
        "Store Manager",
        subject=f"Reorder alert: {len(drugs)} drug(s) below reorder level",
        message=message,
    )
    frappe.db.commit()


# ── Weekly Summary ────────────────────────────────────────────────────────────

def send_weekly_stock_summary():
    """
    Weekly job: send a stock summary email to the Store Manager.
    Covers: low stock, expiring batches, expired batches.
    """
    near_expiry = get_near_expiry_batches(days=30)
    low_stock   = get_drugs_below_reorder()

    sections = []

    if near_expiry:
        rows = "".join(
            f"<tr><td>{b.drug_name}</td><td>{b.batch_no}</td>"
            f"<td>{b.expiry_date}</td><td>{b.days_to_expiry} days</td>"
            f"<td>{b.qty}</td></tr>"
            for b in near_expiry
        )
        sections.append(f"""
        <h3>Batches expiring within 30 days</h3>
        <table border="1" cellpadding="4"><thead>
          <tr><th>Drug</th><th>Batch</th><th>Expiry</th><th>Days left</th><th>Stock</th></tr>
        </thead><tbody>{rows}</tbody></table>
        """)

    if low_stock:
        rows = "".join(
            f"<tr><td>{d.drug_name}</td><td>{d.current_stock}</td><td>{d.reorder_level}</td></tr>"
            for d in low_stock
        )
        sections.append(f"""
        <h3>Drugs below reorder level</h3>
        <table border="1" cellpadding="4"><thead>
          <tr><th>Drug</th><th>Current stock</th><th>Reorder level</th></tr>
        </thead><tbody>{rows}</tbody></table>
        """)

    if not sections:
        return  # Nothing to report

    body = "<h2>Weekly startercy stock summary</h2>" + "".join(sections)

    managers = frappe.get_all(
        "Has Role",
        filters={"role": "Store Manager", "parenttype": "User"},
        fields=["parent"],
    )
    for m in managers:
        frappe.sendmail(
            recipients=[m.parent],
            subject=f"Weekly stock summary — {today()}",
            message=body,
        )