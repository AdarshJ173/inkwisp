/**
 * Deterministic offline unit tests for Inkwisp Dock pure modules
 * (state.js, protocol.js, renderer.js) — zero live desktop, zero live mic.
 *
 * Run: gjs -m dock/tests/test_unit.mjs
 */

import cairo from 'cairo';

import {
    BAR_COUNT,
    CANVAS_HEIGHT,
    CANVAS_WIDTH,
    DockState,
    MAX_BAR_HEIGHTS,
    MIN_BAR_HEIGHTS,
    TARGETS,
    normalizeVisualState,
    resolveErrorFeedback,
} from '../gnome-extension/inkwisp-dock@inkwisp.app/state.js';
import {
    MAX_LINE_BYTES,
    NdjsonFramer,
    buildDeliveryResponse,
    buildSubscribeMessage,
    evaluateDeliverySafety,
    isSensitiveWindow,
    isTerminalWindow,
    normalizePasteChord,
} from '../gnome-extension/inkwisp-dock@inkwisp.app/protocol.js';
import { DockRenderer } from '../gnome-extension/inkwisp-dock@inkwisp.app/renderer.js';
import { verifyDeliveryTarget } from '../gnome-extension/inkwisp-dock@inkwisp.app/focus.js';

let passed = 0;
let failed = 0;

function assert(cond, msg) {
    if (!cond) {
        failed++;
        throw new Error(`ASSERTION FAILED: ${msg}`);
    }
}

function test(name, fn) {
    try {
        fn();
        passed++;
        print(`  PASS  ${name}`);
    } catch (e) {
        failed++;
        printerr(`  FAIL  ${name}: ${e.message}`);
    }
}

print('=== Inkwisp Dock Unit Tests ===');

test('hover hints disclose only state and elapsed time, never the target or raw detail', () => {
    const s = new DockState({nowMs: 0, reducedMotion: true});
    s.setHovered(true);
    assert(!s.getIndicatorLabel(0), 'no hint while idle is hidden');
    s.setState('listening', 1500, {targetApp: 'private', detail: 'secret'});
    assert(s.getIndicatorLabel(65000).includes('01:03'), 'elapsed clock');
    assert(!s.getIndicatorLabel(65000).includes('private'), 'no target app');
    assert(!s.getIndicatorLabel(65000, 'off'), 'bars only');
    s.setHovered(false);
    assert(!s.getIndicatorLabel(65000), 'hidden on pointer leave');
    s.setHandsFree(true);
    assert(s.getIndicatorLabel(65000, 'always') === 'Hands-free  01:03', 'hands-free clock');
    s.setState('error', 65000, {detail: 'secret'});
    assert(s.getIndicatorLabel(65000, 'off') === 'Dictation error', 'safe fallback');
});

test('state normalization covers all daemon aliases', () => {
    assert(normalizeVisualState('idle') === 'idle', 'idle');
    assert(normalizeVisualState('cancelled') === 'idle', 'cancelled -> idle');
    assert(normalizeVisualState('starting') === 'listening', 'starting -> listening');
    assert(normalizeVisualState('recording') === 'listening', 'recording -> listening');
    assert(normalizeVisualState('listening') === 'listening', 'listening');
    assert(normalizeVisualState('transcribing') === 'transcribing', 'transcribing');
    assert(normalizeVisualState('processing') === 'transcribing', 'processing -> transcribing');
    assert(normalizeVisualState('delivering') === 'transcribing', 'delivering -> transcribing');
    assert(normalizeVisualState('pasted') === 'pasted', 'pasted');
    assert(normalizeVisualState('done') === 'pasted', 'done -> pasted');
    assert(normalizeVisualState('copied') === 'copied', 'copied');
    assert(normalizeVisualState('copied_focus_changed') === 'copied', 'copied_focus_changed -> copied');
    assert(normalizeVisualState('error') === 'error', 'error');
});

