/**
 * Inkwisp GNOME Shell Wayland Focus & Editable-Target Classifier
 *
 * Privacy & Safety Invariants:
 * - Zero text, surrounding-text, widget-name, or window-title inspection.
 * - Zero AT-SPI tree enumeration and zero gsettings/accessibility mutations.
 * - Zero keystroke observation and zero synthetic typing/pasting.
 * - Fail-closed: never classifies a window as editable from window identity alone;
 *   requires an active Wayland `zwp_text_input_v3` (`Main.inputMethod.currentFocus`)
 *   or same-window IBus input-context signal (`IBusManager` `focus-in`).
 * - Lock screen or sensitive/password focus -> hard cancel (allowClipboard=false, allowPaste=false).
 * - Non-editable, ambiguous, missing, or changed target (including same-window control
 *   switches tracked via `target_key`) -> copy-only (allowClipboard=true, allowPaste=false,
 *   pasteChord='none').
 */

// Numeric constants mirror Clutter-51.gir and IBus-1.0.gir so pure classification
// remains testable in standalone GJS without loading compositor typelibs.
export const CLUTTER_PURPOSE = Object.freeze({
    NORMAL: 0,
    ALPHA: 1,
    DIGITS: 2,
    NUMBER: 3,
    PHONE: 4,
    URL: 5,
    EMAIL: 6,
    NAME: 7,
    PASSWORD: 8,
    DATE: 9,
    TIME: 10,
    DATETIME: 11,
    TERMINAL: 12,
});

export const CLUTTER_HINT = Object.freeze({
    NONE: 0,
    COMPLETION: 1,
    SPELLCHECK: 2,
    AUTO_CAPITALIZATION: 4,
    LOWERCASE: 8,
    UPPERCASE: 16,
    TITLECASE: 32,
    HIDDEN_TEXT: 64,
    SENSITIVE_DATA: 128,
    LATIN: 256,
});

export const IBUS_PURPOSE = Object.freeze({
    FREE_FORM: 0,
    ALPHA: 1,
    DIGITS: 2,
    NUMBER: 3,
    PHONE: 4,
    URL: 5,
    EMAIL: 6,
    NAME: 7,
    PASSWORD: 8,
    PIN: 9,
    TERMINAL: 10,
    DATE: 11,
    TIME: 12,
    DATETIME: 13,
});

export const IBUS_HINT = Object.freeze({
    NONE: 0,
    SPELLCHECK: 1,
    NO_SPELLCHECK: 2,
    WORD_COMPLETION: 4,
    LOWERCASE: 8,
    UPPERCASE_CHARS: 16,
    UPPERCASE_WORDS: 32,
    UPPERCASE_SENTENCES: 64,
    INHIBIT_OSK: 128,
    VERTICAL_WRITING: 256,
    EMOJI: 512,
    NO_EMOJI: 1024,
    PRIVATE: 2048,
    HIDDEN_TEXT: 4096,
});

// Explicit non-terminal GUI input purposes/hints that distinguish GUI child controls
// (e.g. URL/numeric/dialog/spellchecked search entries) inside a terminal window from
// the terminal viewport itself without AT-SPI or content inspection.
const EXPLICIT_GUI_CLUTTER_PURPOSES = new Set([
    CLUTTER_PURPOSE.ALPHA,
    CLUTTER_PURPOSE.DIGITS,
    CLUTTER_PURPOSE.NUMBER,
    CLUTTER_PURPOSE.PHONE,
    CLUTTER_PURPOSE.URL,
    CLUTTER_PURPOSE.EMAIL,
    CLUTTER_PURPOSE.NAME,
    CLUTTER_PURPOSE.DATE,
    CLUTTER_PURPOSE.TIME,
    CLUTTER_PURPOSE.DATETIME,
]);

const EXPLICIT_GUI_CLUTTER_HINTS =
    CLUTTER_HINT.COMPLETION |
    CLUTTER_HINT.SPELLCHECK |
    CLUTTER_HINT.AUTO_CAPITALIZATION;

const EXPLICIT_GUI_IBUS_PURPOSES = new Set([
    IBUS_PURPOSE.ALPHA,
    IBUS_PURPOSE.DIGITS,
    IBUS_PURPOSE.NUMBER,
    IBUS_PURPOSE.PHONE,
    IBUS_PURPOSE.URL,
    IBUS_PURPOSE.EMAIL,
    IBUS_PURPOSE.NAME,
    IBUS_PURPOSE.DATE,
    IBUS_PURPOSE.TIME,
    IBUS_PURPOSE.DATETIME,
]);

