import frappe
from frappe import _
from starter.controllers.utils import get_fiscal_year
from starter.controllers.entries.gl_entry import create_gl_entry





def on_submit_document(doc, method):
    try:
        create_gl_entry(doc, doc.doctype)
        # create_gl_tax(doc, doc.doctype)
        # create_expense_entry(doc, doc.doctype)
        # update_ref_outstanding(doc, doc.doctype)
 
    except Exception as e:
        frappe.throw(_("An error occurred while creating entries: {0}").format(str(e)))

def on_cancel_document(doc, method):
    try:
        # reverse_ref_outstanding(doc, doc.doctype)
        # revert_payment_ledger_status(doc, doc.doctype)
        delete_associated_records(doc, doc.doctype)
        # reverse_ref_outstanding(doc, doc.doctype)
    except Exception as e:
        frappe.throw(_("An error occurred while deleting associated records: {0}").format(str(e)))

@frappe.whitelist()
def reset_to_draft(doctype, docname):
    if not frappe.has_permission(doctype, 'write'):
        frappe.throw(_("No write permission for {0}").format(doctype))

    doc = frappe.get_doc(doctype, docname)
    if doc.docstatus != 1:
        frappe.throw(_("Only submitted documents can be reset to Draft"))

    frappe.msgprint(_("Resetting document to Draft..."))

    # Call the additional functions
    # reverse_ref_outstanding(doc, doc.doctype)
    # revert_payment_ledger_status(doc, doc.doctype)
    delete_associated_records(doc, doc.doctype)

    doc.cancel()
    frappe.db.set_value(doctype, docname, "docstatus", 0)
    doc.reload()
    doc.save(ignore_permissions=True)

    frappe.msgprint(_("Document reset to Draft"))
    return doc.name

@frappe.whitelist()
def delete_associated_records(doc, voucher_type):
    if hasattr(doc, 'name'):
        filters = {"voucher_no": doc.name, "voucher_type": voucher_type}

        frappe.db.sql(f"""DELETE FROM `tabGL Entry` WHERE voucher_no=%s AND voucher_type=%s""", (doc.name, voucher_type))
        # frappe.db.sql(f"""DELETE FROM `tabLiability History` WHERE voucher_no=%s AND voucher_type=%s""", (doc.name, voucher_type))
        frappe.db.sql(f"""DELETE FROM `tabExpense Ledger Entry` WHERE voucher_no=%s AND voucher_type=%s""", (doc.name, voucher_type))
        # frappe.db.sql(f"""DELETE FROM `tabPayment Ledger` WHERE voucher_name=%s AND voucher_type=%s""", (doc.name, voucher_type))
        # frappe.db.sql(f"""DELETE FROM `tabPayment Ledger Entry` WHERE voucher_name=%s AND voucher_type=%s""", (doc.name, voucher_type))
        # frappe.db.sql(f"""DELETE FROM `tabTransaction Reference` WHERE voucher_name=%s AND voucher_type=%s""", (doc.name, voucher_type))
        # frappe.db.sql(f"""DELETE FROM `tabStock Ledger Entry` WHERE voucher_name=%s AND voucher_type=%s""", (doc.name, voucher_type))

        frappe.db.commit()
  