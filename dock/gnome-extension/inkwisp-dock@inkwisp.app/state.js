/**
 * Pure state machine, 5-bar equalizer audio mapping, adaptive frame pacing,
 * and compact 120x16 tapered-tab geometry for Inkwisp Dock.
 *
 * Zero GNOME Shell / GTK imports so this module runs identically inside
 * GNOME Shell 51 and offline GJS unit/render tests.
 */

export const CANVAS_WIDTH = 120;
export const CANVAS_HEIGHT = 16;

export const BAR_COUNT = 5;
// Guaranteed minimum white vertical bar heights (logical px) matching the
// low-profile reference silhouette — always visible even during silence or stalled audio.
export const MIN_BAR_HEIGHTS = Object.freeze([3, 6, 10, 6, 3]);
// Audio-reactive upper ceiling (logical px) inside the 16px tab height.
export const MAX_BAR_HEIGHTS = Object.freeze([7, 10, 13, 10, 7]);
export const TRANSCRIBING_BASE_HEIGHTS = Object.freeze([4, 6, 8, 6, 4]);
export const IDLE_SUBTLE_HEIGHTS = Object.freeze([2, 3, 5, 3, 2]);

// Unified low-profile 120x16 pure-black tapered tab silhouette across all states.
// Under the shipped default (`idle-visibility = 'hidden'`), idle is 100% hidden (0x0).
export const TARGETS = Object.freeze({
    idle: Object.freeze({ halfW: 60, peakH: 16 }),
    listening: Object.freeze({ halfW: 60, peakH: 16 }),
    transcribing: Object.freeze({ halfW: 60, peakH: 16 }),
    pasted: Object.freeze({ halfW: 60, peakH: 16 }),
    copied: Object.freeze({ halfW: 60, peakH: 16 }),
    error: Object.freeze({ halfW: 60, peakH: 16 }),
});

export const VALID_VISUAL_STATES = Object.freeze(Object.keys(TARGETS));

// Strict allowlist of non-verbose human error labels & accessible guidance.
// Never echo arbitrary raw daemon detail strings or private content into UI/AT-SPI.
export const ERROR_FEEDBACK = Object.freeze({
    no_speech_recognized: Object.freeze({
        label: 'No speech recognized',
        accessible: 'Inkwisp Dock — No speech recognized. Hold the hotkey, speak clearly, then release.',
    }),
    microphone_silent: Object.freeze({
        label: 'Microphone silent',
        accessible: 'Inkwisp Dock — Microphone input was silent. Check your input device and mute state.',
    }),
    audio_capture_failed: Object.freeze({
        label: 'Microphone unavailable',
        accessible: 'Inkwisp Dock — Microphone capture failed. Check your input device and audio permissions.',
    }),
    clipboard_failed: Object.freeze({
        label: 'Clipboard unavailable',
        accessible: 'Inkwisp Dock — Could not copy transcript to clipboard.',
    }),
    engine_not_ready: Object.freeze({
        label: 'Speech engine loading',
        accessible: 'Inkwisp Dock — Speech recognition engine is still loading.',
    }),
    transcription_failed: Object.freeze({
        label: 'Transcription failed',
        accessible: 'Inkwisp Dock — Speech transcription failed. Try again.',
    }),
});

const DEFAULT_ERROR_FEEDBACK = Object.freeze({
    label: 'Dictation error',
    accessible: 'Inkwisp Dock — Dictation error. Try again.',
});

export function resolveErrorFeedback(detail) {
    if (typeof detail === 'string') {
        const key = detail.trim().toLowerCase();
        if (Object.prototype.hasOwnProperty.call(ERROR_FEEDBACK, key))
            return ERROR_FEEDBACK[key];
    }
    return DEFAULT_ERROR_FEEDBACK;
}

const AUDIO_STALE_MS = 280;
const CONFIRM_FALLBACK_MS = 2500;
const DEFAULT_SPECTRUM_BINS = 24;

export function lerp(a, b, t) {
    return a + (b - a) * t;
}

export function clamp(v, lo, hi) {
    return v < lo ? lo : (v > hi ? hi : v);
}

/**
 * Convert a 60 Hz per-frame smoothing factor into a frame-rate-independent alpha.
 */
export function dtAlpha(rateAt60Hz, dtSec) {
    if (dtSec <= 0)
        return 0;
    const clampedDt = Math.min(dtSec, 0.1);
    return 1 - Math.pow(1 - rateAt60Hz, clampedDt * 60);
}

/**
 * Normalize daemon / external state names into canonical dock visual states.
 */
