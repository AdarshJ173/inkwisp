/**
 * Private Unix-socket NDJSON client & GNOME Shell 51 session bridge for Inkwisp Dock.
 *
 * Security & privacy invariants:
 *   - Single private 0600 Unix domain socket ($XDG_RUNTIME_DIR/inkwisp/control.sock)
 *   - Zero public D-Bus paste/clipboard interface
 *   - Never logs transcript text
 *   - Screen locked or sensitive window -> cancel completely (zero clipboard write, zero paste)
 *   - Waits briefly if physical hotkey modifiers (Super/Shift/Alt/Ctrl) are still held
 *     before emitting paste chord; falls back safely to copy-only if modifiers stay held
 *   - Uses `focus.js` (`focusProvider`) for fail-closed editable-target classification and
 *     same-window `target_key` verification before any clipboard/paste delivery
 */

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import St from 'gi://St';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import {
    DEFAULT_SPECTRUM_BINS,
    NdjsonFramer,
    buildActionMessage,
    buildCancelMessage,
    buildDeliveryResponse,
    buildFocusReplyMessage,
    buildFocusUpdateMessage,
    buildSubscribeMessage,
    encodeNdjson,
    evaluateDeliverySafety,
    isSensitiveWindow,
    isTerminalWindow,
} from './protocol.js';

const READ_CHUNK_SIZE = 4096;
const RECONNECT_MIN_MS = 400;
const RECONNECT_MAX_MS = 5000;
const CLIPBOARD_SETTLE_MS = 22;
const MODIFIER_POLL_MS = 25;
const MODIFIER_MAX_WAIT_MS = 350;

const HELD_MODIFIER_MASK =
    Clutter.ModifierType.CONTROL_MASK |
    Clutter.ModifierType.SHIFT_MASK |
    Clutter.ModifierType.MOD1_MASK |
    Clutter.ModifierType.SUPER_MASK |
    Clutter.ModifierType.META_MASK |
    Clutter.ModifierType.MOD4_MASK;

/**
 * Resolve private socket path with priority:
 *   GSettings socket-path > INKWISP_SOCKET > INKWISP_CONTROL_SOCK > $XDG_RUNTIME_DIR/inkwisp/control.sock
 */
export function resolveSocketPath(settingsSocketPath = '') {
    const trimmed = (settingsSocketPath || '').trim();
    if (trimmed.length > 0)
        return trimmed;

    const envSock = GLib.getenv('INKWISP_SOCKET') || GLib.getenv('INKWISP_CONTROL_SOCK');
    if (envSock && envSock.trim().length > 0)
        return envSock.trim();

    const runtimeDir = GLib.get_user_runtime_dir();
    return GLib.build_filenamev([runtimeDir, 'inkwisp', 'control.sock']);
}

export class InkwispBridge {
    constructor(options = {}) {
        this._getSocketPath = options.getSocketPath ?? (() => resolveSocketPath(''));
        this._getShortcut = options.getShortcut ?? (() => '<Super><Alt>v');
        this._getDeliveryMode = options.getDeliveryMode ?? (() => 'paste-and-copy');
        this._focusProvider = options.focusProvider ?? null;

        this._onConnectedChanged = options.onConnectedChanged ?? (() => {});
        this._onStateEvent = options.onStateEvent ?? (() => {});
        this._onAudioEvent = options.onAudioEvent ?? (() => {});
        this._onHealthEvent = options.onHealthEvent ?? (() => {});
        this._onScreenLockActive = options.onScreenLockActive ?? (() => {});

        this._destroyed = false;
        this._connected = false;
        this._connecting = false;
        this._reconnectDelayMs = RECONNECT_MIN_MS;
        this._reconnectSourceId = 0;

        this._cancellable = null;
        this._connection = null;
        this._inputStream = null;
        this._outputStream = null;
        this._decoder = new TextDecoder('utf-8');
        this._encoder = new TextEncoder();
        this._framer = new NdjsonFramer();
        this._writeQueue = [];
        this._writing = false;

        this._activeSessionId = 0;
        this._activeState = 'idle';
        this._sessionStartSnapshot = null;
        this._sessionStartFresh = false;
        this._pendingDeliverySources = new Set();
        this._virtualKeyboard = null;

        this._displayFocusSigId = 0;
        this._shieldLockedSigId = 0;
        this._sessionModeSigId = 0;
        this._focusProviderDisconnect = null;
    }

