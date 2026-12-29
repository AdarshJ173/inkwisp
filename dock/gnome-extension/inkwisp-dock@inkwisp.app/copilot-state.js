/**
 * Pure, deterministic state machine and hardware/timing constants for physical
 * ASUS Copilot key integration in Inkwisp Dock (GNOME Shell 51 Wayland).
 *
 * Zero GNOME Shell / GTK / GLib imports so this module runs identically inside
 * GNOME Shell 51, standalone `gjs -m`, and Node.js unit tests.
 *
 * Verified ASUS ProArt PX13 (HN7306WU) hardware mapping on CachyOS + GNOME 51.2:
 *   - Physical key emits evdev chord: KEY_LEFTMETA (125), KEY_LEFTSHIFT (42), KEY_F23 (193)
 *   - XKB keycode for KEY_F23 is 193 + 8 = 201 (0xc9, <FK23>)
 *   - Modern xkeyboard-config maps <FK23> with PC_SHIFT_SUPER_LEVEL2 -> XF86Assistant (0x10081247)
 *   - Standalone KEY_ASSISTANT (evdev 583, XKB 591) also maps to XF86Assistant
 *   - Mutter accelerator '<Super><Shift>0xc9' matches physical <Super><Shift>+KEY_F23
 *     deterministically across XKB keymap versions without touching /dev/input or keylogging.
 *
 * Gesture contract:
 *   - Press & hold (>= holdThresholdMs): begins capture IMMEDIATELY on key-down
 *     (zero dropped leading syllables for fast speech); release finishes and delivers.
 *   - Single quick tap (< holdThresholdMs, no 2nd tap within doubleTapWindowMs):
 *     cancels provisional capture silently — NEVER produces a bogus transcription.
 *   - Double-tap (two taps with release-to-press gap in [debounceMs, doubleTapWindowMs]):
 *     latches continuous hands-free mode while preserving the active provisional capture;
 *     next double-tap finishes and delivers.
 *   - Stray single tap (or long hold) while locked-on in hands-free mode:
 *     completely ignored — dictation continues uninterrupted.
 *   - Auto-repeat, switch contact bounce, screen lock, external cancel, transcribing guard,
 *     and held-key loss are all handled deterministically.
 */

export const COPILOT_EVDEV_CODES = Object.freeze([125, 42, 193]);
export const COPILOT_XKB_F23_KEYCODE = 201; // 0xc9 = evdev 193 + 8
export const COPILOT_XKB_ASSISTANT_KEYCODE = 591; // evdev 583 + 8
export const COPILOT_KEYSYM_ASSISTANT = 0x10081247; // XF86Assistant
export const COPILOT_KEYSYM_F23 = 0xffd4; // F23 (legacy xkeyboard-config)

/**
 * Ordered Mutter accelerator specifications grabbed with
 * Meta.KeyBindingFlags.IGNORE_AUTOREPEAT | Meta.KeyBindingFlags.TRIGGER_RELEASE.
 *
 * Notice we intentionally DO NOT grab bare 'XF86TouchpadOff' or bare '0xc9',
 * preserving touchpad toggle keys and all normal shortcuts (Super, Shift, Super+Shift+S).
 */
export const COPILOT_ACCELERATORS = Object.freeze([
    Object.freeze({
        accel: '<Super><Shift>0xc9',
        hardwareKeycode: COPILOT_XKB_F23_KEYCODE,
        kind: 'chord_f23_keycode',
    }),
    Object.freeze({
        accel: '<Super><Shift>F23',
        hardwareKeycode: COPILOT_XKB_F23_KEYCODE,
        kind: 'chord_f23_keysym',
    }),
    Object.freeze({
        accel: '<Super><Shift>XF86Assistant',
        hardwareKeycode: COPILOT_XKB_ASSISTANT_KEYCODE,
        kind: 'chord_assistant_keysym',
    }),
    Object.freeze({
        accel: 'XF86Assistant',
        hardwareKeycode: COPILOT_XKB_ASSISTANT_KEYCODE,
        kind: 'standalone_assistant',
    }),
]);

export const DEFAULT_HOLD_THRESHOLD_MS = 220;
export const MIN_HOLD_THRESHOLD_MS = 120;
export const MAX_HOLD_THRESHOLD_MS = 600;

