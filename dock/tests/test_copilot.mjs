/**
 * Deterministic virtual-clock unit & sequence tests for Inkwisp physical
 * ASUS Copilot key integration (`copilot-state.js`).
 *
 * Zero GNOME Shell imports, zero wall-clock sleeps, zero hardware/evdev access.
 * Runs identically under both GJS (`gjs -m dock/tests/test_copilot.mjs`)
 * and Node.js (`node dock/tests/test_copilot.mjs`).
 */

import {
    COPILOT_ACCELERATORS,
    COPILOT_EVDEV_CODES,
    COPILOT_KEYSYM_ASSISTANT,
    COPILOT_XKB_F23_KEYCODE,
    CopilotPhase,
    CopilotStateMachine,
    DEFAULT_DEBOUNCE_MS,
    DEFAULT_DOUBLE_TAP_WINDOW_MS,
    DEFAULT_HOLD_THRESHOLD_MS,
    MAX_DOUBLE_TAP_WINDOW_MS,
    MAX_HOLD_THRESHOLD_MS,
    MIN_DOUBLE_TAP_WINDOW_MS,
    MIN_HOLD_THRESHOLD_MS,
    normalizeCopilotTiming,
} from '../gnome-extension/inkwisp-dock@inkwisp.app/copilot-state.js';

let passed = 0;
let failed = 0;

function assert(cond, msg) {
    if (!cond) {
        failed++;
        throw new Error(`ASSERTION FAILED: ${msg}`);
    }
}

function assertEqual(actual, expected, msg) {
    if (actual !== expected) {
        failed++;
        throw new Error(`ASSERTION FAILED: ${msg} (expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)})`);
    }
}

function test(name, fn) {
    try {
        fn();
        passed++;
        printOut(`  PASS  ${name}`);
    } catch (err) {
        printOut(`  FAIL  ${name}: ${err.message}`);
        if (err.stack)
            printOut(err.stack);
        failed++;
    }
}

function printOut(line) {
    if (typeof console !== 'undefined' && typeof console.log === 'function')
        console.log(line);
    else if (typeof print === 'function')
        print(line);
}

/**
 * Deterministic virtual clock & timer scheduler for exact millisecond replay.
 */
class VirtualClock {
    constructor(startMs = 1000) {
        this.now = startMs;
        this._nextId = 1;
        this._timers = new Map();
    }

    schedule(delayMs, fn) {
        const id = this._nextId++;
        this._timers.set(id, { id, at: this.now + Math.max(0, delayMs), fn });
        return id;
    }

    cancel(id) {
        this._timers.delete(id);
    }

    get pendingCount() {
        return this._timers.size;
    }

    advance(deltaMs) {
        const target = this.now + deltaMs;
        while (true) {
            let next = null;
            for (const entry of this._timers.values()) {
                if (entry.at <= target) {
                    if (!next || entry.at < next.at || (entry.at === next.at && entry.id < next.id))
                        next = entry;
                }
            }
            if (!next)
                break;
            this._timers.delete(next.id);
            this.now = next.at;
            next.fn();
        }
        this.now = target;
    }
}

function createHarness(opts = {}) {
    const clock = new VirtualClock(opts.startMs ?? 1000);
    const events = [];
    let dockState = opts.initialDockState ?? 'idle';

    const sm = new CopilotStateMachine({
        ...opts.timing,
        nowMs: () => clock.now,
        scheduleTimer: (delayMs, fn) => clock.schedule(delayMs, fn),
        cancelTimer: id => clock.cancel(id),
        getDockState: () => dockState,
        onStart: info => {
            events.push({ type: 'start', at: clock.now, ...info });
            if (opts.autoSyncDock !== false)
                dockState = 'listening';
        },
        onStop: info => {
            events.push({ type: 'stop', at: clock.now, ...info });
            if (opts.autoSyncDock !== false)
                dockState = 'idle';
        },
        onCancel: info => {
            events.push({ type: 'cancel', at: clock.now, ...info });
            if (opts.autoSyncDock !== false)
                dockState = 'idle';
        },
        onHandsFreeChanged: active => {
            events.push({ type: 'hands_free', at: clock.now, active });
        },
    });

    return {
        clock,
        events,
        sm,
        setDockState: s => {
            dockState = s;
        },
        getDockState: () => dockState,
        press: (meta = {}) => sm.onKeyDown(clock.now, meta),
        release: () => sm.onKeyUp(clock.now),
    };
}

