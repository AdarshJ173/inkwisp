/**
 * Inkwisp Dock — Native GNOME Shell 51 Extension Preferences (Libadwaita / GTK4)
 *
 * Design principles:
 * - Strictly on-demand native preferences (never spawns background windows or services).
 * - Exposes ONLY settings genuinely honored live by org.gnome.shell.extensions.inkwisp-dock.
 * - Highlights the physical ASUS Copilot key as the primary control while offering a
 *   validated optional fallback shortcut capture dialog with clash protection.
 * - Compatible with GNOME Shell 48–51 (uses Adw.ShortcutLabel on Libadwaita >= 1.8 with
 *   graceful fallback to Gtk.ShortcutLabel on earlier Libadwaita).
 */

import Adw from 'gi://Adw?version=1';
import Gdk from 'gi://Gdk?version=4.0';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Gtk from 'gi://Gtk?version=4.0';
import Pango from 'gi://Pango';

import {ExtensionPreferences} from 'resource:///org/gnome/Shell/Extensions/js/extensions/prefs.js';

export const SCHEMA_ID = 'org.gnome.shell.extensions.inkwisp-dock';
export const DEFAULT_SHORTCUT = '<Super><Alt>v';

import {canonicalizeAcceleratorString, validateSocketPath, _createShortcutBadge,
    _presentShortcutCaptureDialog} from './bindings.js';
export {formatCanonicalAccelerator, canonicalizeAcceleratorString,
    validateCapturedShortcut, validateSocketPath} from './bindings.js';

export const IDLE_VISIBILITY_OPTIONS = Object.freeze([
    {value: 'hidden', label: 'Hidden'},
    {value: 'subtle', label: 'Subtle'},
]);

export const MOTION_MODE_OPTIONS = Object.freeze([
    {value: 'system', label: 'Follow system'},
    {value: 'reduced', label: 'Reduced motion'},
    {value: 'full', label: 'Full motion'},
]);

export const MONITOR_MODE_OPTIONS = Object.freeze([
    {value: 'active', label: 'Active'},
    {value: 'primary', label: 'Primary'},
]);

export const DELIVERY_MODE_OPTIONS = Object.freeze([
    {value: 'paste-and-copy', label: 'Copy & safe auto-paste'},
    {value: 'copy-only', label: 'Copy to clipboard only'},
]);

const ALL_SCHEMA_KEYS = Object.freeze([
    'copilot-key-enabled',
    'toggle-shortcut',
    'idle-visibility',
    'indicator-detail',
    'motion-mode',
    'monitor-mode',
    'delivery-mode',
    'socket-path',
]);

const MAX_NDJSON_LINE_BYTES = 65536;
const RECONNECT_MIN_MS = 1500;
const RECONNECT_MAX_MS = 10000;
const LISTENING_TICK_MS = 250;

const OUTCOME_META = Object.freeze({
    pasted: {label: 'Pasted', tone: 'success'},
    copied: {label: 'Copied', tone: 'success'},
    no_speech_recognized: {label: 'No speech recognized', tone: 'warning'},
    microphone_silent: {label: 'Microphone is silent', tone: 'warning'},
    cancelled: {label: 'Cancelled', tone: 'warning'},
    short_tap: {label: 'Short tap ignored', tone: 'warning'},
    screen_locked: {label: 'Cancelled', tone: 'warning'},
    sensitive_focus: {label: 'Cancelled', tone: 'warning'},
    audio_capture_failed: {label: 'Microphone unavailable', tone: 'error'},
    audio_stream_disconnected: {label: 'Microphone disconnected', tone: 'error'},
    asr_failed: {label: 'Speech recognition failed', tone: 'error'},
    delivery_timeout: {label: 'Paste timed out', tone: 'error'},
    delivery_failed: {label: 'Clipboard unavailable', tone: 'error'},
    error: {label: 'Dictation error', tone: 'error'},
});

const DETAIL_ALIASES = Object.freeze({
    cancelled_screen_locked: 'screen_locked',
    sensitive_window: 'sensitive_focus',
    cancelled_sensitive: 'sensitive_focus',
    clipboard_failed: 'delivery_failed',
});

const STATUS_DOT_TONES = Object.freeze([
    'status-offline',
    'status-ready',
    'status-active',
    'status-success',
    'status-warning',
    'status-error',
]);