export const DEFAULT_DOUBLE_TAP_WINDOW_MS = 340;
export const MIN_DOUBLE_TAP_WINDOW_MS = 180;
export const MAX_DOUBLE_TAP_WINDOW_MS = 900;

export const DEFAULT_DEBOUNCE_MS = 20;
export const MIN_DEBOUNCE_MS = 0;
export const MAX_DEBOUNCE_MS = 80;

export const DEFAULT_MAX_HOLD_MS = 120000;
export const MIN_MAX_HOLD_MS = 5000;
export const MAX_MAX_HOLD_MS = 300000;

export const DEFAULT_UNLATCH_RELEASE_TIMEOUT_MS = 5000;

export const CopilotPhase = Object.freeze({
    IDLE: 'idle',
    ARMING_FIRST: 'arming_first',
    HELD: 'held',
    TAP1_WAIT: 'tap1_wait',
    LATCH_TAP2_DOWN: 'latch_tap2_down',
    HANDS_FREE: 'hands_free',
    UNLATCH_TAP1_DOWN: 'unlatch_tap1_down',
    UNLATCH_HOLD_IGNORED: 'unlatch_hold_ignored',
    UNLATCH_TAP1_WAIT: 'unlatch_tap1_wait',
    UNLATCH_TAP2_DOWN: 'unlatch_tap2_down',
});

function clampInt(value, min, max, fallback) {
    const n = Number(value);
    if (!Number.isFinite(n))
        return fallback;
    const rounded = Math.round(n);
    if (rounded < min)
        return min;
    if (rounded > max)
        return max;
    return rounded;
}

export function normalizeCopilotTiming(raw = {}) {
    return {
        holdThresholdMs: clampInt(
            raw.holdThresholdMs,
            MIN_HOLD_THRESHOLD_MS,
            MAX_HOLD_THRESHOLD_MS,
            DEFAULT_HOLD_THRESHOLD_MS
        ),
        doubleTapWindowMs: clampInt(
            raw.doubleTapWindowMs,
            MIN_DOUBLE_TAP_WINDOW_MS,
            MAX_DOUBLE_TAP_WINDOW_MS,
            DEFAULT_DOUBLE_TAP_WINDOW_MS
        ),
        debounceMs: clampInt(
            raw.debounceMs,
            MIN_DEBOUNCE_MS,
            MAX_DEBOUNCE_MS,
            DEFAULT_DEBOUNCE_MS
        ),
        maxHoldMs: clampInt(
            raw.maxHoldMs,
            MIN_MAX_HOLD_MS,
            MAX_MAX_HOLD_MS,
            DEFAULT_MAX_HOLD_MS
        ),
        unlatchReleaseTimeoutMs: clampInt(
            raw.unlatchReleaseTimeoutMs,
            1000,
            30000,
            DEFAULT_UNLATCH_RELEASE_TIMEOUT_MS
        ),
    };
}

/**
 * Pure deterministic Copilot gesture state machine.
 *
 * All clock reads (`nowMs`) and timer scheduling (`scheduleTimer` / `cancelTimer`)
 * are injectable for 100% deterministic unit testing without wall-clock sleeps.
 */
export class CopilotStateMachine {
    constructor(options = {}) {
        this._config = normalizeCopilotTiming(options);

        this._nowMs = options.nowMs ?? (() => Date.now());
        this._scheduleTimer = options.scheduleTimer ?? ((delayMs, fn) => setTimeout(fn, delayMs));
        this._cancelTimer = options.cancelTimer ?? (id => clearTimeout(id));
        this._getDockState = options.getDockState ?? (() => 'idle');

        this._onStart = options.onStart ?? (() => {});
        this._onStop = options.onStop ?? (() => {});
        this._onCancel = options.onCancel ?? (() => {});
        this._onHandsFreeChanged = options.onHandsFreeChanged ?? (() => {});

        this._phase = CopilotPhase.IDLE;
        this._locked = false;
        this._keyDown = false;
        this._ignoredBounceDown = false;
        this._captureActive = false;
        this._handsFree = false;

        this._pressOriginMs = -1e9;
        this._lastPressMs = -1e9;
        this._lastReleaseMs = -1e9;
        this._lastPressDurationMs = Infinity;

        this._holdTimerId = 0;
        this._doubleTapTimerId = 0;
        this._maxHoldTimerId = 0;
        this._unlatchReleaseTimerId = 0;
    }

