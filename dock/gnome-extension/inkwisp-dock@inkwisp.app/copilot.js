/**
 * Native GNOME Shell 51 Wayland physical ASUS Copilot key controller for Inkwisp Dock.
 *
 * Uses official Mutter 51 accelerator APIs exclusively:
 *   - `global.display.grab_accelerator(accel, Meta.KeyBindingFlags.IGNORE_AUTOREPEAT | Meta.KeyBindingFlags.TRIGGER_RELEASE)`
 *   - `Main.wm.allowKeybinding(name, Shell.ActionMode.NORMAL | Shell.ActionMode.OVERVIEW | Shell.ActionMode.POPUP)`
 *   - `accelerator-activated` (press) and `accelerator-deactivated` (release)
 *
 * Security & privacy invariants:
 *   - Zero `/dev/input` or `evdev` reads, zero `sudo`/udev/`input`-group privileges
 *   - Zero keyboard grabs or keylogging of user typing
 *   - Never enabled in LOCK_SCREEN / UNLOCK_SCREEN action modes; screen lock cancels immediately
 *   - Active-hold-only reversed-release guard attaches ONLY while Copilot is physically down
 *     (matching solely the active Copilot hardware keycode, disconnected immediately on release)
 *   - Strictly synchronous `disable()` with zero leaked grabs, signals, or GLib timers
 */

import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import {
    COPILOT_ACCELERATORS,
    COPILOT_EVDEV_CODES,
    COPILOT_XKB_ASSISTANT_KEYCODE,
    COPILOT_XKB_F23_KEYCODE,
    CopilotPhase,
    CopilotStateMachine,
    normalizeCopilotTiming,
} from './copilot-state.js';

export {
    COPILOT_ACCELERATORS,
    COPILOT_EVDEV_CODES,
    COPILOT_XKB_ASSISTANT_KEYCODE,
    COPILOT_XKB_F23_KEYCODE,
    CopilotPhase,
    CopilotStateMachine,
    normalizeCopilotTiming,
};

const ALLOWED_ACTION_MODES =
    Shell.ActionMode.NORMAL |
    Shell.ActionMode.OVERVIEW |
    Shell.ActionMode.POPUP;

const CHORD_MODIFIER_POLL_MS = 20;
const SUPER_MODIFIER_MASK =
    (Clutter.ModifierType.SUPER_MASK ?? 0) | (Clutter.ModifierType.MOD4_MASK ?? 0);

function areChordModifiersHeld() {
    try {
        const [, , mods] = global.get_pointer();
        const hasShift = (mods & Clutter.ModifierType.SHIFT_MASK) !== 0;
        const hasSuper = (mods & SUPER_MODIFIER_MASK) !== 0;
        return hasShift && hasSuper;
    } catch {
        return true;
    }
}

const COPILOT_KEY_FLAGS =
    Meta.KeyBindingFlags.IGNORE_AUTOREPEAT |
    Meta.KeyBindingFlags.TRIGGER_RELEASE;

function readEnvInt(name) {
    try {
        const raw = GLib.getenv(name);
        if (!raw || raw.trim().length === 0)
            return undefined;
        const parsed = Number.parseInt(raw.trim(), 10);
        return Number.isFinite(parsed) ? parsed : undefined;
    } catch {
        return undefined;
    }
}

function readOptionalSettingsInt(settings, key) {
    if (!settings)
        return undefined;
    try {
        if (settings.settings_schema?.has_key?.(key))
            return settings.get_int(key);
    } catch {
        // key absent on schema; fall back safely
    }
    return undefined;
}

function readEnabledSetting(settings) {
    if (!settings)
        return true;
    try {
        if (!settings.settings_schema || settings.settings_schema.has_key('copilot-key-enabled'))
            return settings.get_boolean('copilot-key-enabled');
    } catch {
        // ignore and default enabled
    }
    return true;
}

function getDefaultSeat() {
    try {
        const ctx = typeof global.stage?.get_context === 'function'
            ? global.stage.get_context()
            : global.stage?.context;
        return ctx?.get_backend?.()?.get_default_seat?.() ?? null;
    } catch {
        return null;
    }
}