const LIVE_STATUS_CSS = `
.inkwisp-status-pill { padding: 4px 12px; border-radius: 9999px; background-color: alpha(currentColor, 0.06); border: 1px solid alpha(currentColor, 0.09); }
.inkwisp-status-dot { min-width: 8px; min-height: 8px; border-radius: 9999px; background-color: alpha(currentColor, 0.35); }
.inkwisp-status-dot.status-ready, .inkwisp-status-dot.status-success { background-color: #57e389; }
.inkwisp-status-dot.status-active { background-color: #3584e4; }
.inkwisp-status-dot.status-warning { background-color: #f6d32d; }
.inkwisp-status-dot.status-error { background-color: #f66151; }
`;

export function resolveDiagnosticSocketPath(settingsSocketPath = '') {
    const trimmed = typeof settingsSocketPath === 'string' ? settingsSocketPath.trim() : '';
    if (trimmed.length > 0)
        return trimmed;
    const envSock = GLib.getenv('INKWISP_SOCKET') || GLib.getenv('INKWISP_CONTROL_SOCK');
    if (envSock && envSock.trim().length > 0)
        return envSock.trim();
    return GLib.build_filenamev([GLib.get_user_runtime_dir(), 'inkwisp', 'control.sock']);
}

export function formatDurationLabel(ms) {
    if (typeof ms !== 'number' || !Number.isFinite(ms) || ms <= 0)
        return '';
    const clamped = Math.min(ms, 3600000);
    if (clamped < 1000)
        return `${Math.round(clamped)}ms`;
    if (clamped < 60000)
        return `${(clamped / 1000).toFixed(1)}s`;
    const s = Math.round(clamped / 1000);
    return `${Math.floor(s / 60)}m ${s % 60}s`;
}

export function mapStateAndDetailToOutcome(state, detail) {
    const raw = typeof detail === 'string' ? detail : '';
    const code = DETAIL_ALIASES[raw] ?? raw;
    if (state === 'pasted' || state === 'copied')
        return state;
    if (state === 'cancelled')
        return ['short_tap', 'screen_locked', 'sensitive_focus'].includes(code) ? code : 'cancelled';
    if (state === 'error') {
        return [
            'no_speech_recognized', 'microphone_silent', 'audio_capture_failed',
            'audio_stream_disconnected', 'asr_failed', 'delivery_timeout', 'delivery_failed',
        ].includes(code) ? code : 'error';
    }
    return null;
}

export function normalizeLastSession(raw) {
    if (!raw || typeof raw !== 'object')
        return null;
    const outcome = typeof raw.outcome === 'string' ? raw.outcome : '';
    if (!Object.prototype.hasOwnProperty.call(OUTCOME_META, outcome))
        return null;
    return {
        sessionId: Number.isInteger(raw.session_id) && raw.session_id >= 0 ? raw.session_id : 0,
        outcome,
        recordingMs: typeof raw.recording_ms === 'number' && Number.isFinite(raw.recording_ms) && raw.recording_ms >= 0
            ? Math.min(raw.recording_ms, 3600000)
            : 0,
    };
}

export function formatLiveStatusIndicator(model) {
    if (!model?.connected)
        return {text: 'Not connected', tone: 'offline'};

    const state = typeof model.state === 'string' ? model.state : 'idle';
    const dur = formatDurationLabel(model.elapsedMs);
    if (state === 'listening')
        return {text: dur ? `Listening · ${dur}` : 'Listening…', tone: 'active'};
    if (state === 'transcribing')
        return {text: dur ? `Transcribing · ${dur}` : 'Transcribing…', tone: 'active'};

    const terminalOutcome = mapStateAndDetailToOutcome(state, model.detail);
    if (terminalOutcome) {
        const meta = OUTCOME_META[terminalOutcome];
        return {text: dur ? `${meta.label} · ${dur}` : meta.label, tone: meta.tone};
    }

    if (model.engineReady === false)
        return {text: 'Starting speech engine…', tone: 'warning'};

    if (model.lastSession && Object.prototype.hasOwnProperty.call(OUTCOME_META, model.lastSession.outcome)) {
        const meta = OUTCOME_META[model.lastSession.outcome];
        const lastDur = formatDurationLabel(model.lastSession.recordingMs);
        return {text: `Ready · Last: ${lastDur ? `${meta.label} (${lastDur})` : meta.label}`, tone: 'ready'};
    }
    return {text: 'Ready', tone: 'ready'};
}

