// Copyright (c) 2026, Alool Technologies and contributors
// For license information, please see license.txt
// pharma_erp/doctype/payment_entry/payment_entry.js
frappe.ui.form.on('Payment Entry', {
    refresh(frm) {
        frm.trigger('toggle_party_fields');
        frm.trigger('update_unallocated');
    },

    payment_type(frm) {
        frm.trigger('toggle_party_fields');
    },

    paid_amount(frm) {
        frm.trigger('update_unallocated');
    },

    toggle_party_fields(frm) {
        const needs_party = ['Receive', 'Pay'].includes(frm.doc.payment_type);
        frm.toggle_display(['party_type', 'party'], needs_party);
        frm.toggle_reqd(['party_type', 'party'], needs_party);
        if (frm.doc.payment_type === 'Receive') {
            frm.set_value('party_type', 'Customer');
        } else if (frm.doc.payment_type === 'Pay') {
            frm.set_value('party_type', 'Supplier');
        }
    },

    update_unallocated(frm) {
        const allocated = (frm.doc.references || [])
            .reduce((s, r) => s + (r.allocated_amount || 0), 0);
        const unalloc = (frm.doc.paid_amount || 0) - allocated;
        frm.set_value('unallocated_amount', Math.round(unalloc * 100) / 100);
    },
});

frappe.ui.form.on('Payment Entry Reference', {
    allocated_amount(frm) { frm.trigger('update_unallocated'); },
    references_remove(frm) { frm.trigger('update_unallocated'); },
});