const EXPLICIT_GUI_IBUS_HINTS =
    IBUS_HINT.SPELLCHECK |
    IBUS_HINT.WORD_COMPLETION |
    IBUS_HINT.UPPERCASE_SENTENCES;

const TERMINAL_APP_IDS = new Set([
    'org.gnome.ptyxis',
    'ptyxis',
    'org.gnome.console',
    'kgx',
    'org.gnome.terminal',
    'gnome-terminal',
    'gnome-terminal-server',
    'kitty',
    'alacritty',
    'foot',
    'footclient',
    'com.mitchellh.ghostty',
    'ghostty',
    'org.wezfurlong.wezterm',
    'wezterm',
    'wezterm-gui',
    'org.kde.konsole',
    'konsole',
    'com.gexperts.tilix',
    'tilix',
    'io.elementary.terminal',
    'xfce4-terminal',
    'terminator',
    'com.raggesilver.blackbox',
    'blackbox',
    'rio',
    'dev.warp.warp',
    'warp',
    'xterm',
    'urxvt',
    'st',
]);

const SENSITIVE_APP_IDS = new Set([
    'gcr-prompter',
    'polkit-gnome-authentication-agent-1',
    'org.gnome.polkit',
    'org.gnome.keyring',
    'org.gnome.seahorse.application',
    'seahorse',
    'org.gnome.shell.portalhelper',
    'pinentry',
    'pinentry-gnome3',
    'pinentry-gtk-2',
    'pinentry-gtk',
    'pinentry-qt',
    'pinentry-curses',
    'ssh-askpass',
    'ksshaskpass',
    'org.keepassxc.keepassxc',
    'keepassxc',
    '1password',
    'com.1password.1password',
    'bitwarden',
    'com.bitwarden.desktop',
]);

// App families that on Wayland may run without text-input-v3/IBus enabled unless
// explicitly configured (e.g. Chromium/Electron without --enable-wayland-ime).
// Still fail-closed (is_editable=false, copy-only), but reported as 'ambiguous'.
const AMBIGUOUS_IME_APP_IDS = new Set([
    'chromium',
    'chromium-browser',
    'google-chrome',
    'brave-browser',
    'microsoft-edge',
    'vivaldi-stable',
    'code',
    'code-oss',
    'codium',
    'vscodium',
    'cursor',
    'windsurf',
    'electron',
    'slack',
    'discord',
    'obsidian',
]);

const SENSITIVE_ACTOR_HINTS = [
    'passwordentry',
    'authprompt',
    'unlockdialog',
    'polkit',
    'keyring',
];

const CURSOR_MOVE_FALLBACK_THRESHOLD_PX = 16;
const TRANSIENT_SENSITIVE_REFOCUS_GRACE_MS = 250;

function normalizeAppToken(value) {
    if (typeof value !== 'string')
        return '';
    let token = value.trim().toLowerCase();
    if (token.endsWith('.desktop'))
        token = token.slice(0, -8);
    return token;
}

export function isKnownTerminalApp(wmClass, appId) {
    const tokens = [normalizeAppToken(appId), normalizeAppToken(wmClass)].filter(Boolean);
    for (const token of tokens) {
        if (TERMINAL_APP_IDS.has(token))
            return true;
    }
    return false;
}

export function isKnownSensitiveApp(wmClass, appId) {
    const tokens = [normalizeAppToken(appId), normalizeAppToken(wmClass)].filter(Boolean);
    for (const token of tokens) {
        if (SENSITIVE_APP_IDS.has(token))
            return true;
        if (token.startsWith('pinentry') || token.includes('askpass') || token.includes('polkit'))
            return true;
    }
    return false;
}

export function isKnownAmbiguousImeApp(wmClass, appId) {
    const tokens = [normalizeAppToken(appId), normalizeAppToken(wmClass)].filter(Boolean);
    for (const token of tokens) {
        if (AMBIGUOUS_IME_APP_IDS.has(token))
            return true;
    }
    return false;
}

export function isSensitiveClutterInput(purpose, hints) {
    const p = Number.isInteger(purpose) ? purpose : -1;
    const h = Number.isInteger(hints) ? hints : 0;
    if (p === CLUTTER_PURPOSE.PASSWORD)
        return true;
    if ((h & CLUTTER_HINT.SENSITIVE_DATA) !== 0)
        return true;
    if ((h & CLUTTER_HINT.HIDDEN_TEXT) !== 0)
        return true;
    return false;
}

export function isSensitiveIBusInput(purpose, hints) {
    const p = Number.isInteger(purpose) ? purpose : -1;
    const h = Number.isInteger(hints) ? hints : 0;
    if (p === IBUS_PURPOSE.PASSWORD || p === IBUS_PURPOSE.PIN)
        return true;
    if ((h & IBUS_HINT.PRIVATE) !== 0)
        return true;
    if ((h & IBUS_HINT.HIDDEN_TEXT) !== 0)
        return true;
    return false;
}