/**
 * Event-driven, read-only local diagnostic socket client (`role: "diagnostic"`, `spectrum_bins: 0`).
 * Never activates the microphone, reads text/titles, touches clipboard, runs subprocesses, or polls.
 */
export class LiveStatusClient {
    constructor(options = {}) {
        this._getSocketPath = options.getSocketPath ?? (() => resolveDiagnosticSocketPath(''));
        this._onUpdate = options.onUpdate ?? (() => {});
        this._destroyed = false;
        this._connected = false;
        this._connecting = false;
        this._reconnectDelayMs = RECONNECT_MIN_MS;
        this._reconnectId = 0;
        this._listeningId = 0;
        this._listeningStartUs = 0;
        this._lastStatusSid = -1;
        this._cancellable = null;
        this._connection = null;
        this._dataIn = null;
        this._outStream = null;
        this._encoder = new TextEncoder();
        this._model = {connected: false, state: 'idle', detail: null, engineReady: true, elapsedMs: 0, sessionId: 0, lastSession: null};
    }

    start() {
        if (!this._destroyed)
            this._connectAsync();
    }

    reconnectNow() {
        if (this._destroyed)
            return;
        this._disconnect(false);
        this._reconnectDelayMs = RECONNECT_MIN_MS;
        this._connectAsync();
    }

    destroy() {
        this._destroyed = true;
        this._stopListeningTick();
        if (this._reconnectId) {
            GLib.Source.remove(this._reconnectId);
            this._reconnectId = 0;
        }
        this._disconnect(false);
    }

    _emit() {
        if (!this._destroyed)
            this._onUpdate(formatLiveStatusIndicator(this._model), {...this._model});
    }

    _stopListeningTick() {
        if (this._listeningId) {
            GLib.Source.remove(this._listeningId);
            this._listeningId = 0;
        }
        this._listeningStartUs = 0;
    }

