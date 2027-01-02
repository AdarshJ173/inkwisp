import Adw from 'gi://Adw?version=1';
import GLib from 'gi://GLib';
import Gtk from 'gi://Gtk?version=4.0';
import * as api from './client.js';
import {box, button, center, choice, clear, group, hint, intro, label,
    language, packName, page, row, style} from './widgets.js';
import {configure} from './models.js';

function shortName(p) {
    if (p.backend === 'tinyasr') return 'TinyASR · CPU';
    return packName(p) + (p.backend === 'onnx' ? ' (ONNX)' : '');
}

function result(ctx, model, data) {
    const top = label(shortName(model), 'heading');
    top.hexpand = true;
    if (data.error) return group('', row(shortName(model), data.error, null, 'dialog-warning'));
    const ms = Math.round(data.warm_ms) + ' ms';
    const score = label(data.reference_words ?
        data.errors + (data.errors === 1 ? ' edit' : ' edits') + '  ·  ' + ms : ms, 'caption-heading', 'accent');
    const body = style(box(true, 10, box(false, 8, top, score)), 'card', 'check-result');
    if (data.original !== data.corrected) {
        body.append(hint('Heard: ' + data.original));
        if (data.reference_words) {
            const change = data.raw_errors - data.errors;
            body.append(label(change === 0 ? 'Spelling changed. Same error count.' :
                Math.abs(change) + (change > 0 ? ' fewer' : ' more') + ' word edits after corrections',
            change < 0 ? 'warning' : 'success', 'caption-heading'));
        }
    }
    const output = label(data.corrected || 'No words recognized.', 'result-text');
    output.selectable = true;
    body.append(output);
    const meta = [data.provider, Math.round(data.load_ms) + ' ms to load'];
    if (data.rss_kb) meta.push(Math.round(data.rss_kb / 1024) + ' MiB resident');
    const foot = hint(meta.join('  ·  '));
    foot.hexpand = true;
    const action = model.active ? label('Current model', 'caption-heading', 'dim-label') :
        button('Use…', () => configure(ctx, model));
    body.append(box(false, 4, foot, action));
    return body;
}