test('compact 120x16 tab silhouette starts hidden and snaps cleanly on listening', () => {
    assert(CANVAS_WIDTH === 120 && CANVAS_HEIGHT === 16, `compact tab ${CANVAS_WIDTH}x${CANVAS_HEIGHT}`);
    assert(BAR_COUNT === 5, 'five equalizer bars');
    const s = new DockState({ nowMs: 0 });
    assert(s.idleVisibility === 'hidden', 'shipped default idleVisibility must be hidden');
    assert(s.isVisuallyEmpty(), 'default hidden idle must start visually empty');
    s.setState('listening', 0);
    s.step(16);
    assert(s.anim.halfW === TARGETS.listening.halfW && s.anim.peakH === TARGETS.listening.peakH, 'exact 120x16 active bounds');
    const bars = s.getBarHeights();
    for (let i = 0; i < BAR_COUNT; i++)
        assert(bars[i] >= MIN_BAR_HEIGHTS[i], `bar ${i} below fixed minimum: ${bars[i]}`);
});

test('real 24-bin and 8-bin audio frames drive 5 bars symmetrically and return to fixed minimum on silence', () => {
    const s = new DockState({ nowMs: 0 });
    s.setState('listening', 0);
    const bins24 = Array.from({ length: 24 }, (_, i) => Math.max(0, 1 - i / 24));
    s.setAudioFrame({ bins: bins24, rms: 0.4, energy: 0.8, speaking: true }, 100);
    s.step(133);
    const left = s.sampleAudio(0.25, 0.133);
    const right = s.sampleAudio(0.75, 0.133);
    const center = s.sampleAudio(0.5, 0.133);
    assert(Math.abs(left - right) < 1e-6, `symmetry ${left} vs ${right}`);
    assert(center > left, `center ${center} should exceed outer ${left}`);
    const barsLoud = Array.from(s.getBarHeights());
    assert(barsLoud[2] > MIN_BAR_HEIGHTS[2] && barsLoud[2] <= MAX_BAR_HEIGHTS[2], `center bar pulsed: ${barsLoud[2]}`);

    // Dynamic resize to 8 bins works seamlessly
    s.setAudioFrame({ bins: [0.9, 0.7, 0.5, 0.3, 0.2, 0.1, 0.05, 0.02], rms: 0.3, energy: 0.6, speaking: true }, 166);
    s.step(200);
    assert(s.sampleAudio(0.5, 0.200) > 0.3, '8-bin interpolation active');

    // Stale audio (>280ms) settles back to exact fixed minimum [3, 6, 10, 6, 3] and parks timer at 0% CPU
    for (let t = 500; t <= 2000; t += 33)
        s.step(t);
    for (let i = 0; i < BAR_COUNT; i++)
        assert(Math.abs(s.getBarHeights()[i] - MIN_BAR_HEIGHTS[i]) < 0.01, `bar ${i} settled to min ${MIN_BAR_HEIGHTS[i]}, got ${s.getBarHeights()[i]}`);
    assert(s.recommendedIntervalMs(2000) === null, 'quiet listening parks timer while 5 bars stay pinned');
});

test('reduced motion shows static 5-bar tab and parks timer (0% CPU)', () => {
    const s = new DockState({ nowMs: 0, reducedMotion: true });
    assert(s.recommendedIntervalMs(0) === null, 'idle reduced motion must stop timer');
    s.setState('listening', 50);
    assert(!s.isVisuallyEmpty() && s.shouldBeVisible(), 'listening visible immediately in reduced motion');
    for (let i = 0; i < BAR_COUNT; i++)
        assert(s.getBarHeights()[i] === MIN_BAR_HEIGHTS[i], `static min bar ${i}`);
    assert(s.recommendedIntervalMs(50) === null, 'listening reduced motion parks timer');
    s.setState('pasted', 100);
    assert(s.anim.halfW === TARGETS.pasted.halfW && s.anim.peakH === TARGETS.pasted.peakH, 'instant snap pasted');
    assert(s.recommendedIntervalMs(100) === null, 'pasted reduced motion must stop timer');
});

