/**
 * Inkwisp Dock — Native GNOME Shell 51 ESM Extension.
 *
 * Renders the fluid OLED halftone bottom-edge notch directly in GNOME Shell's
 * chrome layer with zero focus stealing, curve-hugging click-through input region,
 * native HiDPI scaling, accessibility labels, reduced-motion compliance,
 * alternative <Super><Alt>v shortcut, and clean optional wiring for copilot.js & focus.js.
 */

import Atk from 'gi://Atk';
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';

import { Extension } from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import { InkwispBridge, resolveSocketPath } from './bridge.js';
import { CopilotController } from './copilot.js';
import * as Focus from './focus.js';
import { DockRenderer } from './renderer.js';
import { CANVAS_HEIGHT, CANVAS_WIDTH, DockState, TARGETS } from './state.js';

const KEYBINDING_NAME = 'toggle-shortcut';
const A11Y_SCHEMA = 'org.gnome.desktop.a11y.interface';
const INTERFACE_SCHEMA = 'org.gnome.desktop.interface';
const REC_LED_SIZE = 6;
const LISTENING_WATCHDOG_MS = 1000;

export default class InkwispDockExtension extends Extension {
    enable() {
        this._settings = this.getSettings();
        this._a11ySettings = this._tryGetSystemSettings(A11Y_SCHEMA);
        this._ifaceSettings = this._tryGetSystemSettings(INTERFACE_SCHEMA);

        this._state = new DockState({
            nowMs: this._nowMs(),
            idleVisibility: this._settings.get_string('idle-visibility'),
            reducedMotion: this._computeReducedMotion(),
            fullscreenActive: false,
            overviewActive: Boolean(Main.overview?.visible),
        });
        this._renderer = new DockRenderer();

        this._frameTimerId = 0;
        this._frameIntervalMs = 0;
        this._watchdogTimerId = 0;
        this._escapeAction = Meta.KeyBindingAction.NONE;
        this._escapeBindingName = '';
        this._escapeActivatedId = 0;
        this._keybindingRegistered = false;
        this._unredirectDisabled = false;
        this._copilotController = null;

        this._settingsSignals = [];
        this._systemSignals = [];
        this._shellSignals = [];
        this._lastHitRectKey = '';
        this._lastErrorPillKey = '';
        this._lastRecLedKey = '';

        // 1. Build non-input-affecting OLED paint container + St.DrawingArea above top_window_group
        this._paintContainer = new St.Widget({
            style_class: 'inkwisp-dock-paint-container',
            reactive: false,
            can_focus: false,
            width: CANVAS_WIDTH,
            height: CANVAS_HEIGHT,
            visible: !this._state.isVisuallyEmpty(),
        });

        this._drawingArea = new St.DrawingArea({
            style_class: 'inkwisp-dock-canvas',
            reactive: false,
            can_focus: false,
            width: CANVAS_WIDTH,
            height: CANVAS_HEIGHT,
        });
        this._drawingAreaRepaintId = this._drawingArea.connect('repaint', area => {
            this._onRepaint(area);
        });
        this._paintContainer.add_child(this._drawingArea);

        this._addTopChrome(this._paintContainer);

        // 1b. Independent passive recording LED widget tied strictly to confirmed `listening` state.
        // Decoupled from Cairo waveform amplitude, audio callbacks, mute, hover, and animation timers.
        // Hosts the single #ff3b30 recording dot in GNOME Shell (Cairo suppresses duplicate dot).
        this._recLed = new St.Widget({
            style_class: 'inkwisp-dock-rec-led',
            reactive: false,
            can_focus: false,
            width: REC_LED_SIZE,
            height: REC_LED_SIZE,
            visible: false,
        });
        this._addTopChrome(this._recLed);

        // 2. Build tight curve-hugging reactive hit target (transparent outer corners remain click-through!)
        this._hitActor = new St.Widget({
            style_class: 'inkwisp-dock-hit-target',
            reactive: true,
            can_focus: false,
            track_hover: true,
            visible: false,
            accessible_role: Atk.Role.PUSH_BUTTON,
            accessible_name: this._state.getAccessibleLabel(),
        });
        this._hitButtonId = this._hitActor.connect('button-press-event', (_actor, event) => {
            return this._onHitButtonPress(event);
        });
        this._hitEnterId = this._hitActor.connect('enter-event', () => {
            this._state.setHovered(true);
            this._syncUnredirect();
            this._ensureAnimationRunning();
            return Clutter.EVENT_PROPAGATE;
        });
        this._hitLeaveId = this._hitActor.connect('leave-event', () => {
            this._state.setHovered(false);
            this._syncUnredirect();
            this._ensureAnimationRunning();
            return Clutter.EVENT_PROPAGATE;
        });

        this._addTopChrome(this._hitActor);

        // 2b. Transient non-reactive error pill shown strictly on `state === 'error'`
        // (zero text on idle/listening/transcribing/pasted/copied; never relies on GNOME notification banners)
        this._errorLabel = new St.Label({
            style_class: 'inkwisp-dock-error-pill',
            reactive: false,
            can_focus: false,
            visible: false,
            text: '',
        });
        this._addTopChrome(this._errorLabel);

        // 3. Connect private Unix socket bridge (wired synchronously to focus.js!)
        this._bridge = new InkwispBridge({
            focusProvider: Focus,
            getSocketPath: () => resolveSocketPath(this._settings.get_string('socket-path')),
            getShortcut: () => {
                const list = this._settings.get_strv(KEYBINDING_NAME);
                return list.length > 0 ? list[0] : '';
            },
            getDeliveryMode: () => this._settings.get_string('delivery-mode'),
            onConnectedChanged: connected => {
                this._state.setConnected(connected, this._nowMs());
                this._syncEscapeGuard();
                this._syncListeningWatchdog();
                this._syncRecLed();
                this._syncErrorPill();
                this._syncUnredirect();
                this._updateAccessibleLabel();
                this._ensureAnimationRunning();
            },
            onStateEvent: msg => this._onDaemonState(msg),
            onAudioEvent: msg => this._onDaemonAudio(msg),
            onHealthEvent: () => {},
            onScreenLockActive: () => {
                this._state.setState('idle', this._nowMs(), { detail: null });
                this._syncEscapeGuard();
                this._syncListeningWatchdog();
                this._syncRecLed();
                this._syncErrorPill();
                this._syncUnredirect();
                this._updateAccessibleLabel();
                this._ensureAnimationRunning();
            },
        });

        // 4. Bind settings, shell monitors/fullscreen/scale, and alternative shortcut
        this._connectSettings();
        this._connectShellWatchers();
        this._syncKeybinding();
        this._reposition();
        this._syncPaintVisibility();
        this._syncHitActor();
        this._syncRecLed();
        this._syncErrorPill();
        this._syncUnredirect();

        this._bridge.start();
        if (!this._state.isVisuallyEmpty()) {
            this._drawingArea.queue_repaint();
            this._ensureAnimationRunning();
        }

        // 5. Enable native physical Copilot key controller synchronously
        this._copilotController = new CopilotController({
            settings: this._settings,
            getDockState: () => this._state?.state ?? 'idle',
            onStart: info => {
                this._state?.setHandsFree(info?.mode === 'hands_free');
                this._bridge?.sendStart(info?.source ?? 'copilot', info?.mode ?? 'hold');
            },
            onStop: info => {
                this._state?.setHandsFree(false);
                this._bridge?.sendStop(info?.source ?? 'copilot');
            },
            onCancel: info => {
                this._state?.setHandsFree(false);
                this._bridge?.sendCancel(info?.reason ?? 'short_tap', info?.source ?? 'copilot');
            },
            onHandsFreeChanged: active => {
                this._state?.setHandsFree(Boolean(active));
                this._updateAccessibleLabel();
                this._ensureAnimationRunning();
            },
        });
        this._copilotController.enable();
    }

