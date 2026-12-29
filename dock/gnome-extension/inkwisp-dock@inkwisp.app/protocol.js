/**
 * Pure NDJSON protocol framing, terminal/Ptyxis & sensitive-window classifiers,
 * and delivery safety gate for Inkwisp Dock <-> inkwisp daemon private socket.
 *
 * Zero GNOME Shell / GTK imports for deterministic offline unit testing.
 * Privacy invariant: never log or echo raw transcript text.
 */

export const PROTOCOL_VERSION = 1;
export const MAX_LINE_BYTES = 65536;
export const DEFAULT_SPECTRUM_BINS = 24;

// Terminal emulator wm_class / app_id identifiers (lowercased) that require Ctrl+Shift+V
const TERMINAL_IDS = new Set([
    'org.gnome.ptyxis',
    'ptyxis',
    'org.gnome.console',
    'kgx',
    'org.gnome.terminal',
    'gnome-terminal',
    'gnome-terminal-server',
    'alacritty',
    'kitty',
    'foot',
    'footclient',
    'com.mitchellh.ghostty',
    'ghostty',
    'org.wezfurlong.wezterm',
    'wezterm',
    'wezterm-gui',
    'org.kde.konsole',
    'konsole',
    'tilix',
    'com.gexperts.tilix',
    'terminator',
    'urxvt',
    'rxvt',
    'rxvt-unicode',
    'xterm',
    'uxterm',
    'st',
    'st-256color',
    'rio',
    'dev.warp.warp',
    'warp',
    'warp-terminal',
    'com.raggesilver.blackbox',
    'blackbox',
    'blackbox-terminal',
    'tabby',
    'hyper',
    'sakura',
    'xfce4-terminal',
    'mate-terminal',
    'lxterminal',
    'qterminal',
    'zutty',
    'contour',
    'cool-retro-term',
    'guake',
    'tilda',
    'yakuake',
]);

// System auth / polkit / pinentry / lock prompt identifiers (never copy or paste into these)
const SENSITIVE_SUBSTRINGS = [
    'polkit',
    'gcr-prompter',
    'pinentry',
    'askpass',
    'unlock-dialog',
    'org.gnome.screensaver',
    'gnome-keyring',
    'org.freedesktop.secrets',
    'seahorse-prompt',
];

function normalizeId(raw) {
    if (!raw || typeof raw !== 'string')
        return '';
    let s = raw.trim().toLowerCase();
    if (s.endsWith('.desktop'))
        s = s.slice(0, -8);
    return s;
}

/**
 * Determine whether a window is a terminal emulator requiring Ctrl+Shift+V.
 */
export function isTerminalWindow(wmClass, appId) {
    const a = normalizeId(appId);
    const w = normalizeId(wmClass);
    if (a && TERMINAL_IDS.has(a))
        return true;
    if (w && TERMINAL_IDS.has(w))
        return true;
    // Handle Flatpak / suffixed variants like org.gnome.Ptyxis.Devel
    if (a && (a.startsWith('org.gnome.ptyxis') || a.startsWith('org.gnome.console') || a.startsWith('org.gnome.terminal')))
        return true;
    if (w && (w.includes('ptyxis') || w.includes('ghostty') || w.includes('alacritty') || w.includes('wezterm')))
        return true;
    return false;
}

/**
 * Determine whether a focused window is a system authentication / password prompt.
 */
export function isSensitiveWindow(wmClass, appId) {
    const a = normalizeId(appId);
    const w = normalizeId(wmClass);
    for (const token of SENSITIVE_SUBSTRINGS) {
        if ((a && a.includes(token)) || (w && w.includes(token)))
            return true;
    }
    return false;
}

/**
 * Normalize chord names across protocol spellings ('ctrl+shift+v' / 'ctrl_shift_v').
 */
export function normalizePasteChord(rawChord, fallbackIsTerminal = false) {
    if (typeof rawChord === 'string') {
        const s = rawChord.trim().toLowerCase().replaceAll('+', '_');
        if (s === 'ctrl_shift_v')
            return 'ctrl_shift_v';
        if (s === 'ctrl_v')
            return 'ctrl_v';
        if (s === 'none')
            return 'none';
    }
    return fallbackIsTerminal ? 'ctrl_shift_v' : 'ctrl_v';
}

/**
 * Pure delivery safety decision gate enforced inside the compositor.
 *
 * Guarantees:
 *   1. Screen locked OR sensitive/password prompt -> CANCEL COMPLETELY (zero copy, zero paste).
 *   2. Empty text -> cancel cleanly.
 *   3. copy_only / global deliveryMode==='copy-only' -> copy only, zero paste.
 *   4. Missing/drifted window ID or unconfirmed/non-editable target -> copy only (NO blind paste).
 *   5. Confirmed original focused editable/terminal target -> copy + paste chord.
 */
