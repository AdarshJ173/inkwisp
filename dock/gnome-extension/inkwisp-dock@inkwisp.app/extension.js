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
import { CANVAS_HEIGHT, CANVAS_WIDTH, DockState } from './state.js';

const KEYBINDING_NAME = 'toggle-shortcut';
const A11Y_SCHEMA = 'org.gnome.desktop.a11y.interface';
const INTERFACE_SCHEMA = 'org.gnome.desktop.interface';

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
        });
        this._renderer = new DockRenderer();

        this._frameTimerId = 0;
        this._frameIntervalMs = 0;
        this._escapeAction = Meta.KeyBindingAction.NONE;
        this._escapeBindingName = '';
        this._escapeActivatedId = 0;
        this._keybindingRegistered = false;
        this._copilotController = null;

        this._settingsSignals = [];
        this._systemSignals = [];
        this._shellSignals = [];
        this._lastHitRectKey = '';

        // 1. Build non-input-affecting OLED paint container + St.DrawingArea
        this._paintContainer = new St.Widget({
            style_class: 'inkwisp-dock-paint-container',
            reactive: false,
            can_focus: false,
            width: CANVAS_WIDTH,
            height: CANVAS_HEIGHT,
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

        Main.layoutManager.addChrome(this._paintContainer, {
            affectsStruts: false,
            trackFullscreen: false,
        });

        // 2. Build tight curve-hugging reactive hit target (transparent outer corners remain click-through!)
        this._hitActor = new St.Widget({
            style_class: 'inkwisp-dock-hit-target',
            reactive: true,
            can_focus: false,
            track_hover: true,
            accessible_role: Atk.Role.PUSH_BUTTON,
            accessible_name: this._state.getAccessibleLabel(),
        });
        this._hitButtonId = this._hitActor.connect('button-press-event', (_actor, event) => {
            return this._onHitButtonPress(event);
        });
        this._hitEnterId = this._hitActor.connect('enter-event', () => {
            this._state.setHovered(true);
            this._ensureAnimationRunning();
            return Clutter.EVENT_PROPAGATE;
        });
        this._hitLeaveId = this._hitActor.connect('leave-event', () => {
            this._state.setHovered(false);
            this._ensureAnimationRunning();
            return Clutter.EVENT_PROPAGATE;
        });

        Main.layoutManager.addChrome(this._hitActor, {
            affectsStruts: false,
            trackFullscreen: false,
        });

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
                this._updateAccessibleLabel();
                this._ensureAnimationRunning();
            },
            onStateEvent: msg => this._onDaemonState(msg),
            onAudioEvent: msg => this._onDaemonAudio(msg),
            onHealthEvent: () => {},
            onScreenLockActive: () => {
                this._state.setState('idle', this._nowMs());
                this._syncEscapeGuard();
                this._updateAccessibleLabel();
                this._ensureAnimationRunning();
            },
        });

        // 4. Bind settings, shell monitors/fullscreen/scale, and alternative shortcut
        this._connectSettings();
        this._connectShellWatchers();
        this._syncKeybinding();
        this._reposition();
        this._syncHitActor();

        this._bridge.start();
        this._drawingArea.queue_repaint();
        this._ensureAnimationRunning();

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
        this._stopFrameTimer();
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
            Main.layoutManager.removeChrome(this._hitActor);
            this._hitActor.destroy();
            this._hitActor = null;
        }

        if (this._drawingArea) {
            if (this._drawingAreaRepaintId)
                this._drawingArea.disconnect(this._drawingAreaRepaintId);
            this._drawingAreaRepaintId = 0;
            this._drawingArea = null;
        }

        if (this._paintContainer) {
            Main.layoutManager.removeChrome(this._paintContainer);
            this._paintContainer.destroy();
            this._paintContainer = null;
        }

        this._renderer = null;
        this._state = null;
        this._a11ySettings = null;
        this._ifaceSettings = null;
        this._settings = null;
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
        });
        watch(global.display, 'in-fullscreen-changed', () => {
            this._syncFullscreen();
        });
        watch(global.display, 'notify::focus-window', () => {
            if (this._settings?.get_string('monitor-mode') === 'active') {
                this._reposition();
                this._syncHitActor();
            }
            this._syncFullscreen();
        });

        const themeCtx = St.ThemeContext.get_for_stage(global.stage);
        watch(themeCtx, 'notify::scale-factor', () => {
            this._reposition();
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
    }

    _syncFullscreen() {
        const mon = this._getTargetMonitor();
        const inFullscreen = Boolean(mon?.inFullscreen);
        if (this._state?.setFullscreenActive(inFullscreen)) {
            this._syncHitActor();
            this._ensureAnimationRunning();
        }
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
                this._state.setState('idle', this._nowMs());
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
        if (changed) {
            this._syncEscapeGuard();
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

        this._drawingArea.queue_repaint();
        const nextInterval = this._state.recommendedIntervalMs(this._nowMs());

        if (nextInterval === null) {
            this._stopFrameTimer();
            this._syncHitActor();
            return;
        }

        if (this._frameTimerId && this._frameIntervalMs === nextInterval)
            return;

        this._stopFrameTimer();
        this._frameIntervalMs = nextInterval;
        this._frameTimerId = GLib.timeout_add(GLib.PRIORITY_DEFAULT_IDLE, nextInterval, () => {
            if (!this._state || !this._drawingArea) {
                this._frameTimerId = 0;
                this._frameIntervalMs = 0;
                return GLib.SOURCE_REMOVE;
            }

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
        const themeCtx = St.ThemeContext.get_for_stage(global.stage);
        const scale = Math.max(1, themeCtx?.scale_factor ?? (surfaceW / CANVAS_WIDTH));

        this._renderer.render(cr, surfaceW, surfaceH, scale, this._state, timing);
        cr.$dispose();

        this._syncHitActor();
    }
}