    setFocusProvider(provider) {
        if (this._focusProviderDisconnect) {
            try {
                if (typeof this._focusProviderDisconnect === 'function')
                    this._focusProviderDisconnect();
                else if (typeof this._focusProviderDisconnect.disconnect === 'function')
                    this._focusProviderDisconnect.disconnect();
            } catch {
                // ignore cleanup errors
            }
            this._focusProviderDisconnect = null;
        }
        this._focusProvider = provider;
        if (!this._destroyed && provider && typeof provider.watchFocusChanges === 'function') {
            this._focusProviderDisconnect = provider.watchFocusChanges(snap => {
                this._handleFocusOrLockChanged(snap);
            });
        }
    }

    start() {
        this._destroyed = false;
        this._connectFocusWatchers();
        if (this._focusProvider && !this._focusProviderDisconnect &&
            typeof this._focusProvider.watchFocusChanges === 'function') {
            this._focusProviderDisconnect = this._focusProvider.watchFocusChanges(snap => {
                this._handleFocusOrLockChanged(snap);
            });
        }
        this._scheduleConnect(0);
    }

    reconnectNow() {
        if (this._destroyed)
            return;
        this._disconnectStream(false);
        this._reconnectDelayMs = RECONNECT_MIN_MS;
        this._scheduleConnect(0);
    }

    isConnected() {
        return this._connected;
    }

    isScreenLocked() {
        return Boolean(
            Main.sessionMode?.isLocked ||
            Main.screenShield?.locked
        );
    }

    /**
     * Capture fresh focus snapshot via the active focus classifier (`focus.js`).
     */
    captureFocusSnapshot() {
        const locked = this.isScreenLocked();
        if (this._focusProvider && typeof this._focusProvider.captureFocusSnapshot === 'function') {
            try {
                const snap = this._focusProvider.captureFocusSnapshot();
                if (snap && typeof snap === 'object') {
                    return {
                        ...snap,
                        screen_locked: Boolean(locked || snap.screen_locked),
                    };
                }
            } catch (e) {
                console.warn(`Inkwisp Dock: focus provider snapshot failed: ${e.message}`);
            }
        }

        const win = global.display?.focus_window ?? null;
        if (!win || locked) {
            return {
                window_id: 0,
                wm_class: '',
                app_id: '',
                pid: 0,
                is_terminal: false,
                is_editable: false,
                editable_confidence: 'none',
                paste_chord: 'none',
                screen_locked: locked,
                is_sensitive: locked,
            };
        }

        const windowId = typeof win.get_id === 'function' ? Number(win.get_id()) : 0;
        const wmClass = (typeof win.get_wm_class === 'function' ? win.get_wm_class() : '') || '';
        const gtkAppId = (typeof win.get_gtk_application_id === 'function' ? win.get_gtk_application_id() : '') || '';
        const sandboxId = (typeof win.get_sandboxed_app_id === 'function' ? win.get_sandboxed_app_id() : '') || '';
        const appId = gtkAppId || sandboxId || wmClass;
        const pid = typeof win.get_pid === 'function' ? Number(win.get_pid()) : 0;
        const terminal = isTerminalWindow(wmClass, appId);
        const sensitive = isSensitiveWindow(wmClass, appId);

        // Built-in conservative fallback when focus.js is not loaded yet:
        // terminals are confirmed editable; regular windows rely on focus.js when present.
        return {
            window_id: windowId,
            wm_class: wmClass,
            app_id: appId,
            pid,
            is_terminal: terminal,
            is_editable: true,
            editable_confidence: terminal ? 'confirmed' : 'fallback_window',
            paste_chord: terminal ? 'ctrl_shift_v' : 'ctrl_v',
            screen_locked: false,
            is_sensitive: sensitive,
        };
    }

    sendToggle(source = 'dock_click') {
        if (this.isScreenLocked())
            return false;
        const focus = this.captureFocusSnapshot();
        if (this._activeState !== 'listening' && this._activeState !== 'transcribing') {
            this._sessionStartSnapshot = focus;
            this._sessionStartFresh = true;
        }
        return this.send(buildActionMessage('toggle', focus, { source }));
    }