export function isExplicitGuiClutterInput(purpose, hints) {
    const p = Number.isInteger(purpose) ? purpose : -1;
    const h = Number.isInteger(hints) ? hints : 0;
    if (p === CLUTTER_PURPOSE.TERMINAL)
        return false;
    if (EXPLICIT_GUI_CLUTTER_PURPOSES.has(p))
        return true;
    return (h & EXPLICIT_GUI_CLUTTER_HINTS) !== 0;
}

export function isExplicitGuiIBusInput(purpose, hints) {
    const p = Number.isInteger(purpose) ? purpose : -1;
    const h = Number.isInteger(hints) ? hints : 0;
    if (p === IBUS_PURPOSE.TERMINAL)
        return false;
    if (EXPLICIT_GUI_IBUS_PURPOSES.has(p))
        return true;
    return (h & EXPLICIT_GUI_IBUS_HINTS) !== 0;
}

function isSensitiveShellActor(actor) {
    let cur = actor;
    for (let depth = 0; cur && depth < 5; depth++) {
        const typeName = String(cur.constructor?.$gtype?.name ?? cur.constructor?.name ?? '').toLowerCase();
        for (const hint of SENSITIVE_ACTOR_HINTS) {
            if (typeName.includes(hint))
                return true;
        }

        // Clutter.Text masked password entry check (zero text read)
        const pwChar = cur.password_char ?? cur.passwordChar ?? 0;
        if (typeof pwChar === 'number' && pwChar !== 0)
            return true;
        if (typeof pwChar === 'string' && pwChar.length > 0 && pwChar.charCodeAt(0) !== 0)
            return true;

        const actorPurpose = cur.input_purpose ?? cur.inputPurpose;
        const actorHints = cur.input_hints ?? cur.inputHints;
        if (isSensitiveClutterInput(actorPurpose, actorHints))
            return true;

        cur = typeof cur.get_parent === 'function' ? cur.get_parent() : (cur.parent ?? null);
    }
    return false;
}

/**
 * Pure deterministic classifier turning raw GNOME Shell / InputMethod / IBus signals
 * into a canonical FocusSnapshot.
 *
 * @param {object} signals
 * @returns {object} FocusSnapshot
 */