export function normalizeVisualState(rawState) {
    switch (rawState) {
    case 'idle':
    case 'cancelled':
        return 'idle';
    case 'starting':
    case 'recording':
    case 'listening':
        return 'listening';
    case 'transcribing':
    case 'processing':
    case 'delivering':
        return 'transcribing';
    case 'pasted':
    case 'done':
        return 'pasted';
    case 'copied':
    case 'copied_only':
    case 'copied_focus_changed':
        return 'copied';
    case 'error':
        return 'error';
    default:
        return 'idle';
    }
}

/**
 * Deterministic waveform synthesis used ONLY for offline preview rendering
 * (never used to fake speech during live listening).
 */
export function sampleSimulatedAudio(nx, t) {
    const env = Math.pow(Math.sin(nx * Math.PI), 1.3);
    const w1 = Math.sin(nx * 20 - t * 8.0) * 0.5 + 0.5;
    const w2 = Math.sin(nx * 37 + t * 5.4) * 0.5 + 0.5;
    const cadence = 0.32 + 0.68 * (Math.sin(t * 4.5) * 0.5 + 0.5);
    return (w1 * 0.58 + w2 * 0.42) * env * cadence;
}

export class DockState {
    constructor(options = {}) {
        const nowMs = options.nowMs ?? 0;

        this.state = 'idle';
        this.stateStartMs = nowMs;
        this.lastStepMs = nowMs;
        this.sessionId = 0;
        this.detail = null;
        this.targetApp = '';
        this.isTerminal = false;
        this.engineReady = true;
        this.connected = false;
        this.handsFree = false;

        this.idleVisibility = options.idleVisibility ?? 'hidden'; // 'hidden' | 'subtle'
        this.reducedMotion = Boolean(options.reducedMotion ?? false);
        this.fullscreenActive = Boolean(options.fullscreenActive ?? false);
        this.overviewActive = Boolean(options.overviewActive ?? false);
        this.hovered = false;
        this.simulationMode = Boolean(options.simulationMode ?? false);

        // Real audio spectrum state (24 normalized floats in [0, 1])
        this._rawBins = new Float32Array(DEFAULT_SPECTRUM_BINS);
        this._smoothBins = new Float32Array(DEFAULT_SPECTRUM_BINS);
        this._audioEnergy = 0;
        this._audioRms = 0;
        this._speaking = false;
        this._lastAudioMs = -1e9;

        // 5 vertical equalizer bar heights in logical px (always >= MIN_BAR_HEIGHTS during listening)
        this.bars = new Float64Array(MIN_BAR_HEIGHTS);

        const hidden = this._shouldHideWhenIdle();
        this.anim = {
            halfW: hidden ? 0 : CANVAS_WIDTH / 2,
            peakH: hidden ? 0 : CANVAS_HEIGHT,
            energy: 0,
        };
        this.snapToTarget();
    }

    _shouldHideWhenIdle() {
        return this.state === 'idle' &&
            (this.idleVisibility === 'hidden' || this.fullscreenActive || this.overviewActive);
    }

    setState(rawState, nowMs, meta = {}) {
        const next = normalizeVisualState(rawState);
        const changed = next !== this.state;

        if (meta.sessionId !== undefined)
            this.sessionId = meta.sessionId;
        if (meta.detail !== undefined)
            this.detail = meta.detail;
        if (meta.targetApp !== undefined)
            this.targetApp = meta.targetApp ?? '';
        if (meta.isTerminal !== undefined)
            this.isTerminal = Boolean(meta.isTerminal);
        if (meta.engineReady !== undefined)
            this.engineReady = Boolean(meta.engineReady);

        if (changed) {
            this.state = next;
            this.stateStartMs = nowMs;
            if (next !== 'listening') {
                this._speaking = false;
                this._audioEnergy = 0;
                this._audioRms = 0;
                this.handsFree = false;
            }
            this.snapToTarget();
        }
        return changed;
    }

    setIdleVisibility(mode) {
        const normalized = mode === 'hidden' ? 'hidden' : 'subtle';
        if (this.idleVisibility === normalized)
            return false;
        this.idleVisibility = normalized;
        this.snapToTarget();
        return true;
    }

    setReducedMotion(enabled) {
        const next = Boolean(enabled);
        if (this.reducedMotion === next)
            return false;
        this.reducedMotion = next;
        this.snapToTarget();
        return true;
    }

    setFullscreenActive(active) {
        const next = Boolean(active);
        if (this.fullscreenActive === next)
            return false;
        this.fullscreenActive = next;
        this.snapToTarget();
        return true;
    }

