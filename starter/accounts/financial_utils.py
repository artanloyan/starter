# In your_app/utils/financial_utils.py

import frappe
from frappe import _
import re
import functools
import json
from frappe.utils import flt
from datetime import datetime, timedelta, date
from frappe.utils import getdate, add_months, add_days, formatdate, get_first_day, cint

def get_account_balance(account_name, company, end_date=None):
    filters = {
        'company': company,
        'account': account_name
    }
    date_condition = ""
    if end_date:
        end_date = end_date if isinstance(end_date, date) else end_date.date()
        date_condition = " AND date <= %(end_date)s"
        filters['end_date'] = end_date

    # Get the sum of debits and credits separately for debugging
    gl_entries = frappe.db.sql(f"""
        SELECT SUM(debit) as total_debit, SUM(credit) as total_credit
        FROM `tabGL Entry` 
        WHERE company=%(company)s AND account=%(account)s {date_condition}
    """, filters)
    
    # Calculate the balance as total_debit - total_credit
    if gl_entries and gl_entries[0][0] is not None and gl_entries[0][1] is not None:
        total_debit = gl_entries[0][0] or 0
        total_credit = gl_entries[0][1] or 0
        balance = total_debit - total_credit
        
        # Log the calculation for debugging
        frappe.logger().debug(f"Account: {account_name}, Total Debit: {total_debit}, Total Credit: {total_credit}, Balance: {balance}")
        
        return balance
    else:
        return 0

# In your_app/utils/financial_utils.py

def get_transactions(account_name, start_date, end_date, company=None):
    filters = {
        'account': account_name,
        'date': ['between', [start_date, end_date]]
    }
    if company:
        filters['company'] = company

    transactions = frappe.get_all('GL Entry', filters=filters, fields=[
        'date', 'debit', 'credit', 'voucher_type', 'voucher_no', 'remarks'
    ])

    return transactions


# In your_app/utils/financial_utils.py

def calculate_income_statement(start_date, end_date, company=None):
    revenue_accounts = frappe.get_all('Account', filters={'account_type': 'Income'}, fields=['name'])
    expense_accounts = frappe.get_all('Account', filters={'account_type': 'Expense'}, fields=['name'])

    total_revenue = sum(get_account_balance(acc.name, start_date, end_date, company) for acc in revenue_accounts)
    total_expenses = sum(get_account_balance(acc.name, start_date, end_date, company) for acc in expense_accounts)

    net_profit = total_revenue - total_expenses

    return {
        'total_revenue': total_revenue,
        'total_expenses': total_expenses,
        'net_profit': net_profit
    }

# In your_app/utils/financial_utils.py

def calculate_balance_sheet(as_of_date, company=None):
    asset_accounts = frappe.get_all('Account', filters={'root_type': 'Asset'}, fields=['name'])
    liability_accounts = frappe.get_all('Account', filters={'root_type': 'Liability'}, fields=['name'])
    equity_accounts = frappe.get_all('Account', filters={'root_type': 'Equity'}, fields=['name'])

    total_assets = sum(get_account_balance(acc.name, '1900-01-01', as_of_date, company) for acc in asset_accounts)
    total_liabilities = sum(get_account_balance(acc.name, '1900-01-01', as_of_date, company) for acc in liability_accounts)
    total_equity = sum(get_account_balance(acc.name, '1900-01-01', as_of_date, company) for acc in equity_accounts)

    return {
        'total_assets': total_assets,
        'total_liabilities': total_liabilities,
        'total_equity': total_equity
    }

# In your_app/utils/financial_utils.py



def calculate_cash_flow_statement(start_date, end_date, company=None, cost_center=None, project=None, finance_book=None):
    def get_cash_flows(account_type):
        accounts = frappe.get_all('Account', filters={'account_type': account_type}, fields=['name'])
        account_balances = [
            {
                'account': acc.name,
                'balance': get_account_balance(acc.name, start_date, end_date, company, cost_center, project, finance_book)
            }
            for acc in accounts
        ]
        total_balance = sum(acc['balance'] for acc in account_balances)
        return account_balances, total_balance

    operating_accounts, net_cash_from_operating = get_cash_flows('Operating')
    investing_accounts, net_cash_from_investing = get_cash_flows('Fixed Asset')
    financing_accounts, net_cash_from_financing = get_cash_flows('Financing')

    net_change_in_cash = net_cash_from_operating + net_cash_from_investing + net_cash_from_financing

    return {
        'net_cash_from_operating': net_cash_from_operating,
        'net_cash_from_investing': net_cash_from_investing,
        'net_cash_from_financing': net_cash_from_financing,
        'net_change_in_cash': net_change_in_cash,
        'operating_accounts': operating_accounts,
        'investing_accounts': investing_accounts,
        'financing_accounts': financing_accounts
    }