test('hidden idle visibility leaves zero hit rect, zero ghost tail, and stops timer immediately', () => {
    const s = new DockState({ nowMs: 0 });
    assert(s.idleVisibility === 'hidden', 'default hidden');
    assert(s.isVisuallyEmpty(), 'starts visually empty');
    assert(!s.shouldBeVisible(), 'shouldBeVisible false when settled hidden idle');
    assert(s.recommendedIntervalMs(0) === null, 'timer parked when hidden');
    const rect = s.getHitRect();
    assert(rect.width === 0 && rect.height === 0, 'hit rect empty when hidden');

    // Toggling hidden -> subtle marks shouldBeVisible immediately
    assert(s.setIdleVisibility('subtle'), 'switched to subtle');
    assert(s.shouldBeVisible(), 'shouldBeVisible true immediately on hidden->subtle');
    assert(s.setIdleVisibility('hidden'), 'switched back to hidden');
    assert(!s.shouldBeVisible(), 'shouldBeVisible false again when hidden');

    // Becoming active immediately shows 120x16 hit rect
    s.setState('listening', 100);
    assert(s.shouldBeVisible(), 'shouldBeVisible true on frame 0 of listening');
    assert(s.getHitRect().width === CANVAS_WIDTH && s.getHitRect().height === CANVAS_HEIGHT, '120x16 hit rect active');

    // Returning to idle from active error+hover hides immediately with zero residual timer (0% CPU)
    s.setState('error', 500, { detail: 'no_speech_recognized' });
    s.setHovered(true);
    s.setState('idle', 920, { detail: null });
    assert(!s.shouldBeVisible(), 'hidden immediately on idle');
    assert(s.isVisuallyEmpty() && s.isSettled(), 'visually empty and settled immediately');
    assert(s.getHitRect().width === 0 && s.getHitRect().height === 0, 'zero hit rect on hidden idle');
    assert(s.recommendedIntervalMs(920) === null, 'timer parked immediately (0% CPU)');
});

test('15s+ continuous listening hold persists across speech, silence, zero frames, and reduced motion', () => {
    const s = new DockState({ nowMs: 0, idleVisibility: 'hidden', reducedMotion: false });
    s.setConnected(true, 0);
    s.setState('listening', 0);

    const speechBins = Array.from({ length: 24 }, (_, i) => Math.max(0.05, 0.85 - i * 0.03));
    const quietBins = new Array(24).fill(0);

    for (let t = 33; t <= 15000; t += 33) {
        if (t <= 3000 || (t >= 11000 && t <= 14000)) {
            s.setAudioFrame({ bins: speechBins, rms: 0.35, energy: 0.72, speaking: true }, t);
        } else if (t > 3000 && t <= 7000) {
            s.setAudioFrame({ bins: quietBins, rms: 0.0, energy: 0.0, speaking: false }, t);
        }
        // 7000..11000ms and 14000..15000ms: zero audio frames at all (stalled)
        s.step(t);

        assert(s.state === 'listening', `must remain listening at ${t}ms`);
        assert(s.shouldBeVisible() && !s.isVisuallyEmpty(), `must stay visible at ${t}ms`);
        assert(s.anim.peakH === CANVAS_HEIGHT && s.anim.halfW === CANVAS_WIDTH / 2, `120x16 preserved at ${t}ms`);
        assert(s.getHitRect().width === CANVAS_WIDTH && s.getHitRect().height === CANVAS_HEIGHT, `hit rect preserved at ${t}ms`);
        const bars = s.getBarHeights();
        for (let i = 0; i < BAR_COUNT; i++)
            assert(bars[i] >= MIN_BAR_HEIGHTS[i], `bar ${i} dropped below min at ${t}ms: ${bars[i]}`);
    }

    // Reduced-motion + hidden-idle hold stays firmly visible with fixed minimum bars
    const sr = new DockState({ nowMs: 0, idleVisibility: 'hidden', reducedMotion: true });
    sr.setConnected(true, 0);
    sr.setState('listening', 0);
    for (let t = 33; t <= 13000; t += 33) {
        if (t <= 2000)
            sr.setAudioFrame({ bins: speechBins, rms: 0.3, energy: 0.6, speaking: true }, t);
        sr.step(t);
        assert(sr.state === 'listening' && sr.shouldBeVisible() && !sr.isVisuallyEmpty(), `reduced-motion visible at ${t}ms`);
        for (let i = 0; i < BAR_COUNT; i++)
            assert(sr.getBarHeights()[i] === MIN_BAR_HEIGHTS[i], `reduced-motion bar ${i} at ${t}ms`);
    }
});