printOut('Running Inkwisp Copilot key deterministic state machine tests...');

test('hardware constants match verified ASUS ProArt PX13 evdev/XKB mapping', () => {
    assertEqual(COPILOT_EVDEV_CODES.join(','), '125,42,193', 'evdev chord codes');
    assertEqual(COPILOT_XKB_F23_KEYCODE, 201, 'XKB keycode = 193 + 8');
    assertEqual(COPILOT_KEYSYM_ASSISTANT, 0x10081247, 'XF86Assistant keysym');
    assert(COPILOT_ACCELERATORS.some(a => a.accel === '<Super><Shift>0xc9'), 'grabs <Super><Shift>0xc9');
    assert(COPILOT_ACCELERATORS.some(a => a.accel === 'XF86Assistant'), 'grabs standalone XF86Assistant');
    assert(!COPILOT_ACCELERATORS.some(a => a.accel === '0xc9' || a.accel === 'XF86TouchpadOff'),
        'never grabs bare touchpad toggle key');
});

test('press & hold starts IMMEDIATELY at t=0 (zero dropped syllables) and finishes on release', () => {
    const h = createHarness();
    h.press();
    assertEqual(h.sm.phase, CopilotPhase.ARMING_FIRST, 'arming right on key down');
    assertEqual(h.events.length, 1, 'start emitted immediately at key-down');
    assertEqual(h.events[0].type, 'start', 'first event is start');
    assertEqual(h.events[0].at, 1000, 'zero startup lag before hold threshold');
    assertEqual(h.events[0].mode, 'hold', 'hold mode');
    assertEqual(h.events[0].provisional, true, 'marked provisional until threshold');

    // Advance past hold threshold -> promoted to HELD with zero duplicate start
    h.clock.advance(DEFAULT_HOLD_THRESHOLD_MS);
    assertEqual(h.sm.phase, CopilotPhase.HELD, 'promoted to HELD at threshold');
    assertEqual(h.events.length, 1, 'no duplicate start emitted on promotion');

    // Keep speaking for 1.2s, then release -> stops and delivers cleanly
    h.clock.advance(1200);
    h.release();
    assertEqual(h.sm.phase, CopilotPhase.IDLE, 'back to IDLE on release');
    assertEqual(h.events.length, 2, 'stop emitted on release');
    assertEqual(h.events[1].type, 'stop', 'second event is stop');
    assertEqual(h.events[1].mode, 'hold', 'stop reports hold mode');
    assertEqual(h.clock.pendingCount, 0, 'no leaked timers after release');
});

test('auto-repeat events during press & hold never restart or trigger double-tap', () => {
    const h = createHarness();
    h.press();
    for (let i = 0; i < 15; i++) {
        h.clock.advance(35);
        const accepted = h.press({ isRepeat: true });
        assertEqual(accepted, false, `explicit repeat #${i} suppressed`);
        // Even if OS fails to tag repeat flag, duplicate press while keyDown is suppressed
        const dup = h.press();
        assertEqual(dup, false, `unflagged duplicate press #${i} suppressed`);
    }
    assertEqual(h.sm.phase, CopilotPhase.HELD, 'smoothly in HELD');
    assertEqual(h.events.length, 1, 'still exactly one start event');
    assertEqual(h.sm.isHandsFree, false, 'repeats never latch hands-free');

    h.release();
    assertEqual(h.events.length, 2, 'exactly one stop on release');
    assertEqual(h.events[1].type, 'stop', 'stop emitted');
    assertEqual(h.sm.phase, CopilotPhase.IDLE, 'clean IDLE');
});