export function classifyFocusSignals(signals = {}) {
    const screenLocked = Boolean(signals.screenLocked);
    const modalActive = Boolean(signals.modalActive);
    const shellActorSensitive = Boolean(signals.shellActorSensitive);

    const rawWindowId = Number.isFinite(signals.windowId) && signals.windowId > 0
        ? Math.trunc(signals.windowId)
        : 0;
    const rawPid = Number.isFinite(signals.pid) && signals.pid > 0
        ? Math.trunc(signals.pid)
        : 0;
    const rawWmClass = typeof signals.wmClass === 'string' ? signals.wmClass.trim() : '';
    const rawAppId = typeof signals.appId === 'string' ? signals.appId.trim() : '';

    const hasWaylandImFocus = Boolean(signals.hasWaylandImFocus);
    const clutterPurpose = Number.isInteger(signals.clutterPurpose) ? signals.clutterPurpose : null;
    const clutterHints = Number.isInteger(signals.clutterHints) ? signals.clutterHints : 0;

    const hasIBusFocus = Boolean(signals.hasIBusFocus);
    const ibusPurpose = Number.isInteger(signals.ibusPurpose) ? signals.ibusPurpose : null;
    const ibusHints = Number.isInteger(signals.ibusHints) ? signals.ibusHints : 0;

    const focusInstanceId = Number.isInteger(signals.focusInstanceId) ? signals.focusInstanceId : 0;
    const focusGeneration = Number.isInteger(signals.focusGeneration) ? signals.focusGeneration : 0;

    const inputSensitive =
        (hasWaylandImFocus && isSensitiveClutterInput(clutterPurpose, clutterHints)) ||
        (hasIBusFocus && isSensitiveIBusInput(ibusPurpose, ibusHints));
    const appSensitive = !modalActive && rawWindowId > 0 && isKnownSensitiveApp(rawWmClass, rawAppId);
    const isSensitive = shellActorSensitive || inputSensitive || appSensitive;

    if (screenLocked) {
        return {
            window_id: 0,
            wm_class: '',
            app_id: '',
            pid: 0,
            is_terminal: false,
            is_editable: false,
            editable_confidence: 'non_editable',
            paste_chord: 'none',
            screen_locked: true,
            is_sensitive: isSensitive,
            target_key: '',
            signal_source: 'none',
        };
    }

    if (isSensitive) {
        return {
            window_id: modalActive ? 0 : rawWindowId,
            wm_class: modalActive ? '' : rawWmClass,
            app_id: modalActive ? '' : rawAppId,
            pid: modalActive ? 0 : rawPid,
            is_terminal: false,
            is_editable: false,
            editable_confidence: 'non_editable',
            paste_chord: 'none',
            screen_locked: false,
            is_sensitive: true,
            target_key: '',
            signal_source: 'none',
        };
    }

    // When a GNOME Shell modal (Overview, Run dialog, system dialog) owns focus,
    // never attribute focus to the background application window.
    if (modalActive || rawWindowId === 0) {
        return {
            window_id: 0,
            wm_class: '',
            app_id: '',
            pid: 0,
            is_terminal: false,
            is_editable: false,
            editable_confidence: 'none',
            paste_chord: 'none',
            screen_locked: false,
            is_sensitive: false,
            target_key: '',
            signal_source: 'none',
        };
    }

    const terminalByPurpose =
        (hasWaylandImFocus && clutterPurpose === CLUTTER_PURPOSE.TERMINAL) ||
        (hasIBusFocus && ibusPurpose === IBUS_PURPOSE.TERMINAL);
    const guiChildControlOverride = !terminalByPurpose && (
        (hasWaylandImFocus && isExplicitGuiClutterInput(clutterPurpose, clutterHints)) ||
        (hasIBusFocus && isExplicitGuiIBusInput(ibusPurpose, ibusHints))
    );
    const terminalByApp = isKnownTerminalApp(rawWmClass, rawAppId);
    const isTerminal = terminalByPurpose || (terminalByApp && !guiChildControlOverride);

    let signalSource = 'none';
    if (hasWaylandImFocus)
        signalSource = 'wayland_text_input';
    else if (hasIBusFocus)
        signalSource = 'ibus_context';

    if (signalSource !== 'none') {
        const effectivePurpose = signalSource === 'wayland_text_input'
            ? (clutterPurpose ?? CLUTTER_PURPOSE.NORMAL)
            : (ibusPurpose ?? IBUS_PURPOSE.FREE_FORM);
        const pasteChord = isTerminal ? 'ctrl_shift_v' : 'ctrl_v';
        const targetKey = `w:${rawWindowId}|f:${focusInstanceId}|g:${focusGeneration}|s:${signalSource}|p:${effectivePurpose}|t:${isTerminal ? 1 : 0}`;
        return {
            window_id: rawWindowId,
            wm_class: rawWmClass,
            app_id: rawAppId,
            pid: rawPid,
            is_terminal: isTerminal,
            is_editable: true,
            editable_confidence: 'confirmed',
            paste_chord: pasteChord,
            screen_locked: false,
            is_sensitive: false,
            target_key: targetKey,
            signal_source: signalSource,
        };
    }

    // Fail closed: no active Wayland text-input or IBus focus signal.
    const confidence = isKnownAmbiguousImeApp(rawWmClass, rawAppId)
        ? 'ambiguous'
        : 'non_editable';
    return {
        window_id: rawWindowId,
        wm_class: rawWmClass,
        app_id: rawAppId,
        pid: rawPid,
        is_terminal: isTerminal,
        is_editable: false,
        editable_confidence: confidence,
        paste_chord: 'none',
        screen_locked: false,
        is_sensitive: false,
        target_key: '',
        signal_source: 'none',
    };
}

/**
 * Verify whether clipboard write and/or automatic paste are permitted right before delivery.
 *
 * @param {object|number|null|undefined} expectedSnapshotOrWindowId
 * @param {object|null|undefined} currentSnapshot
 * @returns {{ allowClipboard: boolean, allowPaste: boolean, pasteChord: 'ctrl_shift_v'|'ctrl_v'|'none', reason: string|null }}
 */