test('allowlisted error labels surface no_speech_recognized & microphone_silent without leaking raw strings', () => {
    assert(resolveErrorFeedback('no_speech_recognized').label === 'No speech recognized', 'no_speech_recognized');
    assert(resolveErrorFeedback('microphone_silent').label === 'Microphone silent', 'microphone_silent');
    assert(resolveErrorFeedback('secret private traceback /home/user').label === 'Dictation error', 'raw string sanitized');

    const s = new DockState({ nowMs: 0 });
    assert(s.getErrorLabel() === '', 'no error label when idle');
    s.setState('listening', 10);
    assert(s.getErrorLabel() === '', 'no error label when listening');
    s.setState('error', 20, { detail: 'no_speech_recognized' });
    assert(s.getErrorLabel() === 'No speech recognized', 'error label matches no_speech_recognized');
    assert(s.getAccessibleLabel().includes('No speech recognized'), 'a11y guidance matches');
    s.setState('error', 30, { detail: 'microphone_silent' });
    assert(s.getErrorLabel() === 'Microphone silent', 'error label matches microphone_silent');
    s.setState('idle', 40, { detail: null });
    assert(s.getErrorLabel() === '', 'cleared back to idle');
});

test('subtle idle stays static at 0% CPU and transcribing paces gently at 30Hz', () => {
    const s = new DockState({ nowMs: 0, idleVisibility: 'subtle', reducedMotion: false });
    assert(s.shouldBeVisible() && !s.isVisuallyEmpty(), 'subtle idle visible');
    assert(s.recommendedIntervalMs(0) === null, 'subtle idle requires 0Hz timer');
    s.setState('transcribing', 100);
    assert(s.recommendedIntervalMs(133) === 33, 'transcribing paces at ~30Hz');
    s.setState('pasted', 300);
    assert(s.recommendedIntervalMs(300) === null, 'pasted confirmation requires 0Hz timer');
});

test('unredirect inhibit is strictly balanced for unlocked active states only (restored on idle/lock/disconnect)', () => {
    const s = new DockState({ nowMs: 0, idleVisibility: 'hidden' });
    let disabledCount = 0;
    let enabledCount = 0;
    let isDisabled = false;
    const sync = (locked = false) => {
        const want = s.shouldDisableUnredirect(locked);
        if (want === isDisabled)
            return;
        if (want) {
            disabledCount++;
            isDisabled = true;
        } else {
            enabledCount++;
            isDisabled = false;
        }
    };

    // Idle (hidden or subtle, hovered or not) never inhibits unredirect
    sync(false);
    assert(!isDisabled && disabledCount === 0, 'hidden idle leaves unredirect untouched');
    s.setIdleVisibility('subtle');
    s.setHovered(true);
    sync(false);
    assert(!isDisabled && disabledCount === 0, 'subtle idle + hover leaves unredirect untouched');
    s.setIdleVisibility('hidden');
    s.setHovered(false);

    // Active listening disables unredirect even when fullscreenActive is false
    s.setConnected(true, 10);
    s.setState('listening', 10);
    sync(false);
    assert(isDisabled && disabledCount === 1 && enabledCount === 0, 'listening inhibits unredirect without fullscreen flag');

    // Screen lock restores immediately
    sync(true);
    assert(!isDisabled && disabledCount === 1 && enabledCount === 1, 'screen lock restores unredirect');

    // Unlocked active transcribing re-inhibits; idle restores cleanly
    s.setState('transcribing', 20);
    sync(false);
    assert(isDisabled && disabledCount === 2 && enabledCount === 1, 'transcribing inhibits unredirect');
    s.setState('idle', 30);
    sync(false);
    assert(!isDisabled && disabledCount === 2 && enabledCount === 2, 'idle restores unredirect');

    // Disconnect while listening resets to idle and restores cleanly
    s.setState('listening', 40);
    sync(false);
    assert(isDisabled && disabledCount === 3 && enabledCount === 2, 're-inhibited on listening');
    s.setConnected(false, 50);
    sync(false);
    assert(s.state === 'idle' && !isDisabled && disabledCount === 3 && enabledCount === 3, 'disconnect restores unredirect');
});

test('tapered tab hit test accepts flat plateau and rejects outer shoulder corners', () => {
    const s = new DockState({ nowMs: 0, reducedMotion: true });
    s.setState('listening', 0);
    assert(s.isPointInsideCurve(CANVAS_WIDTH / 2, CANVAS_HEIGHT / 2), 'center plateau inside');
    assert(s.isPointInsideCurve(CANVAS_WIDTH / 2, 1), 'flat top inside');
    assert(!s.isPointInsideCurve(2, 1), 'top-left outer transparent corner outside');
    assert(!s.isPointInsideCurve(CANVAS_WIDTH - 2, 1), 'top-right outer transparent corner outside');
    assert(s.isPointInsideCurve(6, CANVAS_HEIGHT - 1), 'bottom tapered shoulder inside');
});

