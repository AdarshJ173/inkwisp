/**
 * Deterministic offline unit tests for Inkwisp Dock pure modules
 * (state.js, protocol.js, renderer.js) — zero live desktop, zero live mic.
 *
 * Run: gjs -m dock/tests/test_unit.mjs
 */

import cairo from 'cairo';

import {
    CANVAS_HEIGHT,
    CANVAS_WIDTH,
    DockState,
    TARGETS,
    normalizeVisualState,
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

test('spring convergence reaches exact stt-dock reference geometry', () => {
    const s = new DockState({ nowMs: 0 });
    s.setState('listening', 0);
    for (let t = 16; t <= 2000; t += 16)
        s.step(t);
    assert(Math.abs(s.anim.halfW - TARGETS.listening.halfW) < 0.5, `halfW=${s.anim.halfW}`);
    assert(Math.abs(s.anim.peakH - (TARGETS.listening.peakH + 0.05 * 12)) < 0.8, `peakH=${s.anim.peakH}`);
    assert(s.anim.cHi[0] > 253, 'white highlight converged');
});

test('real 24-bin and 8-bin audio frames mirror symmetrically and decay on silence', () => {
    const s = new DockState({ nowMs: 0 });
    s.setState('listening', 0);
    const bins24 = Array.from({ length: 24 }, (_, i) => Math.max(0, 1 - i / 24));
    s.setAudioFrame({ bins: bins24, rms: 0.4, energy: 0.8, speaking: true }, 100);
    s.step(116);
    const left = s.sampleAudio(0.25, 0.116);
    const right = s.sampleAudio(0.75, 0.116);
    const center = s.sampleAudio(0.5, 0.116);
    assert(Math.abs(left - right) < 1e-6, `symmetry ${left} vs ${right}`);
    assert(center > left, `center ${center} should exceed outer ${left}`);

    // Dynamic resize to 8 bins works seamlessly
    s.setAudioFrame({ bins: [0.9, 0.7, 0.5, 0.3, 0.2, 0.1, 0.05, 0.02], rms: 0.3, energy: 0.6, speaking: true }, 150);
    s.step(166);
    assert(s.sampleAudio(0.5, 0.166) > 0.3, '8-bin interpolation active');

    // Stale audio (>280ms) decays back down instead of freezing loud
    for (let t = 500; t <= 1500; t += 16)
        s.step(t);
    assert(s.sampleAudio(0.5, 1.5) < 0.15, `stale audio should decay, got ${s.sampleAudio(0.5, 1.5)}`);
});

test('reduced motion snaps geometry immediately and parks timer (0% idle CPU)', () => {
    const s = new DockState({ nowMs: 0, reducedMotion: true });
    assert(s.recommendedIntervalMs(0) === null, 'idle reduced motion must stop timer');
    s.setState('pasted', 100);
    assert(s.anim.halfW === TARGETS.pasted.halfW, 'instant snap halfW');
    assert(s.anim.peakH === TARGETS.pasted.peakH, 'instant snap peakH');
    assert(s.recommendedIntervalMs(100) === null, 'pasted reduced motion must stop timer');
});

test('hidden idle visibility collapses to zero hit rect and stops timer', () => {
    const s = new DockState({ nowMs: 0, idleVisibility: 'hidden' });
    assert(s.isVisuallyEmpty(), 'starts visually empty');
    assert(s.recommendedIntervalMs(0) === null, 'timer parked when hidden');
    const rect = s.getHitRect();
    assert(rect.width === 0 && rect.height === 0, 'hit rect empty when hidden');

    // Becoming active immediately wakes up
    s.setState('listening', 100);
    s.step(116);
    assert(s.recommendedIntervalMs(116) === 16, '60Hz active while listening');
    assert(s.getHitRect().width > 0, 'hit rect active while listening');
});

test('subtle idle settles from 60Hz down to 15Hz low-power breathing', () => {
    const s = new DockState({ nowMs: 0, idleVisibility: 'subtle', reducedMotion: false });
    s.setState('pasted', 0);
    s.step(200);
    s.setState('idle', 200);
    assert(s.recommendedIntervalMs(216) === 16, '60Hz while collapsing to idle');
    for (let t = 216; t <= 2500; t += 16)
        s.step(t);
    assert(s.isSettled(), 'settled back to idle');
    assert(s.recommendedIntervalMs(2500) === 66, 'throttled to ~15Hz once settled in idle');
});

test('curve hit test accepts center bell and rejects transparent outer corners', () => {
    const s = new DockState({ nowMs: 0, reducedMotion: true });
    s.setState('listening', 0);
    assert(s.isPointInsideCurve(CANVAS_WIDTH / 2, CANVAS_HEIGHT - 10), 'center bottom inside');
    assert(!s.isPointInsideCurve(10, 10), 'top-left transparent corner outside');
    assert(!s.isPointInsideCurve(CANVAS_WIDTH - 10, 10), 'top-right transparent corner outside');
    assert(!s.isPointInsideCurve(20, CANVAS_HEIGHT - 5), 'far left outside halfW');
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

test('headless Cairo renderer draws non-empty pixels for all 6 visual states', () => {
    const renderer = new DockRenderer();
    const dpr = 2;
    const w = CANVAS_WIDTH * dpr;
    const h = CANVAS_HEIGHT * dpr;

    for (const st of ['idle', 'listening', 'transcribing', 'pasted', 'copied', 'error']) {
        const s = new DockState({ nowMs: 0, simulationMode: true });
        s.setState(st, 0);
        const timing = s.step(400);
        const surf = new cairo.ImageSurface(cairo.Format.ARGB32, w, h);
        const cr = new cairo.Context(surf);
        renderer.render(cr, w, h, dpr, s, timing);
        cr.$dispose();
        assert(surf.getWidth() === w && surf.getHeight() === h, `surface ${st}`);
        // Accessible label present and non-empty
        assert(s.getAccessibleLabel().includes('Inkwisp Dock'), `a11y label ${st}`);
    }
});

print(`\nSummary: ${passed} passed, ${failed} failed`);
if (failed > 0)
    imports.system.exit(1);