export function verifyDeliveryTarget(expectedSnapshotOrWindowId, currentSnapshot) {
    const current = currentSnapshot ?? captureFocusSnapshot();

    const expectedObj = (expectedSnapshotOrWindowId !== null && typeof expectedSnapshotOrWindowId === 'object')
        ? expectedSnapshotOrWindowId
        : null;
    const expectedWindowId = expectedObj
        ? (Number.isFinite(expectedObj.window_id) ? Math.trunc(expectedObj.window_id) : 0)
        : (Number.isFinite(expectedSnapshotOrWindowId) ? Math.trunc(expectedSnapshotOrWindowId) : 0);

    // 1. Hard cancel on lock screen (either captured at start or currently locked).
    if (Boolean(current?.screen_locked) || Boolean(expectedObj?.screen_locked)) {
        return {
            allowClipboard: false,
            allowPaste: false,
            pasteChord: 'none',
            reason: 'screen_locked',
        };
    }

    // 2. Hard cancel on password/auth/sensitive target (either start or current).
    if (Boolean(current?.is_sensitive) || Boolean(expectedObj?.is_sensitive)) {
        return {
            allowClipboard: false,
            allowPaste: false,
            pasteChord: 'none',
            reason: 'sensitive_focus',
        };
    }

    // Below this line, transcript is valid and unlocked/non-sensitive -> always allow clipboard.
    const currentWindowId = Number.isFinite(current?.window_id) ? Math.trunc(current.window_id) : 0;

    // 3. Require a focused window and exact match with the original target window.
    if (currentWindowId <= 0) {
        return {
            allowClipboard: true,
            allowPaste: false,
            pasteChord: 'none',
            reason: 'no_focused_window',
        };
    }

    if (expectedWindowId <= 0 || expectedWindowId !== currentWindowId) {
        return {
            allowClipboard: true,
            allowPaste: false,
            pasteChord: 'none',
            reason: 'focus_changed',
        };
    }

    // 4. Require confirmed editable control on BOTH expected (if snapshot provided) and current.
    if (expectedObj) {
        if (!expectedObj.is_editable || expectedObj.editable_confidence !== 'confirmed') {
            return {
                allowClipboard: true,
                allowPaste: false,
                pasteChord: 'none',
                reason: expectedObj.editable_confidence === 'ambiguous'
                    ? 'ambiguous_target'
                    : 'not_editable',
            };
        }
    }

    if (!current.is_editable || current.editable_confidence !== 'confirmed') {
        return {
            allowClipboard: true,
            allowPaste: false,
            pasteChord: 'none',
            reason: current.editable_confidence === 'ambiguous'
                ? 'ambiguous_target'
                : 'not_editable',
        };
    }

    // 5. Same window alone is insufficient: original target control fingerprint must match.
    if (expectedObj) {
        const expectedKey = typeof expectedObj.target_key === 'string' ? expectedObj.target_key : '';
        const currentKey = typeof current.target_key === 'string' ? current.target_key : '';
        if (!expectedKey || !currentKey || expectedKey !== currentKey) {
            return {
                allowClipboard: true,
                allowPaste: false,
                pasteChord: 'none',
                reason: 'target_focus_changed',
            };
        }
    }

    const pasteChord = current.paste_chord === 'ctrl_shift_v' || current.is_terminal
        ? 'ctrl_shift_v'
        : 'ctrl_v';

    return {
        allowClipboard: true,
        allowPaste: true,
        pasteChord,
        reason: null,
    };
}

/**
 * Create a self-contained focus tracker bound to a GNOME Shell runtime (or mock env for tests).
 */