test('terminal classifier detects Ptyxis and common Linux terminals accurately', () => {
    assert(isTerminalWindow('Ptyxis', 'org.gnome.Ptyxis'), 'Ptyxis app_id');
    assert(isTerminalWindow('ptyxis', ''), 'ptyxis wm_class');
    assert(isTerminalWindow('org.gnome.Ptyxis.Devel', ''), 'Ptyxis devel');
    assert(isTerminalWindow('kitty', 'kitty'), 'kitty');
    assert(isTerminalWindow('Alacritty', 'Alacritty'), 'Alacritty');
    assert(isTerminalWindow('ghostty', 'com.mitchellh.ghostty'), 'ghostty');
    assert(isTerminalWindow('kgx', 'org.gnome.Console'), 'GNOME Console');
    assert(!isTerminalWindow('firefox', 'org.mozilla.firefox'), 'Firefox is not terminal');
    assert(!isTerminalWindow('Code', 'code'), 'VS Code is not terminal');
    assert(!isTerminalWindow('zed', 'dev.zed.Zed'), 'Zed is not terminal');
});

test('sensitive classifier flags polkit/pinentry/lock prompts without false positives', () => {
    assert(isSensitiveWindow('gcr-prompter', ''), 'gcr-prompter');
    assert(isSensitiveWindow('polkit-gnome-authentication-agent-1', ''), 'polkit');
    assert(isSensitiveWindow('pinentry-gnome3', ''), 'pinentry');
    assert(!isSensitiveWindow('org.gnome.Ptyxis', 'org.gnome.Ptyxis'), 'Ptyxis not sensitive');
    assert(!isSensitiveWindow('firefox', 'org.mozilla.firefox'), 'Firefox not sensitive');
});

test('delivery safety gate enforces lock, sensitive, focus drift, editable check, and terminal chords', () => {
    // 1. Screen locked -> cancel COMPLETELY (no clipboard!)
    const locked = evaluateDeliverySafety(
        { session_id: 1, text: 'hello', action: 'paste', expected_window_id: 42 },
        { window_id: 42, screen_locked: true, is_sensitive: false, is_terminal: false }
    );
    assert(!locked.allowClipboard && !locked.allowPaste && locked.ackOutcome === 'cancelled', 'locked cancels completely');
    assert(locked.replyOutcome === 'cancelled_screen_locked', 'locked replyOutcome');

    // 2. Sensitive window -> cancel COMPLETELY (no clipboard!)
    const sens = evaluateDeliverySafety(
        { session_id: 2, text: 'secret', action: 'paste', expected_window_id: 42 },
        { window_id: 42, screen_locked: false, is_sensitive: true, is_terminal: false }
    );
    assert(!sens.allowClipboard && !sens.allowPaste && sens.ackOutcome === 'cancelled', 'sensitive cancels completely');

    // 3. Focus drifted -> copy ONLY, NO blind paste!
    const drifted = evaluateDeliverySafety(
        { session_id: 3, text: 'hello', action: 'paste', expected_window_id: 42 },
        { window_id: 99, screen_locked: false, is_sensitive: false, is_terminal: false }
    );
    assert(drifted.allowClipboard && !drifted.allowPaste && drifted.ackOutcome === 'copied', 'drift copies only');
    assert(drifted.replyOutcome === 'copied_focus_changed', 'drift replyOutcome');

    // 4. Non-editable or ambiguous target -> copy ONLY, NO accidental shortcut!
    const ambig = evaluateDeliverySafety(
        { session_id: 4, text: 'hello', action: 'paste', expected_window_id: 42 },
        { window_id: 42, screen_locked: false, is_sensitive: false, is_editable: false, editable_confidence: 'ambiguous' }
    );
    assert(ambig.allowClipboard && !ambig.allowPaste && ambig.detail === 'ambiguous_target', 'ambiguous copies only');

    // 5. Confirmed Ptyxis terminal -> Ctrl+Shift+V
    const ptyxis = evaluateDeliverySafety(
        { session_id: 5, text: 'git status', action: 'paste', expected_window_id: 42 },
        { window_id: 42, screen_locked: false, is_sensitive: false, is_terminal: true, is_editable: true }
    );
    assert(ptyxis.allowClipboard && ptyxis.allowPaste && ptyxis.pasteChord === 'ctrl_shift_v', 'Ptyxis uses ctrl_shift_v');

    // 6. Global user delivery-mode='copy-only' overrides paste cleanly
    const copyPref = evaluateDeliverySafety(
        { session_id: 6, text: 'hello', action: 'paste', expected_window_id: 42 },
        { window_id: 42, screen_locked: false, is_sensitive: false, is_terminal: false, is_editable: true },
        { deliveryMode: 'copy-only' }
    );
    assert(copyPref.allowClipboard && !copyPref.allowPaste && copyPref.ackOutcome === 'copied', 'copy-only preference honored');

    // 7. Chord spelling normalization
    assert(normalizePasteChord('ctrl+shift+v', false) === 'ctrl_shift_v', 'ctrl+shift+v');
    assert(normalizePasteChord('ctrl_v', true) === 'ctrl_v', 'explicit ctrl_v');
});