    get phase() {
        return this._phase;
    }

    get isKeyDown() {
        return this._keyDown;
    }

    get isHandsFree() {
        return this._handsFree;
    }

    get isCaptureActive() {
        return this._captureActive;
    }

    get isLocked() {
        return this._locked;
    }

    get timing() {
        return { ...this._config };
    }

    updateTiming(partial = {}) {
        this._config = normalizeCopilotTiming({ ...this._config, ...partial });
    }

    /**
     * Synchronize with external dock/daemon state changes (e.g., user stopped or
     * cancelled via Escape, dock click, Super+Alt+V, or daemon disconnect).
     */
    syncDockState(dockState) {
        if (!dockState || dockState === 'listening')
            return;

        if (this._phase === CopilotPhase.HANDS_FREE ||
            this._phase === CopilotPhase.UNLATCH_TAP1_WAIT ||
            this._phase === CopilotPhase.TAP1_WAIT) {
            this._clearAllTimers();
            this._captureActive = false;
            this._setHandsFree(false);
            this._phase = CopilotPhase.IDLE;
            this._keyDown = false;
            this._ignoredBounceDown = false;
            return;
        }

        if (this._phase === CopilotPhase.ARMING_FIRST ||
            this._phase === CopilotPhase.HELD ||
            this._phase === CopilotPhase.LATCH_TAP2_DOWN ||
            this._phase === CopilotPhase.UNLATCH_TAP1_DOWN ||
            this._phase === CopilotPhase.UNLATCH_HOLD_IGNORED) {
            // Daemon stopped/cancelled externally while key is still down;
            // hold ignored until physical release so release never re-triggers.
            this._clearAllTimers();
            this._captureActive = false;
            this._setHandsFree(false);
            this._phase = this._keyDown ? CopilotPhase.UNLATCH_TAP2_DOWN : CopilotPhase.IDLE;
        }
    }

    /**
     * Handle screen lock / unlock transitions.
     * Locking immediately aborts any active or provisional capture with zero delivery.
     */
    setScreenLocked(locked) {
        const next = Boolean(locked);
        if (next === this._locked)
            return;
        this._locked = next;
        if (next)
            this.cancel('screen_locked');
    }

    /**
     * Cancel any active/provisional dictation immediately and return cleanly to IDLE.
     */
    cancel(reason = 'user_cancel') {
        const hadCapture = this._captureActive;
        this._clearAllTimers();
        this._keyDown = false;
        this._ignoredBounceDown = false;
        this._captureActive = false;
        this._setHandsFree(false);
        this._phase = CopilotPhase.IDLE;

        if (hadCapture)
            this._onCancel({ reason, source: 'copilot' });
    }