export function evaluateDeliverySafety(request, currentFocus, options = {}) {
    const focus = currentFocus || {};
    const deliveryMode = options.deliveryMode ?? 'paste-and-copy';

    if (focus.screen_locked) {
        return {
            allowClipboard: false,
            allowPaste: false,
            pasteChord: 'none',
            ackOutcome: 'cancelled',
            replyOutcome: 'cancelled_screen_locked',
            detail: 'screen_locked',
        };
    }

    if (focus.is_sensitive) {
        return {
            allowClipboard: false,
            allowPaste: false,
            pasteChord: 'none',
            ackOutcome: 'cancelled',
            replyOutcome: 'cancelled_sensitive',
            detail: 'sensitive_window',
        };
    }

    if (!request || typeof request.text !== 'string' || request.text.length === 0) {
        return {
            allowClipboard: false,
            allowPaste: false,
            pasteChord: 'none',
            ackOutcome: 'cancelled',
            replyOutcome: 'cancelled',
            detail: 'empty',
        };
    }

    const wantsPaste = deliveryMode !== 'copy-only' &&
        request.action !== 'copy_only' &&
        request.paste !== false;

    if (!wantsPaste) {
        return {
            allowClipboard: true,
            allowPaste: false,
            pasteChord: 'none',
            ackOutcome: 'copied',
            replyOutcome: 'copied_only',
            detail: deliveryMode === 'copy-only' ? 'user_copy_only' : null,
        };
    }

    const expectedWin = Number(request.expected_window_id ?? 0);
    const currentWin = Number(focus.window_id ?? 0);

    if (expectedWin <= 0 || currentWin <= 0 || currentWin !== expectedWin) {
        return {
            allowClipboard: true,
            allowPaste: false,
            pasteChord: 'none',
            ackOutcome: 'copied',
            replyOutcome: 'copied_focus_changed',
            detail: 'focus_changed',
        };
    }

    // Honor confirmed editable-field verification when provided by focus.js
    if (focus.is_editable === false ||
        focus.editable_confidence === 'non_editable' ||
        focus.editable_confidence === 'ambiguous' ||
        focus.editable_confidence === 'none') {
        return {
            allowClipboard: true,
            allowPaste: false,
            pasteChord: 'none',
            ackOutcome: 'copied',
            replyOutcome: 'copied_only',
            detail: focus.editable_confidence === 'ambiguous' ? 'ambiguous_target' : 'not_editable',
        };
    }

    const chord = normalizePasteChord(
        request.paste_chord ?? focus.paste_chord,
        Boolean(focus.is_terminal)
    );

    if (chord === 'none') {
        return {
            allowClipboard: true,
            allowPaste: false,
            pasteChord: 'none',
            ackOutcome: 'copied',
            replyOutcome: 'copied_only',
            detail: 'no_paste_chord',
        };
    }

    return {
        allowClipboard: true,
        allowPaste: true,
        pasteChord: chord,
        ackOutcome: 'pasted',
        replyOutcome: 'pasted',
        detail: null,
    };
}

/**
 * Bounded NDJSON stream framer (enforces MAX_LINE_BYTES without unbounded growth).
 * Never logs raw payload text to protect dictation privacy.
 */
export class NdjsonFramer {
    constructor(maxLineBytes = MAX_LINE_BYTES) {
        this._maxLineBytes = maxLineBytes;
        this._buffer = '';
        this._droppingOversized = false;
        this._byteChunks = [];
        this._byteLen = 0;
        this._droppingOversizedBytes = false;
    }

    reset() {
        this._buffer = '';
        this._droppingOversized = false;
        this._byteChunks = [];
        this._byteLen = 0;
        this._droppingOversizedBytes = false;
    }

    _parseLine(line, messages, errors) {
        const trimmed = line.trim();
        if (trimmed.length === 0)
            return;
        try {
            const parsed = JSON.parse(trimmed);
            if (parsed && typeof parsed === 'object')
                messages.push(parsed);
            else
                errors.push('non_object_json');
        } catch {
            errors.push('invalid_json');
        }
    }