    /**
     * Strictly synchronous full cleanup (GNOME Shell 51 forbids async disable()).
     */
    disable() {
        this._stopListeningWatchdog();
        this._stopFrameTimer();
        this._restoreUnredirect();
        this._disconnectEscapeGuard();
        this._unregisterKeybinding();

        if (this._copilotController) {
            try {
                this._copilotController.disable();
            } catch (e) {
                console.warn(`Inkwisp Dock: copilot disable warning: ${e.message}`);
            }
            this._copilotController = null;
        }

        if (this._bridge) {
            this._bridge.destroy();
            this._bridge = null;
        }

        for (const [obj, sigId] of this._settingsSignals)
            obj.disconnect(sigId);
        this._settingsSignals = [];

        for (const [obj, sigId] of this._systemSignals)
            obj.disconnect(sigId);
        this._systemSignals = [];

        for (const [obj, sigId] of this._shellSignals)
            obj.disconnect(sigId);
        this._shellSignals = [];

        if (this._errorLabel) {
            this._removeChrome(this._errorLabel);
            this._errorLabel.destroy();
            this._errorLabel = null;
        }

        if (this._hitActor) {
            if (this._hitButtonId)
                this._hitActor.disconnect(this._hitButtonId);
            if (this._hitEnterId)
                this._hitActor.disconnect(this._hitEnterId);
            if (this._hitLeaveId)
                this._hitActor.disconnect(this._hitLeaveId);
            this._hitButtonId = 0;
            this._hitEnterId = 0;
            this._hitLeaveId = 0;
            this._removeChrome(this._hitActor);
            this._hitActor.destroy();
            this._hitActor = null;
        }

        if (this._recLed) {
            this._removeChrome(this._recLed);
            this._recLed.destroy();
            this._recLed = null;
        }

        if (this._drawingArea) {
            if (this._drawingAreaRepaintId)
                this._drawingArea.disconnect(this._drawingAreaRepaintId);
            this._drawingAreaRepaintId = 0;
            this._drawingArea = null;
        }

        if (this._paintContainer) {
            this._removeChrome(this._paintContainer);
            this._paintContainer.destroy();
            this._paintContainer = null;
        }

        this._renderer = null;
        this._state = null;
        this._a11ySettings = null;
        this._ifaceSettings = null;
        this._settings = null;
    }