export class CopilotController {
    constructor(options = {}) {
        this._settings = options.settings ?? null;
        this._getDockState = options.getDockState ?? (() => 'idle');
        this._onStart = options.onStart ?? (() => {});
        this._onStop = options.onStop ?? (() => {});
        this._onCancel = options.onCancel ?? (() => {});
        this._onHandsFreeChanged = options.onHandsFreeChanged ?? (() => {});
        this._explicitTiming = {
            holdThresholdMs: options.holdThresholdMs,
            doubleTapWindowMs: options.doubleTapWindowMs,
            debounceMs: options.debounceMs,
            maxHoldMs: options.maxHoldMs,
        };

        this._enabled = false;
        this._bound = false;
        this._actions = new Map(); // actionId -> { accel, bindingName, hardwareKeycode, kind }

        this._activatedSigId = 0;
        this._deactivatedSigId = 0;
        this._stageReleaseSigId = 0;
        this._modifierWatchId = 0;
        this._shieldLockedSigId = 0;
        this._sessionModeSigId = 0;
        this._seatDeviceRemovedSigId = 0;
        this._seat = null;
        this._settingsSignals = [];

        this._activeAction = 0;
        this._activeDevice = null;
        this._activeHardwareKeycode = 0;
        this._activeIsChord = false;

        this._machine = new CopilotStateMachine({
            ...this._resolveTiming(),
            nowMs: () => GLib.get_monotonic_time() / 1000,
            scheduleTimer: (delayMs, fn) => GLib.timeout_add(
                GLib.PRIORITY_DEFAULT,
                Math.max(1, Math.round(delayMs)),
                () => {
                    fn();
                    return GLib.SOURCE_REMOVE;
                }
            ),
            cancelTimer: id => {
                if (id)
                    GLib.Source.remove(id);
            },
            getDockState: () => this._getDockState(),
            onStart: info => this._onStart(info),
            onStop: info => this._onStop(info),
            onCancel: info => this._onCancel(info),
            onHandsFreeChanged: active => this._onHandsFreeChanged(active),
        });
    }

    get phase() {
        return this._machine.phase;
    }

    get isHandsFree() {
        return this._machine.isHandsFree;
    }

    get isBound() {
        return this._bound;
    }

    get grabbedAccelerators() {
        return Array.from(this._actions.values()).map(entry => entry.accel);
    }

    enable() {
        if (this._enabled)
            return;
        this._enabled = true;

        this._machine.updateTiming(this._resolveTiming());
        this._machine.setScreenLocked(this._isScreenLocked());

        this._connectSettings();
        this._connectSessionWatchers();

        if (readEnabledSetting(this._settings))
            this._bindAccelerators();
    }

    /**
     * Strictly synchronous full teardown for GNOME Shell Extension.disable().
     */
    disable() {
        if (!this._enabled)
            return;
        this._enabled = false;

        this._disconnectHeldReleaseGuard();
        this._unbindAccelerators();
        this._disconnectSessionWatchers();
        this._disconnectSettings();
        this._machine.destroy();
    }

    /**
     * Optional external state synchronization from extension.js when daemon state changes.
     */
    syncDockState(dockState) {
        if (!this._enabled)
            return;
        this._machine.syncDockState(dockState);
        if (!this._machine.isKeyDown)
            this._disconnectHeldReleaseGuard();
    }

    /**
     * Optional external cancel hook (e.g., Escape pressed while listening).
     */
    cancel(reason = 'user_cancel') {
        this._disconnectHeldReleaseGuard();
        this._machine.cancel(reason);
    }

    _resolveTiming() {
        return normalizeCopilotTiming({
            holdThresholdMs:
                readEnvInt('INKWISP_COPILOT_HOLD_MS') ??
                this._explicitTiming.holdThresholdMs ??
                readOptionalSettingsInt(this._settings, 'copilot-hold-ms'),
            doubleTapWindowMs:
                readEnvInt('INKWISP_COPILOT_DOUBLE_TAP_MS') ??
                this._explicitTiming.doubleTapWindowMs ??
                readOptionalSettingsInt(this._settings, 'copilot-double-tap-ms'),
            debounceMs:
                readEnvInt('INKWISP_COPILOT_DEBOUNCE_MS') ??
                this._explicitTiming.debounceMs ??
                readOptionalSettingsInt(this._settings, 'copilot-debounce-ms'),
            maxHoldMs:
                readEnvInt('INKWISP_COPILOT_MAX_HOLD_MS') ??
                this._explicitTiming.maxHoldMs ??
                readOptionalSettingsInt(this._settings, 'copilot-max-hold-ms'),
        });
    }

    _isScreenLocked() {
        return Boolean(
            Main.sessionMode?.isLocked ||
            Main.screenShield?.locked
        );
    }