    /**
     * Handle physical Copilot key press event.
     *
     * @param {number} [explicitNowMs] Optional monotonic timestamp in milliseconds.
     * @param {object} [meta] Optional metadata (`{ isRepeat?: boolean }`).
     * @returns {boolean} true if the event caused a state transition, false if suppressed.
     */
    onKeyDown(explicitNowMs, meta = {}) {
        const now = explicitNowMs !== undefined ? explicitNowMs : this._nowMs();

        // 1. Lock screen: hard reject
        if (this._locked)
            return false;

        // 2. Explicit repeat or already physically down: ignore auto-repeat / duplicate grab
        if (meta.isRepeat || this._keyDown)
            return false;

        // 3. Mechanical switch bounce handling
        const sinceRelease = now - this._lastReleaseMs;
        if (this._config.debounceMs > 0 && sinceRelease >= 0 && sinceRelease < this._config.debounceMs) {
            // Press-bounce during initial press (down -> <debounce up -> <debounce down):
            // resume ARMING_FIRST seamlessly without false double-tap or dropped hold!
            if (this._phase === CopilotPhase.TAP1_WAIT && this._lastPressDurationMs < this._config.debounceMs) {
                this._clearDoubleTapTimer();
                this._keyDown = true;
                this._phase = CopilotPhase.ARMING_FIRST;
                const elapsed = Math.max(0, now - this._pressOriginMs);
                const remaining = Math.max(0, this._config.holdThresholdMs - elapsed);
                this._scheduleHoldTimer(remaining);
                return true;
            }
            // Otherwise it is post-release contact bounce -> ignore until its matching release.
            this._ignoredBounceDown = true;
            return false;
        }

        // 4. Reconcile with external dock state before processing a new press
        const dockState = this._safeGetDockState();
        if (dockState === 'transcribing') {
            // Never start a conflicting capture while the previous utterance is transcribing
            this._keyDown = true;
            this._ignoredBounceDown = true;
            return false;
        }

        if ((this._phase === CopilotPhase.HANDS_FREE || this._phase === CopilotPhase.UNLATCH_TAP1_WAIT) &&
            dockState !== 'listening') {
            // Self-heal if user stopped/cancelled externally (Escape / dock click / Super+Alt+V)
            this._clearAllTimers();
            this._captureActive = false;
            this._setHandsFree(false);
            this._phase = CopilotPhase.IDLE;
        }

        if (this._phase === CopilotPhase.IDLE && dockState === 'listening') {
            // External shortcut or dock click already started listening; treat as hands-free
            // so a stray single tap won't kill it and a double-tap ends and delivers cleanly.
            this._captureActive = true;
            this._phase = CopilotPhase.HANDS_FREE;
        }

        this._keyDown = true;
        this._ignoredBounceDown = false;
        this._lastPressMs = now;

        switch (this._phase) {
        case CopilotPhase.IDLE: {
            // Start capture IMMEDIATELY on key-down so fast speakers lose ZERO first syllables!
            this._pressOriginMs = now;
            this._phase = CopilotPhase.ARMING_FIRST;
            this._captureActive = true;
            this._onStart({ mode: 'hold', source: 'copilot', provisional: true });
            this._scheduleHoldTimer(this._config.holdThresholdMs);
            return true;
        }

        case CopilotPhase.TAP1_WAIT: {
            // Second tap arrived within doubleTapWindowMs -> latch hands-free!
            // Keep the active provisional capture seamlessly (zero stream reopen delay,
            // preserving any first-syllable transient).
            this._clearDoubleTapTimer();
            this._phase = CopilotPhase.LATCH_TAP2_DOWN;
            this._setHandsFree(true);
            if (!this._captureActive) {
                this._captureActive = true;
                this._onStart({ mode: 'hands_free', source: 'copilot', provisional: false });
            }
            return true;
        }

        case CopilotPhase.HANDS_FREE: {
            // First tap while locked-on -> wait for short release + 2nd tap; do NOT stop yet.
            this._pressOriginMs = now;
            this._phase = CopilotPhase.UNLATCH_TAP1_DOWN;
            this._scheduleHoldTimer(this._config.holdThresholdMs);
            return true;
        }

        case CopilotPhase.UNLATCH_TAP1_WAIT: {
            // Second tap while locked-on -> finish hands-free and deliver immediately!
            this._clearDoubleTapTimer();
            this._phase = CopilotPhase.UNLATCH_TAP2_DOWN;
            const hadCapture = this._captureActive;
            this._captureActive = false;
            this._setHandsFree(false);
            if (hadCapture)
                this._onStop({ source: 'copilot', mode: 'hands_free' });
            this._scheduleUnlatchReleaseTimer();
            return true;
        }

        default:
            return false;
        }
    }