    _startListeningTick(initialMs) {
        const base = typeof initialMs === 'number' && Number.isFinite(initialMs) && initialMs > 0 ? initialMs : 0;
        this._listeningStartUs = GLib.get_monotonic_time() - Math.round(base * 1000);
        if (this._listeningId)
            return;
        this._listeningId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, LISTENING_TICK_MS, () => {
            if (this._destroyed || !this._connected || this._model.state !== 'listening') {
                this._listeningId = 0;
                return GLib.SOURCE_REMOVE;
            }
            this._model.elapsedMs = Math.round(Math.max(0, GLib.get_monotonic_time() - this._listeningStartUs) / 1000);
            this._emit();
            return GLib.SOURCE_CONTINUE;
        });
    }

    _scheduleReconnect() {
        if (this._destroyed || this._connecting || this._connected)
            return;
        if (this._reconnectId)
            GLib.Source.remove(this._reconnectId);
        const delay = this._reconnectDelayMs;
        this._reconnectDelayMs = Math.min(RECONNECT_MAX_MS, delay * 2);
        this._reconnectId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, delay, () => {
            this._reconnectId = 0;
            this._connectAsync();
            return GLib.SOURCE_REMOVE;
        });
    }

    _connectAsync() {
        if (this._destroyed || this._connecting || this._connected)
            return;
        const sockPath = this._getSocketPath();
        if (!sockPath) {
            this._disconnect(true);
            return;
        }
        this._connecting = true;
        const cancellable = new Gio.Cancellable();
        this._cancellable = cancellable;
        new Gio.SocketClient().connect_async(Gio.UnixSocketAddress.new(sockPath), cancellable, (src, res) => {
            if (this._destroyed || cancellable !== this._cancellable)
                return;
            this._connecting = false;
            try {
                const conn = src.connect_finish(res);
                this._connection = conn;
                this._dataIn = new Gio.DataInputStream({base_stream: conn.get_input_stream()});
                this._outStream = conn.get_output_stream();
                this._connected = true;
                this._reconnectDelayMs = RECONNECT_MIN_MS;
                this._lastStatusSid = -1;
                this._model.connected = true;
                this._emit();

                const handshake = `${JSON.stringify({
                    op: 'subscribe',
                    role: 'diagnostic',
                    protocol_version: 1,
                    capabilities: {},
                    spectrum_bins: 0,
                })}\n${JSON.stringify({op: 'status'})}\n`;
                this._writeBytes(handshake);
                this._readNextLine();
            } catch {
                this._disconnect(true);
            }
        });
    }

    _writeBytes(text) {
        if (this._destroyed || !this._connected || !this._outStream)
            return;
        const cancellable = this._cancellable;
        this._outStream.write_all_async(this._encoder.encode(text), GLib.PRIORITY_DEFAULT, cancellable, (stream, res) => {
            if (this._destroyed || cancellable !== this._cancellable)
                return;
            try {
                stream.write_all_finish(res);
            } catch (e) {
                if (!e.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                    this._disconnect(true);
            }
        });
    }

    _readNextLine() {
        if (this._destroyed || !this._connected || !this._dataIn)
            return;
        const cancellable = this._cancellable;
        this._dataIn.read_line_async(GLib.PRIORITY_DEFAULT, cancellable, (stream, res) => {
            if (this._destroyed || cancellable !== this._cancellable)
                return;
            try {
                const [line] = stream.read_line_finish_utf8(res);
                if (line === null) {
                    this._disconnect(true);
                    return;
                }
                if (line.length > 0 && line.length <= MAX_NDJSON_LINE_BYTES) {
                    try {
                        const msg = JSON.parse(line);
                        if (msg && typeof msg === 'object')
                            this._handleMessage(msg);
                    } catch {
                        // ignore malformed NDJSON lines silently
                    }
                }
                this._readNextLine();
            } catch (e) {
                if (!e.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                    this._disconnect(true);
            }
        });
    }

    _disconnect(scheduleReconnect) {
        this._stopListeningTick();
        this._connected = false;
        this._connecting = false;
        if (this._cancellable) {
            try { this._cancellable.cancel(); } catch { /* ignore */ }
            this._cancellable = null;
        }
        if (this._connection) {
            try { this._connection.close(null); } catch { /* ignore */ }
            this._connection = null;
        }
        this._dataIn = null;
        this._outStream = null;
        this._model.connected = false;
        this._model.state = 'idle';
        this._model.detail = null;
        this._model.elapsedMs = 0;
        this._model.lastSession = null;
        if (!this._destroyed)
            this._emit();
        if (scheduleReconnect && !this._destroyed)
            this._scheduleReconnect();
    }

    _handleMessage(msg) {
        if (msg.ok === true && msg.status && typeof msg.status === 'object') {
            const st = msg.status;
            if (typeof st.engine_ready === 'boolean')
                this._model.engineReady = st.engine_ready;
            if (Number.isInteger(st.session_id) && st.session_id >= 0)
                this._model.sessionId = st.session_id;
            this._model.lastSession = normalizeLastSession(st.last_session);
            this._model.state = typeof st.state === 'string' ? st.state : 'idle';
            if (this._model.state === 'listening')
                this._startListeningTick(this._model.elapsedMs);
            else
                this._stopListeningTick();
            this._emit();
            return;
        }

        if (msg.event === 'state') {
            const prev = this._model.state;
            const next = typeof msg.state === 'string' ? msg.state : 'idle';
            const sid = Number.isInteger(msg.session_id) && msg.session_id >= 0 ? msg.session_id : this._model.sessionId;
            const elapsedMs = typeof msg.elapsed_ms === 'number' && Number.isFinite(msg.elapsed_ms) && msg.elapsed_ms >= 0
                ? Math.min(msg.elapsed_ms, 3600000)
                : 0;
            if (typeof msg.engine_ready === 'boolean')
                this._model.engineReady = msg.engine_ready;
            this._model.sessionId = sid;
            this._model.state = next;
            this._model.detail = typeof msg.detail === 'string' ? msg.detail : null;
            this._model.elapsedMs = elapsedMs;
            if (next === 'listening')
                this._startListeningTick(elapsedMs);
            else
                this._stopListeningTick();

            const outcome = mapStateAndDetailToOutcome(next, this._model.detail);
            if (outcome) {
                this._model.lastSession = {sessionId: sid, outcome, recordingMs: elapsedMs};
            } else if (next === 'idle' && prev !== 'idle' && sid > 0 && sid !== this._lastStatusSid) {
                this._lastStatusSid = sid;
                this._writeBytes(`${JSON.stringify({op: 'status'})}\n`);
            }
            this._emit();
            return;
        }

        if (msg.event === 'health' && typeof msg.engine_ready === 'boolean') {
            this._model.engineReady = msg.engine_ready;
            this._emit();
        }
    }
}

/**
 * Create a crisp, non-interactive pill badge for gesture summaries.
 *
 * @param {string} text
 * @returns {Gtk.Label}
 */
function _createGestureBadge(text) {
    const badge = new Gtk.Label({
        label: text,
        valign: Gtk.Align.CENTER,
    });
    badge.add_css_class('caption-heading');
    badge.add_css_class('dim-label');
    return badge;
}

/**
 * Resolve the Inkwisp app icon gracefully whether installed in hicolor icon theme,
 * loaded directly from a repo checkout, or running in a minimal test environment.
 *
 * @param {Gio.File|null} extensionDir
 * @returns {Gtk.Image}
 */
function _createBrandIcon(extensionDir) {
    const display = Gdk.Display.get_default();
    const iconTheme = display ? Gtk.IconTheme.get_for_display(display) : null;

    if (iconTheme?.has_icon('inkwisp')) {
        return new Gtk.Image({
            icon_name: 'inkwisp',
            pixel_size: 64,
            valign: Gtk.Align.CENTER,
        });
    }

    // Fallback to repo asset path during development checkouts
    const candidatePaths = [];
    if (extensionDir) {
        const repoIcon = extensionDir
            .get_parent()?.get_parent()?.get_parent()
            ?.get_child('assets')
            ?.get_child('icons')
            ?.get_child('hicolor')
            ?.get_child('scalable')
            ?.get_child('apps')
            ?.get_child('inkwisp.svg');
        if (repoIcon)
            candidatePaths.push(repoIcon);
    }

    for (const file of candidatePaths) {
        if (file.query_exists(null)) {
            const img = Gtk.Image.new_from_file(file.get_path());
            img.set_pixel_size(64);
            img.set_valign(Gtk.Align.CENTER);
            return img;
        }
    }

    if (iconTheme?.has_icon('inkwisp-symbolic')) {
        return new Gtk.Image({
            icon_name: 'inkwisp-symbolic',
            pixel_size: 48,
            valign: Gtk.Align.CENTER,
        });
    }

    return new Gtk.Image({
        icon_name: 'audio-input-microphone-symbolic',
        pixel_size: 48,
        valign: Gtk.Align.CENTER,
    });
}

/**
 * Bind an Adw.ComboRow bidirectionally to a string GSettings key with re-entrancy protection.
 *
 * @param {Gio.Settings} settings
 * @param {string} key
 * @param {Adw.ComboRow} row
 * @param {ReadonlyArray<{value: string, label: string}>} options
 * @param {Array<() => void>} cleanups
 */
function _bindStringComboRow(settings, key, row, options, cleanups) {
    const model = Gtk.StringList.new(options.map(opt => opt.label));
    row.set_model(model);

    let syncing = false;

    const syncFromSettings = () => {
        const current = settings.get_string(key);
        const idx = Math.max(0, options.findIndex(opt => opt.value === current));
        if (row.get_selected() !== idx) {
            syncing = true;
            row.set_selected(idx);
            syncing = false;
        }
    };

    syncFromSettings();

    const rowSignalId = row.connect('notify::selected', () => {
        if (syncing)
            return;
        const idx = row.get_selected();
        const chosen = options[idx];
        if (chosen && settings.get_string(key) !== chosen.value)
            settings.set_string(key, chosen.value);
    });

    const settingsSignalId = settings.connect(`changed::${key}`, () => {
        syncFromSettings();
    });

    cleanups.push(() => {
        row.disconnect(rowSignalId);
        settings.disconnect(settingsSignalId);
    });
}

/**
 * Confirm and reset all Inkwisp Dock preferences to their schema defaults.
 *
 * @param {Adw.PreferencesWindow} window
 * @param {Gio.Settings} settings
 * @param {(message: string) => void} showToast
 */
function _presentResetConfirmDialog(window, settings, showToast) {
    const dialog = new Adw.AlertDialog({
        heading: 'Reset Preferences?',
        body: 'Restores Copilot key, Super+Alt+V shortcut, dock appearance, delivery mode, and socket path to defaults.',
    });
    dialog.add_response('cancel', 'Cancel');
    dialog.add_response('reset', 'Reset Defaults');
    dialog.set_response_appearance('reset', Adw.ResponseAppearance.DESTRUCTIVE);
    dialog.set_default_response('cancel');
    dialog.set_close_response('cancel');

    dialog.connect('response', (_dlg, response) => {
        if (response !== 'reset')
            return;
        for (const key of ALL_SCHEMA_KEYS)
            settings.reset(key);
        showToast('Preferences restored to defaults');
    });

    dialog.present(window);
}

export default class InkwispPreferences extends ExtensionPreferences {
    /**
     * Populate the native GNOME Shell 51 Libadwaita preferences window.
     *
     * @param {Adw.PreferencesWindow} window
     */
    fillPreferencesWindow(window) {
        const settings = this.getSettings(SCHEMA_ID);
        const cleanups = [];

        window.set_title('Inkwisp');
        window.set_default_size(620, 740);
        window.set_search_enabled(false);

        const showToast = message => {
            if (typeof window.add_toast === 'function')
                window.add_toast(new Adw.Toast({title: message, timeout: 3}));
        };

        const page = new Adw.PreferencesPage({
            title: 'Inkwisp',
            icon_name: 'preferences-system-symbolic',
        });

        // ── Identity Header + Compact Live Local Status Indicator ──────────
        const display = Gdk.Display.get_default();
        if (display) {
            const cssProvider = new Gtk.CssProvider();
            if (typeof cssProvider.load_from_string === 'function')
                cssProvider.load_from_string(LIVE_STATUS_CSS);
            else
                cssProvider.load_from_data(LIVE_STATUS_CSS, -1);
            Gtk.StyleContext.add_provider_for_display(
                display,
                cssProvider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            );
            cleanups.push(() => {
                Gtk.StyleContext.remove_provider_for_display(display, cssProvider);
            });
        }

        const headerGroup = new Adw.PreferencesGroup();
        const brandBox = new Gtk.Box({
            orientation: Gtk.Orientation.VERTICAL,
            spacing: 8,
            halign: Gtk.Align.CENTER,
            margin_top: 4,
            margin_bottom: 4,
        });
        brandBox.append(_createBrandIcon(this.dir ?? null));

        const titleLabel = new Gtk.Label({
            label: 'Inkwisp',
            halign: Gtk.Align.CENTER,
        });
        titleLabel.add_css_class('title-2');
        brandBox.append(titleLabel);

        const statusPill = new Gtk.Box({
            orientation: Gtk.Orientation.HORIZONTAL,
            spacing: 8,
            halign: Gtk.Align.CENTER,
            valign: Gtk.Align.CENTER,
            tooltip_text: 'Live read-only status from the local Inkwisp daemon.',
        });
        statusPill.add_css_class('inkwisp-status-pill');

        const statusDot = new Gtk.Box({
            valign: Gtk.Align.CENTER,
        });
        statusDot.add_css_class('inkwisp-status-dot');
        statusDot.add_css_class('status-offline');

        const statusLabel = new Gtk.Label({
            label: 'Not connected',
            halign: Gtk.Align.CENTER,
            ellipsize: Pango.EllipsizeMode.END,
            max_width_chars: 52,
        });
        statusLabel.add_css_class('caption');
        statusLabel.add_css_class('dim-label');

        statusPill.append(statusDot);
        statusPill.append(statusLabel);
        brandBox.append(statusPill);

        const applyStatusView = view => {
            statusLabel.set_label(view.text);
            for (const cls of STATUS_DOT_TONES)
                statusDot.remove_css_class(cls);
            statusDot.add_css_class(`status-${view.tone}`);
            if (view.tone === 'offline')
                statusLabel.add_css_class('dim-label');
            else
                statusLabel.remove_css_class('dim-label');
        };

        const liveStatusClient = new LiveStatusClient({
            getSocketPath: () => resolveDiagnosticSocketPath(settings.get_string('socket-path')),
            onUpdate: applyStatusView,
        });
        cleanups.push(() => liveStatusClient.destroy());

        headerGroup.add(brandBox);
        page.add(headerGroup);

        // ── 1. Primary Control: Copilot Key ─────────────────────────────────
        const copilotGroup = new Adw.PreferencesGroup({
            title: 'Primary Control',
        });

        const copilotSwitchRow = new Adw.SwitchRow({
            title: 'Copilot key',
            subtitle: 'Use the ASUS Copilot key as the primary dictation trigger.',
        });
        settings.bind(
            'copilot-key-enabled',
            copilotSwitchRow,
            'active',
            Gio.SettingsBindFlags.DEFAULT
        );
        copilotGroup.add(copilotSwitchRow);

        const holdRow = new Adw.ActionRow({
            title: 'Hold to talk',
            subtitle: 'Starts immediately. Release to copy and paste.',
            activatable: false,
        });
        holdRow.add_suffix(_createGestureBadge('Hold'));
        copilotGroup.add(holdRow);

        const doubleTapRow = new Adw.ActionRow({
            title: 'Double-tap for hands-free',
            subtitle: 'Starts continuous dictation. Double-tap again to finish.',
            activatable: false,
        });
        doubleTapRow.add_suffix(_createGestureBadge('2× Tap'));
        copilotGroup.add(doubleTapRow);

        const tapGuardRow = new Adw.ActionRow({
            title: 'Single taps and repeats ignored',
            subtitle: 'Prevents accidental capture or restart.',
            activatable: false,
        });
        tapGuardRow.add_suffix(_createGestureBadge('Guard'));
        copilotGroup.add(tapGuardRow);

        const syncCopilotDetailSensitivity = () => {
            const enabled = settings.get_boolean('copilot-key-enabled');
            holdRow.set_sensitive(enabled);
            doubleTapRow.set_sensitive(enabled);
            tapGuardRow.set_sensitive(enabled);
        };
        syncCopilotDetailSensitivity();
        const copilotSigId = settings.connect('changed::copilot-key-enabled', syncCopilotDetailSensitivity);
        cleanups.push(() => settings.disconnect(copilotSigId));

        page.add(copilotGroup);

        // ── 2. Optional Alternative Keyboard Shortcut ───────────────────────
        const shortcutGroup = new Adw.PreferencesGroup({
            title: 'Alternative Shortcut',
        });

        const shortcutRow = new Adw.ActionRow({
            title: 'Toggle dictation',
            subtitle: 'Optional fallback shortcut. Disable to use only the Copilot key.',
            activatable: true,
        });

        const shortcutSuffixBox = new Gtk.Box({
            orientation: Gtk.Orientation.HORIZONTAL,
            spacing: 8,
            valign: Gtk.Align.CENTER,
        });

        const shortcutBadge = _createShortcutBadge('');
        shortcutSuffixBox.append(shortcutBadge);

        const resetShortcutButton = new Gtk.Button({
            icon_name: 'view-refresh-symbolic',
            valign: Gtk.Align.CENTER,
            tooltip_text: 'Reset to Super+Alt+V',
        });
        resetShortcutButton.add_css_class('flat');
        resetShortcutButton.connect('clicked', () => {
            settings.reset('toggle-shortcut');
            showToast('Alternative shortcut reset to Super+Alt+V');
        });
        shortcutSuffixBox.append(resetShortcutButton);

        shortcutRow.add_suffix(shortcutSuffixBox);
        shortcutRow.connect('activated', () => {
            _presentShortcutCaptureDialog(window, settings, showToast);
        });

        const defaultCanonical = canonicalizeAcceleratorString(DEFAULT_SHORTCUT);
        const syncShortcutUi = () => {
            const list = settings.get_strv('toggle-shortcut').filter(s => s && s.trim().length > 0);
            const activeAccel = list[0] ?? '';
            shortcutBadge.set_accelerator(activeAccel);
            const activeCanonical = canonicalizeAcceleratorString(activeAccel);
            resetShortcutButton.set_visible(activeCanonical !== defaultCanonical);
        };
        syncShortcutUi();
        const shortcutSigId = settings.connect('changed::toggle-shortcut', syncShortcutUi);
        cleanups.push(() => settings.disconnect(shortcutSigId));

        shortcutGroup.add(shortcutRow);
        page.add(shortcutGroup);

        // ── 3. Dock Appearance ──────────────────────────────────────────────
        const dockGroup = new Adw.PreferencesGroup({
            title: 'Dock Appearance',
        });

        const idleRow = new Adw.ComboRow({
            title: 'When idle',
            subtitle: 'Hide completely until active, or show a subtle bottom notch.',
        });
        _bindStringComboRow(settings, 'idle-visibility', idleRow, IDLE_VISIBILITY_OPTIONS, cleanups);
        dockGroup.add(idleRow);

        const detailRow = new Adw.ComboRow({title: 'Recording time and hints'});
        _bindStringComboRow(settings, 'indicator-detail', detailRow, [
            {value: 'hover', label: 'On hover'},
            {value: 'always', label: 'While active'},
            {value: 'off', label: 'Bars only'},
        ], cleanups);
        dockGroup.add(detailRow);

        const motionRow = new Adw.ComboRow({
            title: 'Motion',
            subtitle: 'Follow GNOME accessibility settings or use static rendering.',
        });
        _bindStringComboRow(settings, 'motion-mode', motionRow, MOTION_MODE_OPTIONS, cleanups);
        dockGroup.add(motionRow);

        const monitorRow = new Adw.ComboRow({
            title: 'Display',
            subtitle: 'Anchor on the active window display or always the primary display.',
        });
        _bindStringComboRow(settings, 'monitor-mode', monitorRow, MONITOR_MODE_OPTIONS, cleanups);
        dockGroup.add(monitorRow);

        page.add(dockGroup);

        // ── 4. Transcript Delivery & Focus Safety ───────────────────────────
        const deliveryGroup = new Adw.PreferencesGroup({
            title: 'Transcript Delivery',
        });

        const deliveryRow = new Adw.ComboRow({
            title: 'Delivery mode',
            subtitle: 'Paste into the focused text field or copy only.',
        });
        _bindStringComboRow(settings, 'delivery-mode', deliveryRow, DELIVERY_MODE_OPTIONS, cleanups);
        deliveryGroup.add(deliveryRow);

        const safetyRow = new Adw.ActionRow({
            title: 'Safe paste',
            subtitle: 'Always copies to the clipboard. Pastes into the confirmed original text field (Ctrl+Shift+V in terminals, Ctrl+V elsewhere). Without a text field or if focus changes, it only copies; password fields and the lock screen cancel.',
            activatable: false,
        });
        safetyRow.add_suffix(_createGestureBadge('Always On'));
        deliveryGroup.add(safetyRow);

        page.add(deliveryGroup);

        // ── 5. Advanced (Collapsed by Default) ──────────────────────────────
        const advancedGroup = new Adw.PreferencesGroup();
        const advancedExpander = new Adw.ExpanderRow({
            title: 'Advanced',
            subtitle: 'Socket path override and reset',
            expanded: false,
        });

        const socketRow = new Adw.EntryRow({
            title: 'Control socket override',
            show_apply_button: true,
        });
        socketRow.set_tooltip_text(
            'Leave empty to use $XDG_RUNTIME_DIR/inkwisp/control.sock (or INKWISP_SOCKET).'
        );

        let syncingSocket = false;
        const syncSocketUi = () => {
            const current = settings.get_string('socket-path');
            if (socketRow.get_text() !== current) {
                syncingSocket = true;
                socketRow.set_text(current);
                syncingSocket = false;
            }
            socketRow.remove_css_class('error');
        };
        syncSocketUi();

        const socketApplyId = socketRow.connect('apply', () => {
            if (syncingSocket)
                return;
            const check = validateSocketPath(socketRow.get_text());
            if (!check.valid) {
                socketRow.add_css_class('error');
                showToast(check.message ?? 'Invalid socket path');
                return;
            }
            socketRow.remove_css_class('error');
            if (settings.get_string('socket-path') !== check.value)
                settings.set_string('socket-path', check.value);
            if (socketRow.get_text() !== check.value) {
                syncingSocket = true;
                socketRow.set_text(check.value);
                syncingSocket = false;
            }
            showToast(check.value ? 'Custom socket path saved' : 'Using default runtime socket path');
        });

        const socketSigId = settings.connect('changed::socket-path', () => {
            syncSocketUi();
            liveStatusClient.reconnectNow();
        });
        cleanups.push(() => {
            socketRow.disconnect(socketApplyId);
            settings.disconnect(socketSigId);
        });
        advancedExpander.add_row(socketRow);

        const resetAllRow = new Adw.ActionRow({
            title: 'Reset preferences',
            subtitle: 'Restore all settings to their defaults.',
            activatable: false,
        });
        const resetAllButton = new Gtk.Button({
            label: 'Reset',
            valign: Gtk.Align.CENTER,
        });
        resetAllButton.add_css_class('destructive-action');
        resetAllButton.connect('clicked', () => {
            _presentResetConfirmDialog(window, settings, showToast);
        });
        resetAllRow.add_suffix(resetAllButton);
        advancedExpander.add_row(resetAllRow);

        advancedGroup.add(advancedExpander);
        page.add(advancedGroup);

        window.add(page);

        // Keep cleanup lifecycle deterministic when the preferences dialog closes
        let cleanedUp = false;
        const runCleanups = () => {
            if (cleanedUp)
                return;
            cleanedUp = true;
            for (const fn of cleanups) {
                try {
                    fn();
                } catch {
                    // ignore already-disposed signal targets during teardown
                }
            }
            cleanups.length = 0;
        };
        window.connect('close-request', () => {
            runCleanups();
            return false;
        });
        window.connect('destroy', runCleanups);

        liveStatusClient.start();
    }
}