    setOverviewActive(active) {
        const next = Boolean(active);
        if (this.overviewActive === next)
            return false;
        this.overviewActive = next;
        this.snapToTarget();
        return true;
    }

    setHovered(hovered) {
        const next = Boolean(hovered);
        if (this.hovered === next)
            return false;
        this.hovered = next;
        return true;
    }

    setHandsFree(active) {
        this.handsFree = Boolean(active);
    }

    setConnected(connected, nowMs) {
        const next = Boolean(connected);
        if (this.connected === next)
            return false;
        this.connected = next;
        if (!next && this.state !== 'idle') {
            this.setState('idle', nowMs, { detail: null });
        }
        return true;
    }

    /**
     * Ingest a real audio spectrum frame from `inkwisp daemon`.
     */
    setAudioFrame(frame, nowMs) {
        if (!frame)
            return;
        const bins = Array.isArray(frame.bins) ? frame.bins : null;
        if (bins && bins.length > 0) {
            if (this._rawBins.length !== bins.length) {
                this._rawBins = new Float32Array(bins.length);
                this._smoothBins = new Float32Array(bins.length);
            }
            for (let i = 0; i < bins.length; i++) {
                const v = Number(bins[i]);
                this._rawBins[i] = Number.isFinite(v) ? clamp(v, 0, 1) : 0;
            }
        }
        const rms = Number(frame.rms);
        const energy = Number(frame.energy);
        this._audioRms = Number.isFinite(rms) ? clamp(rms, 0, 1) : 0;
        this._audioEnergy = Number.isFinite(energy)
            ? clamp(energy, 0, 1)
            : clamp(this._audioRms * 1.4, 0, 1);
        this._speaking = Boolean(frame.speaking);
        this._lastAudioMs = nowMs;
    }

    clearAudio() {
        this._rawBins.fill(0);
        this._smoothBins.fill(0);
        this._audioEnergy = 0;
        this._audioRms = 0;
        this._speaking = false;
        this._lastAudioMs = -1e9;
    }

    snapToTarget() {
        if (this._shouldHideWhenIdle()) {
            this.anim.halfW = 0;
            this.anim.peakH = 0;
            this.anim.energy = 0;
            this.bars.fill(0);
            return;
        }
        const base = TARGETS[this.state] ?? TARGETS.idle;
        this.anim.halfW = base.halfW;
        this.anim.peakH = base.peakH;
        this.anim.energy = 0;

        if (this.state === 'listening') {
            for (let i = 0; i < BAR_COUNT; i++)
                this.bars[i] = MIN_BAR_HEIGHTS[i];
        } else if (this.state === 'transcribing') {
            for (let i = 0; i < BAR_COUNT; i++)
                this.bars[i] = TRANSCRIBING_BASE_HEIGHTS[i];
        } else if (this.state === 'idle') {
            for (let i = 0; i < BAR_COUNT; i++)
                this.bars[i] = IDLE_SUBTLE_HEIGHTS[i];
        } else {
            this.bars.fill(0);
        }
    }

    /**
     * Sample mirrored audio amplitude at normalized horizontal coordinate nx in [0, 1].
     */
    sampleAudio(nx, tSec) {
        if (this.simulationMode)
            return sampleSimulatedAudio(nx, tSec);

        const len = this._smoothBins.length;
        if (len === 0)
            return 0;

        const distCenter = Math.abs(nx - 0.5) * 2; // 0 at center, 1 at edges
        const fIdx = clamp(distCenter * (len - 1) * 0.72, 0, len - 1);
        const i0 = Math.floor(fIdx);
        const i1 = Math.min(len - 1, i0 + 1);
        const frac = fIdx - i0;
        const binVal = this._smoothBins[i0] * (1 - frac) + this._smoothBins[i1] * frac;
        const shaped = binVal > 0.04 ? Math.pow(binVal, 0.75) : binVal;
        const env = Math.pow(Math.sin(clamp(nx, 0, 1) * Math.PI), 0.65);
        return clamp(shaped * (0.45 + 0.55 * env), 0, 1);
    }

    _hasResidualAudio() {
        for (let i = 0; i < this._smoothBins.length; i++) {
            if (this._smoothBins[i] > 0.02)
                return true;
        }
        for (let i = 0; i < BAR_COUNT; i++) {
            if (this.bars[i] > MIN_BAR_HEIGHTS[i] + 0.15)
                return true;
        }
        return false;
    }

