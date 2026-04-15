frappe.provide("frappe.treeview_settings");
frappe.provide("frappe.views.trees");
frappe.provide("clinix");

frappe.treeview_settings["Company"] = {

	ignore_fields: ["parent_company"],
	get_tree_nodes: "clinix.csetup.doctype.company.company.get_children",
	add_tree_node: "clinix.csetup.doctype.company.company.add_node",
	filters: [
		{
			fieldname: "company",
			fieldtype: "Link",
			options: "Company",
			label: __("Company"),
			get_query: function () {
				var filters = {
				  filters: [["Company", "is_group", "=", 1]],
				};
				console.log("Current filters:", filters);
				return filters;
			  },

		},
	],
	breadcrumb: "Setup",
	root_label: "All Companies",
	get_tree_root: false,
	menu_items: [
		{
			label: __("New Company"),
			action: function () {
				frappe.new_doc("Company", true);
			},
			condition: 'frappe.boot.user.can_create.indexOf("Company") !== -1',
		},
	],
	onload: function (treeview) {
		treeview.make_tree();
	},
};