test('single quick tap cancels silently and NEVER produces a bogus transcription', () => {
    const h = createHarness();
    h.press();
    h.clock.advance(80); // < holdThresholdMs (220ms)
    h.release();
    assertEqual(h.sm.phase, CopilotPhase.TAP1_WAIT, 'waiting briefly for optional 2nd tap');
    assertEqual(h.events.filter(e => e.type === 'stop').length, 0, 'never stops/transcribes on short tap');

    h.clock.advance(DEFAULT_DOUBLE_TAP_WINDOW_MS);
    assertEqual(h.sm.phase, CopilotPhase.IDLE, 'returned to IDLE on timeout');
    assertEqual(h.events.length, 2, 'start + silent cancel only');
    assertEqual(h.events[1].type, 'cancel', 'cancelled provisional capture');
    assertEqual(h.events[1].reason, 'short_tap', 'reason is short_tap');
    assertEqual(h.events.filter(e => e.type === 'stop').length, 0, 'zero transcription triggered');
    assertEqual(h.clock.pendingCount, 0, 'zero leaked timers');
});

test('double-tap latches hands-free without restarting stream; next double-tap ends and delivers', () => {
    const h = createHarness();

    // Tap 1 (80ms)
    h.press();
    h.clock.advance(80);
    h.release();
    assertEqual(h.sm.phase, CopilotPhase.TAP1_WAIT, 'tap 1 complete');

    // Gap (90ms <= 340ms) -> Tap 2 latches hands-free
    h.clock.advance(90);
    h.press();
    assertEqual(h.sm.phase, CopilotPhase.LATCH_TAP2_DOWN, 'latched on tap 2 press');
    assertEqual(h.sm.isHandsFree, true, 'hands-free active');
    assertEqual(h.events.filter(e => e.type === 'start').length, 1, 'reuses initial capture with zero stream restart');
    assertEqual(h.events.filter(e => e.type === 'cancel').length, 0, 'zero cancellation');
    assert(h.events.some(e => e.type === 'hands_free' && e.active === true), 'emitted handsFreeChanged(true)');

    // Even if user holds tap 2 down for 400ms with auto-repeats, releasing stays HANDS_FREE
    h.clock.advance(200);
    h.press({ isRepeat: true });
    h.clock.advance(200);
    h.release();
    assertEqual(h.sm.phase, CopilotPhase.HANDS_FREE, 'remains HANDS_FREE after tap 2 release');
    assertEqual(h.events.filter(e => e.type === 'stop').length, 0, 'still recording');

    // Speak hands-free for 5 seconds
    h.clock.advance(5000);

    // Double-tap again to end & deliver
    h.press();
    h.clock.advance(75);
    h.release();
    assertEqual(h.sm.phase, CopilotPhase.UNLATCH_TAP1_WAIT, 'awaiting 2nd unlatch tap');
    assertEqual(h.events.filter(e => e.type === 'stop').length, 0, 'does not stop on first tap');

    h.clock.advance(100);
    h.press();
    assertEqual(h.sm.phase, CopilotPhase.UNLATCH_TAP2_DOWN, 'unlatch triggered on 2nd tap down');
    assertEqual(h.sm.isHandsFree, false, 'hands-free cleared');
    assertEqual(h.events.filter(e => e.type === 'stop').length, 1, 'exactly one stop emitted');
    assertEqual(h.events[h.events.length - 1].mode, 'hands_free', 'stop reports hands_free');

    // Auto-repeat before releasing unlatch tap 2 must NOT start a new session
    h.clock.advance(100);
    h.press({ isRepeat: true });
    h.release();
    assertEqual(h.sm.phase, CopilotPhase.IDLE, 'cleanly IDLE after tap 2 release');
    assertEqual(h.events.filter(e => e.type === 'start').length, 1, 'no accidental restart');
    assertEqual(h.clock.pendingCount, 0, 'zero leaked timers');
});