    /**
     * Handle physical Copilot key release event.
     *
     * @param {number} [explicitNowMs] Optional monotonic timestamp in milliseconds.
     * @returns {boolean} true if the event caused a state transition, false if suppressed.
     */
    onKeyUp(explicitNowMs) {
        const now = explicitNowMs !== undefined ? explicitNowMs : this._nowMs();

        if (this._ignoredBounceDown) {
            this._ignoredBounceDown = false;
            this._keyDown = false;
            return false;
        }

        if (!this._keyDown)
            return false;

        this._keyDown = false;
        this._lastReleaseMs = now;
        this._lastPressDurationMs = Math.max(0, now - this._lastPressMs);

        switch (this._phase) {
        case CopilotPhase.ARMING_FIRST: {
            // Released before holdThresholdMs -> quick tap #1; wait up to doubleTapWindowMs
            // for tap #2 before silently cancelling provisional capture.
            this._clearHoldTimer();
            this._phase = CopilotPhase.TAP1_WAIT;
            this._scheduleDoubleTapTimer();
            return true;
        }

        case CopilotPhase.HELD: {
            // Confirmed press-and-hold released -> stop capture and deliver!
            this._clearMaxHoldTimer();
            this._phase = CopilotPhase.IDLE;
            const hadCapture = this._captureActive;
            this._captureActive = false;
            this._setHandsFree(false);
            if (hadCapture)
                this._onStop({ source: 'copilot', mode: 'hold' });
            return true;
        }

        case CopilotPhase.LATCH_TAP2_DOWN: {
            // Latching 2nd tap released -> remain continuously recording in HANDS_FREE.
            this._phase = CopilotPhase.HANDS_FREE;
            return true;
        }

        case CopilotPhase.UNLATCH_TAP1_DOWN: {
            // Quick tap #1 while hands-free -> wait for tap #2 to confirm unlatch.
            this._clearHoldTimer();
            this._phase = CopilotPhase.UNLATCH_TAP1_WAIT;
            this._scheduleDoubleTapTimer();
            return true;
        }

        case CopilotPhase.UNLATCH_HOLD_IGNORED: {
            // Long hold while already hands-free -> ignore cleanly, remain HANDS_FREE.
            this._phase = CopilotPhase.HANDS_FREE;
            return true;
        }

        case CopilotPhase.UNLATCH_TAP2_DOWN: {
            // Unlatching 2nd tap released -> back to IDLE.
            this._clearUnlatchReleaseTimer();
            this._phase = CopilotPhase.IDLE;
            return true;
        }

        default:
            this._phase = CopilotPhase.IDLE;
            return false;
        }
    }

    /**
     * Handle lost key-release event (e.g., keyboard unplugged, suspend/resume,
     * compositor grab interruption, or max-hold watchdog expiration).
     */
    onHeldKeyLost(reason = 'held_key_lost') {
        if (!this._keyDown &&
            this._phase !== CopilotPhase.ARMING_FIRST &&
            this._phase !== CopilotPhase.HELD &&
            this._phase !== CopilotPhase.LATCH_TAP2_DOWN &&
            this._phase !== CopilotPhase.UNLATCH_TAP1_DOWN &&
            this._phase !== CopilotPhase.UNLATCH_HOLD_IGNORED &&
            this._phase !== CopilotPhase.UNLATCH_TAP2_DOWN) {
            return false;
        }

        this._keyDown = false;
        this._ignoredBounceDown = false;
        this._clearHoldTimer();
        this._clearMaxHoldTimer();
        this._clearUnlatchReleaseTimer();

        switch (this._phase) {
        case CopilotPhase.ARMING_FIRST: {
            // Lost release before hold threshold -> cancel provisional capture safely (no bogus paste)
            this._phase = CopilotPhase.IDLE;
            const hadCapture = this._captureActive;
            this._captureActive = false;
            this._setHandsFree(false);
            if (hadCapture)
                this._onCancel({ reason, source: 'copilot' });
            return true;
        }

        case CopilotPhase.HELD: {
            // User already held and spoke past threshold -> finalize and deliver cleanly!
            this._phase = CopilotPhase.IDLE;
            const hadCapture = this._captureActive;
            this._captureActive = false;
            this._setHandsFree(false);
            if (hadCapture)
                this._onStop({ source: 'copilot', mode: 'hold', reason });
            return true;
        }

        case CopilotPhase.LATCH_TAP2_DOWN:
        case CopilotPhase.UNLATCH_TAP1_DOWN:
        case CopilotPhase.UNLATCH_HOLD_IGNORED: {
            // Already latched hands-free -> stay cleanly in HANDS_FREE without losing speech
            this._phase = CopilotPhase.HANDS_FREE;
            return true;
        }

        case CopilotPhase.UNLATCH_TAP2_DOWN: {
            this._phase = CopilotPhase.IDLE;
            return true;
        }

        default:
            return false;
        }
    }

