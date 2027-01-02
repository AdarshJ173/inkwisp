import Adw from 'gi://Adw?version=1';
import Gtk from 'gi://Gtk?version=4.0';
import * as api from './client.js';
import {box, button, center, choice, confirm, deviceNames, family, group, hint, icon,
    intro, label, language, mib, packName, page, row, style, tool} from './widgets.js';

export function configure(ctx, pack) {
    const e = ctx.data.engine;
    const dialog = new Adw.Dialog({title: 'Speech model', content_width: 496, content_height: 565});
    const langs = pack.languages.map(l => [l, language(l)]);
    if (pack.backend !== 'tinyasr') langs.unshift(['auto', 'Detect automatically']);
    const tag = pack.languages.includes(e.language) || e.language === 'auto' ? e.language : pack.languages[0];
    const lang = choice('Language', langs, tag);
    const device = choice('Processor', pack.devices.map(d => [d, deviceNames[d]]),
        pack.backend === e.backend ? e.device : pack.devices[0]);
    const options = group('Recognition', lang, device);
    const tiny = pack.backend === 'tinyasr';
    const quality = tiny ? choice('Decoding', [
        [1, 'Fastest'], [4, 'Balanced'], [6, 'Thorough'],
        ...[2, 3, 5, 7, 8].map(n => [n, 'Beam ' + n]),
    ], e.tiny_beam) : choice('Style', [['clean', 'Clean'], ['verbatim', 'Verbatim']], e.mode);
    options.add(quality);
    const help = hint(tiny ? 'One language at a time. A wider beam tries more possible word sequences, at a cost in CPU time.'
        : 'GPU support depends on the installed worker and drivers. A failed switch keeps the previous model.');
    const verify = button('Verify files', () => {
        dialog.close();
        ctx.change(async () => { await api.cli('models', 'verify', pack.id); }, 'All files match their checksums.');
    }, 'flat');
    const remove = button('Remove', () => confirm(dialog, 'Remove this model?',
        'You can download it again. Files shared with other packs stay installed.', 'Remove', () => {
            dialog.close();
            ctx.change(async () => { await api.cli('models', 'remove', pack.id); }, 'Model removed.');
        }), 'destructive-action', 'flat');
    remove.visible = !pack.active;
    const apply = button(pack.active ? 'Apply changes' : 'Use model', () => {
        dialog.close();
        ctx.save({model: pack.id, language: lang.valueOfSelection(), device: device.valueOfSelection(),
            [tiny ? 'tiny_beam' : 'mode']: quality.valueOfSelection()}, 'Speech model updated.');
    }, 'suggested-action', 'pill');
    apply.sensitive = pack.worker;
    const actions = box(false, 6, verify, remove, new Gtk.Box({hexpand: true}), apply);
    const body = page(intro(packName(pack), family(pack) + '  ·  ' + mib(pack.size_bytes)), options,
        pack.worker ? help : hint('Install the ' + pack.backend + ' worker with ./install.sh --backend ' + pack.backend), actions);
    const content = new Adw.ToolbarView({content: body});
    content.add_top_bar(new Adw.HeaderBar());
    dialog.child = content;
    dialog.present(ctx.win);
}

function packRow(ctx, pack) {
    const installed = pack.installed;
    const subtitle = family(pack) + '  ·  ' + mib(installed ? pack.size_bytes : pack.download_bytes);
    const action = installed ? button(pack.active ? 'Configure' : 'Use…', () => configure(ctx, pack))
        : button('Download', () => get());
    const line = row(packName(pack), subtitle, action);
    line.title_lines = 2;
    if (pack.active) line.add_prefix(style(icon('object-select'), 'success'));
    if (installed) {
        line.activatable_widget = action;
    } else if (!pack.worker) {
        line.subtitle += '  ·  Needs ' + pack.backend + ' worker';
        action.label = 'Setup';
        action.connect('clicked', () => ctx.toast('Install the worker with ./install.sh --backend ' + pack.backend));
    }
    const progress = new Gtk.ProgressBar({valign: center, width_request: 76, visible: false, show_text: true});
    line.add_suffix(progress);
    async function get() {
        if (!pack.worker || ctx.busy || ctx.testing) return;
        action.visible = false;
        progress.visible = true;
        const ok = await ctx.change(async () => {
            await api.download(pack.id, ({percent}) => {
                progress.fraction = percent / 100;
                progress.text = percent < 100 ? percent + '%' : 'Checking';
            });
        }, 'Downloaded and verified. Select the model to use it.');
        if (!ok) {
            action.visible = true;
            progress.visible = false;
        }
    }
    return line;
}

export function models(ctx) {
    const search = new Gtk.SearchEntry({placeholder_text: 'Find a language, model or processor'});
    const installed = group('On this computer');
    const available = group('Available to download');
    const empty = new Adw.StatusPage({icon_name: 'system-search-symbolic', title: 'No matches',
        description: 'Try a language name or code, such as Telugu or te.'});
    const records = ctx.data.packs.slice().sort((a, b) =>
        Number(b.active) - Number(a.active) ||
        Number(b.worker) - Number(a.worker) ||
        Number(b.languages.includes(ctx.data.engine.language)) - Number(a.languages.includes(ctx.data.engine.language)) ||
        packName(a).localeCompare(packName(b)));
    const rows = records.map(pack => {
        const line = packRow(ctx, pack);
        (pack.installed ? installed : available).add(line);
        const match = [packName(pack), family(pack), pack.id, ...pack.languages, ...pack.languages.map(language),
            ...pack.devices, ...pack.devices.map(d => deviceNames[d])].join(' ').toLowerCase();
        return {pack, line, match};
    });
    function filter() {
        let local = false, remote = false;
        const terms = search.text.trim().toLowerCase().split(/\s+/);
        for (const {line, pack, match} of rows) {
            line.visible = terms.every(term => match.includes(term));
            if (!line.visible) continue;
            if (pack.installed) local = true;
            else remote = true;
        }
        installed.visible = local;
        available.visible = remote;
        empty.visible = !local && !remote;
    }
    search.connect('search-changed', filter);
    filter();
    return page(intro('Model library', 'Download once, then dictate offline. Languages in a pack share one download.'),
        search, installed, available, empty, hint('TinyASR packs include a shared Silero speech detector. Sizes show what is still needed. Downloads come from Hugging Face and are verified before use.'));
}
