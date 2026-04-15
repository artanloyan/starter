"""
pharma_erp/utils/finance.py

The accounting engine. Every financial document posts through here.

Design: strict double-entry. Every post_gl_entries() call must contain
balanced debit/credit rows or it raises before touching the database.

Account types used in this app:
  Asset       — Cash, Bank, Accounts Receivable, Inventory
  Liability   — Accounts Payable, VAT Payable
  Income      — Drug Sales
  Expense     — Cost of Goods Sold, Salaries, Overheads
  Equity      — Owner's Equity, Retained Earnings
"""

import frappe
from frappe import _
from frappe.utils import flt, today, nowtime


# ── GL Entry Posting ──────────────────────────────────────────────────────────

def post_gl_entries(voucher_type, voucher_no, entries, posting_date=None, posting_time=None):
    """
    Post a balanced set of GL entries for a voucher.

    entries: list of dicts with keys:
        account       (str, required)
        debit         (float, default 0)
        credit        (float, default 0)
        party_type    (str, optional)  e.g. "Supplier", "Customer"
        party         (str, optional)  name of the party
        against       (str, optional)  description of the counter entry
        remarks       (str, optional)

    Raises ValidationError if entries are unbalanced.
    """
    _validate_balanced(entries)

    posting_date = posting_date or today()
    posting_time = posting_time or nowtime()

    for e in entries:
        gl = frappe.new_doc("GL Entry")
        gl.voucher_type    = voucher_type
        gl.voucher_no      = voucher_no
        gl.account         = e["account"]
        gl.debit           = flt(e.get("debit", 0))
        gl.credit          = flt(e.get("credit", 0))
        gl.party_type      = e.get("party_type", "")
        gl.party           = e.get("party", "")
        gl.against         = e.get("against", "")
        gl.remarks         = e.get("remarks", "")
        gl.posting_date    = posting_date
        gl.posting_time    = posting_time
        gl.is_cancelled    = 0
        gl.insert(ignore_permissions=True)


def cancel_gl_entries(voucher_type, voucher_no):
    """
    Reverse all GL entries for a voucher by posting equal and opposite entries.
    Marks originals as is_cancelled = 1.
    """
    originals = frappe.get_all(
        "GL Entry",
        filters={"voucher_type": voucher_type, "voucher_no": voucher_no, "is_cancelled": 0},
        fields=["name", "account", "debit", "credit", "party_type", "party",
                "against", "remarks", "posting_date"],
    )
    reversal_entries = []
    for g in originals:
        frappe.db.set_value("GL Entry", g.name, "is_cancelled", 1)
        reversal_entries.append({
            "account":    g.account,
            "debit":      flt(g.credit),   # swap
            "credit":     flt(g.debit),    # swap
            "party_type": g.party_type,
            "party":      g.party,
            "against":    g.against,
            "remarks":    f"Reversal of {voucher_type} {voucher_no}",
        })

    if reversal_entries:
        post_gl_entries(voucher_type, f"REV-{voucher_no}", reversal_entries)


def _validate_balanced(entries):
    total_debit  = round(sum(flt(e.get("debit",  0)) for e in entries), 2)
    total_credit = round(sum(flt(e.get("credit", 0)) for e in entries), 2)
    if total_debit != total_credit:
        frappe.throw(
            _(f"Unbalanced GL entries: total debit {total_debit} ≠ total credit {total_credit}.")
        )


# ── Pre-built Entry Patterns ──────────────────────────────────────────────────
# These build the GL entry lists for common transactions.
# Controllers call these, then pass the result to post_gl_entries().

def purchase_invoice_entries(doc):
    """
    When a Purchase Invoice is submitted:
      DR  Inventory / Stock Account      (total amount per item at cost)
      DR  Input VAT Account              (input tax if any)
      CR  Accounts Payable (Supplier)    (grand total)
    """
    settings = _get_accounts()
    _validate_accounts(["inventory_account", "accounts_payable"], settings)
    entries = []

    # Line items → inventory
    for item in doc.items:
        entries.append({
            "account": settings.inventory_account,
            "debit":   flt(item.amount),
            "against": f"Accounts Payable - {doc.supplier}",
            "remarks": f"{item.drug_name} | Batch {item.batch_no}",
        })
        if flt(item.get("tax_amount", 0)):
            entries.append({
                "account": settings.input_vat_account,
                "debit":   flt(item.tax_amount),
                "against": f"Accounts Payable - {doc.supplier}",
            })

    # Accounts Payable
    entries.append({
        "account":    settings.accounts_payable,
        "credit":     flt(doc.grand_total),
        "party_type": "Supplier",
        "party":      doc.supplier,
        "against":    settings.inventory_account,
    })

    return entries