    _addTopChrome(actor) {
        const params = { affectsStruts: false, trackFullscreen: false };
        if (typeof Main.layoutManager?.addTopChrome === 'function')
            Main.layoutManager.addTopChrome(actor, params);
        else
            Main.layoutManager.addChrome(actor, params);
    }

    _removeChrome(actor) {
        try {
            Main.layoutManager?.removeChrome?.(actor);
        } catch {
            // ignore during shell teardown
        }
    }

    _nowMs() {
        return GLib.get_monotonic_time() / 1000;
    }

    _tryGetSystemSettings(schemaId) {
        try {
            const source = Gio.SettingsSchemaSource.get_default();
            if (source && source.lookup(schemaId, true))
                return new Gio.Settings({ schema_id: schemaId });
        } catch {
            // schema unavailable on this system
        }
        return null;
    }

    _computeReducedMotion() {
        const mode = this._settings?.get_string('motion-mode') ?? 'system';
        if (mode === 'reduced')
            return true;
        if (mode === 'full')
            return false;

        let reduced = false;
        try {
            if (this._a11ySettings)
                reduced = this._a11ySettings.get_string('reduced-motion') === 'reduce';
        } catch {
            // key absent on older GNOME
        }
        try {
            if (this._ifaceSettings && !this._ifaceSettings.get_boolean('enable-animations'))
                reduced = true;
        } catch {
            // ignore
        }
        return reduced;
    }

