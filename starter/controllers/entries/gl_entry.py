import frappe
from frappe import _
from starter.controllers.utils import get_fiscal_year





@frappe.whitelist()
def create_gl_entry(doc, voucher_type):

    default_company = frappe.db.get_single_value("Global Defaults", "default_company")

    fiscal_year = get_fiscal_year(doc.date)

    for item in doc.accounting_entries:
        gl_entry = frappe.get_doc({
            'doctype': 'GL Entry',
            'posting_date': doc.date,
            'account': item.account, 
            'debit': item.debit,
            'credit': item.credit,
            'debit_in_account_currency': item.debit,
            'credit_in_account_currency': item.credit,
            'cheque_no': doc.cheque_no,
            'voucher_type': voucher_type,
            'voucher_no': doc.name,
            # 'voucher_name': doc.name,
            'branch': doc.branch,
            'company': default_company,
            'party_type': doc.party_type,
            'party': doc.party,
            'purpose': doc.purpose,
            'payment_type':doc.payment_type,
            # 'type':doc.payment_type,
            'fiscal_year':fiscal_year,
            'sub_total': doc.sub_total,
            'grand_total': doc.grand_total,
            'against_voucher_type': doc.doctype_name,
            'against_voucher': doc.reference_name,
            'show_report':1,
            'type': getattr(doc, 'type', None),

            'remarks': f'Created from {voucher_type}'
        })
        gl_entry.insert(ignore_permissions=True)
       
        # Notify user that a new GL Entry has been created
        frappe.msgprint(f"A new GL Entry has been created for the {voucher_type} with name {doc.name}", alert=True)