    sendStart(source = 'dock_click', mode = 'toggle') {
        if (this.isScreenLocked())
            return false;
        const focus = this.captureFocusSnapshot();
        this._sessionStartSnapshot = focus;
        this._sessionStartFresh = true;
        return this.send(buildActionMessage('start', focus, { source, mode }));
    }

    sendStop(source = 'dock_click') {
        const focus = this.captureFocusSnapshot();
        return this.send(buildActionMessage('stop', focus, { source }));
    }

    sendCancel(reason = 'user_cancel', source = 'dock_click') {
        this._clearPendingDeliveries();
        this._sessionStartSnapshot = null;
        this._sessionStartFresh = false;
        return this.send(buildCancelMessage(this._activeSessionId, reason, source));
    }

    sendStatus() {
        return this.send({ op: 'status' });
    }

    sendFocusUpdate(snapshot = null) {
        if (!this._connected)
            return false;
        const focus = snapshot ?? this.captureFocusSnapshot();
        return this.send(buildFocusUpdateMessage(focus));
    }

    send(obj) {
        if (!this._connected || !this._outputStream)
            return false;
        const line = encodeNdjson(obj);
        const bytes = this._encoder.encode(line);
        this._writeQueue.push(bytes);
        this._drainWriteQueue();
        return true;
    }

    /**
     * Synchronous best-effort teardown for GNOME Shell Extension.disable() (must NOT be async).
     */
    destroy() {
        this._destroyed = true;
        this._clearPendingDeliveries();
        this._disconnectFocusWatchers();

        if (this._reconnectSourceId) {
            GLib.Source.remove(this._reconnectSourceId);
            this._reconnectSourceId = 0;
        }

        // If an active session is running (e.g., screen locked triggering disable()),
        // emit a synchronous final cancel frame before closing the socket.
        if (this._connected && this._outputStream &&
            (this._activeState === 'listening' || this._activeState === 'transcribing')) {
            try {
                const reason = this.isScreenLocked() ? 'screen_locked' : 'extension_disabled';
                const cancelBytes = this._encoder.encode(
                    encodeNdjson(buildCancelMessage(this._activeSessionId, reason, 'shell_lifecycle'))
                );
                this._outputStream.write_all(cancelBytes, null);
            } catch {
                // ignore errors on teardown
            }
        }

        this._disconnectStream(false);
        this._virtualKeyboard = null;
    }

    _connectFocusWatchers() {
        if (global.display && !this._displayFocusSigId) {
            this._displayFocusSigId = global.display.connect('notify::focus-window', () => {
                this._handleFocusOrLockChanged();
            });
        }
        if (Main.screenShield && !this._shieldLockedSigId) {
            this._shieldLockedSigId = Main.screenShield.connect('locked-changed', () => {
                this._handleFocusOrLockChanged();
            });
        }
        if (Main.sessionMode && !this._sessionModeSigId) {
            this._sessionModeSigId = Main.sessionMode.connect('updated', () => {
                this._handleFocusOrLockChanged();
            });
        }
    }

    _disconnectFocusWatchers() {
        if (this._displayFocusSigId && global.display) {
            global.display.disconnect(this._displayFocusSigId);
            this._displayFocusSigId = 0;
        }
        if (this._shieldLockedSigId && Main.screenShield) {
            Main.screenShield.disconnect(this._shieldLockedSigId);
            this._shieldLockedSigId = 0;
        }
        if (this._sessionModeSigId && Main.sessionMode) {
            Main.sessionMode.disconnect(this._sessionModeSigId);
            this._sessionModeSigId = 0;
        }
        if (this._focusProviderDisconnect) {
            try {
                if (typeof this._focusProviderDisconnect === 'function')
                    this._focusProviderDisconnect();
                else if (typeof this._focusProviderDisconnect.disconnect === 'function')
                    this._focusProviderDisconnect.disconnect();
            } catch {
                // ignore
            }
            this._focusProviderDisconnect = null;
        }
    }