    _connectSettings() {
        const bind = (key, cb) => {
            const id = this._settings.connect(`changed::${key}`, cb);
            this._settingsSignals.push([this._settings, id]);
        };

        bind(KEYBINDING_NAME, () => this._syncKeybinding());
        bind('idle-visibility', () => {
            this._state.setIdleVisibility(this._settings.get_string('idle-visibility'));
            this._syncHitActor();
            this._ensureAnimationRunning();
        });
        bind('motion-mode', () => {
            this._state.setReducedMotion(this._computeReducedMotion());
            this._ensureAnimationRunning();
        });
        bind('monitor-mode', () => {
            this._reposition();
            this._syncHitActor();
        });
        bind('socket-path', () => {
            this._bridge?.reconnectNow();
        });

        if (this._a11ySettings) {
            try {
                const id = this._a11ySettings.connect('changed::reduced-motion', () => {
                    this._state?.setReducedMotion(this._computeReducedMotion());
                    this._ensureAnimationRunning();
                });
                this._systemSignals.push([this._a11ySettings, id]);
            } catch {
                // ignore if key missing
            }
        }
        if (this._ifaceSettings) {
            try {
                const id = this._ifaceSettings.connect('changed::enable-animations', () => {
                    this._state?.setReducedMotion(this._computeReducedMotion());
                    this._ensureAnimationRunning();
                });
                this._systemSignals.push([this._ifaceSettings, id]);
            } catch {
                // ignore
            }
        }
    }

    _connectShellWatchers() {
        const watch = (obj, sig, cb) => {
            if (!obj)
                return;
            const id = obj.connect(sig, cb);
            this._shellSignals.push([obj, id]);
        };

        watch(Main.layoutManager, 'monitors-changed', () => {
            this._reposition();
            this._syncHitActor();
            this._syncRecLed();
            this._syncErrorPill();
            if (this._paintContainer?.visible)
                this._drawingArea?.queue_repaint();
        });
        watch(Main.layoutManager, 'startup-complete', () => {
            this._reposition();
            this._syncHitActor();
            this._syncRecLed();
            this._syncErrorPill();
            if (this._paintContainer?.visible)
                this._drawingArea?.queue_repaint();
        });
        watch(Main.overview, 'showing', () => {
            if (this._state?.setOverviewActive(true)) {
                this._syncHitActor();
                this._ensureAnimationRunning();
            }
        });
        watch(Main.overview, 'hidden', () => {
            if (this._state?.setOverviewActive(false)) {
                this._syncHitActor();
                this._ensureAnimationRunning();
            }
        });
        watch(global.display, 'in-fullscreen-changed', () => {
            this._syncFullscreen();
        });
        watch(global.display, 'notify::focus-window', () => {
            if (this._settings?.get_string('monitor-mode') === 'active') {
                this._reposition();
                this._syncHitActor();
                this._syncRecLed();
                this._syncErrorPill();
            }
            this._syncFullscreen();
        });

        const themeCtx = St.ThemeContext.get_for_stage(global.stage);
        watch(themeCtx, 'notify::scale-factor', () => {
            this._reposition();
            this._syncRecLed();
            this._syncErrorPill();
            if (this._paintContainer?.visible)
                this._drawingArea?.queue_repaint();
        });
        watch(this._drawingArea, 'notify::resource-scale', () => {
            this._reposition();
            this._syncRecLed();
            this._syncErrorPill();
            if (this._paintContainer?.visible)
                this._drawingArea?.queue_repaint();
        });
    }

    _syncKeybinding() {
        this._unregisterKeybinding();
        const shortcuts = this._settings.get_strv(KEYBINDING_NAME).filter(s => s && s.trim().length > 0);
        if (shortcuts.length === 0)
            return;

        Main.wm.addKeybinding(
            KEYBINDING_NAME,
            this._settings,
            Meta.KeyBindingFlags.IGNORE_AUTOREPEAT,
            Shell.ActionMode.NORMAL | Shell.ActionMode.OVERVIEW,
            () => {
                if (this._bridge && !this._bridge.isScreenLocked())
                    this._bridge.sendToggle('shortcut');
            }
        );
        this._keybindingRegistered = true;
    }

