import Adw from 'gi://Adw?version=1';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Gtk from 'gi://Gtk?version=4.0';
import * as api from './client.js';
import {box, button, choice, confirm, group, hint, intro, label, language, linkRow, packName, page, row, tool} from './widgets.js';
import {configure} from './models.js';

export async function bindings() {
    const path = GLib.build_filenamev([GLib.get_user_data_dir(),
        'gnome-shell/extensions/inkwisp-dock@inkwisp.app/bindings.js']);
    return GLib.file_test(path, GLib.FileTest.IS_REGULAR) ?
        import(Gio.File.new_for_path(path).get_uri()) : null;
}

function runtime(ctx) {
    const d = new Adw.Dialog({title: 'Audio & performance', content_width: 570, content_height: 665});
    const patch = {};
    const info = label('', 'error', 'caption');
    const save = button('Apply', async () => {
        if (ctx.busy) return;
        save.sensitive = false;
        const ok = await ctx.save(patch, 'Audio and performance settings updated.');
        if (ok) d.close();
        else {
            info.label = 'Not applied. Check the ranges and finish any active recording.';
            save.sensitive = true;
        }
    }, 'suggested-action');
    save.sensitive = false;
    const update = (key, value) => {
        patch[key] = value;
        save.sensitive = true;
    };
    function spin(section, key, title, lower, upper, step = 1, digits = 0, subtitle = '') {
        const widget = new Adw.SpinRow({title, subtitle, use_markup: false, digits,
            adjustment: new Gtk.Adjustment({lower, upper, step_increment: step,
                page_increment: step * 5, value: ctx.data[section][key] ?? 0})});
        widget.connect('notify::value', () => update(key, Number(widget.value.toFixed(digits))));
        return widget;
    }
    const advanced = new Adw.ExpanderRow({title: 'Engine timeouts', subtitle: 'Milliseconds'});
    const meters = new Adw.ExpanderRow({title: 'Dock signal and feedback'});
    const exclude = new Adw.ExpanderRow({title: 'Applications', subtitle: 'Comma-separated IDs or window classes'});
    for (const [key, title, lo, hi, step] of [
        ['startup_timeout_ms', 'Startup', 1000, 600000, 1000],
        ['infer_timeout_ms', 'Recognition', 1000, 600000, 1000],
        ['cancel_grace_ms', 'Cancel grace period', 0, 5000, 50],
    ]) advanced.add_row(spin('engine', key, title, lo, hi, step));
    meters.add_row(spin('audio', 'spectrum_hz', 'Updates per second', 10, 60, 5));
    meters.add_row(spin('audio', 'spectrum_bins', 'Default frequency bands', 8, 32));
    for (const [key, title, lo, hi, step] of [
        ['debounce_ms', 'Toggle debounce (ms)', 0, 1000, 10],
        ['auto_idle_ms', 'Result duration (ms)', 100, 15000, 100],
        ['cancel_idle_ms', 'Cancel duration (ms)', 50, 10000, 50],
        ['deliver_timeout_ms', 'Delivery timeout (ms)', 500, 30000, 100],
    ]) meters.add_row(spin('delivery', key, title, lo, hi, step));
    for (const [key, title] of [['terminal_classes', 'Terminals'], ['sensitive_classes', 'Additional private apps']]) {
        const fixed = key === 'sensitive_classes' ? ctx.data.protected : [];
        const field = new Adw.EntryRow({title, text: ctx.data.delivery[key].filter(x => !fixed.includes(x)).join(', ')});
        field.connect('notify::text', () => update(key, [...new Set([...fixed, ...field.text.split(',').map(v => v.trim()).filter(Boolean)])]));
        exclude.add_row(field);
    }
    const settings = page(info,
        group('Resources',
            spin('engine', 'threads', 'CPU threads', 0, 64, 1, 0, '0 lets the worker decide'),
            spin('engine', 'idle_unload_s', 'Unload after (seconds)', 0, 86400, 30, 0, '0 keeps the model warm'),
            spin('audio', 'max_recording_s', 'Recording limit (seconds)', 10, 7200, 30)),
        group('Speech detection',
            spin('audio', 'speech_rms_threshold', 'Speech level', 0.0001, 0.25, 0.0005, 4, 'Lower for quiet speech'),
            spin('audio', 'silence_rms_threshold', 'Silence level', 0.00001, 0.25, 0.0005, 5, 'Keep below speech level'),
            spin('audio', 'min_speech_ms', 'Minimum speech (ms)', 20, 2000, 20)),
        group('Long recordings',
            spin('audio', 'chunk_min_speech_s', 'Earliest split (s)', 1, 34, 1, 1),
            spin('audio', 'chunk_target_s', 'Target length (s)', 1, 34, 1, 1),
            spin('audio', 'chunk_max_s', 'Maximum length (s)', 1, 34, 1, 1),
            spin('audio', 'chunk_pause_ms', 'Pause before split (ms)', 100, 3000, 50)),
        group('Advanced', meters, advanced, exclude));
    const bar = new Adw.HeaderBar({show_end_title_buttons: false, show_start_title_buttons: false});
    bar.pack_start(button('Cancel', () => d.close()));
    bar.pack_end(save);
    d.child = new Adw.ToolbarView({content: settings});
    d.child.add_top_bar(bar);
    d.present(ctx.win);
}

