#!/usr/bin/env gjs -m
/**
 * Isolated GJS unit tests for dock/gnome-extension/inkwisp-dock@inkwisp.app/focus.js.
 *
 * Covers positive and negative classification, same-window editable -> non-editable
 * downgrade, same-window control A -> control B target_key mismatch, terminal vs GUI
 * paste chords, Qt 6 HIDDEN_TEXT and password/polkit/keyring hard-cancel, lock screen
 * hard-cancel, IBus ready(false) reset guard, and watcher teardown.
 */

import {
    CLUTTER_HINT,
    CLUTTER_PURPOSE,
    IBUS_HINT,
    IBUS_PURPOSE,
    captureFocusSnapshot,
    classifyFocusSignals,
    createFocusTracker,
    isKnownAmbiguousImeApp,
    isKnownSensitiveApp,
    isKnownTerminalApp,
    verifyDeliveryTarget,
} from '../gnome-extension/inkwisp-dock@inkwisp.app/focus.js';

let passed = 0;
let failed = 0;

function assert(cond, msg) {
    if (!cond)
        throw new Error(`Assertion failed: ${msg}`);
}

function assertEq(actual, expected, msg) {
    if (actual !== expected)
        throw new Error(`${msg}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
}

function test(name, fn) {
    try {
        fn();
        passed += 1;
        print(`  PASS  ${name}`);
    } catch (err) {
        failed += 1;
        printerr(`  FAIL  ${name}\n        ${err?.message ?? err}`);
    }
}

class MockSignalSource {
    constructor() {
        this._nextId = 1;
        this._handlers = new Map();
    }

    connect(signalName, cb) {
        const id = this._nextId++;
        this._handlers.set(id, {signalName, cb});
        return id;
    }

    disconnect(id) {
        this._handlers.delete(id);
    }

    emit(signalName, ...args) {
        for (const {signalName: name, cb} of [...this._handlers.values()]) {
            if (name === signalName)
                cb(this, ...args);
        }
    }

    get handlerCount() {
        return this._handlers.size;
    }
}

function makeMockEnv() {
    const display = new MockSignalSource();
    display.focus_window = null;
    display.get_focus_window = () => display.focus_window;

    const stage = new MockSignalSource();
    stage.key_focus = null;
    stage.get_key_focus = () => stage.key_focus;

    const screenShield = new MockSignalSource();
    screenShield.locked = false;

    const sessionMode = new MockSignalSource();
    sessionMode.isLocked = false;
    sessionMode.isGreeter = false;
    sessionMode.currentMode = 'user';

    const overview = new MockSignalSource();
    overview.visible = false;

    const im = new MockSignalSource();
    im.currentFocus = null;
    im.content_purpose = CLUTTER_PURPOSE.NORMAL;
    im.content_hints = CLUTTER_HINT.NONE;

    const ibusManager = new MockSignalSource();

    const state = {
        modalCount: 0,
        nowMs: 1000,
        display,
        stage,
        screenShield,
        sessionMode,
        overview,
        im,
        ibusManager,
    };

    const env = {
        nowMs: () => state.nowMs,
        getDisplay: () => display,
        getStage: () => stage,
        getWindowTracker: () => ({get_window_app: () => null}),
        getScreenShield: () => screenShield,
        getSessionMode: () => sessionMode,
        getOverview: () => overview,
        getOverviewVisible: () => overview.visible,
        getModalCount: () => state.modalCount,
        getInputMethod: () => im,
        getIBusManager: () => ibusManager,
    };

    return {state, env};
}

function makeWindow(id, wmClass, appId, pid = 1000) {
    return {
        get_id: () => id,
        get_pid: () => pid,
        get_wm_class: () => wmClass,
        get_gtk_application_id: () => appId,
        get_sandboxed_app_id: () => '',
    };
}

function makeImFocus(focused = true) {
    return {
        is_focused: () => focused,
    };
}

print('Running Inkwisp focus.js isolated unit tests...');

test('standalone default snapshot fails closed with zero text/title fields', () => {
    const snap = captureFocusSnapshot();
    assertEq(snap.window_id, 0, 'window_id');
    assertEq(snap.is_editable, false, 'is_editable');
    assertEq(snap.editable_confidence, 'none', 'editable_confidence');
    assertEq(snap.paste_chord, 'none', 'paste_chord');
    assert(!('title' in snap), 'must not store window title');
    assert(!('text' in snap), 'must not store text contents');
    assert(!('surrounding_text' in snap), 'must not store surrounding text');
    assert(!('widget_name' in snap), 'must not store widget names');
});

test('confirmed Wayland editable GTK4/Firefox/Zed target allows Ctrl+V paste', () => {
    const snap = classifyFocusSignals({
        windowId: 101,
        pid: 4200,
        wmClass: 'org.gnome.TextEditor',
        appId: 'org.gnome.TextEditor',
        hasWaylandImFocus: true,
        clutterPurpose: CLUTTER_PURPOSE.NORMAL,
        clutterHints: CLUTTER_HINT.NONE,
        focusInstanceId: 3,
        focusGeneration: 7,
    });
    assertEq(snap.is_editable, true, 'is_editable');
    assertEq(snap.editable_confidence, 'confirmed', 'confidence');
    assertEq(snap.is_terminal, false, 'is_terminal');
    assertEq(snap.paste_chord, 'ctrl_v', 'paste_chord');
    assertEq(snap.signal_source, 'wayland_text_input', 'signal_source');
    assert(snap.target_key.length > 0, 'target_key non-empty');

    const decision = verifyDeliveryTarget(snap, snap);
    assertEq(decision.allowClipboard, true, 'allowClipboard');
    assertEq(decision.allowPaste, true, 'allowPaste');
    assertEq(decision.pasteChord, 'ctrl_v', 'pasteChord');
    assertEq(decision.reason, null, 'reason');
});

test('confirmed Wayland terminal (Ptyxis / purpose=TERMINAL / kitty / alacritty) selects Ctrl+Shift+V', () => {
    assert(isKnownTerminalApp('Ptyxis', 'org.gnome.Ptyxis'), 'Ptyxis terminal');
    assert(isKnownTerminalApp('kitty', 'kitty.desktop'), 'kitty terminal');
    assert(isKnownTerminalApp('Alacritty', 'Alacritty'), 'alacritty terminal');
    assert(isKnownTerminalApp('foot', ''), 'foot terminal');
    assert(isKnownTerminalApp('', 'com.mitchellh.ghostty'), 'ghostty terminal');

    const snapByPurpose = classifyFocusSignals({
        windowId: 202,
        wmClass: 'custom-term',
        appId: 'dev.example.Term',
        hasWaylandImFocus: true,
        clutterPurpose: CLUTTER_PURPOSE.TERMINAL,
        focusInstanceId: 1,
        focusGeneration: 2,
    });
    assertEq(snapByPurpose.is_editable, true, 'purpose terminal editable');
    assertEq(snapByPurpose.is_terminal, true, 'purpose terminal flag');
    assertEq(snapByPurpose.paste_chord, 'ctrl_shift_v', 'purpose terminal chord');

    const snapPtyxis = classifyFocusSignals({
        windowId: 203,
        wmClass: 'Ptyxis',
        appId: 'org.gnome.Ptyxis',
        hasWaylandImFocus: true,
        clutterPurpose: CLUTTER_PURPOSE.NORMAL,
        focusInstanceId: 2,
        focusGeneration: 4,
    });
    const decision = verifyDeliveryTarget(snapPtyxis, snapPtyxis);
    assertEq(decision.allowClipboard, true, 'allowClipboard');
    assertEq(decision.allowPaste, true, 'allowPaste');
    assertEq(decision.pasteChord, 'ctrl_shift_v', 'pasteChord');
    assertEq(decision.reason, null, 'reason');
});

test('terminal window WITHOUT active IM focus fails closed as copy-only (never trusts window class alone)', () => {
    const snap = classifyFocusSignals({
        windowId: 204,
        wmClass: 'Ptyxis',
        appId: 'org.gnome.Ptyxis',
        hasWaylandImFocus: false,
        hasIBusFocus: false,
    });
    assertEq(snap.is_terminal, true, 'still recognizes terminal metadata');
    assertEq(snap.is_editable, false, 'not editable without IM focus');
    assertEq(snap.editable_confidence, 'non_editable', 'non_editable');
    assertEq(snap.paste_chord, 'none', 'paste_chord none');

    const decision = verifyDeliveryTarget(204, snap);
    assertEq(decision.allowClipboard, true, 'allowClipboard');
    assertEq(decision.allowPaste, false, 'allowPaste');
    assertEq(decision.pasteChord, 'none', 'pasteChord none');
    assertEq(decision.reason, 'not_editable', 'reason');
});

test('non-editable window (Gtk.Label / read-only view) fails closed as copy-only', () => {
    const snap = classifyFocusSignals({
        windowId: 301,
        wmClass: 'QaReadonly',
        appId: 'app.inkwisp.QaReadonly',
        hasWaylandImFocus: false,
        hasIBusFocus: false,
    });
    assertEq(snap.is_editable, false, 'is_editable');
    assertEq(snap.editable_confidence, 'non_editable', 'confidence');
    assertEq(snap.paste_chord, 'none', 'paste_chord');

    const decision = verifyDeliveryTarget(snap, snap);
    assertEq(decision.allowClipboard, true, 'allowClipboard');
    assertEq(decision.allowPaste, false, 'allowPaste');
    assertEq(decision.pasteChord, 'none', 'pasteChord');
    assertEq(decision.reason, 'not_editable', 'reason');
});

test('same-window editable -> read-only/no-target downgrade right before dispatch (snapshot AND window_id)', () => {
    const {state, env} = makeMockEnv();
    const tracker = createFocusTracker(env);
    const unsub = tracker.watchFocusChanges(() => {});

    state.display.focus_window = makeWindow(401, 'firefox', 'org.mozilla.firefox', 5000);
    state.im.currentFocus = makeImFocus(true);
    state.im.content_purpose = CLUTTER_PURPOSE.NORMAL;
    state.im.content_hints = CLUTTER_HINT.NONE;

    const startSnap = tracker.captureFocusSnapshot();
    assertEq(startSnap.is_editable, true, 'start editable');
    assertEq(startSnap.window_id, 401, 'start window_id');

    // User clicks non-editable page body inside the EXACT SAME window (401).
    state.im.currentFocus = null;
    state.ibusManager.emit('focus-out');

    const liveSnap = tracker.captureFocusSnapshot();
    assertEq(liveSnap.window_id, 401, 'window unchanged');
    assertEq(liveSnap.is_editable, false, 'live no longer editable');
    assertEq(liveSnap.paste_chord, 'none', 'paste_chord none');

    // Even if daemon sent conditional Paste with expected_window_id=401, JS downgrades!
    const fromWindowId = tracker.verifyDeliveryTarget(401, liveSnap);
    assertEq(fromWindowId.allowClipboard, true, 'window_id path allows clipboard');
    assertEq(fromWindowId.allowPaste, false, 'window_id path denies paste');
    assertEq(fromWindowId.pasteChord, 'none', 'window_id path pasteChord none');
    assertEq(fromWindowId.reason, 'not_editable', 'window_id path reason');

    // Full startSnapshot check also downgrades!
    const fromSnapshot = tracker.verifyDeliveryTarget(startSnap, liveSnap);
    assertEq(fromSnapshot.allowClipboard, true, 'snapshot path allows clipboard');
    assertEq(fromSnapshot.allowPaste, false, 'snapshot path denies paste');
    assertEq(fromSnapshot.pasteChord, 'none', 'snapshot path pasteChord none');
    assertEq(fromSnapshot.reason, 'not_editable', 'snapshot path reason');

    unsub();
});

test('same-window focus switch Entry A -> Entry B invalidates target_key (copy-only)', () => {
    const {state, env} = makeMockEnv();
    const tracker = createFocusTracker(env);
    const unsub = tracker.watchFocusChanges(() => {});

    state.display.focus_window = makeWindow(501, 'firefox', 'org.mozilla.firefox', 5100);
    const sharedSurfaceFocus = makeImFocus(true);
    state.im.currentFocus = sharedSurfaceFocus;
    state.ibusManager.emit('focus-in');

    const entryASnap = tracker.captureFocusSnapshot();
    assertEq(entryASnap.is_editable, true, 'Entry A editable');

    // User tabs from Entry A to Entry B inside the SAME window & SAME wl_surface focus object:
    // IBus fires focus-out then focus-in.
    state.ibusManager.emit('focus-out');
    state.ibusManager.emit('focus-in');

    const entryBSnap = tracker.captureFocusSnapshot();
    assertEq(entryBSnap.window_id, 501, 'same window');
    assertEq(entryBSnap.is_editable, true, 'Entry B also editable');
    assert(entryASnap.target_key !== entryBSnap.target_key, 'target_key must change across controls');

    const decision = tracker.verifyDeliveryTarget(entryASnap, entryBSnap);
    assertEq(decision.allowClipboard, true, 'allowClipboard');
    assertEq(decision.allowPaste, false, 'allowPaste must be false when control changed');
    assertEq(decision.pasteChord, 'none', 'pasteChord none');
    assertEq(decision.reason, 'target_focus_changed', 'reason target_focus_changed');

    unsub.disconnect();
});

test('same-window switch Entry A -> Entry B without IBus daemon detected via cursor-location-changed fallback', () => {
    const {state, env} = makeMockEnv();
    const tracker = createFocusTracker(env);
    const unsub = tracker.watchFocusChanges(() => {});

    state.display.focus_window = makeWindow(502, 'QaEditable', 'app.inkwisp.QaEditable', 5200);
    state.im.currentFocus = makeImFocus(true);
    state.im.emit('cursor-location-changed', {x: 20, y: 40, width: 2, height: 18});

    const entryASnap = tracker.captureFocusSnapshot();
    // Same window, no IBus running, user clicks Entry B 90px lower.
    state.im.emit('cursor-location-changed', {x: 20, y: 130, width: 2, height: 18});
    const entryBSnap = tracker.captureFocusSnapshot();

    assert(entryASnap.target_key !== entryBSnap.target_key, 'fallback cursor jump updates target_key');
    const decision = tracker.verifyDeliveryTarget(entryASnap, entryBSnap);
    assertEq(decision.allowClipboard, true, 'allowClipboard');
    assertEq(decision.allowPaste, false, 'allowPaste false');
    assertEq(decision.reason, 'target_focus_changed', 'reason target_focus_changed');

    unsub();
});

test('window change mid-session downgrades to copy-only with focus_changed', () => {
    const snapA = classifyFocusSignals({
        windowId: 601,
        wmClass: 'TextEditor',
        appId: 'org.gnome.TextEditor',
        hasWaylandImFocus: true,
        focusInstanceId: 1,
        focusGeneration: 1,
    });
    const snapB = classifyFocusSignals({
        windowId: 602,
        wmClass: 'Ptyxis',
        appId: 'org.gnome.Ptyxis',
        hasWaylandImFocus: true,
        focusInstanceId: 2,
        focusGeneration: 2,
    });
    const decision = verifyDeliveryTarget(snapA, snapB);
    assertEq(decision.allowClipboard, true, 'allowClipboard');
    assertEq(decision.allowPaste, false, 'allowPaste');
    assertEq(decision.pasteChord, 'none', 'pasteChord');
    assertEq(decision.reason, 'focus_changed', 'reason');
});

test('password, Qt6 HIDDEN_TEXT, SENSITIVE_DATA, IBus PIN/PRIVATE, Shell PasswordEntry, and sensitive apps hard-cancel', () => {
    const cases = [
        {
            name: 'Wayland PASSWORD purpose',
            sig: {windowId: 701, appId: 'app.inkwisp.QaPassword', hasWaylandImFocus: true, clutterPurpose: CLUTTER_PURPOSE.PASSWORD},
        },
        {
            name: 'Qt6 Wayland NORMAL + HIDDEN_TEXT hint',
            sig: {windowId: 702, appId: 'org.qt.Demo', hasWaylandImFocus: true, clutterPurpose: CLUTTER_PURPOSE.NORMAL, clutterHints: CLUTTER_HINT.HIDDEN_TEXT},
        },
        {
            name: 'Wayland SENSITIVE_DATA hint',
            sig: {windowId: 703, appId: 'org.mozilla.firefox', hasWaylandImFocus: true, clutterPurpose: CLUTTER_PURPOSE.NORMAL, clutterHints: CLUTTER_HINT.SENSITIVE_DATA},
        },
        {
            name: 'IBus PIN purpose',
            sig: {windowId: 704, appId: 'x11.app', hasIBusFocus: true, ibusPurpose: IBUS_PURPOSE.PIN},
        },
        {
            name: 'IBus PRIVATE hint',
            sig: {windowId: 705, appId: 'x11.app', hasIBusFocus: true, ibusPurpose: IBUS_PURPOSE.FREE_FORM, ibusHints: IBUS_HINT.PRIVATE},
        },
        {
            name: 'Shell modal PasswordEntry actor (Polkit/Keyring)',
            sig: {windowId: 706, appId: 'org.gnome.TextEditor', modalActive: true, shellActorSensitive: true},
        },
        {
            name: 'Known sensitive app gcr-prompter',
            sig: {windowId: 707, wmClass: 'gcr-prompter', appId: 'gcr-prompter', hasWaylandImFocus: true},
        },
        {
            name: 'Known sensitive app pinentry-gnome3',
            sig: {windowId: 708, wmClass: 'pinentry-gnome3', appId: '', hasWaylandImFocus: true},
        },
        {
            name: 'Known sensitive app KeePassXC',
            sig: {windowId: 709, wmClass: 'KeePassXC', appId: 'org.keepassxc.KeePassXC', hasWaylandImFocus: true},
        },
    ];

    assert(isKnownSensitiveApp('polkit-gnome-authentication-agent-1', ''), 'polkit sensitive');
    assert(isKnownSensitiveApp('ksshaskpass', ''), 'askpass sensitive');

    for (const c of cases) {
        const snap = classifyFocusSignals(c.sig);
        assertEq(snap.is_sensitive, true, `${c.name}: is_sensitive`);
        assertEq(snap.is_editable, false, `${c.name}: is_editable`);
        assertEq(snap.paste_chord, 'none', `${c.name}: paste_chord`);

        const dec = verifyDeliveryTarget(snap.window_id || 1, snap);
        assertEq(dec.allowClipboard, false, `${c.name}: allowClipboard MUST be false`);
        assertEq(dec.allowPaste, false, `${c.name}: allowPaste MUST be false`);
        assertEq(dec.pasteChord, 'none', `${c.name}: pasteChord`);
        assertEq(dec.reason, 'sensitive_focus', `${c.name}: reason`);
    }

    // Also test Shell St.PasswordEntry / Clutter.Text password_char detection in tracker
    const {state, env} = makeMockEnv();
    const tracker = createFocusTracker(env);
    state.display.focus_window = makeWindow(710, 'TextEditor', 'org.gnome.TextEditor');
    state.modalCount = 1;
    state.stage.key_focus = {
        constructor: {name: 'ClutterText'},
        password_char: 9679, // '●'
        get_parent: () => ({constructor: {name: 'StPasswordEntry'}, get_parent: () => null}),
    };
    const modalPwSnap = tracker.captureFocusSnapshot();
    assertEq(modalPwSnap.is_sensitive, true, 'Shell modal password actor detected');
    const modalDec = tracker.verifyDeliveryTarget(710, modalPwSnap);
    assertEq(modalDec.allowClipboard, false, 'Shell modal password cancels clipboard');
    assertEq(modalDec.allowPaste, false, 'Shell modal password cancels paste');
    assertEq(modalDec.reason, 'sensitive_focus', 'Shell modal password reason');
});

test('screen lock (screenShield or sessionMode) hard-cancels zero clipboard & zero paste', () => {
    const {state, env} = makeMockEnv();
    const tracker = createFocusTracker(env);
    const unsub = tracker.watchFocusChanges(() => {});

    state.display.focus_window = makeWindow(801, 'TextEditor', 'org.gnome.TextEditor');
    state.im.currentFocus = makeImFocus(true);
    const unlockedSnap = tracker.captureFocusSnapshot();
    assertEq(unlockedSnap.is_editable, true, 'unlocked start editable');

    state.screenShield.locked = true;
    state.screenShield.emit('locked-changed');
    const lockedSnap = tracker.captureFocusSnapshot();
    assertEq(lockedSnap.screen_locked, true, 'screen_locked');
    assertEq(lockedSnap.is_editable, false, 'not editable when locked');

    const dec = tracker.verifyDeliveryTarget(unlockedSnap, lockedSnap);
    assertEq(dec.allowClipboard, false, 'zero clipboard on lock');
    assertEq(dec.allowPaste, false, 'zero paste on lock');
    assertEq(dec.pasteChord, 'none', 'pasteChord none');
    assertEq(dec.reason, 'screen_locked', 'reason screen_locked');

    // sessionMode.isLocked / isGreeter also triggers screen_locked
    state.screenShield.locked = false;
    state.sessionMode.isLocked = true;
    const modeLockedSnap = tracker.captureFocusSnapshot();
    assertEq(modeLockedSnap.screen_locked, true, 'sessionMode.isLocked triggers lock');

    unsub();
});

test('non-sensitive Shell modal / Overview does not attribute focus to background window', () => {
    const {state, env} = makeMockEnv();
    const tracker = createFocusTracker(env);
    state.display.focus_window = makeWindow(850, 'TextEditor', 'org.gnome.TextEditor');
    state.im.currentFocus = makeImFocus(true);
    state.overview.visible = true;

    const snap = tracker.captureFocusSnapshot();
    assertEq(snap.window_id, 0, 'background window not attributed during Overview');
    assertEq(snap.is_editable, false, 'not editable during Overview');
    assertEq(snap.editable_confidence, 'none', 'confidence none');
    const dec = tracker.verifyDeliveryTarget(850, snap);
    assertEq(dec.allowClipboard, true, 'allowClipboard');
    assertEq(dec.allowPaste, false, 'allowPaste false');
    assertEq(dec.reason, 'no_focused_window', 'reason no_focused_window');
});

test('XWayland IBus focus-in confirms editable, IBus ready(false) resets stale state, and window switch clears IBus', () => {
    const {state, env} = makeMockEnv();
    const tracker = createFocusTracker(env);
    const unsub = tracker.watchFocusChanges(() => {});

    // XWayland VS Code: Wayland currentFocus is null, IBus emits focus-in.
    state.display.focus_window = makeWindow(901, 'code', 'code', 9001);
    state.im.currentFocus = null;
    state.ibusManager.emit('focus-in');
    state.ibusManager.emit('set-content-type', IBUS_PURPOSE.FREE_FORM, IBUS_HINT.NONE);

    const xwSnap = tracker.captureFocusSnapshot();
    assertEq(xwSnap.is_editable, true, 'IBus XWayland editable');
    assertEq(xwSnap.signal_source, 'ibus_context', 'signal_source ibus_context');
    assertEq(xwSnap.paste_chord, 'ctrl_v', 'paste_chord ctrl_v');

    // IBus daemon drops without focus-out -> ready(false) MUST clear stale editable state!
    state.ibusManager.emit('ready', false);
    const afterDrop = tracker.captureFocusSnapshot();
    assertEq(afterDrop.is_editable, false, 'ready(false) clears stale IBus focus');
    assertEq(afterDrop.editable_confidence, 'ambiguous', 'code without IM is ambiguous');
    assertEq(afterDrop.paste_chord, 'none', 'paste_chord none after IBus drop');

    // Re-focus via IBus on 901, then switch window to non-editable 902 without focus-out.
    state.ibusManager.emit('focus-in');
    assertEq(tracker.captureFocusSnapshot().is_editable, true, 're-focused on 901');
    state.display.focus_window = makeWindow(902, 'QaReadonly', 'app.inkwisp.QaReadonly', 9002);
    state.display.emit('notify::focus-window');
    const win902 = tracker.captureFocusSnapshot();
    assertEq(win902.window_id, 902, 'switched to 902');
    assertEq(win902.is_editable, false, 'stale IBus from 901 must not leak to 902');

    unsub();
});

test('Chromium/Electron without active Wayland IME reports ambiguous and fails closed copy-only', () => {
    assert(isKnownAmbiguousImeApp('chromium', 'chromium'), 'chromium ambiguous IME family');
    assert(isKnownAmbiguousImeApp('Code', 'code'), 'VS Code ambiguous IME family');

    const snap = classifyFocusSignals({
        windowId: 950,
        wmClass: 'chromium',
        appId: 'chromium',
        hasWaylandImFocus: false,
        hasIBusFocus: false,
    });
    assertEq(snap.is_editable, false, 'ambiguous is not editable');
    assertEq(snap.editable_confidence, 'ambiguous', 'confidence ambiguous');
    assertEq(snap.paste_chord, 'none', 'paste_chord none');

    const dec = verifyDeliveryTarget(950, snap);
    assertEq(dec.allowClipboard, true, 'allowClipboard');
    assertEq(dec.allowPaste, false, 'allowPaste false');
    assertEq(dec.pasteChord, 'none', 'pasteChord none');
    assertEq(dec.reason, 'ambiguous_target', 'reason ambiguous_target');
});

test('watchFocusChanges notifies on transitions and cleans up all handlers on disconnect', () => {
    const {state, env} = makeMockEnv();
    const tracker = createFocusTracker(env);
    const events = [];
    const h1 = tracker.watchFocusChanges(s => events.push(s));
    const h2 = tracker.watchFocusChanges(() => {});

    assert(state.display.handlerCount > 0, 'display connected');
    assert(state.im.handlerCount > 0, 'im connected');
    assert(state.ibusManager.handlerCount > 0, 'ibusManager connected');

    state.display.focus_window = makeWindow(1001, 'TextEditor', 'org.gnome.TextEditor');
    state.display.emit('notify::focus-window');
    assertEq(events.length, 1, 'callback fired once');
    assertEq(events[0].window_id, 1001, 'event snapshot has window_id');

    h1();
    assert(state.display.handlerCount > 0, 'still connected while h2 active');
    h2.disconnect();
    assertEq(state.display.handlerCount, 0, 'display disconnected cleanly');
    assertEq(state.stage.handlerCount, 0, 'stage disconnected cleanly');
    assertEq(state.screenShield.handlerCount, 0, 'screenShield disconnected cleanly');
    assertEq(state.sessionMode.handlerCount, 0, 'sessionMode disconnected cleanly');
    assertEq(state.overview.handlerCount, 0, 'overview disconnected cleanly');
    assertEq(state.im.handlerCount, 0, 'im disconnected cleanly');
    assertEq(state.ibusManager.handlerCount, 0, 'ibusManager disconnected cleanly');
});

test('async IBus catch-up and no-op set-content-type do not spuriously invalidate target_key', () => {
    const {state, env} = makeMockEnv();
    const tracker = createFocusTracker(env);
    const unsub = tracker.watchFocusChanges(() => {});

    // Window focuses + Wayland text-input-v3 activates immediately at t=1000ms
    state.nowMs = 1000;
    state.display.focus_window = makeWindow(1101, 'org.gnome.TextEditor', 'org.gnome.TextEditor', 7000);
    state.display.emit('notify::focus-window');
    state.im.currentFocus = makeImFocus(true);
    state.im.content_purpose = CLUTTER_PURPOSE.NORMAL;
    state.im.content_hints = CLUTTER_HINT.NONE;
    state.ibusManager.emit('set-content-type', IBUS_PURPOSE.FREE_FORM, IBUS_HINT.NONE);

    // User presses dictation hotkey at t=1005ms BEFORE async IBus focus-in arrives at t=1012ms
    state.nowMs = 1005;
    const startSnap = tracker.captureFocusSnapshot();
    assertEq(startSnap.is_editable, true, 'start editable');

    state.nowMs = 1012;
    state.ibusManager.emit('focus-in');
    // Repeated no-op set-content-type with identical purpose & hints
    state.ibusManager.emit('set-content-type', IBUS_PURPOSE.FREE_FORM, IBUS_HINT.NONE);

    const deliverySnap = tracker.captureFocusSnapshot();
    assertEq(deliverySnap.target_key, startSnap.target_key, 'target_key stays stable on initial async IBus catch-up and no-op content-type');
    const dec = tracker.verifyDeliveryTarget(startSnap, deliverySnap);
    assertEq(dec.allowPaste, true, 'paste remains allowed');
    assertEq(dec.pasteChord, 'ctrl_v', 'pasteChord ctrl_v');

    // Genuine same-window focus-out -> focus-in right afterwards STILL invalidates target_key!
    state.nowMs = 1050;
    state.ibusManager.emit('focus-out');
    state.ibusManager.emit('focus-in');
    const switchedSnap = tracker.captureFocusSnapshot();
    assert(switchedSnap.target_key !== startSnap.target_key, 'genuine focus-out -> focus-in invalidates target_key');
    const decSwitched = tracker.verifyDeliveryTarget(startSnap, switchedSnap);
    assertEq(decSwitched.allowPaste, false, 'paste denied after control switch');
    assertEq(decSwitched.reason, 'target_focus_changed', 'reason target_focus_changed');

    unsub();
});

test('terminal app GUI child controls with explicit non-terminal purpose or hints select Ctrl+V while preserving normal terminal Ctrl+Shift+V', () => {
    // Normal Vte.Terminal pane inside Ptyxis -> Ctrl+Shift+V
    const vtePane = classifyFocusSignals({
        windowId: 1201,
        wmClass: 'Ptyxis',
        appId: 'org.gnome.Ptyxis',
        hasWaylandImFocus: true,
        clutterPurpose: CLUTTER_PURPOSE.TERMINAL,
        clutterHints: CLUTTER_HINT.NONE,
        focusInstanceId: 1,
        focusGeneration: 1,
    });
    assertEq(vtePane.is_terminal, true, 'Vte.Terminal pane stays terminal');
    assertEq(vtePane.paste_chord, 'ctrl_shift_v', 'Vte.Terminal pane uses ctrl_shift_v');

    // Non-VTE terminal reporting NORMAL/NONE inside known terminal app -> preserved Ctrl+Shift+V
    const plainTerm = classifyFocusSignals({
        windowId: 1202,
        wmClass: 'Alacritty',
        appId: 'Alacritty',
        hasWaylandImFocus: true,
        clutterPurpose: CLUTTER_PURPOSE.NORMAL,
        clutterHints: CLUTTER_HINT.NONE,
        focusInstanceId: 1,
        focusGeneration: 1,
    });
    assertEq(plainTerm.is_terminal, true, 'plain terminal stays terminal');
    assertEq(plainTerm.paste_chord, 'ctrl_shift_v', 'plain terminal preserves ctrl_shift_v');

    // GUI child control inside Ptyxis with explicit non-terminal purpose (e.g. URL/NUMBER/DIGITS) -> Ctrl+V
    const urlChild = classifyFocusSignals({
        windowId: 1201,
        wmClass: 'Ptyxis',
        appId: 'org.gnome.Ptyxis',
        hasWaylandImFocus: true,
        clutterPurpose: CLUTTER_PURPOSE.URL,
        clutterHints: CLUTTER_HINT.NONE,
        focusInstanceId: 1,
        focusGeneration: 2,
    });
    assertEq(urlChild.is_editable, true, 'URL child editable');
    assertEq(urlChild.is_terminal, false, 'URL child overrides terminal flag');
    assertEq(urlChild.paste_chord, 'ctrl_v', 'URL child selects ctrl_v');
    const decUrl = verifyDeliveryTarget(urlChild, urlChild);
    assertEq(decUrl.allowPaste, true, 'URL child allows paste');
    assertEq(decUrl.pasteChord, 'ctrl_v', 'URL child decision ctrl_v');

    // GUI child control inside Ptyxis with SPELLCHECK/COMPLETION hint (e.g. search/filter input) -> Ctrl+V
    const searchHintChild = classifyFocusSignals({
        windowId: 1201,
        wmClass: 'Ptyxis',
        appId: 'org.gnome.Ptyxis',
        hasWaylandImFocus: true,
        clutterPurpose: CLUTTER_PURPOSE.NORMAL,
        clutterHints: CLUTTER_HINT.SPELLCHECK,
        focusInstanceId: 1,
        focusGeneration: 3,
    });
    assertEq(searchHintChild.is_editable, true, 'spellcheck child editable');
    assertEq(searchHintChild.is_terminal, false, 'spellcheck child overrides terminal flag');
    assertEq(searchHintChild.paste_chord, 'ctrl_v', 'spellcheck child selects ctrl_v');

    // Same-window transition from Vte.Terminal pane to GUI child control still fails closed to copy-only
    const decSwitch = verifyDeliveryTarget(vtePane, urlChild);
    assertEq(decSwitch.allowClipboard, true, 'same-window pane->child still allows clipboard');
    assertEq(decSwitch.allowPaste, false, 'same-window pane->child denies paste');
    assertEq(decSwitch.reason, 'target_focus_changed', 'reason target_focus_changed');

    // IBus explicit GUI purpose inside terminal app also selects Ctrl+V
    const ibusNumChild = classifyFocusSignals({
        windowId: 1203,
        wmClass: 'Ptyxis',
        appId: 'org.gnome.Ptyxis',
        hasIBusFocus: true,
        ibusPurpose: IBUS_PURPOSE.NUMBER,
        ibusHints: IBUS_HINT.NONE,
        focusGeneration: 1,
    });
    assertEq(ibusNumChild.is_terminal, false, 'IBus NUMBER child overrides terminal flag');
    assertEq(ibusNumChild.paste_chord, 'ctrl_v', 'IBus NUMBER child selects ctrl_v');
});

test('transient popup focus-steal (e.g. wl-paste) preserves password sensitivity during brief async text-input re-enable gap', () => {
    const {state, env} = makeMockEnv();
    const tracker = createFocusTracker(env);
    const unsub = tracker.watchFocusChanges(() => {});

    // 1. Password window focused with Wayland PASSWORD purpose
    state.nowMs = 2000;
    state.display.focus_window = makeWindow(1301, 'app.inkwisp.QaPassword', 'app.inkwisp.QaPassword', 8000);
    state.im.currentFocus = makeImFocus(true);
    state.im.content_purpose = CLUTTER_PURPOSE.PASSWORD;
    state.im.content_hints = CLUTTER_HINT.NONE;
    const snapPw = tracker.captureFocusSnapshot();
    assertEq(snapPw.is_sensitive, true, 'initial password snapshot sensitive');

    // 2. Transient wl-paste window steals focus briefly, then returns focus to same window_id
    //    5ms before GTK4 re-commits zwp_text_input_v3.enable()
    state.nowMs = 2020;
    state.im.currentFocus = null;
    state.display.focus_window = makeWindow(1399, 'wl-paste', 'wl-paste', 8099);
    state.display.emit('notify::focus-window');

    state.nowMs = 2045;
    state.display.focus_window = makeWindow(1301, 'app.inkwisp.QaPassword', 'app.inkwisp.QaPassword', 8000);
    state.display.emit('notify::focus-window');
    // currentFocus is STILL null during the 5-20ms async GTK4 re-enable window
    const snapGap = tracker.captureFocusSnapshot();
    assertEq(snapGap.is_sensitive, true, 'password stays sensitive during transient 250ms re-enable gap');
    const decGap = tracker.verifyDeliveryTarget(1301, snapGap);
    assertEq(decGap.allowClipboard, false, 'hard-cancels clipboard during transient gap');
    assertEq(decGap.allowPaste, false, 'hard-cancels paste during transient gap');
    assertEq(decGap.reason, 'sensitive_focus', 'reason sensitive_focus');

    // 3. Once the same window focuses a confirmed non-sensitive editable entry, grace clears immediately
    state.nowMs = 2060;
    state.im.currentFocus = makeImFocus(true);
    state.im.content_purpose = CLUTTER_PURPOSE.NORMAL;
    state.im.content_hints = CLUTTER_HINT.NONE;
    const snapNormal = tracker.captureFocusSnapshot();
    assertEq(snapNormal.is_sensitive, false, 'non-sensitive editable clears grace immediately');
    assertEq(snapNormal.is_editable, true, 'non-sensitive editable confirmed');

    // 4. Grace also expires cleanly after >250ms if window moves to a non-editable control
    state.nowMs = 3000;
    state.im.currentFocus = makeImFocus(true);
    state.im.content_purpose = CLUTTER_PURPOSE.PASSWORD;
    tracker.captureFocusSnapshot();
    state.nowMs = 3300;
    state.im.currentFocus = null;
    const snapExpired = tracker.captureFocusSnapshot();
    assertEq(snapExpired.is_sensitive, false, 'grace expires cleanly after 250ms');
    assertEq(snapExpired.is_editable, false, 'still fails closed non-editable');

    unsub();
});

print(`\nfocus.js unit test summary: ${passed} passed, ${failed} failed`);
if (failed > 0)
    imports.system.exit(1);