def sales_invoice_entries(doc):
    """
    When a Sales Invoice is submitted:
      DR  Accounts Receivable / Cash     (grand total)
      CR  Drug Sales Income              (subtotal)
      CR  VAT Payable                    (tax amount)
      DR  Cost of Goods Sold             (cost of stock issued — if valuation_rate set)
      CR  Inventory                      (cost of stock issued — if valuation_rate set)
    """
    settings = _get_accounts()
    _validate_accounts(["sales_income", "vat_payable", "cash_account"], settings)
    entries = []

    # Receivable / Cash
    entries.append({
        "account":    _get_payment_account(doc),
        "debit":      flt(doc.grand_total),
        "party_type": "Customer" if doc.customer else "",
        "party":      doc.customer or "",
        "against":    settings.sales_income,
    })

    # Income
    entries.append({
        "account": settings.sales_income,
        "credit":  flt(doc.subtotal) - flt(doc.get("discount_amt", 0)),
        "against": doc.customer or "Walk-in",
    })

    # VAT
    if flt(doc.total_tax):
        entries.append({
            "account": settings.vat_payable,
            "credit":  flt(doc.total_tax),
            "against": doc.customer or "Walk-in",
        })

    # COGS and inventory reduction
    cogs_total = flt(doc.get("total_cost", 0))  # computed in controller
    if cogs_total:
        entries.append({
            "account": settings.cogs_account,
            "debit":   cogs_total,
            "against": settings.inventory_account,
        })
        entries.append({
            "account": settings.inventory_account,
            "credit":  cogs_total,
            "against": settings.cogs_account,
        })

    return entries


def payment_received_entries(doc):
    """
    Payment received from customer:
      DR  Cash / Bank
      CR  Accounts Receivable
    """
    settings = _get_accounts()
    return [
        {
            "account":    _get_mode_account(doc.mode_of_payment),
            "debit":      flt(doc.paid_amount),
            "party_type": "Customer",
            "party":      doc.party,
            "against":    settings.accounts_receivable,
        },
        {
            "account":    settings.accounts_receivable,
            "credit":     flt(doc.paid_amount),
            "party_type": "Customer",
            "party":      doc.party,
            "against":    _get_mode_account(doc.mode_of_payment),
        },
    ]


def payment_made_entries(doc):
    """
    Payment made to supplier:
      DR  Accounts Payable
      CR  Cash / Bank
    """
    settings = _get_accounts()
    return [
        {
            "account":    settings.accounts_payable,
            "debit":      flt(doc.paid_amount),
            "party_type": "Supplier",
            "party":      doc.party,
            "against":    _get_mode_account(doc.mode_of_payment),
        },
        {
            "account":    _get_mode_account(doc.mode_of_payment),
            "credit":     flt(doc.paid_amount),
            "party_type": "Supplier",
            "party":      doc.party,
            "against":    settings.accounts_payable,
        },
    ]


# ── Balance Queries ───────────────────────────────────────────────────────────

def get_account_balance(account, as_of_date=None):
    """
    Return net balance (debit − credit) for an account up to as_of_date.
    Positive = debit balance (assets, expenses)
    Negative = credit balance (liabilities, income, equity)
    """
    as_of_date = as_of_date or today()
    result = frappe.db.sql(
        """
        SELECT COALESCE(SUM(debit) - SUM(credit), 0)
        FROM   `tabGL Entry`
        WHERE  account      = %s
          AND  posting_date <= %s
          AND  is_cancelled  = 0
        """,
        (account, as_of_date),
    )
    return flt(result[0][0]) if result else 0.0


def get_party_balance(party_type, party, account, as_of_date=None):
    """Return outstanding balance for a party (supplier or customer)."""
    as_of_date = as_of_date or today()
    result = frappe.db.sql(
        """
        SELECT COALESCE(SUM(debit) - SUM(credit), 0)
        FROM   `tabGL Entry`
        WHERE  party_type   = %s
          AND  party        = %s
          AND  account      = %s
          AND  posting_date <= %s
          AND  is_cancelled  = 0
        """,
        (party_type, party, account, as_of_date),
    )
    return flt(result[0][0]) if result else 0.0