function portable() {
    return group('Desktop shortcuts',
        row('Toggle dictation', 'inkwisp toggle', null, 'preferences-desktop-keyboard'),
        row('Push to talk', 'Bind “inkwisp start” on press and “inkwisp stop” on release.'),
        row('Discard recording', 'inkwisp cancel'),
        row('Clipboard only', 'Bind these commands in your desktop settings. Use wl-copy on Wayland, xclip or xsel on X11. No keystrokes are injected.'));
}

function shell(ctx) {
    const s = ctx.dock;
    const control = new Adw.SwitchRow({title: 'Copilot key', subtitle: 'Hold to dictate. Double-tap for hands-free.'});
    s.bind('copilot-key-enabled', control, 'active', Gio.SettingsBindFlags.DEFAULT);
    const display = () => {
        const key = s.get_strv('toggle-shortcut')[0];
        if (!key) return 'Disabled';
        const [ok, value, mods] = Gtk.accelerator_parse(key);
        return ok ? Gtk.accelerator_get_label(value, mods) : key;
    };
    const shortcut = row('Toggle shortcut', display(), box(false, 3,
        tool('edit-undo', 'Restore default shortcut', () => {
            s.reset('toggle-shortcut');
            shortcut.subtitle = display();
        }),
        button('Change…', () => {
            if (!ctx.keys) {
                ctx.tryAction(() => api.run(['gnome-extensions', 'prefs', 'inkwisp-dock@inkwisp.app']));
                return;
            }
            ctx.keys._presentShortcutCaptureDialog(ctx.win, s, msg => {
                shortcut.subtitle = display();
                ctx.toast(msg);
            });
        })));
    function select(key, title, values) {
        return choice(title, values, s.get_string(key), value => s.set_string(key, value));
    }
    const input = group('Shortcuts and delivery', control, shortcut,
        select('delivery-mode', 'After dictation', [['paste-and-copy', 'Copy & safe paste'], ['copy-only', 'Copy only']]));
    const feedback = group('Recording indicator');
    if (s.settings_schema.has_key('indicator-detail')) feedback.add(select('indicator-detail',
        'Show status', [['hover', 'On hover'], ['always', 'While active'], ['off', 'Bars only']]));
    feedback.add(select('idle-visibility', 'When idle', [['hidden', 'Hide'], ['subtle', 'Show small tab']]));
    feedback.add(select('monitor-mode', 'Display', [['active', 'Active monitor'], ['primary', 'Primary monitor']]));
    feedback.add(select('motion-mode', 'Motion', [['system', 'Follow system'], ['reduced', 'Reduced'], ['full', 'Full']]));
    const other = new Adw.ExpanderRow({title: 'GNOME connection'});
    if (ctx.keys) {
        const socket = new Adw.EntryRow({title: 'Dock socket path (blank for default)', show_apply_button: true, text: s.get_string('socket-path')});
        socket.connect('apply', () => {
            const check = ctx.keys.validateSocketPath(socket.text);
            if (!check.valid) return ctx.toast(check.message);
            s.set_string('socket-path', check.value);
            ctx.toast('Dock connection updated.');
        });
        other.add_row(socket);
    }
    const reset = button('Reset', () => confirm(ctx.win, 'Reset GNOME controls?',
        'Restore shortcuts, delivery, indicator and the dock connection. Models and spellings stay unchanged.', 'Reset', () => {
            for (const key of s.settings_schema.list_keys()) s.reset(key);
            ctx.pages.delete(4);
            ctx.visit(4);
        }));
    other.add_row(row('Restore defaults', 'Only the GNOME controls', reset));
    feedback.add(other);
    return [input, feedback, hint('Automatic paste needs the same confirmed text field at the start and end. If focus changes, only the clipboard is used.')];
}

export function preferences(ctx) {
    const current = ctx.data.audio.input_device;
    const mics = [['', 'System default'], ...ctx.mics];
    if (current && !mics.some(m => m[0] === current)) mics.push([current, current + ' (not found)']);
    const source = choice('Microphone', mics, current, async value => {
        if (!await ctx.save({input_device: value}, 'Microphone updated.')) {
            ctx.pages.delete(4);
            ctx.visit(4);
        }
    });
    const refresh = tool('view-refresh', 'Refresh microphones', async () => {
        ctx.mics = await api.inputs();
        ctx.pages.delete(4);
        ctx.visit(4);
    });
    const model = linkRow('Language & model', language(ctx.data.engine.language) + '  ·  ' +
        (ctx.active?.backend === 'tinyasr' ? 'TinyASR' : packName(ctx.active)),
        'audio-headphones', () => ctx.active?.installed ? configure(ctx, ctx.active) : ctx.visit(1));
    const general = group('Recognition', source, model, linkRow('Audio & performance',
        'Sensitivity, memory, long recordings and advanced settings', 'preferences-system', () => runtime(ctx)));
    general.header_suffix = refresh;
    const extra = ctx.dock ? shell(ctx) : [];
    if (!ctx.status?.dock_connected) extra.unshift(portable());
    return page(intro('Preferences', 'Choose how to speak, where text goes and what appears on screen.'), general, ...extra);
}