export function createFocusTracker(env) {
    const focusObjectIds = new WeakMap();
    let nextFocusObjectId = 1;
    let focusGeneration = 1;

    let ibusFocused = false;
    let ibusFocusWindowId = 0;
    let ibusPurpose = null;
    let ibusHints = 0;
    let ibusReady = false;
    let ibusHadFocusOutOnWindow = false;
    let lastWindowFocusMs = 0;
    let lastClutterPurpose = null;
    let lastClutterHints = null;
    let lastPanelState = null;
    let lastCursorRect = null;
    let lastObservedFocusObj = null;
    let lastSensitiveWindowId = 0;
    let lastSensitiveWindowMs = 0;

    const nowMs = () => (typeof env?.nowMs === 'function' ? env.nowMs() : Date.now());

    const listeners = new Set();
    let connected = false;
    const signalCleanups = [];

    function getFocusObjectId(focusObj) {
        if (!focusObj || (typeof focusObj !== 'object' && typeof focusObj !== 'function'))
            return 0;
        let id = focusObjectIds.get(focusObj);
        if (!id) {
            id = nextFocusObjectId++;
            focusObjectIds.set(focusObj, id);
        }
        return id;
    }

    function readFocusedWindow() {
        const display = env?.getDisplay?.() ?? null;
        const win = display?.get_focus_window?.() ?? display?.focus_window ?? null;
        if (!win)
            return {windowId: 0, pid: 0, wmClass: '', appId: ''};

        const windowId = typeof win.get_id === 'function' ? win.get_id() : (win.id ?? 0);
        const pid = typeof win.get_pid === 'function' ? win.get_pid() : (win.pid ?? 0);
        const wmClass = typeof win.get_wm_class === 'function'
            ? (win.get_wm_class() ?? '')
            : (win.wm_class ?? '');

        let appId = '';
        if (typeof win.get_gtk_application_id === 'function')
            appId = win.get_gtk_application_id() ?? '';
        if (!appId && typeof win.get_sandboxed_app_id === 'function')
            appId = win.get_sandboxed_app_id() ?? '';
        if (!appId) {
            const tracker = env?.getWindowTracker?.() ?? null;
            const app = tracker?.get_window_app?.(win) ?? null;
            if (app && typeof app.get_id === 'function')
                appId = app.get_id() ?? '';
        }
        if (!appId && typeof win.app_id === 'string')
            appId = win.app_id;

        return {windowId, pid, wmClass, appId};
    }

    function isLockedNow() {
        const shield = env?.getScreenShield?.() ?? null;
        const sessionMode = env?.getSessionMode?.() ?? null;
        if (shield?.locked === true)
            return true;
        if (sessionMode?.isLocked === true || sessionMode?.isGreeter === true)
            return true;
        const modeName = sessionMode?.currentMode;
        if (modeName === 'lock-screen' || modeName === 'unlock-dialog' || modeName === 'gdm')
            return true;
        return false;
    }

    function isModalActiveNow() {
        const modalCount = env?.getModalCount?.() ?? 0;
        const overviewVisible = Boolean(env?.getOverviewVisible?.());
        return modalCount > 0 || overviewVisible;
    }

    function resetIBusState() {
        ibusFocused = false;
        ibusFocusWindowId = 0;
        ibusPurpose = null;
        ibusHints = 0;
    }

    function captureSnapshot() {
        const im = env?.getInputMethod?.() ?? null;
        const curFocusObj = im?.currentFocus ?? null;
        if (curFocusObj !== lastObservedFocusObj) {
            lastObservedFocusObj = curFocusObj;
            focusGeneration += 1;
            if (!curFocusObj)
                lastCursorRect = null;
        }

        const hasWaylandImFocus = curFocusObj !== null &&
            (typeof curFocusObj.is_focused !== 'function' || Boolean(curFocusObj.is_focused()));
        const clutterPurpose = hasWaylandImFocus
            ? (im?.content_purpose ?? im?.contentPurpose ?? CLUTTER_PURPOSE.NORMAL)
            : null;
        const clutterHints = hasWaylandImFocus
            ? (im?.content_hints ?? im?.contentHints ?? 0)
            : 0;

        const winInfo = readFocusedWindow();
        const stage = env?.getStage?.() ?? null;
        const keyFocus = stage?.get_key_focus?.() ?? stage?.key_focus ?? null;

        // Guard: IBus focus only applies to the same window it was reported on.
        const validIBusFocus = ibusFocused && winInfo.windowId > 0 && ibusFocusWindowId === winInfo.windowId;

        const now = nowMs();
        const directInputSensitive =
            (hasWaylandImFocus && isSensitiveClutterInput(clutterPurpose, clutterHints)) ||
            (validIBusFocus && isSensitiveIBusInput(ibusPurpose, ibusHints));
        if (directInputSensitive && winInfo.windowId > 0) {
            lastSensitiveWindowId = winInfo.windowId;
            lastSensitiveWindowMs = now;
        } else if ((hasWaylandImFocus || validIBusFocus) && winInfo.windowId === lastSensitiveWindowId) {
            // Same window now confirmed focused on a non-sensitive editable control.
            lastSensitiveWindowId = 0;
            lastSensitiveWindowMs = 0;
        }

        // Fail-safe: if a transient popup (e.g. wl-paste or popover) briefly stole
        // focus from a password field and returned to the same window_id before the
        // client's async zwp_text_input_v3 re-enable commit arrives, stay sensitive.
        const transientSensitiveRefocus =
            !hasWaylandImFocus &&
            !validIBusFocus &&
            winInfo.windowId > 0 &&
            winInfo.windowId === lastSensitiveWindowId &&
            (now - lastSensitiveWindowMs) <= TRANSIENT_SENSITIVE_REFOCUS_GRACE_MS;

        return classifyFocusSignals({
            screenLocked: isLockedNow(),
            modalActive: isModalActiveNow(),
            shellActorSensitive: isSensitiveShellActor(keyFocus) || transientSensitiveRefocus,
            windowId: winInfo.windowId,
            pid: winInfo.pid,
            wmClass: winInfo.wmClass,
            appId: winInfo.appId,
            hasWaylandImFocus,
            clutterPurpose,
            clutterHints,
            hasIBusFocus: validIBusFocus,
            ibusPurpose: validIBusFocus ? ibusPurpose : null,
            ibusHints: validIBusFocus ? ibusHints : 0,
            focusInstanceId: hasWaylandImFocus ? getFocusObjectId(curFocusObj) : 0,
            focusGeneration,
        });
    }

    function emitChange() {
        if (listeners.size === 0)
            return;
        const snap = captureSnapshot();
        for (const cb of [...listeners]) {
            try {
                cb(snap);
            } catch (e) {
                logError(e, 'inkwisp focus watcher callback error');
            }
        }
    }

    function connectSignal(obj, signalName, handler) {
        if (!obj || typeof obj.connect !== 'function')
            return;
        try {
            const id = obj.connect(signalName, handler);
            signalCleanups.push(() => {
                try {
                    if (typeof obj.disconnect === 'function')
                        obj.disconnect(id);
                } catch {
                    // Object may already be disposed on Shell teardown.
                }
            });
        } catch {
            // Signal not available on this object/version; fail safely.
        }
    }

    function ensureConnected() {
        if (connected)
            return;
        connected = true;

        const display = env?.getDisplay?.() ?? null;
        const stage = env?.getStage?.() ?? null;
        const screenShield = env?.getScreenShield?.() ?? null;
        const sessionMode = env?.getSessionMode?.() ?? null;
        const overview = env?.getOverview?.() ?? null;
        const im = env?.getInputMethod?.() ?? null;
        const ibusManager = env?.getIBusManager?.() ?? null;

        connectSignal(display, 'notify::focus-window', () => {
            resetIBusState();
            ibusHadFocusOutOnWindow = false;
            lastWindowFocusMs = nowMs();
            lastClutterPurpose = null;
            lastClutterHints = null;
            lastCursorRect = null;
            focusGeneration += 1;
            emitChange();
        });

        connectSignal(stage, 'notify::key-focus', () => {
            focusGeneration += 1;
            emitChange();
        });

        connectSignal(screenShield, 'locked-changed', () => {
            if (isLockedNow())
                resetIBusState();
            focusGeneration += 1;
            emitChange();
        });

        connectSignal(sessionMode, 'updated', () => {
            if (isLockedNow())
                resetIBusState();
            focusGeneration += 1;
            emitChange();
        });

        connectSignal(overview, 'showing', () => {
            focusGeneration += 1;
            emitChange();
        });
        connectSignal(overview, 'hidden', () => {
            focusGeneration += 1;
            emitChange();
        });

        connectSignal(im, 'notify::content-purpose', () => {
            const nextPurpose = im?.content_purpose ?? im?.contentPurpose ?? null;
            if (nextPurpose !== lastClutterPurpose) {
                lastClutterPurpose = nextPurpose;
                focusGeneration += 1;
                emitChange();
            }
        });

        connectSignal(im, 'notify::content-hints', () => {
            const nextHints = im?.content_hints ?? im?.contentHints ?? 0;
            if (nextHints !== lastClutterHints) {
                lastClutterHints = nextHints;
                focusGeneration += 1;
                emitChange();
            }
        });

        connectSignal(im, 'input-panel-state', (_obj, state) => {
            if (state !== lastPanelState) {
                lastPanelState = state;
                focusGeneration += 1;
                emitChange();
            }
        });

        // Fallback same-window control-switch detector when IBus daemon is absent
        // (e.g. minimal headless Wayland sessions). Ignored while IBus is active
        // because IBus emits authoritative focus-out / focus-in transitions.
        connectSignal(im, 'cursor-location-changed', (_obj, rect) => {
            if (ibusReady || !rect)
                return;
            const x = typeof rect.get_x === 'function' ? rect.get_x() : (rect.x ?? 0);
            const y = typeof rect.get_y === 'function' ? rect.get_y() : (rect.y ?? 0);
            const w = typeof rect.get_width === 'function' ? rect.get_width() : (rect.width ?? 0);
            const h = typeof rect.get_height === 'function' ? rect.get_height() : (rect.height ?? 0);
            const nextRect = {x, y, w, h};
            if (lastCursorRect !== null) {
                const dx = Math.abs(nextRect.x - lastCursorRect.x);
                const dy = Math.abs(nextRect.y - lastCursorRect.y);
                const dh = Math.abs(nextRect.h - lastCursorRect.h);
                if (dy > CURSOR_MOVE_FALLBACK_THRESHOLD_PX ||
                    dx > CURSOR_MOVE_FALLBACK_THRESHOLD_PX ||
                    dh > 4) {
                    lastCursorRect = nextRect;
                    focusGeneration += 1;
                    emitChange();
                    return;
                }
            }
            lastCursorRect = nextRect;
        });

        connectSignal(ibusManager, 'ready', (_mgr, ready) => {
            ibusReady = Boolean(ready);
            if (!ibusReady) {
                // Critical IBus reset guard: ready(false) does not emit focus-out.
                resetIBusState();
                focusGeneration += 1;
                emitChange();
            }
        });

        connectSignal(ibusManager, 'focus-in', () => {
            const winInfo = readFocusedWindow();
            const curFocusObj = im?.currentFocus ?? null;
            const hasWaylandIm = curFocusObj !== null &&
                (typeof curFocusObj.is_focused !== 'function' || Boolean(curFocusObj.is_focused()));
            const isAsyncInitialWaylandCatchup =
                hasWaylandIm &&
                !ibusHadFocusOutOnWindow &&
                !ibusFocused &&
                (nowMs() - lastWindowFocusMs) <= 150;

            ibusReady = true;
            ibusFocused = winInfo.windowId > 0;
            ibusFocusWindowId = winInfo.windowId;
            if (!isAsyncInitialWaylandCatchup)
                focusGeneration += 1;
            emitChange();
        });

        connectSignal(ibusManager, 'focus-out', () => {
            resetIBusState();
            ibusHadFocusOutOnWindow = true;
            focusGeneration += 1;
            emitChange();
        });

        connectSignal(ibusManager, 'set-content-type', (_mgr, purpose, hints) => {
            const nextPurpose = Number.isInteger(purpose) ? purpose : null;
            const nextHints = Number.isInteger(hints) ? hints : 0;
            if (nextPurpose !== ibusPurpose || nextHints !== ibusHints) {
                ibusPurpose = nextPurpose;
                ibusHints = nextHints;
                focusGeneration += 1;
                emitChange();
            }
        });
    }

    function teardownIfIdle() {
        if (listeners.size > 0 || !connected)
            return;
        while (signalCleanups.length > 0) {
            const fn = signalCleanups.pop();
            fn();
        }
        connected = false;
        resetIBusState();
        ibusHadFocusOutOnWindow = false;
        lastWindowFocusMs = 0;
        lastClutterPurpose = null;
        lastClutterHints = null;
        lastPanelState = null;
        lastCursorRect = null;
        lastSensitiveWindowId = 0;
        lastSensitiveWindowMs = 0;
    }

    function watch(callback) {
        if (typeof callback !== 'function')
            throw new TypeError('watchFocusChanges requires a callback function');
        ensureConnected();
        listeners.add(callback);

        let active = true;
        const disconnect = () => {
            if (!active)
                return;
            active = false;
            listeners.delete(callback);
            teardownIfIdle();
        };
        disconnect.disconnect = disconnect;
        return disconnect;
    }

    function destroy() {
        listeners.clear();
        teardownIfIdle();
    }

    return {
        captureFocusSnapshot: captureSnapshot,
        watchFocusChanges: watch,
        verifyDeliveryTarget: (expected, current) =>
            verifyDeliveryTarget(expected, current ?? captureSnapshot()),
        destroy,
    };
}