    _unregisterKeybinding() {
        if (!this._keybindingRegistered)
            return;
        try {
            Main.wm.removeKeybinding(KEYBINDING_NAME);
        } catch {
            // ignore
        }
        this._keybindingRegistered = false;
    }

    _getTargetMonitor() {
        const mode = this._settings?.get_string('monitor-mode') ?? 'active';
        if (mode === 'active') {
            const win = global.display?.focus_window;
            if (win) {
                const idx = win.get_monitor();
                if (idx >= 0 && idx < Main.layoutManager.monitors.length)
                    return Main.layoutManager.monitors[idx];
            }
            if (Main.layoutManager.currentMonitor)
                return Main.layoutManager.currentMonitor;
        }
        return Main.layoutManager.primaryMonitor ?? Main.layoutManager.monitors[0] ?? null;
    }

    _reposition() {
        if (!this._paintContainer)
            return;
        const mon = this._getTargetMonitor();
        if (!mon)
            return;

        const x = Math.round(mon.x + (mon.width - CANVAS_WIDTH) / 2);
        const y = Math.round(mon.y + mon.height - CANVAS_HEIGHT);
        this._baseX = x;
        this._baseY = y;
        this._paintContainer.set_position(x, y);
        this._syncFullscreen();
        this._lastHitRectKey = '';
        this._lastErrorPillKey = '';
        this._lastRecLedKey = '';
    }

    _syncPaintVisibility() {
        if (!this._paintContainer || !this._state)
            return;
        const locked = Boolean(this._bridge?.isScreenLocked?.());
        const shouldShow = !locked && this._state.shouldBeVisible();
        if (shouldShow) {
            if (this._paintContainer.opacity !== 255)
                this._paintContainer.opacity = 255;
            if (!this._paintContainer.visible)
                this._paintContainer.show();
        } else if (this._paintContainer.visible) {
            this._paintContainer.hide();
        }
    }

    _syncRecLed() {
        if (!this._recLed || !this._state)
            return;
        const show = this._state.state === 'listening' && !this._bridge?.isScreenLocked?.();
        if (!show) {
            if (this._recLed.visible)
                this._recLed.hide();
            this._lastRecLedKey = '';
            return;
        }
        const effectivePeakH = Math.max(TARGETS.listening.peakH, this._state.anim.peakH);
        const cx = (this._baseX ?? 0) + CANVAS_WIDTH * 0.5;
        const iconY = (this._baseY ?? 0) + CANVAS_HEIGHT - effectivePeakH * 0.46;
        const x = Math.round(cx - REC_LED_SIZE * 0.5);
        const y = Math.round(iconY - REC_LED_SIZE * 0.5);
        const key = `${x}:${y}`;
        if (key !== this._lastRecLedKey) {
            this._lastRecLedKey = key;
            this._recLed.set_position(x, y);
        }
        if (this._recLed.opacity !== 255)
            this._recLed.opacity = 255;
        if (!this._recLed.visible)
            this._recLed.show();
    }

    _syncListeningWatchdog() {
        const shouldWatch = Boolean(
            this._state?.state === 'listening' && !this._bridge?.isScreenLocked?.()
        );
        if (!shouldWatch) {
            this._stopListeningWatchdog();
            return;
        }
        if (this._watchdogTimerId)
            return;
        this._watchdogTimerId = GLib.timeout_add(
            GLib.PRIORITY_DEFAULT,
            LISTENING_WATCHDOG_MS,
            () => {
                if (!this._state || this._state.state !== 'listening' || this._bridge?.isScreenLocked?.()) {
                    this._watchdogTimerId = 0;
                    return GLib.SOURCE_REMOVE;
                }
                // Guarantee active dock & passive recording LED remain pinned & repainting for the entire hold
                this._syncPaintVisibility();
                this._syncRecLed();
                this._syncHitActor();
                this._syncUnredirect();
                this._ensureAnimationRunning();
                return GLib.SOURCE_CONTINUE;
            }
        );
    }

    _stopListeningWatchdog() {
        if (this._watchdogTimerId) {
            GLib.Source.remove(this._watchdogTimerId);
            this._watchdogTimerId = 0;
        }
    }

