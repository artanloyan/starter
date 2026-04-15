// Copyright (c) 2026, Alool Technologies and contributors
// For license information, please see license.txt

// pharma_erp/doctype/journal_entry/journal_entry.js
frappe.ui.form.on('Journal Entry', {
    refresh(frm) {
        frm.trigger('show_balance_status');
    },

    show_balance_status(frm) {
        const rows  = frm.doc.accounts || [];
        const dr    = rows.reduce((s, r) => s + (r.debit  || 0), 0);
        const cr    = rows.reduce((s, r) => s + (r.credit || 0), 0);
        const diff  = Math.abs(dr - cr);
        const color = diff < 0.01 ? 'green' : 'red';
        const label = diff < 0.01 ? __('Balanced') : __(`Unbalanced by ${format_currency(diff)}`);
        frm.page.set_indicator(label, color);
    },
});

frappe.ui.form.on('Journal Entry Account', {
    debit(frm)  { frm.trigger('show_balance_status'); },
    credit(frm) { frm.trigger('show_balance_status'); },
    accounts_remove(frm) { frm.trigger('show_balance_status'); },
    accounts_add(frm)    { frm.trigger('show_balance_status'); },
});