    _handleFocusOrLockChanged(precomputedSnapshot = null) {
        if (this._destroyed)
            return;
        const snap = precomputedSnapshot ?? this.captureFocusSnapshot();
        if (snap.screen_locked || snap.is_sensitive) {
            this._clearPendingDeliveries();
            if (this._activeState === 'listening' || this._activeState === 'transcribing') {
                const reason = snap.screen_locked ? 'screen_locked' : 'sensitive_focus';
                const source = snap.screen_locked ? 'shell_lock' : 'sensitive_focus';
                this.sendCancel(reason, source);
                if (snap.screen_locked)
                    this._onScreenLockActive();
            }
        }
        if (this._connected)
            this.sendFocusUpdate(snap);
    }

    _scheduleConnect(delayMs) {
        if (this._destroyed || this._connecting || this._connected)
            return;
        if (this._reconnectSourceId) {
            GLib.Source.remove(this._reconnectSourceId);
            this._reconnectSourceId = 0;
        }
        this._reconnectSourceId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, delayMs, () => {
            this._reconnectSourceId = 0;
            this._connectAsync();
            return GLib.SOURCE_REMOVE;
        });
    }

    _connectAsync() {
        if (this._destroyed || this._connecting || this._connected)
            return;

        const sockPath = this._getSocketPath();
        if (!sockPath) {
            this._scheduleReconnectWithBackoff();
            return;
        }

        this._connecting = true;
        this._cancellable = new Gio.Cancellable();
        const client = new Gio.SocketClient();
        const address = Gio.UnixSocketAddress.new(sockPath);

        client.connect_async(address, this._cancellable, (src, res) => {
            this._connecting = false;
            if (this._destroyed)
                return;

            try {
                const conn = src.connect_finish(res);
                this._connection = conn;
                this._inputStream = conn.get_input_stream();
                this._outputStream = conn.get_output_stream();
                this._connected = true;
                this._reconnectDelayMs = RECONNECT_MIN_MS;
                this._framer.reset();
                this._writeQueue = [];
                this._writing = false;

                this._onConnectedChanged(true);

                // Register as trusted GNOME Shell dock & send initial focus snapshot
                this.send(buildSubscribeMessage(this._getShortcut(), DEFAULT_SPECTRUM_BINS));
                this.sendFocusUpdate();

                this._readNextChunk();
            } catch {
                this._disconnectStream(true);
            }
        });
    }

    _scheduleReconnectWithBackoff() {
        if (this._destroyed)
            return;
        const delay = this._reconnectDelayMs;
        this._reconnectDelayMs = Math.min(RECONNECT_MAX_MS, Math.round(this._reconnectDelayMs * 1.75));
        this._scheduleConnect(delay);
    }

    _disconnectStream(scheduleReconnect) {
        const wasConnected = this._connected;
        this._connected = false;
        this._connecting = false;
        this._writeQueue = [];
        this._writing = false;
        this._framer.reset();
        this._clearPendingDeliveries();

        if (this._cancellable) {
            try {
                this._cancellable.cancel();
            } catch {
                // ignore
            }
            this._cancellable = null;
        }

        if (this._connection) {
            try {
                this._connection.close(null);
            } catch {
                // ignore
            }
            this._connection = null;
        }
        this._inputStream = null;
        this._outputStream = null;

        if (wasConnected) {
            this._activeState = 'idle';
            this._sessionStartSnapshot = null;
            this._sessionStartFresh = false;
            this._onConnectedChanged(false);
        }

        if (scheduleReconnect && !this._destroyed)
            this._scheduleReconnectWithBackoff();
    }

    _readNextChunk() {
        if (this._destroyed || !this._connected || !this._inputStream)
            return;

        const cancellable = this._cancellable;
        this._inputStream.read_bytes_async(
            READ_CHUNK_SIZE,
            GLib.PRIORITY_DEFAULT,
            cancellable,
            (stream, res) => {
                if (this._destroyed || cancellable !== this._cancellable)
                    return;

                try {
                    const gbytes = stream.read_bytes_finish(res);
                    if (!gbytes || gbytes.get_size() === 0) {
                        this._disconnectStream(true);
                        return;
                    }
                    const { messages, errors } = this._framer.pushBytes(gbytes.toArray(), this._decoder);
                    if (errors.length > 0) {
                        // Never log raw frame text
                        console.warn(`Inkwisp Dock: protocol frame warning (${errors.join(',')})`);
                    }
                    for (const msg of messages)
                        this._handleDaemonMessage(msg);

                    this._readNextChunk();
                } catch (e) {
                    if (!e.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED)) {
                        console.warn(`Inkwisp Dock: socket read error: ${e.message ?? e}`);
                        this._disconnectStream(true);
                    }
                }
            }
        );
    }

    _drainWriteQueue() {
        if (this._writing || !this._connected || !this._outputStream || this._writeQueue.length === 0)
            return;

        this._writing = true;
        const payload = this._writeQueue.shift();
        const cancellable = this._cancellable;

        this._outputStream.write_all_async(
            payload,
            GLib.PRIORITY_DEFAULT,
            cancellable,
            (stream, res) => {
                this._writing = false;
                if (this._destroyed || cancellable !== this._cancellable)
                    return;
                try {
                    stream.write_all_finish(res);
                    this._drainWriteQueue();
                } catch (e) {
                    if (!e.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                        this._disconnectStream(true);
                }
            }
        );
    }

    _handleDaemonMessage(msg) {
        const evt = msg.event;
        if (!evt)
            return;

        if (evt === 'state') {
            const prevState = this._activeState;
            const prevSession = this._activeSessionId;
            if (msg.session_id !== undefined)
                this._activeSessionId = Number(msg.session_id) || 0;
            this._activeState = String(msg.state || 'idle');

            // Ensure we have a fresh start snapshot for every new session (including CLI/external starts
            // or rapid back-to-back dictations before auto-idle completes)
            if (this._activeState === 'listening' &&
                (prevState !== 'listening' || this._activeSessionId !== prevSession || !this._sessionStartSnapshot)) {
                if (!this._sessionStartFresh || !this._sessionStartSnapshot)
                    this._sessionStartSnapshot = this.captureFocusSnapshot();
                this._sessionStartFresh = false;
            } else if (
                this._activeState === 'idle' ||
                this._activeState === 'cancelled' ||
                this._activeState === 'pasted' ||
                this._activeState === 'copied' ||
                this._activeState === 'error'
            ) {
                this._sessionStartSnapshot = null;
                this._sessionStartFresh = false;
            }
            this._onStateEvent(msg);
        } else if (evt === 'audio') {
            this._onAudioEvent(msg);
        } else if (evt === 'health') {
            this._onHealthEvent(msg);
        } else if (evt === 'req_focus') {
            const snap = this.captureFocusSnapshot();
            this.send(buildFocusReplyMessage(msg.req_id ?? '', snap));
        } else if (evt === 'deliver' || evt === 'req_deliver') {
            this._handleDeliveryRequest(msg);
        }
    }

    _evaluateWithFocusProvider(request, snap) {
        const deliveryMode = this._getDeliveryMode();
        if (this._focusProvider && typeof this._focusProvider.verifyDeliveryTarget === 'function') {
            try {
                const reqWinId = Number(request.expected_window_id ?? 0);
                // Prefer full start snapshot (captures original target_key for same-window control switches!)
                const expectedTarget = (this._sessionStartSnapshot &&
                    (reqWinId <= 0 || this._sessionStartSnapshot.window_id === reqWinId))
                    ? this._sessionStartSnapshot
                    : reqWinId;

                const verdict = this._focusProvider.verifyDeliveryTarget(expectedTarget, snap);
                if (verdict && typeof verdict === 'object') {
                    // Enforce focus.js fail-closed hard cancels (screen_locked / sensitive_focus)
                    if (!verdict.allowClipboard) {
                        const isLock = verdict.reason === 'screen_locked';
                        return {
                            allowClipboard: false,
                            allowPaste: false,
                            pasteChord: 'none',
                            ackOutcome: 'cancelled',
                            replyOutcome: isLock ? 'cancelled_screen_locked' : 'cancelled_sensitive',
                            detail: verdict.reason ?? 'cancelled',
                        };
                    }

                    if (!request || typeof request.text !== 'string' || request.text.length === 0) {
                        return {
                            allowClipboard: false,
                            allowPaste: false,
                            pasteChord: 'none',
                            ackOutcome: 'cancelled',
                            replyOutcome: 'cancelled',
                            detail: 'empty',
                        };
                    }

                    const wantsPaste = deliveryMode !== 'copy-only' &&
                        request.action !== 'copy_only' &&
                        request.paste !== false;

                    if (!wantsPaste) {
                        return {
                            allowClipboard: true,
                            allowPaste: false,
                            pasteChord: 'none',
                            ackOutcome: 'copied',
                            replyOutcome: 'copied_only',
                            detail: deliveryMode === 'copy-only' ? 'user_copy_only' : null,
                        };
                    }

                    if (!verdict.allowPaste || !verdict.pasteChord || verdict.pasteChord === 'none') {
                        const drifted = verdict.reason === 'focus_changed' ||
                            verdict.reason === 'target_focus_changed';
                        return {
                            allowClipboard: true,
                            allowPaste: false,
                            pasteChord: 'none',
                            ackOutcome: 'copied',
                            replyOutcome: drifted ? 'copied_focus_changed' : 'copied_only',
                            detail: verdict.reason ?? 'not_editable',
                        };
                    }

                    return {
                        allowClipboard: true,
                        allowPaste: true,
                        pasteChord: verdict.pasteChord === 'ctrl_shift_v' ? 'ctrl_shift_v' : 'ctrl_v',
                        ackOutcome: 'pasted',
                        replyOutcome: 'pasted',
                        detail: null,
                    };
                }
            } catch (e) {
                console.warn(`Inkwisp Dock: focus provider verification failed: ${e.message}`);
            }
        }
        return evaluateDeliverySafety(request, snap, { deliveryMode });
    }

    _handleDeliveryRequest(request) {
        const initialFocus = this.captureFocusSnapshot();
        const decision = this._evaluateWithFocusProvider(request, initialFocus);

        // Rule 1: Screen locked / sensitive / empty -> CANCEL COMPLETELY (zero clipboard write!)
        if (!decision.allowClipboard) {
            this.send(buildDeliveryResponse(request, decision, initialFocus));
            return;
        }

        // Rule 2: Write transcript to native GNOME Wayland clipboard (never logged)
        try {
            St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, request.text);
        } catch (e) {
            console.warn(`Inkwisp Dock: clipboard write failed: ${e.message}`);
            this.send(buildDeliveryResponse(request, {
                allowClipboard: false,
                allowPaste: false,
                pasteChord: 'none',
                ackOutcome: 'error',
                replyOutcome: 'error',
                detail: 'clipboard_failed',
            }, initialFocus));
            return;
        }

        // Rule 3: Copy-only or unconfirmed/drifted focus -> return copied immediately (no blind paste!)
        if (!decision.allowPaste) {
            this.send(buildDeliveryResponse(request, decision, initialFocus));
            return;
        }

        // Rule 4: Wait briefly for Wayland selection flush AND for physical modifiers
        // (e.g., Super+Shift from ASUS Copilot release or Super+Alt from fallback shortcut)
        // to be released so we never fire an accidental modified shortcut.
        const startUs = GLib.get_monotonic_time();
        this._scheduleVerifiedPaste(request, startUs, CLIPBOARD_SETTLE_MS);
    }

    _scheduleVerifiedPaste(request, startUs, delayMs) {
        if (this._destroyed)
            return;

        let srcId = 0;
        srcId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, delayMs, () => {
            this._pendingDeliverySources.delete(srcId);
            if (this._destroyed)
                return GLib.SOURCE_REMOVE;

            // Re-verify lock, sensitivity, and exact original window identity right before paste!
            const currentFocus = this.captureFocusSnapshot();
            const recheck = this._evaluateWithFocusProvider(request, currentFocus);

            if (!recheck.allowClipboard) {
                // Screen locked or sensitive dialog popped during the 20ms settle window:
                // clear clipboard immediately and cancel cleanly!
                try {
                    St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, '');
                } catch {
                    // ignore
                }
                this.send(buildDeliveryResponse(request, recheck, currentFocus));
                return GLib.SOURCE_REMOVE;
            }

            if (!recheck.allowPaste) {
                // Focus drifted during settle -> keep copied, do NOT blind-paste!
                this.send(buildDeliveryResponse(request, recheck, currentFocus));
                return GLib.SOURCE_REMOVE;
            }

            // Suppress still-held hardware modifiers (Super/Shift/Alt/Ctrl)
            const heldMods = this._getHeldModifiers();
            const waitedMs = (GLib.get_monotonic_time() - startUs) / 1000;
            if (heldMods !== 0 && waitedMs < MODIFIER_MAX_WAIT_MS) {
                this._scheduleVerifiedPaste(request, startUs, MODIFIER_POLL_MS);
                return GLib.SOURCE_REMOVE;
            }

            if (heldMods !== 0) {
                // Modifiers are STILL held past safety window -> copy-only instead of accidental chord!
                this.send(buildDeliveryResponse(request, {
                    allowClipboard: true,
                    allowPaste: false,
                    pasteChord: 'none',
                    ackOutcome: 'copied',
                    replyOutcome: 'copied_only',
                    detail: 'modifiers_held',
                }, currentFocus));
                return GLib.SOURCE_REMOVE;
            }

            try {
                this._emitPasteChord(recheck.pasteChord);
                this.send(buildDeliveryResponse(request, recheck, currentFocus));
            } catch (e) {
                console.warn(`Inkwisp Dock: virtual paste failed, kept copied: ${e.message}`);
                this.send(buildDeliveryResponse(request, {
                    allowClipboard: true,
                    allowPaste: false,
                    pasteChord: 'none',
                    ackOutcome: 'copied',
                    replyOutcome: 'copied_only',
                    detail: 'paste_chord_failed',
                }, currentFocus));
            }

            return GLib.SOURCE_REMOVE;
        });
        this._pendingDeliverySources.add(srcId);
    }

    _getHeldModifiers() {
        try {
            const [, , mods] = global.get_pointer();
            return mods & HELD_MODIFIER_MASK;
        } catch {
            return 0;
        }
    }

    _getVirtualKeyboard() {
        if (this._virtualKeyboard)
            return this._virtualKeyboard;

        // Verified GNOME Shell 51.2 API: global.stage.get_context().get_backend().get_default_seat()
        const ctx = typeof global.stage?.get_context === 'function'
            ? global.stage.get_context()
            : global.stage?.context;
        const backend = ctx?.get_backend?.();
        const seat = backend?.get_default_seat?.();
        if (!seat)
            throw new Error('Clutter default seat unavailable');

        this._virtualKeyboard = seat.create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
        return this._virtualKeyboard;
    }

    /**
     * Inject Ctrl+V or Ctrl+Shift+V (NEVER Enter) with guaranteed modifier release.
     */
    _emitPasteChord(pasteChord) {
        const vkbd = this._getVirtualKeyboard();
        const useShift = pasteChord === 'ctrl_shift_v';
        let t = GLib.get_monotonic_time();
        let ctrlDown = false;
        let shiftDown = false;
        let vDown = false;

        try {
            vkbd.notify_keyval(t, Clutter.KEY_Control_L, Clutter.KeyState.PRESSED);
            ctrlDown = true;
            t += 1000;

            if (useShift) {
                vkbd.notify_keyval(t, Clutter.KEY_Shift_L, Clutter.KeyState.PRESSED);
                shiftDown = true;
                t += 1000;
            }

            // Use lowercase KEY_v so XKB resolves the physical 'v' key across layouts (QWERTY/Dvorak/Colemak)
            vkbd.notify_keyval(t, Clutter.KEY_v, Clutter.KeyState.PRESSED);
            vDown = true;
            t += 1000;

            vkbd.notify_keyval(t, Clutter.KEY_v, Clutter.KeyState.RELEASED);
            vDown = false;
            t += 1000;
        } finally {
            if (vDown) {
                t += 1000;
                vkbd.notify_keyval(t, Clutter.KEY_v, Clutter.KeyState.RELEASED);
            }
            if (shiftDown) {
                t += 1000;
                vkbd.notify_keyval(t, Clutter.KEY_Shift_L, Clutter.KeyState.RELEASED);
            }
            if (ctrlDown) {
                t += 1000;
                vkbd.notify_keyval(t, Clutter.KEY_Control_L, Clutter.KeyState.RELEASED);
            }
        }
    }

    _clearPendingDeliveries() {
        for (const id of this._pendingDeliverySources)
            GLib.Source.remove(id);
        this._pendingDeliverySources.clear();
    }
}