    _syncFullscreen() {
        const mon = this._getTargetMonitor();
        const inFullscreen = Boolean(mon?.inFullscreen);
        if (this._state?.setFullscreenActive(inFullscreen)) {
            this._syncHitActor();
            this._ensureAnimationRunning();
        }
        this._syncUnredirect();
    }

    _syncUnredirect() {
        const locked = Boolean(this._bridge?.isScreenLocked?.());
        const isActive = Boolean(this._state && this._state.state !== 'idle' && !locked);
        const needsCompositor = Boolean(
            this._state &&
            !locked &&
            this._state.fullscreenActive &&
            (isActive || (!this._state.isVisuallyEmpty() && this._state.hovered))
        );
        if (needsCompositor === this._unredirectDisabled)
            return;
        try {
            if (needsCompositor) {
                if (typeof global.compositor?.disable_unredirect === 'function') {
                    global.compositor.disable_unredirect();
                    this._unredirectDisabled = true;
                }
            } else {
                this._restoreUnredirect();
            }
        } catch {
            // ignore on compositors without unredirect API
        }
    }

    _restoreUnredirect() {
        if (!this._unredirectDisabled)
            return;
        this._unredirectDisabled = false;
        try {
            if (typeof global.compositor?.enable_unredirect === 'function')
                global.compositor.enable_unredirect();
        } catch {
            // ignore
        }
    }

    _syncErrorPill() {
        if (!this._errorLabel || !this._state)
            return;

        const label = (this._bridge?.isScreenLocked?.()) ? '' : this._state.getErrorLabel();
        if (!label) {
            if (this._errorLabel.visible)
                this._errorLabel.hide();
            this._lastErrorPillKey = '';
            return;
        }

        if (this._errorLabel.text !== label)
            this._errorLabel.text = label;

        const [, natW] = this._errorLabel.get_preferred_width(-1);
        const [, natH] = this._errorLabel.get_preferred_height(natW);
        const pillW = Math.max(88, Math.ceil(natW));
        const pillH = Math.max(22, Math.ceil(natH));
        const peakH = Math.max(TARGETS.error.peakH, Math.round(this._state.anim.peakH));

        const x = Math.round((this._baseX ?? 0) + (CANVAS_WIDTH - pillW) / 2);
        const y = Math.round((this._baseY ?? 0) + CANVAS_HEIGHT - peakH - pillH - 8);
        const key = `${label}:${x}:${y}:${pillW}:${pillH}`;
        if (key === this._lastErrorPillKey && this._errorLabel.visible)
            return;
        this._lastErrorPillKey = key;

        this._errorLabel.set_position(x, y);
        this._errorLabel.show();
    }

    _syncHitActor() {
        if (!this._hitActor || !this._state)
            return;
        const rect = this._state.getHitRect();
        const key = `${this._baseX ?? 0}:${this._baseY ?? 0}:${rect.x}:${rect.y}:${rect.width}:${rect.height}`;
        if (key === this._lastHitRectKey)
            return;
        this._lastHitRectKey = key;

        if (rect.width <= 0 || rect.height <= 0) {
            this._hitActor.hide();
            this._hitActor.set_size(0, 0);
            return;
        }

        this._hitActor.set_position((this._baseX ?? 0) + rect.x, (this._baseY ?? 0) + rect.y);
        this._hitActor.set_size(rect.width, rect.height);
        this._hitActor.show();
    }