test('focus.js verifyDeliveryTarget catches same-window target_key switches and sensitive fields', () => {
    const startSnap = {
        window_id: 101,
        app_id: 'org.gnome.Ptyxis',
        is_terminal: true,
        is_editable: true,
        is_sensitive: false,
        screen_locked: false,
        editable_confidence: 'confirmed',
        editable_source: 'wayland_text_input',
        target_key: 'win:101:im:1',
    };

    // Exact match -> Ptyxis Ctrl+Shift+V allowed
    const ok = verifyDeliveryTarget(startSnap, { ...startSnap });
    assert(ok.allowClipboard && ok.allowPaste && ok.pasteChord === 'ctrl_shift_v', 'confirmed Ptyxis match');

    // Same window but different editable control (target_key switched) -> copy only!
    const drifted = verifyDeliveryTarget(startSnap, { ...startSnap, target_key: 'win:101:im:2' });
    assert(drifted.allowClipboard && !drifted.allowPaste && drifted.pasteChord === 'none', 'same-window control drift copies only');

    // Sensitive/password focus -> hard cancel (zero clipboard, zero paste)
    const sensitive = verifyDeliveryTarget(startSnap, { ...startSnap, is_sensitive: true, is_editable: false });
    assert(!sensitive.allowClipboard && !sensitive.allowPaste, 'sensitive focus hard cancels');

    // Screen locked -> hard cancel (zero clipboard, zero paste)
    const locked = verifyDeliveryTarget(startSnap, { ...startSnap, screen_locked: true });
    assert(!locked.allowClipboard && !locked.allowPaste, 'screen lock hard cancels');
});

test('NDJSON framer handles split chunks, bursts, invalid JSON, and 64KiB line limit', () => {
    const framer = new NdjsonFramer();
    const r1 = framer.push('{"event":"state","st');
    assert(r1.messages.length === 0 && r1.errors.length === 0, 'partial held');
    const r2 = framer.push('ate":"listening"}\n{"event":"audio","bins":[0.5]}\n');
    assert(r2.messages.length === 2 && r2.messages[0].state === 'listening', 'recombined burst');

    const r3 = framer.push('{broken\n{"event":"health"}\n');
    assert(r3.errors.includes('invalid_json') && r3.messages.length === 1, 'recovers after invalid JSON');

    const huge = 'x'.repeat(MAX_LINE_BYTES + 100) + '\n{"event":"state","state":"idle"}\n';
    const r4 = framer.push(huge);
    assert(r4.errors.includes('line_too_large') && r4.messages.length === 1 && r4.messages[0].state === 'idle', 'drops oversized safely');
});

test('NDJSON byte framer handles split multi-byte UTF-8 without GJS TextDecoder stream option', () => {
    const framer = new NdjsonFramer();
    const enc = new TextEncoder();
    const dec = new TextDecoder('utf-8');
    // Multi-byte UTF-8 payload (em-dash + accented chars) split mid-codepoint across chunks
    const raw = enc.encode('{"event":"deliver","text":"café — résumé"}\n{"event":"state","state":"idle"}\n');
    const splitAt = 31; // right inside multi-byte UTF-8 sequence
    const b1 = framer.pushBytes(raw.subarray(0, splitAt), dec);
    assert(b1.messages.length === 0 && b1.errors.length === 0, 'partial utf-8 held');
    const b2 = framer.pushBytes(raw.subarray(splitAt), dec);
    assert(b2.errors.length === 0 && b2.messages.length === 2, 'recombined both frames');
    assert(b2.messages[0].text === 'café — résumé', 'multi-byte UTF-8 intact');
    assert(b2.messages[1].state === 'idle', 'second frame intact');

    // Oversized byte frame dropped safely without unbounded buffering
    const oversized = new Uint8Array(MAX_LINE_BYTES + 32);
    oversized.fill(0x61);
    oversized[oversized.length - 1] = 0x0a;
    const b3 = framer.pushBytes(oversized, dec);
    assert(b3.errors.includes('line_too_large') && b3.messages.length === 0, 'oversized bytes dropped');
    const b4 = framer.pushBytes(enc.encode('{"event":"health","ok":true}\n'), dec);
    assert(b4.errors.length === 0 && b4.messages.length === 1 && b4.messages[0].ok === true, 'recovers after oversized bytes');
});