    /**
     * Advance 5-bar audio smoothing & state animation to nowMs.
     * Never times out or hides an active `listening` hold.
     */
    step(nowMs) {
        const dtMs = Math.max(0, nowMs - this.lastStepMs);
        this.lastStepMs = nowMs;
        const dtSec = dtMs * 0.001;
        const tSec = nowMs * 0.001;

        // Local safety fallback if daemon disconnects mid-confirmation (NEVER during listening)
        if ((this.state === 'pasted' || this.state === 'copied' || this.state === 'error') &&
            !this.connected &&
            !this.simulationMode &&
            (nowMs - this.stateStartMs) > CONFIRM_FALLBACK_MS) {
            this.setState('idle', nowMs, { detail: null });
        }

        const elapsed = Math.max(0, (nowMs - this.stateStartMs) * 0.001);

        if (this._shouldHideWhenIdle()) {
            this.snapToTarget();
            return { tSec, elapsed };
        }

        const base = TARGETS[this.state] ?? TARGETS.idle;
        this.anim.halfW = base.halfW;
        this.anim.peakH = base.peakH;

        const dt = dtSec || (1 / 30);
        const audioFresh = (nowMs - this._lastAudioMs) <= AUDIO_STALE_MS;
        const attackA = this.reducedMotion ? 0.65 : dtAlpha(0.45, dt);
        const releaseA = this.reducedMotion ? 0.45 : dtAlpha(0.20, dt);

        for (let i = 0; i < this._smoothBins.length; i++) {
            const targetBin = (this.state === 'listening' && audioFresh) ? this._rawBins[i] : 0;
            const cur = this._smoothBins[i];
            const k = targetBin > cur ? attackA : releaseA;
            const next = lerp(cur, targetBin, k);
            this._smoothBins[i] = next < 0.01 ? 0 : next;
        }

        if (this.state === 'listening') {
            let liveEnergy = 0;
            if (this.simulationMode)
                liveEnergy = sampleSimulatedAudio(0.5, tSec);
            else if (audioFresh)
                liveEnergy = Math.max(this._audioEnergy, this._smoothBins[0] ?? 0);
            this.anim.energy = lerp(this.anim.energy, liveEnergy, dtAlpha(0.25, dt));

            // 5 equalizer bars anchored strictly at or above MIN_BAR_HEIGHTS = [3, 6, 10, 6, 3]
            const samplePositions = [0.16, 0.34, 0.50, 0.66, 0.84];
            for (let i = 0; i < BAR_COUNT; i++) {
                const minH = MIN_BAR_HEIGHTS[i];
                const maxH = MAX_BAR_HEIGHTS[i];
                if (this.reducedMotion) {
                    this.bars[i] = minH;
                } else {
                    const amp = this.sampleAudio(samplePositions[i], tSec);
                    const targetH = clamp(minH + amp * (maxH - minH), minH, maxH);
                    const k = targetH > this.bars[i] ? attackA : releaseA;
                    const nextH = lerp(this.bars[i], targetH, k);
                    this.bars[i] = nextH <= minH + 0.08 ? minH : clamp(nextH, minH, maxH);
                }
            }
        } else if (this.state === 'transcribing') {
            this.anim.energy = 0;
            for (let i = 0; i < BAR_COUNT; i++) {
                if (this.reducedMotion) {
                    this.bars[i] = TRANSCRIBING_BASE_HEIGHTS[i];
                } else {
                    const wave = 0.5 + 0.5 * Math.sin(tSec * 4.8 - i * 0.85);
                    this.bars[i] = 3.5 + wave * 5.5;
                }
            }
        } else if (this.state === 'idle') {
            this.anim.energy = 0;
            for (let i = 0; i < BAR_COUNT; i++)
                this.bars[i] = IDLE_SUBTLE_HEIGHTS[i];
        } else {
            this.anim.energy = 0;
            this.bars.fill(0);
        }

        return { tSec, elapsed };
    }

    getBarHeights() {
        return this.bars;
    }

    isSettled() {
        if (this._shouldHideWhenIdle())
            return this.isVisuallyEmpty();
        if (this.state === 'listening')
            return !this._hasResidualAudio();
        return this.state !== 'transcribing';
    }

    /**
     * Adaptive timer interval in milliseconds, or `null` when timer should be stopped (0% CPU).
     * Note: hiding the timer NEVER hides the visible native tab or its 5 white minimum bars!
     */
    recommendedIntervalMs(nowMs) {
        if (this._shouldHideWhenIdle())
            return null;

        if (this.reducedMotion)
            return null;

        if (this.state === 'listening') {
            const audioFresh = (nowMs - this._lastAudioMs) <= AUDIO_STALE_MS;
            if (this.simulationMode || audioFresh || this._hasResidualAudio())
                return 33; // ~30 Hz bar audio pulse; parks at 0% CPU on quiet holds while 5 bars stay pinned
            return null;
        }

        if (this.state === 'transcribing')
            return 33; // gentle 30 Hz bar wave

        // idle (subtle), pasted, copied, error: crisp static silhouette -> 0% CPU
        return null;
    }