    _onHitButtonPress(event) {
        if (!this._state || !this._bridge)
            return Clutter.EVENT_PROPAGATE;

        // Verify pointer is strictly inside the fluid Bezier bell curve (never steal transparent corner clicks)
        const [stageX, stageY] = event.get_coords();
        const lx = stageX - (this._baseX ?? 0);
        const ly = stageY - (this._baseY ?? 0);
        if (!this._state.isPointInsideCurve(lx, ly))
            return Clutter.EVENT_PROPAGATE;

        const button = event.get_button();
        if (button === Clutter.BUTTON_PRIMARY) {
            const st = this._state.state;
            if (st === 'idle') {
                this._bridge.sendToggle('dock_click');
            } else if (st === 'listening') {
                this._bridge.sendStop('dock_click');
            } else if (st === 'pasted' || st === 'copied' || st === 'error') {
                this._state.setState('idle', this._nowMs(), { detail: null });
                this._syncErrorPill();
                this._syncUnredirect();
                this._updateAccessibleLabel();
                this._ensureAnimationRunning();
            }
            return Clutter.EVENT_STOP;
        }

        if (button === Clutter.BUTTON_SECONDARY || button === Clutter.BUTTON_MIDDLE) {
            if (this._state.state === 'listening' || this._state.state === 'transcribing') {
                this._copilotController?.cancel?.('dock_click');
                this._bridge.sendCancel('user_cancel', 'dock_click');
                return Clutter.EVENT_STOP;
            }
        }

        return Clutter.EVENT_PROPAGATE;
    }

    _onDaemonState(msg) {
        if (!this._state)
            return;
        const now = this._nowMs();
        const changed = this._state.setState(msg.state, now, {
            sessionId: Number(msg.session_id) || 0,
            detail: msg.detail ?? null,
            targetApp: msg.target_app ?? '',
            isTerminal: Boolean(msg.is_terminal),
            engineReady: msg.engine_ready !== undefined ? Boolean(msg.engine_ready) : true,
        });
        this._copilotController?.syncDockState?.(this._state.state);
        if (changed || this._state.state === 'error' || this._state.state === 'listening') {
            this._syncEscapeGuard();
            this._syncListeningWatchdog();
            this._syncPaintVisibility();
            this._syncRecLed();
            this._syncErrorPill();
            this._syncUnredirect();
            this._updateAccessibleLabel();
        }
        this._ensureAnimationRunning();
    }

    _onDaemonAudio(msg) {
        if (!this._state)
            return;
        const now = this._nowMs();
        this._state.setAudioFrame(msg, now);
        if (this._state.state === 'listening')
            this._ensureAnimationRunning();
    }

    _syncEscapeGuard() {
        if (this._state?.state === 'listening') {
            if (this._escapeAction === Meta.KeyBindingAction.NONE && global.display) {
                let action = Meta.KeyBindingAction.NONE;
                try {
                    action = global.display.grab_accelerator(
                        'Escape',
                        Meta.KeyBindingFlags.IGNORE_AUTOREPEAT
                    );
                } catch {
                    action = Meta.KeyBindingAction.NONE;
                }
                if (action !== Meta.KeyBindingAction.NONE) {
                    const bindingName = Meta.external_binding_name_for_action(action);
                    Main.wm.allowKeybinding(
                        bindingName,
                        Shell.ActionMode.NORMAL | Shell.ActionMode.OVERVIEW | Shell.ActionMode.POPUP
                    );
                    this._escapeAction = action;
                    this._escapeBindingName = bindingName;
                    this._escapeActivatedId = global.display.connect(
                        'accelerator-activated',
                        (_display, activatedAction) => {
                            if (activatedAction === this._escapeAction &&
                                this._state?.state === 'listening') {
                                this._copilotController?.cancel?.('escape');
                                this._bridge?.sendCancel('user_cancel', 'escape');
                            }
                        }
                    );
                }
            }
        } else {
            this._disconnectEscapeGuard();
        }
    }

    _disconnectEscapeGuard() {
        if (this._escapeActivatedId && global.display) {
            try {
                global.display.disconnect(this._escapeActivatedId);
            } catch {
                // ignore
            }
            this._escapeActivatedId = 0;
        }
        if (this._escapeBindingName) {
            try {
                Main.wm.allowKeybinding(this._escapeBindingName, Shell.ActionMode.NONE);
            } catch {
                // ignore
            }
            this._escapeBindingName = '';
        }
        if (this._escapeAction !== Meta.KeyBindingAction.NONE && global.display) {
            try {
                global.display.ungrab_accelerator(this._escapeAction);
            } catch {
                // ignore
            }
            this._escapeAction = Meta.KeyBindingAction.NONE;
        }
    }