test('stray single tap and accidental long hold while locked-on (HANDS_FREE) are ignored', () => {
    const h = createHarness();
    // Latch hands-free
    h.press(); h.clock.advance(60); h.release();
    h.clock.advance(80);
    h.press(); h.clock.advance(60); h.release();
    assertEqual(h.sm.phase, CopilotPhase.HANDS_FREE, 'in HANDS_FREE');

    // Stray single quick tap while speaking
    h.clock.advance(1500);
    h.press(); h.clock.advance(70); h.release();
    assertEqual(h.sm.phase, CopilotPhase.UNLATCH_TAP1_WAIT, 'briefly waiting for 2nd tap');
    h.clock.advance(DEFAULT_DOUBLE_TAP_WINDOW_MS + 10);
    assertEqual(h.sm.phase, CopilotPhase.HANDS_FREE, 'stray single tap ignored, still HANDS_FREE');
    assertEqual(h.events.filter(e => e.type === 'stop').length, 0, 'recording uninterrupted');
    assertEqual(h.events.filter(e => e.type === 'cancel').length, 0, 'no cancel');

    // Accidental long hold (>= holdThresholdMs) while in HANDS_FREE
    h.clock.advance(1000);
    h.press();
    h.clock.advance(DEFAULT_HOLD_THRESHOLD_MS + 200);
    assertEqual(h.sm.phase, CopilotPhase.UNLATCH_HOLD_IGNORED, 'long hold classified as ignored');
    h.release();
    assertEqual(h.sm.phase, CopilotPhase.HANDS_FREE, 'returned straight to HANDS_FREE');

    // Immediate quick tap 100ms later must NOT pair with the ignored long hold to stop!
    h.clock.advance(100);
    h.press(); h.clock.advance(60); h.release();
    assertEqual(h.sm.phase, CopilotPhase.UNLATCH_TAP1_WAIT, 'treated as fresh tap 1, not tap 2');
    assertEqual(h.events.filter(e => e.type === 'stop').length, 0, 'still recording');

    // Clean double-tap finishes
    h.clock.advance(90);
    h.press(); h.clock.advance(60); h.release();
    assertEqual(h.sm.phase, CopilotPhase.IDLE, 'clean stop on real double-tap');
    assertEqual(h.events.filter(e => e.type === 'stop').length, 1, 'exactly one stop');
});

test('mechanical switch contact bounce: press-bounce recovers hold, release-bounce ignored', () => {
    const h = createHarness();

    // Case A: press-bounce during hold: down(0) -> up(5ms) -> down(10ms) -> hold 400ms -> up
    h.press();
    h.clock.advance(5);
    h.release();
    h.clock.advance(5); // 5ms < debounceMs (20ms), prior pulse was 5ms < 20ms
    const resumed = h.press();
    assertEqual(resumed, true, 'press-bounce seamlessly resumes ARMING_FIRST');
    assertEqual(h.sm.phase, CopilotPhase.ARMING_FIRST, 'back in ARMING_FIRST, NOT false double-tap');
    assertEqual(h.sm.isHandsFree, false, 'did NOT falsely latch hands-free');
    assertEqual(h.events.filter(e => e.type === 'start').length, 1, 'only one start');

    // Hold threshold completes at original press + 220ms (210ms remaining)
    h.clock.advance(210);
    assertEqual(h.sm.phase, CopilotPhase.HELD, 'promoted to HELD on schedule');

    h.clock.advance(200);
    h.release();
    assertEqual(h.sm.phase, CopilotPhase.IDLE, 'clean stop');
    assertEqual(h.events.filter(e => e.type === 'stop').length, 1, 'delivered once');

    // Case B: release-bounce 6ms after hold release must NOT start a phantom session!
    h.clock.advance(6);
    const bounceAfterHold = h.press();
    assertEqual(bounceAfterHold, false, 'post-hold release bounce suppressed');
    h.clock.advance(5);
    h.release();
    assertEqual(h.sm.phase, CopilotPhase.IDLE, 'remains IDLE');
    assertEqual(h.events.filter(e => e.type === 'start').length, 1, 'no phantom start');

    // Case C: release-bounce 6ms after quick tap (70ms) must NOT falsely latch hands-free!
    h.clock.advance(100);
    h.press();
    h.clock.advance(70);
    h.release();
    assertEqual(h.sm.phase, CopilotPhase.TAP1_WAIT, 'in TAP1_WAIT');
    h.clock.advance(6); // < 20ms bounce after real 70ms tap
    const bounceAfterTap = h.press();
    assertEqual(bounceAfterTap, false, 'post-tap release bounce suppressed');
    h.clock.advance(5);
    h.release();
    assertEqual(h.sm.phase, CopilotPhase.TAP1_WAIT, 'still waiting, NOT falsely latched');
    h.clock.advance(DEFAULT_DOUBLE_TAP_WINDOW_MS);
    assertEqual(h.sm.phase, CopilotPhase.IDLE, 'cancelled cleanly as short_tap');
    assertEqual(h.sm.isHandsFree, false, 'never latched');
});