    _connectSettings() {
        if (!this._settings)
            return;

        const watchKey = (key, cb) => {
            try {
                if (!this._settings.settings_schema || this._settings.settings_schema.has_key(key)) {
                    const id = this._settings.connect(`changed::${key}`, cb);
                    this._settingsSignals.push([this._settings, id]);
                }
            } catch {
                // optional key absent on schema
            }
        };

        watchKey('copilot-key-enabled', () => {
            if (!this._enabled)
                return;
            if (readEnabledSetting(this._settings)) {
                this._bindAccelerators();
            } else {
                this._disconnectHeldReleaseGuard();
                this._unbindAccelerators();
                this._machine.cancel('copilot_disabled');
            }
        });

        for (const key of ['copilot-hold-ms', 'copilot-double-tap-ms', 'copilot-debounce-ms', 'copilot-max-hold-ms']) {
            watchKey(key, () => {
                if (this._enabled)
                    this._machine.updateTiming(this._resolveTiming());
            });
        }
    }

    _disconnectSettings() {
        for (const [obj, id] of this._settingsSignals) {
            try {
                obj.disconnect(id);
            } catch {
                // ignore
            }
        }
        this._settingsSignals = [];
    }

    _connectSessionWatchers() {
        if (Main.screenShield && !this._shieldLockedSigId) {
            this._shieldLockedSigId = Main.screenShield.connect('locked-changed', () => {
                this._onLockOrModeChanged();
            });
        }
        if (Main.sessionMode && !this._sessionModeSigId) {
            this._sessionModeSigId = Main.sessionMode.connect('updated', () => {
                this._onLockOrModeChanged();
            });
        }

        this._seat = getDefaultSeat();
        if (this._seat && !this._seatDeviceRemovedSigId) {
            try {
                this._seatDeviceRemovedSigId = this._seat.connect('device-removed', (_seat, device) => {
                    if (this._machine.isKeyDown && this._activeDevice && device === this._activeDevice) {
                        this._disconnectHeldReleaseGuard();
                        this._clearActivePress();
                        this._machine.onHeldKeyLost('device_removed');
                    }
                });
            } catch {
                this._seatDeviceRemovedSigId = 0;
            }
        }
    }

    _disconnectSessionWatchers() {
        if (this._shieldLockedSigId && Main.screenShield) {
            Main.screenShield.disconnect(this._shieldLockedSigId);
            this._shieldLockedSigId = 0;
        }
        if (this._sessionModeSigId && Main.sessionMode) {
            Main.sessionMode.disconnect(this._sessionModeSigId);
            this._sessionModeSigId = 0;
        }
        if (this._seatDeviceRemovedSigId && this._seat) {
            try {
                this._seat.disconnect(this._seatDeviceRemovedSigId);
            } catch {
                // ignore
            }
            this._seatDeviceRemovedSigId = 0;
        }
        this._seat = null;
    }

    _onLockOrModeChanged() {
        const locked = this._isScreenLocked();
        if (locked) {
            this._disconnectHeldReleaseGuard();
            this._clearActivePress();
        }
        this._machine.setScreenLocked(locked);
    }

    _bindAccelerators() {
        if (this._bound || !global.display)
            return;

        this._actions.clear();
        for (const spec of COPILOT_ACCELERATORS) {
            let action = Meta.KeyBindingAction.NONE;
            try {
                action = global.display.grab_accelerator(spec.accel, COPILOT_KEY_FLAGS);
            } catch {
                action = Meta.KeyBindingAction.NONE;
            }
            if (action === Meta.KeyBindingAction.NONE || this._actions.has(action))
                continue;

            const bindingName = Meta.external_binding_name_for_action(action);
            Main.wm.allowKeybinding(bindingName, ALLOWED_ACTION_MODES);
            this._actions.set(action, {
                accel: spec.accel,
                bindingName,
                hardwareKeycode: spec.hardwareKeycode,
                kind: spec.kind,
            });
        }

        if (this._actions.size === 0)
            return;

        this._activatedSigId = global.display.connect(
            'accelerator-activated',
            (_display, action, device, _timestamp) => {
                this._onAcceleratorActivated(action, device);
            }
        );

        this._deactivatedSigId = global.display.connect(
            'accelerator-deactivated',
            (_display, action, _device, _timestamp) => {
                this._onAcceleratorDeactivated(action);
            }
        );

        this._bound = true;
    }