    _updateAccessibleLabel() {
        if (this._hitActor && this._state)
            this._hitActor.accessible_name = this._state.getAccessibleLabel();
    }

    _ensureAnimationRunning() {
        if (!this._state || !this._drawingArea)
            return;

        const locked = Boolean(this._bridge?.isScreenLocked?.());
        if (locked) {
            this._stopFrameTimer();
            this._syncPaintVisibility();
            this._syncHitActor();
            this._syncRecLed();
            return;
        }

        if (this._state.shouldBeVisible()) {
            // Show _paintContainer BEFORE queueing repaint so hidden -> active or hidden -> subtle paints frame 1
            this._syncPaintVisibility();
            this._drawingArea.queue_repaint();
        } else if (this._paintContainer?.visible) {
            // Run one final CLEAR repaint so the Cairo texture is 100% transparent before hiding
            this._drawingArea.queue_repaint();
        }

        const nextInterval = this._state.recommendedIntervalMs(this._nowMs());

        if (nextInterval === null) {
            this._stopFrameTimer();
            this._syncHitActor();
            this._syncRecLed();
            return;
        }

        if (this._frameTimerId && this._frameIntervalMs === nextInterval)
            return;

        this._stopFrameTimer();
        this._frameIntervalMs = nextInterval;
        this._frameTimerId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, nextInterval, () => {
            if (!this._state || !this._drawingArea || this._bridge?.isScreenLocked?.()) {
                this._frameTimerId = 0;
                this._frameIntervalMs = 0;
                return GLib.SOURCE_REMOVE;
            }

            if (this._state.shouldBeVisible() && !this._paintContainer?.visible)
                this._syncPaintVisibility();

            this._drawingArea.queue_repaint();
            const wanted = this._state.recommendedIntervalMs(this._nowMs());
            if (wanted === null) {
                this._frameTimerId = 0;
                this._frameIntervalMs = 0;
                return GLib.SOURCE_REMOVE;
            }
            if (wanted !== this._frameIntervalMs) {
                this._frameTimerId = 0;
                this._frameIntervalMs = 0;
                this._ensureAnimationRunning();
                return GLib.SOURCE_REMOVE;
            }
            return GLib.SOURCE_CONTINUE;
        });
    }

    _stopFrameTimer() {
        if (this._frameTimerId) {
            GLib.Source.remove(this._frameTimerId);
            this._frameTimerId = 0;
        }
        this._frameIntervalMs = 0;
    }

    _onRepaint(area) {
        if (!this._state || !this._renderer)
            return;

        const timing = this._state.step(this._nowMs());
        const cr = area.get_context();
        const [surfaceW, surfaceH] = area.get_surface_size();
        // Keep Cairo drawing coordinates strictly matched to St.DrawingArea's surface coordinate
        // space (`surfaceW / CANVAS_WIDTH`) so logical-scaling mode (`surfaceW = 320`, `device_scale = 2`)
        // never double-scales geometry, while passing `resource_scale` for native HiDPI dot pitch.
        const coordScale = surfaceW > 0 ? (surfaceW / CANVAS_WIDTH) : 1;
        let resourceScale = 1;
        try {
            if (typeof area.get_resource_scale === 'function')
                resourceScale = area.get_resource_scale();
        } catch {
            resourceScale = 1;
        }
        const pixelDensity = Math.max(
            coordScale,
            Number.isFinite(resourceScale) && resourceScale > 0 ? resourceScale : 1
        );

        this._renderer.render(cr, surfaceW, surfaceH, coordScale, this._state, timing, pixelDensity, {
            drawListeningDot: !this._recLed,
        });
        cr.$dispose();

        this._syncPaintVisibility();
        this._syncHitActor();
        this._syncRecLed();
        this._syncErrorPill();
        this._syncUnredirect();
    }
}