    /**
     * Synchronous full cleanup (must cancel every pending timer).
     */
    destroy() {
        this._clearAllTimers();
        const hadCapture = this._captureActive;
        this._captureActive = false;
        this._keyDown = false;
        this._ignoredBounceDown = false;
        this._setHandsFree(false);
        this._phase = CopilotPhase.IDLE;
        if (hadCapture)
            this._onCancel({ reason: 'controller_disabled', source: 'copilot' });
    }

    _safeGetDockState() {
        try {
            return String(this._getDockState() || 'idle');
        } catch {
            return 'idle';
        }
    }

    _setHandsFree(active) {
        const next = Boolean(active);
        if (this._handsFree === next)
            return;
        this._handsFree = next;
        this._onHandsFreeChanged(next);
    }

    _scheduleHoldTimer(delayMs) {
        this._clearHoldTimer();
        this._holdTimerId = this._scheduleTimer(delayMs, () => {
            this._holdTimerId = 0;
            this._onHoldThresholdReached();
        });
    }

    _onHoldThresholdReached() {
        if (!this._keyDown)
            return;

        if (this._phase === CopilotPhase.ARMING_FIRST) {
            this._phase = CopilotPhase.HELD;
            this._scheduleMaxHoldTimer();
        } else if (this._phase === CopilotPhase.UNLATCH_TAP1_DOWN) {
            // Long hold while already locked-on -> ignore, never stop or count as tap #1
            this._phase = CopilotPhase.UNLATCH_HOLD_IGNORED;
        }
    }

    _scheduleDoubleTapTimer() {
        this._clearDoubleTapTimer();
        this._doubleTapTimerId = this._scheduleTimer(this._config.doubleTapWindowMs, () => {
            this._doubleTapTimerId = 0;
            this._onDoubleTapExpired();
        });
    }

    _onDoubleTapExpired() {
        if (this._phase === CopilotPhase.TAP1_WAIT) {
            // Single quick tap -> cancel provisional capture silently, NEVER transcribe!
            this._phase = CopilotPhase.IDLE;
            const hadCapture = this._captureActive;
            this._captureActive = false;
            this._setHandsFree(false);
            if (hadCapture)
                this._onCancel({ reason: 'short_tap', source: 'copilot' });
        } else if (this._phase === CopilotPhase.UNLATCH_TAP1_WAIT) {
            // Stray single tap while locked-on -> ignore cleanly, remain HANDS_FREE!
            this._phase = CopilotPhase.HANDS_FREE;
        }
    }

    _scheduleMaxHoldTimer() {
        this._clearMaxHoldTimer();
        this._maxHoldTimerId = this._scheduleTimer(this._config.maxHoldMs, () => {
            this._maxHoldTimerId = 0;
            if (this._phase === CopilotPhase.HELD)
                this.onHeldKeyLost('max_hold_timeout');
        });
    }

    _scheduleUnlatchReleaseTimer() {
        this._clearUnlatchReleaseTimer();
        this._unlatchReleaseTimerId = this._scheduleTimer(this._config.unlatchReleaseTimeoutMs, () => {
            this._unlatchReleaseTimerId = 0;
            if (this._phase === CopilotPhase.UNLATCH_TAP2_DOWN) {
                this._keyDown = false;
                this._phase = CopilotPhase.IDLE;
            }
        });
    }

    _clearHoldTimer() {
        if (this._holdTimerId) {
            this._cancelTimer(this._holdTimerId);
            this._holdTimerId = 0;
        }
    }

    _clearDoubleTapTimer() {
        if (this._doubleTapTimerId) {
            this._cancelTimer(this._doubleTapTimerId);
            this._doubleTapTimerId = 0;
        }
    }

    _clearMaxHoldTimer() {
        if (this._maxHoldTimerId) {
            this._cancelTimer(this._maxHoldTimerId);
            this._maxHoldTimerId = 0;
        }
    }

    _clearUnlatchReleaseTimer() {
        if (this._unlatchReleaseTimerId) {
            this._cancelTimer(this._unlatchReleaseTimerId);
            this._unlatchReleaseTimerId = 0;
        }
    }

    _clearAllTimers() {
        this._clearHoldTimer();
        this._clearDoubleTapTimer();
        this._clearMaxHoldTimer();
        this._clearUnlatchReleaseTimer();
    }
}