test('screen lock cancels active/provisional/hands-free sessions and blocks input while locked', () => {
    // 1. Lock during HELD
    const h = createHarness();
    h.press();
    h.clock.advance(DEFAULT_HOLD_THRESHOLD_MS + 50);
    assertEqual(h.sm.phase, CopilotPhase.HELD, 'in HELD');
    h.sm.setScreenLocked(true);
    assertEqual(h.sm.phase, CopilotPhase.IDLE, 'reset to IDLE on lock');
    assertEqual(h.events[h.events.length - 1].type, 'cancel', 'cancelled capture on lock');
    assertEqual(h.events[h.events.length - 1].reason, 'screen_locked', 'reason screen_locked');
    assertEqual(h.events.filter(e => e.type === 'stop').length, 0, 'never delivers on lock');

    // Pressing while locked is completely rejected
    h.clock.advance(200);
    assertEqual(h.press(), false, 'press ignored while locked');
    assertEqual(h.events.filter(e => e.type === 'start').length, 1, 'no new start while locked');

    // Unlock and latch hands-free, then lock mid-session
    h.sm.setScreenLocked(false);
    h.clock.advance(100);
    h.press(); h.clock.advance(60); h.release();
    h.clock.advance(80);
    h.press(); h.clock.advance(60); h.release();
    assertEqual(h.sm.phase, CopilotPhase.HANDS_FREE, 'in HANDS_FREE');

    h.sm.setScreenLocked(true);
    assertEqual(h.sm.phase, CopilotPhase.IDLE, 'HANDS_FREE cancelled on lock');
    assertEqual(h.sm.isHandsFree, false, 'hands-free cleared on lock');
    assertEqual(h.events[h.events.length - 1].type, 'cancel', 'cancel emitted');
    assertEqual(h.clock.pendingCount, 0, 'zero leaked timers');
});

