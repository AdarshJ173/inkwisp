import Adw from 'gi://Adw?version=1';
import Gtk from 'gi://Gtk?version=4.0';
import {box, button, center, group, hint, icon, intro, label, page, row, style, tool} from './widgets.js';

export function dictionary(ctx) {
    const rules = ctx.data.words;
    const heard = new Adw.EntryRow({title: 'When the model writes'});
    const written = new Adw.EntryRow({title: 'Replace it with'});
    const fields = group('New spelling', heard, written);
    const title = label('Your spellings', 'heading');
    let editing = -1;
    const save = button('Add spelling', () => {
        if (!save.sensitive) return;
        const next = [...rules];
        next[editing === -1 ? rules.length : editing] = {spoken: heard.text.trim(), written: written.text.trim()};
        ctx.save({words: next}, 'Spelling saved for every model.');
    }, 'suggested-action', 'pill');
    const cancel = button('Cancel', () => {
        editing = -1;
        heard.text = written.text = '';
        fields.title = 'New spelling';
        save.label = 'Add spelling';
        cancel.visible = false;
    }, 'flat');
    cancel.visible = save.sensitive = false;
    const validate = () => {
        save.sensitive = Boolean(heard.text.trim() && written.text.trim() && heard.text.trim() !== written.text.trim());
    };
    heard.connect('notify::text', validate);
    written.connect('notify::text', validate);
    heard.connect('entry-activated', () => written.grab_focus());
    written.connect('entry-activated', () => { if (save.sensitive) save.activate(); });
    const sample = hint('Example: “ink wisp” becomes “Inkwisp”.');
    sample.hexpand = true;
    const actions = box(false, 5, sample, cancel, save);
    const list = group('');
    const scroll = page(intro('Personal dictionary',
        'Fix a recurring mistake once. Whole phrases match across all models, regardless of case.'),
        box(true, 12, fields, actions), box(true, 10, title, list),
        hint('Only the pairs you add are saved, in your private settings file. Longer matches win and replacements are never applied twice.'));
    rules.forEach((entry, i) => {
        const edit = tool('document-edit', 'Edit spelling', () => {
            editing = i;
            fields.title = 'Edit spelling';
            save.label = 'Update';
            cancel.visible = true;
            heard.text = entry.spoken;
            written.text = entry.written;
            scroll.vadjustment.value = 0;
            heard.grab_focus();
        });
        const remove = tool('user-trash', 'Remove spelling', async () => {
            if (await ctx.save({words: rules.filter((_, idx) => idx !== i)}, 'Spelling removed.')) {
                const undo = new Adw.Toast({title: 'Restore removed spelling?', button_label: 'Undo', timeout: 6});
                undo.connect('button-clicked', () => ctx.save({words: [...ctx.data.words, entry]}));
                ctx.overlay.add_toast(undo);
            }
        });
        list.add(row(entry.written, entry.spoken, box(false, 2, edit, remove), 'insert-text'));
    });
    if (!rules.length) list.add(row('No spellings yet', 'Add a name, technical term or phrase you use often.', null, 'insert-text'));
    return scroll;
}
