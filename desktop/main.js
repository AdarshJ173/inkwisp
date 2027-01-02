import Adw from 'gi://Adw?version=1';
import Gdk from 'gi://Gdk?version=4.0';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Gtk from 'gi://Gtk?version=4.0';
import * as api from './client.js';
import {box, button, center, group, hint, icon, label, page, row, style, tool} from './widgets.js';
import {Dictation} from './overview.js';
import {models} from './models.js';
import {voiceCheck} from './check.js';
import {dictionary} from './dictionary.js';
import {bindings, preferences} from './preferences.js';

const routes = [
    ['Dictation', 'audio-input-microphone'],
    ['Models', 'drive-harddisk', models],
    ['Voice check', 'audio-headphones', voiceCheck],
    ['Dictionary', 'insert-text', dictionary],
    ['Preferences', 'preferences-system', preferences],
];

class Desktop {
    constructor(app) {
        this.app = app;
        this.win = new Adw.ApplicationWindow({
            application: app, title: 'Inkwisp', default_width: 1000, default_height: 736,
            width_request: 360, height_request: 440, icon_name: 'inkwisp',
        });
        this.dock = api.dockSettings();
        this.mics = [];
        this.pages = new Map();
        this.status = null;
        this.busy = false;
        this.sidebar = new Gtk.ListBox({selection_mode: Gtk.SelectionMode.SINGLE,
            css_classes: ['navigation-sidebar'], vexpand: true});
        for (const [title, name] of routes) {
            const entry = style(box(false, 13, icon(name, 18), label(title)), 'nav-item');
            this.sidebar.append(entry);
        }
        this.sidebar.connect('row-activated', (_, r) => this.visit(r.get_index()));
        const brand = new Adw.HeaderBar({show_end_title_buttons: false,
            title_widget: new Gtk.Label({label: ''})});
        const mark = new Gtk.Image({icon_name: 'inkwisp', pixel_size: 33});
        if (!Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).has_icon('inkwisp'))
            mark.set_from_icon_name('audio-input-microphone-symbolic');
        brand.pack_start(box(false, 9, mark, label('Inkwisp', 'brand')));
        this.stateDot = style(icon('media-record', 10), 'dim-label');
        this.stateLabel = label('Connecting', 'caption-heading');
        this.stateHint = hint('Local service');
        const connection = style(box(false, 10, this.stateDot,
            box(true, 1, this.stateLabel, this.stateHint)), 'service');
        const nav = new Adw.ToolbarView({content: box(true, 0, this.sidebar, connection)});
        nav.add_top_bar(brand);
        this.heading = label('Dictation', 'heading');
        const bar = new Adw.HeaderBar({title_widget: this.heading, show_start_title_buttons: false});
        this.toggle = tool('sidebar-show', 'Show navigation', () => this.split.show_sidebar = true);
        this.toggle.visible = false;
        bar.pack_start(this.toggle);
        bar.pack_end(tool('dialog-information', 'System details', () => this.details()));
        this.activity = new Gtk.Spinner({visible: false});
        bar.pack_end(this.activity);
        this.view = new Adw.ToolbarView({content: new Adw.StatusPage({
            title: 'Opening Inkwisp', child: new Gtk.Spinner({spinning: true, halign: center}),
        })});
        this.view.add_top_bar(bar);
        this.split = new Adw.OverlaySplitView({sidebar: nav, content: this.view,
            min_sidebar_width: 202, max_sidebar_width: 222, sidebar_width_fraction: 0.23});
        const bp = new Adw.Breakpoint({condition: Adw.BreakpointCondition.parse('max-width: 720px')});
        bp.connect('apply', () => {
            this.split.collapsed = true; this.split.show_sidebar = false;
            this.toggle.visible = true; bar.show_start_title_buttons = true;
        });
        bp.connect('unapply', () => {
            this.split.collapsed = false; this.split.show_sidebar = true;
            this.toggle.visible = false; bar.show_start_title_buttons = false;
        });
        const narrow = new Adw.Breakpoint({condition: Adw.BreakpointCondition.parse('max-width: 878px')});
        const adapt = small => {
            this.narrowModels = small;
            this.pages.get(1)?.adapt(small);
        };
        narrow.connect('apply', () => adapt(true));
        narrow.connect('unapply', () => adapt(false));
        bp.connect('apply', () => adapt(true));
        bp.connect('unapply', () => adapt(false));
        this.win.add_breakpoint(narrow);
        this.win.add_breakpoint(bp);
        this.overlay = new Adw.ToastOverlay({child: this.split});
        this.win.content = this.overlay;
        this.win.connect('close-request', () => {
            if (this.busy) {
                this.toast('Wait for the current change to finish.');
                return true;
            }
            this.closed = true;
            this.stopTest?.();
            this.monitor?.close();
            if (this.onDockChange) this.dock.disconnect(this.onDockChange);
            this.overview?.dispose();
            return false;
        });
        this.accelerator('close', '<Control>w', () => this.win.close());
        this.accelerator('cancel', 'Escape', () => {
            if (this.win.visible_dialog) return;
            if (this.testing) this.stopTest?.();
            else if (['listening', 'transcribing'].includes(this.status?.state))
                this.tryAction(() => api.cli('cancel'));
        });
        routes.forEach((_, i) => this.accelerator('view' + i, '<Control>' + (i + 1), () => this.visit(i)));
        this.accelerator('preferences', '<Control>comma', () => this.visit(4));
        this.win.present();
        this.load();
    }

    accelerator(name, shortcut, action) {
        const a = new Gio.SimpleAction({name});
        a.connect('activate', action);
        this.win.add_action(a);
        this.app.set_accels_for_action('win.' + name, [shortcut]);
    }
    async load() {
        try {
            [this.data, this.mics, this.keys] = await Promise.all([
                api.readSettings(), api.inputs(), this.dock ? bindings().catch(() => null) : null,
            ]);
            if (this.closed) return;
            this.overview = new Dictation(this);
            this.pages.set(0, this.overview.page);
            this.visit(this.data.configured ? 0 : 1);
            this.monitor = new api.Monitor(this.data.socket, msg => this.event(msg));
            if (this.dock) this.onDockChange = this.dock.connect('changed', () => this.render());
            this.refresh();
        } catch (error) {
            this.view.content = new Adw.StatusPage({title: 'Cannot open settings',
                icon_name: 'dialog-warning-symbolic', description: GLib.markup_escape_text(error.message, -1),
                child: button('Try again', () => this.load(), 'suggested-action')});
            console.error(error);
        }
    }
    get active() { return this.data?.packs.find(p => p.active); }
    visit(index) {
        if (!this.overview || !routes[index]) return;
        if (this.index === 2 && index !== 2) {
            this.stopTest?.();
            this.pages.delete(2); // let go of reference text and results on navigation
        }
        this.index = index;
        this.sidebar.select_row(this.sidebar.get_row_at_index(index));
        this.heading.label = routes[index][0];
        if (!this.pages.has(index)) this.pages.set(index, routes[index][2](this));
        this.view.content = this.pages.get(index);
        if (this.split.collapsed) this.split.show_sidebar = false;
        this.render();
    }
    toast(title) {
        if (!this.closed) this.overlay.add_toast(new Adw.Toast({
            title: GLib.markup_escape_text(String(title).slice(0, 220), -1), timeout: 4,
        }));
    }
    async tryAction(fn) {
        try { return await fn(); } catch (e) { this.toast(e.message); return false; }
    }
    async change(work, message) {
        if (this.testing || this.busy) return this.toast('Finish the current operation first.');
        this.busy = this.activity.visible = this.activity.spinning = true;
        try {
            const next = await work();
            this.data = next ?? await api.readSettings();
            this.pages = new Map([[0, this.overview.page]]);
            this.visit(this.index);
            await this.refresh();
            this.toast(message);
            return true;
        } catch (e) {
            this.toast(e.message);
            return false;
        } finally {
            this.busy = this.activity.visible = this.activity.spinning = false;
        }
    }
    save(patch, message = 'Saved') { return this.change(() => api.apply(patch), message); }
    event(msg) {
        if (this.closed) return;
        if (msg.event === 'audio') {
            if (this.index === 0) this.overview.audio(msg);
        } else if (msg.event === 'offline') {
            this.status = null;
            this.render();
        } else if (msg.event === 'state' || msg.event === 'health') {
            this.status = {...this.status, ...msg};
            this.render();
            this.refresh();
        }
    }
    async refresh() {
        const ticket = this.ticket = (this.ticket ?? 0) + 1;
        const status = await api.status().catch(() => null);
        if (!this.closed && ticket === this.ticket) {
            this.status = status;
            this.render();
        }
    }
    render() {
        const state = this.status;
        this.stateDot.set_css_classes([state ? 'success' : 'warning']);
        this.stateLabel.label = state ? 'Service running' : 'Service offline';
        this.stateHint.label = state?.dock_connected ? 'GNOME connected' : state ? 'Clipboard mode' : 'Start from Dictation';
        this.overview?.update();
    }
    async details() {
        if (!this.data) return;
        await this.refresh();
        const s = this.status;
        const details = group('Local runtime',
            row('Session', [GLib.getenv('XDG_CURRENT_DESKTOP'), GLib.getenv('XDG_SESSION_TYPE')].filter(Boolean).join(' · ') || 'Linux'),
            row('Recognition engine', s?.provider ?? 'Not running'),
            row('Model memory', s?.engine_rss_kb ? Math.round(s.engine_rss_kb / 1024) + ' MiB resident' : 'Not loaded'),
            row('Runtime memory', s?.daemon_rss_kb ? (s.daemon_rss_kb / 1024).toFixed(1) + ' MiB resident' : 'Not running'),
            row('Model startup', s?.cold_start_ms ? Math.round(s.cold_start_ms) + ' ms' : 'Not measured'),
            row('Delivery', s?.dock_connected ? 'GNOME focus checks available' : 'Copy only, no simulated keys'),
            row('Privacy', 'No recording or transcript history. Your desktop clipboard manager may keep copies.'));
        const dialog = new Adw.Dialog({title: 'System details', content_width: 470, content_height: 585});
        const content = new Adw.ToolbarView({content: page(details)});
        content.add_top_bar(new Adw.HeaderBar());
        dialog.child = content;
        dialog.present(this.win);
    }
}

const app = new Adw.Application({application_id: 'app.inkwisp.Inkwisp'});
app.connect('startup', () => {
    GLib.set_application_name('Inkwisp');
    const css = new Gtk.CssProvider();
    css.load_from_file(Gio.File.new_for_uri(import.meta.url).get_parent().get_child('style.css'));
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION);
});
app.connect('activate', () => {
    if (app.active_window) app.active_window.present();
    else new Desktop(app);
});
app.run([]);
