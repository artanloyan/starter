// Copyright (c) 2026, Alool Technologies and contributors
// For license information, please see license.txt

frappe.ui.form.on("Branch", {
	refresh(frm) {
        if (!frm.is_new()) {
			frm.doc.abbr && frm.set_df_property("abbr", "read_only", 1);
        }


	},

    branch_name: function (frm) {
		if (frm.doc.__islocal) {
			// add missing " " arg in split method
			let parts = frm.doc.branch_name.split(" ");
			let abbr = $.map(parts, function (p) {
				return p ? p.substr(0, 1).toUpperCase() : null;
			}).join("");
			frm.set_value("abbr", abbr) ;
		}
	},

});