test('held-key loss (device unplug / focus grab loss / max-hold watchdog) recovers cleanly', () => {
    // 1. Lost before hold threshold (ARMING_FIRST) -> cancels cleanly, zero bogus transcription
    const h1 = createHarness();
    h1.press();
    h1.clock.advance(50);
    h1.sm.onHeldKeyLost('device_removed');
    assertEqual(h1.sm.phase, CopilotPhase.IDLE, 'recovered to IDLE');
    assertEqual(h1.events[1].type, 'cancel', 'cancelled provisional capture');
    assertEqual(h1.events[1].reason, 'device_removed', 'preserves loss reason');

    // 2. Lost during confirmed HELD -> stops & delivers speech safely
    const h2 = createHarness();
    h2.press();
    h2.clock.advance(DEFAULT_HOLD_THRESHOLD_MS + 500);
    assertEqual(h2.sm.phase, CopilotPhase.HELD, 'in HELD');
    h2.sm.onHeldKeyLost('device_removed');
    assertEqual(h2.sm.phase, CopilotPhase.IDLE, 'recovered to IDLE');
    assertEqual(h2.events[1].type, 'stop', 'delivered confirmed hold audio');

    // 3. Max-hold watchdog prevents stuck recording forever
    const h3 = createHarness({ timing: { maxHoldMs: 5000 } });
    h3.press();
    h3.clock.advance(DEFAULT_HOLD_THRESHOLD_MS + 5000);
    assertEqual(h3.sm.phase, CopilotPhase.IDLE, 'max-hold watchdog finalized stuck hold');
    assertEqual(h3.events[1].type, 'stop', 'watchdog emitted stop');
    assertEqual(h3.events[1].reason, 'max_hold_timeout', 'reason is max_hold_timeout');

    // 4. Lost release during LATCH_TAP2_DOWN -> remains HANDS_FREE safely
    const h4 = createHarness();
    h4.press(); h4.clock.advance(60); h4.release();
    h4.clock.advance(80);
    h4.press();
    assertEqual(h4.sm.phase, CopilotPhase.LATCH_TAP2_DOWN, 'in LATCH_TAP2_DOWN');
    h4.sm.onHeldKeyLost('device_removed');
    assertEqual(h4.sm.phase, CopilotPhase.HANDS_FREE, 'stays HANDS_FREE on tap-2 release loss');
    assertEqual(h4.sm.isKeyDown, false, 'keyDown cleared so future double-tap works');

    // 5. Lost release during UNLATCH_TAP2_DOWN recovers via unlatchReleaseTimeoutMs
    const h5 = createHarness({ timing: { unlatchReleaseTimeoutMs: 1000 } });
    h5.press(); h5.clock.advance(60); h5.release();
    h5.clock.advance(80);
    h5.press(); h5.clock.advance(60); h5.release();
    h5.clock.advance(500);
    h5.press(); h5.clock.advance(60); h5.release();
    h5.clock.advance(80);
    h5.press(); // unlatch stop emitted, but release never arrives!
    assertEqual(h5.sm.phase, CopilotPhase.UNLATCH_TAP2_DOWN, 'in UNLATCH_TAP2_DOWN');
    h5.clock.advance(1000);
    assertEqual(h5.sm.phase, CopilotPhase.IDLE, 'recovered to IDLE after unlatch timeout');
});

test('external Escape/dock/Super+Alt+V transitions and transcribing guard stay 100% synced', () => {
    const h = createHarness();

    // Latch hands-free, then external Escape/dock stops daemon (dockState -> idle)
    h.press(); h.clock.advance(60); h.release();
    h.clock.advance(80);
    h.press(); h.clock.advance(60); h.release();
    assertEqual(h.sm.phase, CopilotPhase.HANDS_FREE, 'in HANDS_FREE');

    h.setDockState('idle'); // without calling syncDockState, next press self-heals!
    h.clock.advance(500);
    h.press();
    assertEqual(h.sm.phase, CopilotPhase.ARMING_FIRST, 'self-healed and started fresh capture');
    assertEqual(h.events.filter(e => e.type === 'start').length, 2, 'started 2nd session');
    h.clock.advance(DEFAULT_HOLD_THRESHOLD_MS + 100);
    h.release();
    assertEqual(h.sm.phase, CopilotPhase.IDLE, 'finished 2nd session');

    // Transcribing guard: presses while daemon is transcribing are ignored
    h.setDockState('transcribing');
    h.clock.advance(100);
    assertEqual(h.press(), false, 'press suppressed while transcribing');
    h.clock.advance(60);
    h.release();
    assertEqual(h.sm.phase, CopilotPhase.IDLE, 'remains IDLE');
    assertEqual(h.events.filter(e => e.type === 'start').length, 2, 'no conflicting start');

    // External Super+Alt+V started listening -> Copilot stray tap ignored, double-tap stops
    h.setDockState('listening');
    h.clock.advance(200);
    h.press(); h.clock.advance(60); h.release();
    h.clock.advance(DEFAULT_DOUBLE_TAP_WINDOW_MS + 20);
    assertEqual(h.sm.phase, CopilotPhase.HANDS_FREE, 'stray tap ignored for external listening');
    assertEqual(h.events.filter(e => e.type === 'stop').length, 1, 'still only prior stop');

    h.press(); h.clock.advance(60); h.release();
    h.clock.advance(80);
    h.press(); h.clock.advance(60); h.release();
    assertEqual(h.sm.phase, CopilotPhase.IDLE, 'double-tap ended external listening');
    assertEqual(h.events.filter(e => e.type === 'stop').length, 2, 'stop emitted');
});