    /**
     * Feed a raw UTF-8 Uint8Array chunk, splitting on 0x0a ('\n') byte boundaries BEFORE
     * calling `decoder.decode(lineBytes)` without `{ stream: true }` (required on GJS where
     * TextDecoder does not implement `{ stream: true }`, while preserving exact multi-byte
     * UTF-8 safety across arbitrary socket read boundaries).
     */
    pushBytes(bytes, decoder = new TextDecoder('utf-8')) {
        const messages = [];
        const errors = [];
        if (!bytes || bytes.length === 0)
            return { messages, errors };

        let start = 0;
        for (let i = 0; i < bytes.length; i++) {
            if (bytes[i] === 0x0a) { // '\n'
                const part = bytes.subarray(start, i);
                start = i + 1;

                if (this._droppingOversizedBytes) {
                    this._droppingOversizedBytes = false;
                    this._byteChunks = [];
                    this._byteLen = 0;
                    continue;
                }

                const totalLen = this._byteLen + part.length;
                if (totalLen === 0) {
                    this._byteChunks = [];
                    this._byteLen = 0;
                    continue;
                }

                if (totalLen > this._maxLineBytes) {
                    this._byteChunks = [];
                    this._byteLen = 0;
                    errors.push('line_too_large');
                    continue;
                }

                let lineBytes;
                if (this._byteChunks.length === 0) {
                    lineBytes = part;
                } else {
                    lineBytes = new Uint8Array(totalLen);
                    let offset = 0;
                    for (const prev of this._byteChunks) {
                        lineBytes.set(prev, offset);
                        offset += prev.length;
                    }
                    lineBytes.set(part, offset);
                    this._byteChunks = [];
                    this._byteLen = 0;
                }

                let lineStr;
                try {
                    lineStr = decoder.decode(lineBytes);
                } catch {
                    errors.push('invalid_utf8');
                    continue;
                }
                this._parseLine(lineStr, messages, errors);
            }
        }

        if (start < bytes.length) {
            const tailLen = bytes.length - start;
            if (!this._droppingOversizedBytes) {
                if (this._byteLen + tailLen > this._maxLineBytes) {
                    this._byteChunks = [];
                    this._byteLen = 0;
                    this._droppingOversizedBytes = true;
                    errors.push('line_too_large');
                } else {
                    this._byteChunks.push(bytes.slice(start));
                    this._byteLen += tailLen;
                }
            }
        }

        return { messages, errors };
    }

    /**
     * Feed a decoded UTF-8 string chunk; returns `{ messages, errors }`.
     */
    push(chunk) {
        const messages = [];
        const errors = [];
        if (!chunk || chunk.length === 0)
            return { messages, errors };

        let start = 0;
        for (let i = 0; i < chunk.length; i++) {
            if (chunk.charCodeAt(i) === 10) { // '\n'
                const part = chunk.slice(start, i);
                start = i + 1;

                if (this._droppingOversized) {
                    this._droppingOversized = false;
                    this._buffer = '';
                    continue;
                }

                const line = (this._buffer + part).trim();
                this._buffer = '';
                if (line.length === 0)
                    continue;
                if (line.length > this._maxLineBytes) {
                    errors.push('line_too_large');
                    continue;
                }
                this._parseLine(line, messages, errors);
            }
        }

        if (start < chunk.length) {
            const tail = chunk.slice(start);
            if (!this._droppingOversized) {
                if (this._buffer.length + tail.length > this._maxLineBytes) {
                    this._buffer = '';
                    this._droppingOversized = true;
                    errors.push('line_too_large');
                } else {
                    this._buffer += tail;
                }
            }
        }

        return { messages, errors };
    }
}

export function encodeNdjson(obj) {
    return `${JSON.stringify(obj)}\n`;
}

export function buildSubscribeMessage(shortcut = '<Super><Alt>v', spectrumBins = DEFAULT_SPECTRUM_BINS) {
    return {
        op: 'subscribe',
        role: 'dock',
        client: 'inkwisp-gnome-dock',
        protocol: PROTOCOL_VERSION,
        protocol_version: PROTOCOL_VERSION,
        spectrum_bins: spectrumBins,
        capabilities: {
            dock_ui: true,
            focus: true,
            clipboard: true,
            paste_chord: true,
            hotkey: shortcut,
            copilot_key: true,
        },
        shortcut,
    };
}

export function buildActionMessage(op, focus = null, extra = {}) {
    const msg = { op, ...extra };
    if (focus)
        msg.focus = focus;
    return msg;
}

export function buildCancelMessage(sessionId = 0, reason = 'user_cancel', source = 'dock') {
    const msg = { op: 'cancel', reason, source };
    if (sessionId > 0)
        msg.session_id = sessionId;
    return msg;
}

export function buildFocusUpdateMessage(focus) {
    return {
        op: 'focus_update',
        focus,
    };
}

export function buildFocusReplyMessage(reqId, focus) {
    return {
        op: 'focus_reply',
        req_id: reqId,
        ...focus,
    };
}

export function buildDeliveryResponse(request, outcomeInfo, focus) {
    const chordWire = outcomeInfo.pasteChord === 'ctrl_shift_v'
        ? 'ctrl+shift+v'
        : (outcomeInfo.pasteChord === 'ctrl_v' ? 'ctrl+v' : 'none');

    // Support both request styles cleanly (`req_deliver` -> `deliver_reply`, `deliver` -> `delivery_ack`)
    if (request.event === 'req_deliver' || request.req_id !== undefined) {
        return {
            op: 'deliver_reply',
            req_id: request.req_id ?? '',
            session_id: request.session_id ?? 0,
            outcome: outcomeInfo.replyOutcome,
            window_id: focus?.window_id ?? 0,
            target_app: focus?.app_id || focus?.wm_class || '',
            is_terminal: Boolean(focus?.is_terminal),
            chord: chordWire,
            detail: outcomeInfo.detail ?? null,
        };
    }

    return {
        op: 'delivery_ack',
        session_id: request.session_id ?? 0,
        outcome: outcomeInfo.ackOutcome,
        detail: outcomeInfo.detail ?? null,
    };
}