    _unbindAccelerators() {
        if (!this._bound)
            return;

        if (this._activatedSigId && global.display) {
            global.display.disconnect(this._activatedSigId);
            this._activatedSigId = 0;
        }
        if (this._deactivatedSigId && global.display) {
            global.display.disconnect(this._deactivatedSigId);
            this._deactivatedSigId = 0;
        }

        for (const [action, entry] of this._actions.entries()) {
            try {
                Main.wm.allowKeybinding(entry.bindingName, Shell.ActionMode.NONE);
            } catch {
                // ignore
            }
            try {
                global.display?.ungrab_accelerator(action);
            } catch {
                // ignore
            }
        }
        this._actions.clear();
        this._clearActivePress();
        this._bound = false;
    }

    _onAcceleratorActivated(action, device) {
        const entry = this._actions.get(action);
        if (!entry)
            return;

        if (this._isScreenLocked()) {
            this._machine.setScreenLocked(true);
            return;
        }

        this._activeAction = action;
        this._activeDevice = device ?? null;
        this._activeHardwareKeycode = entry.hardwareKeycode;
        this._activeIsChord = entry.kind.startsWith('chord_');

        const transitioned = this._machine.onKeyDown(GLib.get_monotonic_time() / 1000);
        if (transitioned || this._machine.isKeyDown)
            this._attachHeldReleaseGuard();
    }

    _onAcceleratorDeactivated(action) {
        if (!this._actions.has(action))
            return;

        this._disconnectHeldReleaseGuard();
        this._clearActivePress();
        this._machine.onKeyUp(GLib.get_monotonic_time() / 1000);
    }

    /**
     * Reversed-release safety guard:
     * If firmware or the user releases Super/Shift BEFORE F23, XKB shifts <FK23>
     * back to level 0 (XF86TouchpadOff) so Mutter does not emit `accelerator-deactivated`.
     *
     * Two complementary active-hold-only guards (zero monitoring when idle):
     * 1. Stage `captured-event` catches & swallows orphaned keycode 201/591 release
     *    whenever GNOME Shell stage has focus (Overview, popups, desktop).
     * 2. For `<Super><Shift>` chords while a Wayland client window has focus (where
     *    stage `captured-event` does not see client key releases), a 20ms modifier
     *    mask check via `global.get_pointer()[2]` detects the instant Super or Shift
     *    drops, guaranteeing clean release with zero keylogging or idle polling.
     */
    _attachHeldReleaseGuard() {
        if (!this._stageReleaseSigId && global.stage && this._activeHardwareKeycode) {
            this._stageReleaseSigId = global.stage.connect('captured-event', (_stage, event) => {
                if (event.type() !== Clutter.EventType.KEY_RELEASE)
                    return Clutter.EVENT_PROPAGATE;
                if (event.get_key_code() !== this._activeHardwareKeycode)
                    return Clutter.EVENT_PROPAGATE;

                this._disconnectHeldReleaseGuard();
                this._clearActivePress();
                this._machine.onKeyUp(GLib.get_monotonic_time() / 1000);
                // Swallow the orphaned F23/Assistant release so XF86TouchpadOff never leaks
                return Clutter.EVENT_STOP;
            });
        }

        if (this._activeIsChord && !this._modifierWatchId) {
            this._modifierWatchId = GLib.timeout_add(
                GLib.PRIORITY_DEFAULT,
                CHORD_MODIFIER_POLL_MS,
                () => {
                    if (!this._enabled || !this._machine.isKeyDown || !this._activeIsChord) {
                        this._modifierWatchId = 0;
                        return GLib.SOURCE_REMOVE;
                    }
                    if (!areChordModifiersHeld()) {
                        this._modifierWatchId = 0;
                        this._disconnectHeldReleaseGuard();
                        this._clearActivePress();
                        this._machine.onKeyUp(GLib.get_monotonic_time() / 1000);
                        return GLib.SOURCE_REMOVE;
                    }
                    return GLib.SOURCE_CONTINUE;
                }
            );
        }
    }

    _disconnectHeldReleaseGuard() {
        if (this._stageReleaseSigId && global.stage) {
            global.stage.disconnect(this._stageReleaseSigId);
            this._stageReleaseSigId = 0;
        }
        if (this._modifierWatchId) {
            GLib.Source.remove(this._modifierWatchId);
            this._modifierWatchId = 0;
        }
    }

    _clearActivePress() {
        this._activeAction = 0;
        this._activeDevice = null;
        this._activeHardwareKeycode = 0;
        this._activeIsChord = false;
    }
}

export default CopilotController;