test('timing accessibility bounds & slow motor double-tap support', () => {
    const clampedLow = normalizeCopilotTiming({ holdThresholdMs: 10, doubleTapWindowMs: 50, debounceMs: -5 });
    assertEqual(clampedLow.holdThresholdMs, MIN_HOLD_THRESHOLD_MS, 'min hold clamp');
    assertEqual(clampedLow.doubleTapWindowMs, MIN_DOUBLE_TAP_WINDOW_MS, 'min double-tap clamp');
    assertEqual(clampedLow.debounceMs, 0, 'min debounce clamp');

    const clampedHigh = normalizeCopilotTiming({ holdThresholdMs: 9999, doubleTapWindowMs: 9999, debounceMs: 500 });
    assertEqual(clampedHigh.holdThresholdMs, MAX_HOLD_THRESHOLD_MS, 'max hold clamp');
    assertEqual(clampedHigh.doubleTapWindowMs, MAX_DOUBLE_TAP_WINDOW_MS, 'max double-tap clamp');
    assertEqual(clampedHigh.debounceMs, 80, 'max debounce clamp');

    const invalid = normalizeCopilotTiming({ holdThresholdMs: 'bad', doubleTapWindowMs: NaN, debounceMs: undefined });
    assertEqual(invalid.holdThresholdMs, DEFAULT_HOLD_THRESHOLD_MS, 'invalid hold fallback');
    assertEqual(invalid.doubleTapWindowMs, DEFAULT_DOUBLE_TAP_WINDOW_MS, 'invalid double-tap fallback');
    assertEqual(invalid.debounceMs, DEFAULT_DEBOUNCE_MS, 'invalid debounce fallback');

    // Slow accessibility double-tap (650ms gap with 800ms window, 450ms hold threshold)
    const h = createHarness({ timing: { holdThresholdMs: 450, doubleTapWindowMs: 800 } });
    h.press(); h.clock.advance(300); h.release(); // 300ms tap < 450ms hold threshold
    assertEqual(h.sm.phase, CopilotPhase.TAP1_WAIT, 'slow 300ms tap recognized as tap');
    h.clock.advance(650); // 650ms gap <= 800ms window
    h.press(); h.clock.advance(250); h.release();
    assertEqual(h.sm.phase, CopilotPhase.HANDS_FREE, 'accessibility slow double-tap latched hands-free');
});

test('destroy() performs synchronous cleanup with zero leaked timers', () => {
    const h = createHarness();
    h.press();
    h.clock.advance(80);
    h.release();
    assert(h.clock.pendingCount > 0, 'timer active before destroy');
    h.sm.destroy();
    assertEqual(h.clock.pendingCount, 0, 'all timers cancelled synchronously');
    assertEqual(h.sm.phase, CopilotPhase.IDLE, 'reset to IDLE');
    assertEqual(h.events[h.events.length - 1].type, 'cancel', 'active provisional capture cancelled');
    assertEqual(h.events[h.events.length - 1].reason, 'controller_disabled', 'reason controller_disabled');
});

printOut(`\nCopilot state machine results: ${passed} passed, ${failed} failed`);
if (failed > 0) {
    if (typeof imports !== 'undefined' || typeof GLib !== 'undefined')
        throw new Error(`${failed} tests failed`);
    process.exit(1);
}
