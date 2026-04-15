



import frappe
from frappe import _

from json import loads
from frappe.utils import today
from frappe.utils import money_in_words


from frappe.utils import (
	add_days,
	cint,
	create_batch,
	cstr,
	flt,
	formatdate,
	get_datetime,
	get_number_format_info,
	getdate,
	now,
	nowdate,
)



@frappe.whitelist()
def get_fiscal_year():
    today_date = today()
    fiscal_year = frappe.db.sql("""
        SELECT name
        FROM `tabFiscal Year`
        WHERE %s BETWEEN year_start_date AND year_end_date
        """, today_date, as_dict=True)

    if fiscal_year:
        return fiscal_year[0].name
    else:
        frappe.throw("Current fiscal year not found")
        
@frappe.whitelist()
def get_account_balance(account):
    balance = frappe.db.sql("""
        SELECT SUM(debit) - SUM(credit)
        FROM `tabGL Entry`
        WHERE account = %s AND show_report = 1
    """, account)

    return balance[0][0] if balance and balance[0][0] else 0

@frappe.whitelist()
def amount_in_word(currency):
    amount_in_words = money_in_words(currency , "ETB" ,"Cent" )
    return amount_in_words


@frappe.whitelist()
def utils_get_referenced_doc(doctype_name, reference_name):
    try:
        doc = frappe.get_doc(doctype_name, reference_name)

        data = {
            "hd": {},
            "tables": {}
        }

        for field in frappe.get_meta(doctype_name).fields:
            fieldname = field.fieldname

            if field.fieldtype == "Table":
                data["tables"][fieldname] = doc.get(fieldname)
            elif fieldname in ["name", "doctype"]:
                continue
            else:
                data["hd"][fieldname] = doc.get(fieldname)

        return data

    except Exception as e:
        frappe.log_error(message=f"Error fetching referenced doctype details: {str(e)}", title="Fetch Doctype Error")
        frappe.throw(_("Error fetching referenced doctype details. Please try again."))

@frappe.whitelist()
def utils_get_referenced_doctype(doctype_name, reference_name):
    try:
        # Fetch the document based on doctype_name and reference_name
        doc = frappe.get_doc(doctype_name, reference_name)

        # Initialize lists to hold items and head data
        items_data = []
        head_data = {}

        # Iterate over all fields of the fetched document's metadata
        for field in frappe.get_meta(doctype_name).fields:
            fieldname = field.fieldname
            if fieldname == "items":
                # Process items table
                items_data = doc.get("items")
            elif fieldname in ["name", "doctype"]:
                # Skip fields like 'name' and 'doctype'
                continue
            else:
                # Add field to head_data
                head_data[fieldname] = doc.get(fieldname)

        # Return fetched data including items and head data
        return {
            "items": items_data,
            "hd": head_data
        }

    except Exception as e:
        frappe.log_error(f"Error fetching referenced doctype details: {str(e)}", title="Fetch Doctype Error")
        frappe.throw(_("Error fetching referenced doctype details. Please try again."))


@frappe.whitelist()
def check_existing_reference(target_doctype, doctype_name, reference_name):
    records = frappe.get_all(
        target_doctype,
        filters={
            "doctype_name": doctype_name,
            "reference_name": reference_name
        },
        fields=["name"]
    )
    return {"records": records}