// ============================================================================
// Live GNOME Shell 51 Runtime Singleton (loaded only inside gnome-shell)
// ============================================================================

let _defaultTracker = null;

if (typeof globalThis.global !== 'undefined' && globalThis.global?.display) {
    const [
        {default: Shell},
        Main,
        IBusManager,
    ] = await Promise.all([
        import('gi://Shell'),
        import('resource:///org/gnome/shell/ui/main.js'),
        import('resource:///org/gnome/shell/misc/ibusManager.js'),
    ]);

    _defaultTracker = createFocusTracker({
        getDisplay: () => globalThis.global.display,
        getStage: () => globalThis.global.stage,
        getWindowTracker: () => Shell.WindowTracker.get_default(),
        getScreenShield: () => Main.screenShield,
        getSessionMode: () => Main.sessionMode,
        getOverview: () => Main.overview,
        getOverviewVisible: () => Boolean(Main.overview?.visible),
        getModalCount: () => Main.modalCount ?? 0,
        getInputMethod: () => Main.inputMethod,
        getIBusManager: () => IBusManager.getIBusManager(),
    });
} else {
    _defaultTracker = createFocusTracker(null);
}

/**
 * Capture a synchronous privacy-safe snapshot of the currently focused window
 * and editable input-method state.
 */
export function captureFocusSnapshot() {
    return _defaultTracker.captureFocusSnapshot();
}

/**
 * Subscribe to focus, lock, modal, InputMethod, and IBus focus transitions.
 * Returns a disconnect handle callable as either `unsub()` or `unsub.disconnect()`.
 */
export function watchFocusChanges(callback) {
    return _defaultTracker.watchFocusChanges(callback);
}
