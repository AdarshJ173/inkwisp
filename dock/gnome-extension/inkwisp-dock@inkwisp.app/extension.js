/**
 * Inkwisp Dock — Native GNOME Shell 51 ESM Extension.
 *
 * Renders the ultra-compact 120x16 pure-black tapered bottom-edge hardware tab
 * directly in GNOME Shell's top chrome layer using native `St.Widget` actors:
 *   - Static pure-black tapered-shoulder vector silhouette (`tab-shape.svg`)
 *   - Five crisp thin white native `St.Widget` vertical equalizer bars (guaranteed
 *     visible minimum profile `[3, 6, 10, 6, 3]` throughout the entire listening
 *     hold, pulsing cleanly with real microphone audio, zero Cairo dependency)
 *   - Compact status micro-glyphs (emerald check, ice-cyan clipboard, crimson cross)
 *     and transient allowlisted error pill strictly on `state === 'error'`
 *   - Completely hidden at idle by default (`idle-visibility = 'hidden'`, 0x0 hit target, 0% CPU)
 *   - Zero focus stealing, native HiDPI crispness, accessibility labels, reduced-motion
 *     compliance, `<Super><Alt>v` shortcut, `Escape` cancel, and clean wiring for
 *     `copilot.js` and `focus.js`.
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
import { BAR_X_CENTERS, DockRenderer } from './renderer.js';
import {
    BAR_COUNT,
    CANVAS_HEIGHT,
    CANVAS_WIDTH,
    DockState,
    MIN_BAR_HEIGHTS,
} from './state.js';

const KEYBINDING_NAME = 'toggle-shortcut';
const A11Y_SCHEMA = 'org.gnome.desktop.a11y.interface';
const INTERFACE_SCHEMA = 'org.gnome.desktop.interface';
const BAR_ACTOR_WIDTH = 1; // 1 logical px = crisp 2 physical px at 2.0x HiDPI
const GLYPH_WIDTH = 28;
const GLYPH_HEIGHT = 14;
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
        this._lastBarStateClass = '';

        // 1. Native pure-black tapered-shoulder 120x16 hardware tab (tab-shape.svg via CSS)
        // Completely independent of Cairo repaints, waveform fades, or animation timers.
        this._paintContainer = new St.Widget({
            style_class: 'inkwisp-dock-paint-container',
            reactive: false,
            can_focus: false,
            width: CANVAS_WIDTH,
            height: CANVAS_HEIGHT,
            visible: false,
        });

        // 1a. Five native St.Widget thin white vertical equalizer bars
        this._barsBox = new St.Widget({
            style_class: 'inkwisp-dock-bars',
            reactive: false,
            can_focus: false,
            width: CANVAS_WIDTH,
            height: CANVAS_HEIGHT,
            visible: false,
        });
        this._bars = [];
        for (let i = 0; i < BAR_COUNT; i++) {
            const bar = new St.Widget({
                style_class: 'inkwisp-dock-bar',
                reactive: false,
                can_focus: false,
                width: BAR_ACTOR_WIDTH,
                height: MIN_BAR_HEIGHTS[i],
            });
            this._barsBox.add_child(bar);
            this._bars.push(bar);
        }
        this._paintContainer.add_child(this._barsBox);

        // 1b. Tiny centered vector micro-glyph used strictly for pasted/copied/error confirmations
        this._glyphArea = new St.DrawingArea({
            style_class: 'inkwisp-dock-glyph',
            reactive: false,
            can_focus: false,
            x: Math.round((CANVAS_WIDTH - GLYPH_WIDTH) / 2),
            y: Math.round((CANVAS_HEIGHT - GLYPH_HEIGHT) / 2),
            width: GLYPH_WIDTH,
            height: GLYPH_HEIGHT,
            visible: false,
        });
        this._glyphRepaintId = this._glyphArea.connect('repaint', area => {
            this._onGlyphRepaint(area);
        });
        this._paintContainer.add_child(this._glyphArea);

        this._addTopChrome(this._paintContainer);

        // 2. Tight reactive hit target matching the active 120x16 tab (hidden 0x0 when idle)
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
            this._syncErrorPill();
            return Clutter.EVENT_PROPAGATE;
        });
        this._hitLeaveId = this._hitActor.connect('leave-event', () => {
            this._state.setHovered(false);
            this._syncErrorPill();
            return Clutter.EVENT_PROPAGATE;
        });

        this._addTopChrome(this._hitActor);

        // 2b. Non-reactive hover hint or allowlisted error; never takes focus.
        this._errorLabel = new St.Label({
            style_class: 'inkwisp-dock-error-pill',
            reactive: false,
            can_focus: false,
            visible: false,
            text: '',
        });
        this._addTopChrome(this._errorLabel);

        // 3. Connect private Unix socket bridge (wired synchronously to focus.js)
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
                this._syncAllVisuals();
            },
            onStateEvent: msg => this._onDaemonState(msg),
            onAudioEvent: msg => this._onDaemonAudio(msg),
            onHealthEvent: () => {},
            onScreenLockActive: () => {
                this._state.setState('idle', this._nowMs(), { detail: null });
                this._syncAllVisuals();
            },
        });

        // 4. Bind settings, shell watchers, and alternative shortcut
        this._connectSettings();
        this._connectShellWatchers();
        this._syncKeybinding();
        this._reposition();
        this._syncAllVisuals();

        this._bridge.start();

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
                this._syncErrorPill();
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

        if (this._glyphArea) {
            if (this._glyphRepaintId)
                this._glyphArea.disconnect(this._glyphRepaintId);
            this._glyphRepaintId = 0;
            this._glyphArea = null;
        }

        this._bars = [];
        this._barsBox = null;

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
        bind('indicator-detail', () => this._syncErrorPill());
        bind('idle-visibility', () => {
            this._state.setIdleVisibility(this._settings.get_string('idle-visibility'));
            this._syncAllVisuals();
        });
        bind('motion-mode', () => {
            this._state.setReducedMotion(this._computeReducedMotion());
            this._syncAllVisuals();
        });
        bind('monitor-mode', () => {
            this._reposition();
            this._syncHitActor();
            this._syncErrorPill();
        });
        bind('socket-path', () => {
            this._bridge?.reconnectNow();
        });

        if (this._a11ySettings) {
            try {
                const id = this._a11ySettings.connect('changed::reduced-motion', () => {
                    this._state?.setReducedMotion(this._computeReducedMotion());
                    this._syncAllVisuals();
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
                    this._syncAllVisuals();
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
            this._syncErrorPill();
            if (this._glyphArea?.visible)
                this._glyphArea.queue_repaint();
        });
        watch(Main.layoutManager, 'startup-complete', () => {
            this._reposition();
            this._syncHitActor();
            this._syncErrorPill();
            if (this._glyphArea?.visible)
                this._glyphArea.queue_repaint();
        });
        watch(Main.overview, 'showing', () => {
            if (this._state?.setOverviewActive(true))
                this._syncAllVisuals();
        });
        watch(Main.overview, 'hidden', () => {
            if (this._state?.setOverviewActive(false))
                this._syncAllVisuals();
        });
        watch(global.display, 'in-fullscreen-changed', () => {
            this._syncFullscreen();
        });
        watch(global.display, 'notify::focus-window', () => {
            if (this._settings?.get_string('monitor-mode') === 'active') {
                this._reposition();
                this._syncHitActor();
                this._syncErrorPill();
            }
            this._syncFullscreen();
        });

        const themeCtx = St.ThemeContext.get_for_stage(global.stage);
        watch(themeCtx, 'notify::scale-factor', () => {
            this._reposition();
            this._syncErrorPill();
            if (this._glyphArea?.visible)
                this._glyphArea.queue_repaint();
        });
        watch(this._glyphArea, 'notify::resource-scale', () => {
            if (this._glyphArea?.visible)
                this._glyphArea.queue_repaint();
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
    }

    _syncAllVisuals() {
        if (!this._state)
            return;
        this._syncEscapeGuard();
        this._syncListeningWatchdog();
        this._syncPaintVisibility();
        this._syncContentMode();
        this._syncBarWidgets();
        this._syncHitActor();
        this._syncErrorPill();
        this._syncUnredirect();
        this._updateAccessibleLabel();
        this._ensureAnimationRunning();
    }

    _raiseActorToTop(actor) {
        if (!actor || this._bridge?.isScreenLocked?.())
            return;
        const parent = actor.get_parent?.();
        if (parent && typeof parent.set_child_above_sibling === 'function')
            parent.set_child_above_sibling(actor, null);
    }

    _syncPaintVisibility() {
        if (!this._paintContainer || !this._state)
            return;
        const locked = Boolean(this._bridge?.isScreenLocked?.());
        const shouldShow = !locked && this._state.shouldBeVisible();
        if (shouldShow) {
            const wasHidden = !this._paintContainer.visible;
            if (this._paintContainer.opacity !== 255)
                this._paintContainer.opacity = 255;
            if (wasHidden) {
                this._paintContainer.show();
                this._raiseActorToTop(this._paintContainer);
                if (this._hitActor?.visible)
                    this._raiseActorToTop(this._hitActor);
                if (this._errorLabel?.visible)
                    this._raiseActorToTop(this._errorLabel);
            }
        } else if (this._paintContainer.visible) {
            this._paintContainer.hide();
        }
    }

    _syncContentMode() {
        if (!this._state || !this._barsBox || !this._glyphArea)
            return;
        const locked = Boolean(this._bridge?.isScreenLocked?.());
        const visible = !locked && this._state.shouldBeVisible();
        if (!visible) {
            if (this._barsBox.visible)
                this._barsBox.hide();
            if (this._glyphArea.visible)
                this._glyphArea.hide();
            return;
        }

        const st = this._state.state;
        const showBars = st === 'listening' || st === 'transcribing' || st === 'idle';
        if (showBars) {
            if (this._glyphArea.visible)
                this._glyphArea.hide();

            const targetClass = st === 'listening'
                ? 'inkwisp-dock-bars inkwisp-dock-bars-listening'
                : (st === 'transcribing'
                    ? 'inkwisp-dock-bars inkwisp-dock-bars-transcribing'
                    : 'inkwisp-dock-bars inkwisp-dock-bars-idle');
            if (this._lastBarStateClass !== targetClass) {
                this._lastBarStateClass = targetClass;
                this._barsBox.style_class = targetClass;
            }
            if (this._barsBox.opacity !== 255)
                this._barsBox.opacity = 255;
            if (!this._barsBox.visible)
                this._barsBox.show();
        } else {
            if (this._barsBox.visible)
                this._barsBox.hide();
            if (!this._glyphArea.visible)
                this._glyphArea.show();
            this._glyphArea.queue_repaint();
        }
    }

    _syncBarWidgets() {
        if (!this._state || !this._bars || this._bars.length !== BAR_COUNT)
            return;
        const st = this._state.state;
        if (st !== 'listening' && st !== 'transcribing' && st !== 'idle')
            return;

        const heights = this._state.getBarHeights();
        const cy = CANVAS_HEIGHT * 0.5;
        for (let i = 0; i < BAR_COUNT; i++) {
            const bar = this._bars[i];
            const minH = st === 'listening' ? MIN_BAR_HEIGHTS[i] : 2;
            const h = Math.max(minH, Math.min(CANVAS_HEIGHT - 2, Math.round(heights[i] || minH)));
            const x = Math.round(BAR_X_CENTERS[i] - BAR_ACTOR_WIDTH * 0.5);
            const y = Math.round(cy - h * 0.5);
            if (bar.x !== x || bar.y !== y) bar.set_position(x, y);
            if (bar.height !== h) bar.set_size(BAR_ACTOR_WIDTH, h);
            if (bar.opacity !== 255)
                bar.opacity = 255;
            if (!bar.visible)
                bar.show();
        }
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
                // Guarantee native pure-black tab & 5 white equalizer bars remain pinned throughout hold
                this._syncPaintVisibility();
                this._syncContentMode();
                this._syncBarWidgets();
                this._syncHitActor();
                this._syncErrorPill(); // once per second even with motion reduced
                this._syncUnredirect();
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
        if (this._state?.setFullscreenActive(inFullscreen))
            this._syncAllVisuals();
        else
            this._syncUnredirect();
    }

    _syncUnredirect() {
        const locked = Boolean(this._bridge?.isScreenLocked?.());
        // Inhibit compositor unredirect strictly while an unlocked active state
        // is shown (matching GNOME Shell OSD), and restore on idle/lock/disconnect/disable.
        const needsCompositor = Boolean(this._state?.shouldDisableUnredirect(locked));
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

        const label = (this._bridge?.isScreenLocked?.()) ? '' :
            this._state.getIndicatorLabel(this._nowMs(), this._settings.get_string('indicator-detail'));
        if (!label) {
            if (this._errorLabel.visible)
                this._errorLabel.hide();
            this._lastErrorPillKey = '';
            return;
        }

        const style = this._state.state === 'error' ? 'inkwisp-dock-error-pill' : 'inkwisp-dock-time-pill';
        if (this._errorLabel.style_class !== style)
            this._errorLabel.style_class = style;
        if (this._errorLabel.text !== label)
            this._errorLabel.text = label;

        const [, natW] = this._errorLabel.get_preferred_width(-1);
        const [, natH] = this._errorLabel.get_preferred_height(natW);
        const pillW = Math.max(88, Math.ceil(natW));
        const pillH = Math.max(22, Math.ceil(natH));

        const x = Math.round((this._baseX ?? 0) + (CANVAS_WIDTH - pillW) / 2);
        const y = Math.round((this._baseY ?? 0) - pillH - 6);
        const key = `${label}:${x}:${y}:${pillW}:${pillH}`;
        if (key === this._lastErrorPillKey && this._errorLabel.visible)
            return;
        this._lastErrorPillKey = key;

        const wasHidden = !this._errorLabel.visible;
        this._errorLabel.set_position(x, y);
        this._errorLabel.show();
        if (wasHidden)
            this._raiseActorToTop(this._errorLabel);
    }

    _syncHitActor() {
        if (!this._hitActor || !this._state)
            return;
        const locked = Boolean(this._bridge?.isScreenLocked?.());
        const rect = locked
            ? { x: 0, y: CANVAS_HEIGHT, width: 0, height: 0 }
            : this._state.getHitRect();
        const key = `${this._baseX ?? 0}:${this._baseY ?? 0}:${rect.x}:${rect.y}:${rect.width}:${rect.height}`;
        if (key === this._lastHitRectKey)
            return;
        this._lastHitRectKey = key;

        if (rect.width <= 0 || rect.height <= 0) {
            this._state.setHovered(false);
            this._hitActor.hide();
            this._hitActor.set_size(0, 0);
            return;
        }

        const wasHidden = !this._hitActor.visible;
        this._hitActor.set_position((this._baseX ?? 0) + rect.x, (this._baseY ?? 0) + rect.y);
        this._hitActor.set_size(rect.width, rect.height);
        this._hitActor.show();
        if (wasHidden)
            this._raiseActorToTop(this._hitActor);
    }

    _onHitButtonPress(event) {
        if (!this._state || !this._bridge)
            return Clutter.EVENT_PROPAGATE;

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
                this._syncAllVisuals();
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
        this._state.setState(msg.state, now, {
            sessionId: Number(msg.session_id) || 0,
            detail: msg.detail ?? null,
            targetApp: msg.target_app ?? '',
            isTerminal: Boolean(msg.is_terminal),
            engineReady: msg.engine_ready !== undefined ? Boolean(msg.engine_ready) : true,
        });
        this._copilotController?.syncDockState?.(this._state.state);
        if (this._state.state !== 'idle' && this._settings?.get_string('monitor-mode') === 'active')
            this._reposition();
        this._syncAllVisuals();
    }

    _onDaemonAudio(msg) {
        if (!this._state)
            return;
        const now = this._nowMs();
        this._state.setAudioFrame(msg, now);
        if (this._state.state === 'listening' && !this._state.reducedMotion) {
            // Coalesce 40+ Hz telemetry onto the existing 30 Hz display clock.
            this._ensureAnimationRunning();
        }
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
        if (!this._state)
            return;

        const locked = Boolean(this._bridge?.isScreenLocked?.());
        if (locked) {
            this._stopFrameTimer();
            return;
        }

        const nextInterval = this._state.recommendedIntervalMs(this._nowMs());
        if (nextInterval === null) {
            this._stopFrameTimer();
            return;
        }

        if (this._frameTimerId && this._frameIntervalMs === nextInterval)
            return;

        this._stopFrameTimer();
        this._frameIntervalMs = nextInterval;
        this._frameTimerId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, nextInterval, () => {
            if (!this._state || this._bridge?.isScreenLocked?.()) {
                this._frameTimerId = 0;
                this._frameIntervalMs = 0;
                return GLib.SOURCE_REMOVE;
            }

            const now = this._nowMs();
            this._state.step(now);
            this._syncBarWidgets();

            const wanted = this._state.recommendedIntervalMs(now);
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

    _onGlyphRepaint(area) {
        if (!this._state || !this._renderer)
            return;
        const cr = area.get_context();
        const [surfaceW, surfaceH] = area.get_surface_size();
        const coordScale = surfaceW > 0 ? (surfaceW / GLYPH_WIDTH) : 1;
        this._renderer.renderGlyph(cr, surfaceW, surfaceH, coordScale, this._state.state);
        cr.$dispose();
    }
}