export function voiceCheck(ctx) {
    const installed = ctx.data.packs.filter(p => p.installed && p.worker);
    const langs = [...new Set(installed.flatMap(p => p.languages))];
    if (!installed.length) return page(intro('Voice check', 'Download a model to test recognition.'),
        button('Browse models', () => ctx.visit(1), 'suggested-action'));
    const current = ctx.data.engine.language;
    const lang = choice('Language', langs.map(l => [l, language(l)]), langs.includes(current) ? current : 'en', rebuild);
    const selectors = group('Compare installed models', lang);
    let left, right;
    function rebuild() {
        if (left) selectors.remove(left);
        if (right) selectors.remove(right);
        const choices = installed.filter(m => m.languages.includes(lang.valueOfSelection()));
        const primary = choices.find(m => m.active) ?? choices[0];
        const second = choices.find(m => m.backend !== primary.backend) ?? choices.find(m => m !== primary);
        const names = choices.map(m => [m.id, shortName(m)]);
        left = choice('First model', names, primary.id);
        right = choice('Second model', [['', 'None'], ...names], second?.id ?? '');
        right.sensitive = choices.length > 1;
        selectors.add(left);
        selectors.add(right);
    }
    rebuild();
    const reference = new Adw.EntryRow({title: 'Words you plan to say (optional)'});
    const results = box(true, 12);
    const info = hint('Use one short sentence. A reference lets you count word errors before and after your dictionary.');
    const record = button('Record 10 seconds', () => start(null), 'suggested-action', 'pill');
    const wav = button('Open WAV…', () => {
        const filter = new Gtk.FileFilter();
        filter.add_suffix('wav');
        const dialog = new Gtk.FileDialog({title: 'Choose up to 30 seconds of speech', default_filter: filter});
        dialog.open(ctx.win, null, (fileDialog, res) => {
            try {
                const path = fileDialog.open_finish(res)?.get_path();
                if (path) start(path);
            } catch (e) {
                if (!e.matches(Gtk.DialogError, Gtk.DialogError.DISMISSED)) ctx.toast(e.message);
            }
        });
    }, 'pill');
    const controls = box(false, 8, record, wav);
    controls.halign = center;
    const cancel = button('Discard', () => ctx.stopTest?.(), 'flat');
    const finish = button('Finish', () => {
        process?.send_signal(10); // SIGUSR1 on Linux x86_64 and aarch64
        measuring();
    }, 'pill');
    const progress = label('Checking…', 'heading');
    const working = box(false, 8, new Gtk.Spinner({spinning: true}), progress, finish, cancel);
    working.halign = center;
    working.visible = false;
    const form = box(true, 22, selectors, box(true, 8, group('Reference', reference), info));
    const scroll = page(intro('Voice check', 'One sample, the same words for every model. Nothing is pasted or saved.'),
        form, controls, working, results);
    let timer = 0, process = null;
    function measuring() {
        if (timer) GLib.source_remove(timer);
        timer = 0;
        progress.label = 'Comparing…';
        finish.visible = false;
    }
    async function start(path) {
        if (ctx.busy || ctx.testing || ['listening', 'transcribing'].includes(ctx.status?.state))
            return ctx.toast('Finish the current operation first.');
        const ids = [left.valueOfSelection(), right.valueOfSelection()].filter(Boolean);
        if (ids[0] === ids[1]) return ctx.toast('Choose two different models or select None.');
        const args = ['--language', lang.valueOfSelection(), ...ids.flatMap(id => ['--model', id]),
            ...(path ? ['--wav', path] : ['--listen', '10'])];
        let discard = false;
        ctx.testing = true;
        ctx.stopTest = () => {
            discard = true;
            process?.force_exit();
        };
        ctx.render();
        clear(results);
        controls.visible = selectors.sensitive = reference.sensitive = false;
        working.visible = true;
        measuring();
        if (!path) {
            progress.label = 'Listening · 10 s';
            let left = 10;
            timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 1000, () => {
                left--;
                if (left <= 0) {
                    timer = 0;
                    measuring();
                    return GLib.SOURCE_REMOVE;
                }
                finish.visible = true;
                progress.label = 'Listening · ' + left + ' s';
                return GLib.SOURCE_CONTINUE;
            });
        }
        try {
            const report = await api.compare(args, reference.text, child => process = child);
            if (discard || ctx.closed) return;
            const wipe = button('Clear', () => {
                clear(results);
                reference.text = '';
                form.visible = controls.visible = true;
                scroll.vadjustment.value = 0;
            }, 'flat');
            const heading = label((report.audio_ms / 1000).toFixed(1) + ' s sample  ·  ' + language(report.language), 'heading');
            heading.hexpand = true;
            results.append(box(false, 8, heading, wipe));
            if (reference.text.trim())
                results.append(box(true, 4, hint('Reference'), label(reference.text.trim())));
            for (const data of report.models)
                results.append(result(ctx, installed.find(p => p.id === data.id), data));
            results.append(hint('Median of three warm decodes after one warmup. No microphone or paste time. Edits count added, missing and changed words, ignoring case and punctuation.'));
            // Keep both results in view. Don't let an edited reference appear
            // beside the error counts for an earlier, different sentence.
            form.visible = false;
            scroll.vadjustment.value = 0;
        } catch (e) {
            if (!discard && !ctx.closed) ctx.toast(e.message);
        } finally {
            if (timer) GLib.source_remove(timer);
            timer = 0;
            process = ctx.stopTest = null;
            ctx.testing = false;
            if (!ctx.closed) {
                working.visible = false;
                selectors.sensitive = reference.sensitive = true;
                controls.visible = form.visible;
                ctx.render();
            }
        }
    }
    return scroll;
}