    isVisuallyEmpty() {
        return this.anim.peakH <= 0.25 || this.anim.halfW <= 0.25;
    }

    shouldBeVisible() {
        return !this._shouldHideWhenIdle() || !this.isVisuallyEmpty();
    }

    /**
     * Returns true strictly when an unlocked active state is displayed and
     * compositor unredirect should be inhibited (matching GNOME Shell OSD).
     * Never returns true at idle (hidden or subtle) or while screen-locked.
     */
    shouldDisableUnredirect(locked = false) {
        return !locked && this.state !== 'idle' && this.shouldBeVisible();
    }

    /**
     * Tight logical-pixel bounding box of the active 120x16 tab (0x0 when idle hidden).
     */
    getHitRect() {
        if (this.isVisuallyEmpty() || this._shouldHideWhenIdle())
            return { x: 0, y: CANVAS_HEIGHT, width: 0, height: 0 };

        return {
            x: 0,
            y: 0,
            width: CANVAS_WIDTH,
            height: CANVAS_HEIGHT,
        };
    }

    /**
     * Exact point-in-tab check in logical coordinates [0..120, 0..16] matching tab-shape.svg.
     */
    isPointInsideCurve(lx, ly) {
        if (this.isVisuallyEmpty() || this._shouldHideWhenIdle())
            return false;
        if (lx < 0 || lx > CANVAS_WIDTH || ly < 0 || ly > CANVAS_HEIGHT)
            return false;

        // Flat top plateau [22..98] spans full height [0..16]; tapered shoulders slope to bottom edge
        const shoulderW = 22;
        if (lx >= shoulderW && lx <= CANVAS_WIDTH - shoulderW)
            return true;

        const distFromEdge = lx < shoulderW ? lx : (CANVAS_WIDTH - lx);
        const u = clamp(distFromEdge / shoulderW, 0, 1);
        const topY = CANVAS_HEIGHT * Math.pow(1 - u, 1.35);
        return ly >= topY - 1.5;
    }

    /**
     * Concise allowlisted visual label shown strictly on `error` state (empty on all other states).
     * Never exposes raw/arbitrary error strings or private data.
     */
    getErrorLabel() {
        if (this.state !== 'error')
            return '';
        return resolveErrorFeedback(this.detail).label;
    }

    // Only disclose state and elapsed time. The app name, debug detail and
    // transcript are never eligible for the visible hint.
    getIndicatorLabel(nowMs, mode = 'hover') {
        if (!this.shouldBeVisible()) return '';
        if (this.state === 'error') return this.getErrorLabel();
        if (mode === 'off' || (!this.hovered && mode !== 'always')) return '';
        switch (this.state) {
        case 'listening': {
            const secs = Math.max(0, Math.floor((nowMs - this.stateStartMs) / 1000));
            const stamp = String(Math.floor(secs / 60)).padStart(2, '0') + ':' +
                String(secs % 60).padStart(2, '0');
            const name = this.handsFree ? 'Hands-free' : 'Listening';
            return name + '  ' + stamp + (this.hovered ? '   ·   Click to finish   ·   Esc to cancel' : '');
        }
        case 'transcribing': return this.hovered ? 'Transcribing   ·   Right-click to cancel' : 'Transcribing';
        case 'pasted': return 'Pasted';
        case 'copied': return 'Copied to clipboard';
        case 'idle': return this.hovered ? 'Click to dictate' : '';
        default: return '';
        }
    }

    /**
     * Screen-reader accessible name (strictly non-visual; zero canvas text).
     */
    getAccessibleLabel() {
        switch (this.state) {
        case 'listening':
            return this.handsFree
                ? 'Inkwisp Dock — Listening hands-free. Activate to stop and transcribe; secondary click to cancel.'
                : 'Inkwisp Dock — Listening. Activate to stop and transcribe; secondary click to cancel.';
        case 'transcribing':
            return 'Inkwisp Dock — Transcribing speech.';
        case 'pasted':
            return 'Inkwisp Dock — Pasted into focused app and copied to clipboard.';
        case 'copied':
            return 'Inkwisp Dock — Copied to clipboard.';
        case 'error':
            return resolveErrorFeedback(this.detail).accessible;
        case 'idle':
        default:
            return 'Inkwisp Dock — Idle. Activate to start speech dictation.';
        }
    }
}
