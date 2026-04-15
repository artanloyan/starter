frappe.provide("clinix.caccounts");
frappe.listview_settings["Company"] = {
	onload() {
		frappe.breadcrumbs.add("Accounts");
	},
};