def get_trial_balance(as_of_date=None):
    """Return all accounts with their debit/credit totals and net balance."""
    as_of_date = as_of_date or today()
    return frappe.db.sql(
        """
        SELECT
            g.account,
            a.account_type,
            a.account_name,
            COALESCE(SUM(g.debit),  0) AS total_debit,
            COALESCE(SUM(g.credit), 0) AS total_credit,
            COALESCE(SUM(g.debit) - SUM(g.credit), 0) AS balance
        FROM
            `tabGL Entry` g
            INNER JOIN `tabAccount` a ON a.name = g.account
        WHERE
            g.posting_date <= %(date)s
            AND g.is_cancelled = 0
        GROUP BY g.account, a.account_type, a.account_name
        ORDER BY a.account_type, a.account_name
        """,
        {"date": as_of_date},
        as_dict=True,
    )


def get_income_statement(from_date, to_date):
    """Income and expense totals for the P&L statement."""
    return frappe.db.sql(
        """
        SELECT
            a.account_type,
            a.account_name,
            g.account,
            COALESCE(SUM(g.credit) - SUM(g.debit), 0) AS amount
        FROM
            `tabGL Entry` g
            INNER JOIN `tabAccount` a ON a.name = g.account
        WHERE
            a.account_type IN ('Income', 'Expense')
            AND g.posting_date BETWEEN %(from_date)s AND %(to_date)s
            AND g.is_cancelled = 0
        GROUP BY a.account_type, a.account_name, g.account
        ORDER BY a.account_type DESC, amount DESC
        """,
        {"from_date": from_date, "to_date": to_date},
        as_dict=True,
    )


def get_balance_sheet(as_of_date=None):
    """Asset, liability, and equity balances for the Balance Sheet."""
    as_of_date = as_of_date or today()
    return frappe.db.sql(
        """
        SELECT
            a.account_type,
            a.account_name,
            g.account,
            COALESCE(SUM(g.debit) - SUM(g.credit), 0) AS balance
        FROM
            `tabGL Entry` g
            INNER JOIN `tabAccount` a ON a.name = g.account
        WHERE
            a.account_type IN ('Asset', 'Liability', 'Equity')
            AND g.posting_date <= %(date)s
            AND g.is_cancelled = 0
        GROUP BY a.account_type, a.account_name, g.account
        ORDER BY a.account_type, a.account_name
        """,
        {"date": as_of_date},
        as_dict=True,
    )


# ── Internal Helpers ──────────────────────────────────────────────────────────

_accounts_cache = None


def _get_accounts():
    """
    Fetch GL account configuration from Pharma POS Settings.
    Raises a clear error if any critical account is not configured.
    This prevents silent None-account GL entries from crashing the background job.
    """
    global _accounts_cache
    if not _accounts_cache:
        s = frappe.get_single("Pharma POS Settings")
        _accounts_cache = frappe._dict({
            "inventory_account":   s.get("inventory_account"),
            "input_vat_account":   s.get("input_vat_account"),
            "accounts_payable":    s.get("accounts_payable"),
            "accounts_receivable": s.get("accounts_receivable"),
            "sales_income":        s.get("sales_income"),
            "vat_payable":         s.get("vat_payable"),
            "cogs_account":        s.get("cogs_account"),
            "cash_account":        s.get("cash_account"),
        })
    return _accounts_cache


def _validate_accounts(required_keys, accounts):
    """
    Called before posting GL entries.
    Raises a descriptive error if any required account is not configured,
    rather than letting a None account silently crash the GL insert.
    """
    missing = [k for k in required_keys if not accounts.get(k)]
    if missing:
        field_map = {
            "inventory_account":   "inventory_account",
            "input_vat_account":   "input_vat_account",
            "accounts_payable":    "accounts_payable",
            "accounts_receivable": "accounts_receivable",
            "sales_income":        "sales_income_account",
            "vat_payable":         "vat_payable_account",
            "cogs_account":        "cogs_account",
            "cash_account":        "cash_account",
        }
        settings_fields = [field_map.get(k, k) for k in missing]
        frappe.throw(
            f"GL posting failed. The following accounts are not configured in "
            f"Pharma POS Settings: {', '.join(settings_fields)}. "
            f"Go to Pharma POS Settings and set all required account fields."
        )


def _get_payment_account(doc):
    """Resolve the correct debit account based on payment mode."""
    mode = doc.get("payment_mode") or "Cash"
    return _get_mode_account(mode)




def _get_mode_account(mode_of_payment):
    accounts = _get_accounts()
    mapping = {
        "Cash":      accounts.cash_account,
        "M-Pesa":    frappe.db.get_value("Mode of Payment Account", {"parent": "M-Pesa"}, "default_account"),
        "Insurance": accounts.accounts_receivable,
        "Credit":    accounts.accounts_receivable,
    }
    return mapping.get(mode_of_payment, accounts.cash_account)


def clear_accounts_cache():
    global _accounts_cache
    _accounts_cache = None