test('protocol message builders match locked Inkwisp schema', () => {
    const sub = buildSubscribeMessage('<Super><Alt>v', 24);
    assert(sub.op === 'subscribe' && sub.role === 'dock' && sub.protocol_version === 1 && sub.spectrum_bins === 24, 'subscribe');
    assert(!('protocol' in sub), 'subscribe must not emit duplicate protocol alias alongside protocol_version');
    const ack = buildDeliveryResponse(
        { event: 'deliver', session_id: 7 },
        { ackOutcome: 'pasted', replyOutcome: 'pasted', pasteChord: 'ctrl_shift_v', detail: null },
        { window_id: 42, app_id: 'org.gnome.Ptyxis', is_terminal: true }
    );
    assert(ack.op === 'delivery_ack' && ack.outcome === 'pasted', 'delivery_ack');
    const rep = buildDeliveryResponse(
        { event: 'req_deliver', req_id: 'r9', session_id: 7 },
        { ackOutcome: 'pasted', replyOutcome: 'pasted', pasteChord: 'ctrl_shift_v', detail: null },
        { window_id: 42, app_id: 'org.gnome.Ptyxis', is_terminal: true }
    );
    assert(rep.op === 'deliver_reply' && rep.req_id === 'r9' && rep.chord === 'ctrl+shift+v', 'deliver_reply');
});

test('headless Cairo renderer & glyph helper draw cleanly for all active states and empty hidden idle', () => {
    const renderer = new DockRenderer();
    const dpr = 2;
    const w = CANVAS_WIDTH * dpr;
    const h = CANVAS_HEIGHT * dpr;

    // 1. Default hidden idle renders 100% transparent surface
    const hiddenIdle = new DockState({ nowMs: 0 });
    const hiddenTiming = hiddenIdle.step(100);
    const hiddenSurf = new cairo.ImageSurface(cairo.Format.ARGB32, w, h);
    const hcr = new cairo.Context(hiddenSurf);
    renderer.render(hcr, w, h, dpr, hiddenIdle, hiddenTiming);
    hcr.$dispose();
    assert(hiddenIdle.isVisuallyEmpty(), 'hidden idle stays visually empty');

    // 2. All 6 visual states render cleanly at 2x
    for (const st of ['idle', 'listening', 'transcribing', 'pasted', 'copied', 'error']) {
        const s = new DockState({ nowMs: 0, idleVisibility: 'subtle', simulationMode: true });
        s.setState(st, 0);
        const timing = s.step(400);
        const surf = new cairo.ImageSurface(cairo.Format.ARGB32, w, h);
        const cr = new cairo.Context(surf);
        renderer.render(cr, w, h, dpr, s, timing);
        cr.$dispose();
        assert(surf.getWidth() === w && surf.getHeight() === h, `surface ${st}`);
        assert(s.getAccessibleLabel().includes('Inkwisp Dock'), `a11y label ${st}`);
    }

    // 3. Dedicated compact status micro-glyph surface (28x14 logical @ 2x)
    for (const st of ['pasted', 'copied', 'error']) {
        const gSurf = new cairo.ImageSurface(cairo.Format.ARGB32, 56, 28);
        const gcr = new cairo.Context(gSurf);
        renderer.renderGlyph(gcr, 56, 28, dpr, st);
        gcr.$dispose();
        assert(gSurf.getWidth() === 56 && gSurf.getHeight() === 28, `glyph ${st}`);
    }
});

print(`\nSummary: ${passed} passed, ${failed} failed`);
if (failed > 0)
    imports.system.exit(1);