def get_period_list(from_fiscal_year, to_fiscal_year, period_start_date, period_end_date, filter_based_on, periodicity, company):
    period_list = []

    if filter_based_on == 'Fiscal Year':
        fiscal_year = frappe.get_doc('Fiscal Year', from_fiscal_year)
        start_date = fiscal_year.year_start_date
        end_date = fiscal_year.year_end_date
    elif filter_based_on == 'Date Range':
        start_date = getdate(period_start_date)
        end_date = getdate(period_end_date)

    months_to_add = {"Yearly": 12, "Half-Yearly": 6, "Quarterly": 3, "Monthly": 1}[periodicity]

    current_date = start_date
    while current_date <= end_date:
        period_end = add_months(current_date, months_to_add) - timedelta(days=1)
        if period_end > end_date:
            period_end = end_date
        period_list.append({
            'from_date': current_date,
            'to_date': period_end,
            'key': current_date.strftime('%b_%Y').lower(),
            'label': get_label(periodicity, current_date, period_end),
            'year_start_date': start_date,
            'year_end_date': end_date
        })
        current_date = add_months(current_date, months_to_add)

    return period_list

def get_label(periodicity, from_date, to_date):
    if periodicity == "Yearly":
        if formatdate(from_date, "YYYY") == formatdate(to_date, "YYYY"):
            label = formatdate(from_date, "YYYY")
        else:
            label = formatdate(from_date, "YYYY") + "-" + formatdate(to_date, "YYYY")
    else:
        label = formatdate(from_date, "MMM YY") + "-" + formatdate(to_date, "MMM YY")

    return label


# Add functions to fetch income, expense, and cash flow data

def get_data(company, account_type, dr_or_cr, period_list, filters, accumulated_values, ignore_closing_entries, ignore_accumulated_values_for_fy):
    # This function should fetch data based on account type, debit/credit, and other filters
    # Here we mock the implementation for simplicity
    data = []
    for period in period_list:
        data.append({
            "key": period["key"],
            "amount": 1000  # Mock value, replace with actual calculation
        })
    return data

def get_net_profit_loss(income, expense, period_list, company):
    net_profit_loss = {}
    for period in period_list:
        net_profit_loss[period["key"]] = sum(i["amount"] for i in income if i["key"] == period["key"]) - sum(e["amount"] for e in expense if e["key"] == period["key"])
    return net_profit_loss











import frappe
import re
import functools

def get_accounts(company):
    accounts = frappe.db.sql("""
        SELECT name, account_number, parent_account, root_type, report_type, account_name, account_type, is_group
        FROM `tabAccount`
        WHERE company=%s
        ORDER BY lft
    """, (company,), as_dict=True)
    return accounts

def filter_accounts(accounts, depth=20):
    parent_children_map = {}
    accounts_by_name = {}
    for d in accounts:
        accounts_by_name[d['name']] = d
        parent_children_map.setdefault(d['parent_account'] or None, []).append(d)

    filtered_accounts = []

    def add_to_list(parent, level):
        if level < depth:
            children = parent_children_map.get(parent) or []
            sort_accounts(children, is_root=True if parent is None else False)

            for child in children:
                child['indent'] = level
                filtered_accounts.append(child)
                add_to_list(child['name'], level + 1)

    add_to_list(None, 0)

    return filtered_accounts, accounts_by_name, parent_children_map

def sort_accounts(accounts, is_root=False, key="name"):
    """Sort root types as Asset, Liability, Equity, Income, Expense"""

    def compare_accounts(a, b):
        if re.split(r"\W+", a[key])[0].isdigit():
            # if chart of accounts is numbered, then sort by number
            return int(a[key] > b[key]) - int(a[key] < b[key])
        elif is_root:
            if a['report_type'] != b['report_type'] and a['report_type'] == "Balance Sheet":
                return -1
            if a['root_type'] != b['root_type'] and a['root_type'] == "Asset":
                return -1
            if a['root_type'] == "Liability" and b['root_type'] == "Equity":
                return -1
            if a['root_type'] == "Income" and b['root_type'] == "Expense":
                return -1
        else:
            # sort by key (number) or name
            return int(a[key] > b[key]) - int(a[key] < b[key])
        return 1

    accounts.sort(key=functools.cmp_to_key(compare_accounts))
    
    
    
    
@frappe.whitelist()
def save_report_filters(report_name, filter_name, filters):
    user = frappe.session.user
    existing_filter = frappe.db.exists("Saved Report Filters", {
        "report_name": report_name,
        "user": user,
        "filter_name": filter_name
    })

    if existing_filter:
        doc = frappe.get_doc("Saved Report Filters", existing_filter)
        doc.filters = json.dumps(filters)
        doc.save()
    else:
        doc = frappe.get_doc({
            "doctype": "Saved Report Filters",
            "report_name": report_name,
            "user": user,
            "filter_name": filter_name,
            "filters": json.dumps(filters)
        })
        doc.insert()
    return "Filters saved successfully"

@frappe.whitelist()
def get_saved_report_filters(report_name):
    user = frappe.session.user
    filters = frappe.get_all("Saved Report Filters", filters={
        "report_name": report_name,
        "user": user
    }, fields=["name", "filter_name", "filters"])
    return filters

@frappe.whitelist()
def apply_saved_filter(filter_id):
    doc = frappe.get_doc("Saved Report Filters", filter_id)
    return json.loads(doc.filters)





@frappe.whitelist()
def get_default_fiscal_year():
    """Return default fiscal year from Global Defaults"""
    return frappe.db.get_single_value("Global Defaults", "fiscal_year")
