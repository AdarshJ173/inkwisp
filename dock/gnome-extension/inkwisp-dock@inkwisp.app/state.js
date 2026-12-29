/**
 * Pure state machine, spring interpolation, audio spectrum resampling,
 * adaptive frame pacing, and curve geometry for Inkwisp Dock.
 *
 * Zero GNOME Shell / GTK imports so this module runs identically inside
 * GNOME Shell 51 and offline GJS unit/render tests.
 */

export const CANVAS_WIDTH = 480;
export const CANVAS_HEIGHT = 110;

// 4x4 Bayer Ordered Dithering Matrix (values in [0, 1))
export const BAYER_4X4 = [
    [0 / 16, 8 / 16, 2 / 16, 10 / 16],
    [12 / 16, 4 / 16, 14 / 16, 6 / 16],
    [3 / 16, 11 / 16, 1 / 16, 9 / 16],
    [15 / 16, 7 / 16, 13 / 16, 5 / 16],
];

// Target geometry & OLED hardware monochrome/accent palette per visual state.
// Directly calibrated to the user's fluid OLED halftone bottom-notch reference.
export const TARGETS = Object.freeze({
    idle: Object.freeze({
        halfW: 112,
        peakH: 20,
        rimAlpha: 0.14,
        cHi: [140, 140, 148],
        cLo: [44, 44, 48],
    }),
    listening: Object.freeze({
        halfW: 185,
        peakH: 58,
        rimAlpha: 0.28,
        cHi: [255, 255, 255],
        cLo: [115, 115, 124],
    }),
    transcribing: Object.freeze({
        halfW: 158,
        peakH: 46,
        rimAlpha: 0.26,
        cHi: [244, 234, 222],
        cLo: [145, 124, 104],
    }),
    pasted: Object.freeze({
        halfW: 148,
        peakH: 44,
        rimAlpha: 0.34,
        cHi: [226, 255, 236],
        cLo: [48, 209, 88],
    }),
    copied: Object.freeze({
        halfW: 148,
        peakH: 44,
        rimAlpha: 0.34,
        cHi: [224, 246, 255],
        cLo: [90, 200, 250],
    }),
    error: Object.freeze({
        halfW: 144,
        peakH: 40,
        rimAlpha: 0.32,
        cHi: [255, 224, 222],
        cLo: [255, 69, 58],
    }),
});

export const VALID_VISUAL_STATES = Object.freeze(Object.keys(TARGETS));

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
 * Evaluate the cubic Bezier fluid S-curve top Y for a given X in canvas space.
 * Curve matches traceFluidCurve:
 *   leftX = cx - halfW, rightX = cx + halfW, topY = bottomY - peakH
 *   shoulder = halfW * 0.42, crown = halfW * 0.38
 *
 * Uses symmetric normalized parameter u in [0, 1] from edge to center.
 */
export function buildCurveTopYLut(cx, bottomY, halfW, peakH, minX, step, colCount) {
    const out = new Float64Array(colCount);
    if (halfW <= 0.5 || peakH <= 0.5) {
        out.fill(bottomY + 1);
        return out;
    }

    // Build a dense 64-sample monotonic LUT in normalized distance d = |x - cx| / halfW in [0, 1]
    // For the right half: P0=(0, peakH), P1=(0.38, peakH), P2=(0.58, 0), P3=(1, 0) in (d, h).
    // Note: x(u) = 3(1-u)^2 u (0.38) + 3(1-u) u^2 (0.58) + u^3 is strictly increasing in u.
    const SAMPLES = 64;
    const sampleD = new Float64Array(SAMPLES + 1);
    const sampleH = new Float64Array(SAMPLES + 1);
    for (let i = 0; i <= SAMPLES; i++) {
        const u = i / SAMPLES;
        const omt = 1 - u;
        const omt2 = omt * omt;
        const u2 = u * u;
        sampleD[i] = 3 * omt2 * u * 0.38 + 3 * omt * u2 * 0.58 + u2 * u;
        sampleH[i] = (omt2 * omt + 3 * omt2 * u) * peakH;
    }

    for (let gx = 0; gx < colCount; gx++) {
        const x = minX + (gx + 0.5) * step;
        const d = Math.abs(x - cx) / halfW;
        if (d >= 1.0) {
            out[gx] = bottomY + 1;
            continue;
        }
        // Binary search in sampleD
        let lo = 0;
        let hi = SAMPLES;
        while (hi - lo > 1) {
            const mid = (lo + hi) >> 1;
            if (sampleD[mid] <= d)
                lo = mid;
            else
                hi = mid;
        }
        const span = sampleD[hi] - sampleD[lo];
        const f = span > 1e-9 ? (d - sampleD[lo]) / span : 0;
        const h = sampleH[lo] + (sampleH[hi] - sampleH[lo]) * f;
        out[gx] = bottomY - h;
    }
    return out;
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

        this.idleVisibility = options.idleVisibility ?? 'subtle'; // 'subtle' | 'hidden'
        this.reducedMotion = Boolean(options.reducedMotion ?? false);
        this.fullscreenActive = Boolean(options.fullscreenActive ?? false);
        this.hovered = false;
        this.simulationMode = Boolean(options.simulationMode ?? false);

        // Real audio spectrum state (24 normalized floats in [0, 1])
        this._rawBins = new Float32Array(DEFAULT_SPECTRUM_BINS);
        this._smoothBins = new Float32Array(DEFAULT_SPECTRUM_BINS);
        this._audioEnergy = 0;
        this._audioRms = 0;
        this._speaking = false;
        this._lastAudioMs = -1e9;

        // Logical-pixel animated parameters (scaled by dpr at draw time)
        const init = this._getEffectiveTarget();
        this.anim = {
            halfW: init.halfW,
            peakH: init.peakH,
            rimAlpha: init.rimAlpha,
            horizonAlpha: init.horizonAlpha,
            cHi: [...init.cHi],
            cLo: [...init.cLo],
            energy: 0,
            hoverBoost: 0,
        };
    }

    _shouldHideWhenIdle() {
        return this.state === 'idle' &&
            (this.idleVisibility === 'hidden' || this.fullscreenActive);
    }

    _getEffectiveTarget() {
        const base = TARGETS[this.state] ?? TARGETS.idle;
        if (this._shouldHideWhenIdle()) {
            return {
                halfW: base.halfW * 0.72,
                peakH: 0,
                rimAlpha: 0,
                horizonAlpha: 0,
                cHi: base.cHi,
                cLo: base.cLo,
            };
        }
        return {
            halfW: base.halfW,
            peakH: base.peakH,
            rimAlpha: base.rimAlpha,
            horizonAlpha: 1,
            cHi: base.cHi,
            cLo: base.cLo,
        };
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
            if (this.reducedMotion)
                this.snapToTarget();
        }
        return changed;
    }

    setIdleVisibility(mode) {
        const normalized = mode === 'hidden' ? 'hidden' : 'subtle';
        if (this.idleVisibility === normalized)
            return false;
        this.idleVisibility = normalized;
        if (this.reducedMotion)
            this.snapToTarget();
        return true;
    }

    setReducedMotion(enabled) {
        const next = Boolean(enabled);
        if (this.reducedMotion === next)
            return false;
        this.reducedMotion = next;
        if (next)
            this.snapToTarget();
        return true;
    }

    setFullscreenActive(active) {
        const next = Boolean(active);
        if (this.fullscreenActive === next)
            return false;
        this.fullscreenActive = next;
        if (this.reducedMotion)
            this.snapToTarget();
        return true;
    }

    setHovered(hovered) {
        const next = Boolean(hovered);
        if (this.hovered === next)
            return false;
        this.hovered = next;
        if (this.reducedMotion)
            this.anim.hoverBoost = next ? 0.08 : 0;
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
        const tgt = this._getEffectiveTarget();
        this.anim.halfW = tgt.halfW;
        this.anim.peakH = tgt.peakH;
        this.anim.rimAlpha = tgt.rimAlpha;
        this.anim.horizonAlpha = tgt.horizonAlpha;
        this.anim.cHi[0] = tgt.cHi[0];
        this.anim.cHi[1] = tgt.cHi[1];
        this.anim.cHi[2] = tgt.cHi[2];
        this.anim.cLo[0] = tgt.cLo[0];
        this.anim.cLo[1] = tgt.cLo[1];
        this.anim.cLo[2] = tgt.cLo[2];
        this.anim.energy = 0;
        this.anim.hoverBoost = this.hovered && !this._shouldHideWhenIdle() ? 0.08 : 0;
    }

    /**
     * Sample mirrored audio amplitude at normalized horizontal coordinate nx in [0, 1].
     * Mirrors from center outward exactly like stt-dock.html (distCenter * len * 0.65),
     * with smooth linear interpolation across any bin count (8, 16, 24, 32...).
     */
    sampleAudio(nx, tSec) {
        if (this.simulationMode)
            return sampleSimulatedAudio(nx, tSec);

        const len = this._smoothBins.length;
        if (len === 0)
            return 0.05;

        const distCenter = Math.abs(nx - 0.5) * 2; // 0 at center, 1 at edges
        const fIdx = clamp(distCenter * (len - 1) * 0.72, 0, len - 1);
        const i0 = Math.floor(fIdx);
        const i1 = Math.min(len - 1, i0 + 1);
        const frac = fIdx - i0;
        const binVal = this._smoothBins[i0] * (1 - frac) + this._smoothBins[i1] * frac;
        const env = Math.pow(Math.sin(clamp(nx, 0, 1) * Math.PI), 0.75);
        return clamp(Math.max(0.05, binVal * (0.45 + 0.55 * env)), 0.05, 1.0);
    }

    /**
     * Advance state springs & audio smoothing to nowMs.
     * Also enforces the local fallback timeout if confirmation state lingers after disconnect.
     */
    step(nowMs) {
        const dtMs = Math.max(0, nowMs - this.lastStepMs);
        this.lastStepMs = nowMs;
        const dtSec = dtMs * 0.001;
        const tSec = nowMs * 0.001;

        // Local safety fallback if daemon disconnects mid-confirmation
        if ((this.state === 'pasted' || this.state === 'copied' || this.state === 'error') &&
            !this.connected &&
            !this.simulationMode &&
            (nowMs - this.stateStartMs) > CONFIRM_FALLBACK_MS) {
            this.setState('idle', nowMs, { detail: null });
        }

        // Smooth real audio bins (fast attack, fluid release, decay on stale frames)
        const audioFresh = (nowMs - this._lastAudioMs) <= AUDIO_STALE_MS;
        const attackA = this.reducedMotion ? 0.65 : dtAlpha(0.45, dtSec || (1 / 60));
        const releaseA = this.reducedMotion ? 0.45 : dtAlpha(0.18, dtSec || (1 / 60));
        for (let i = 0; i < this._smoothBins.length; i++) {
            const targetBin = (this.state === 'listening' && audioFresh) ? this._rawBins[i] : 0.05;
            const cur = this._smoothBins[i];
            const k = targetBin > cur ? attackA : releaseA;
            this._smoothBins[i] = lerp(cur, targetBin, k);
        }

        const elapsed = Math.max(0, (nowMs - this.stateStartMs) * 0.001);
        const tgt = this._getEffectiveTarget();

        let liveEnergy = 0;
        if (this.state === 'listening') {
            if (this.simulationMode) {
                liveEnergy = sampleSimulatedAudio(0.5, tSec);
            } else if (audioFresh) {
                liveEnergy = Math.max(this._audioEnergy, this._smoothBins[0] ?? 0);
            } else {
                liveEnergy = 0.05;
            }
        } else if (!this.reducedMotion) {
            if ((this.state === 'pasted' || this.state === 'copied') && elapsed < 0.35)
                liveEnergy = Math.sin((elapsed / 0.35) * Math.PI) * 0.45;
            else if (this.state === 'error' && elapsed < 0.30)
                liveEnergy = Math.sin((elapsed / 0.30) * Math.PI) * 0.30;
        }

        if (this.reducedMotion) {
            this.anim.energy = this.state === 'listening' ? liveEnergy * 0.45 : 0;
            this.anim.halfW = tgt.halfW;
            this.anim.peakH = tgt.peakH + (this.state === 'listening' ? this.anim.energy * 6 : 0);
            this.anim.rimAlpha = tgt.rimAlpha;
            this.anim.horizonAlpha = tgt.horizonAlpha;
            for (let i = 0; i < 3; i++) {
                this.anim.cHi[i] = tgt.cHi[i];
                this.anim.cLo[i] = tgt.cLo[i];
            }
            this.anim.hoverBoost = this.hovered && !this._shouldHideWhenIdle() ? 0.08 : 0;
            return { tSec, elapsed };
        }

        const ease = dtAlpha(0.10, dtSec || (1 / 60));
        const energyEase = dtAlpha(0.18, dtSec || (1 / 60));
        const colorEase = dtAlpha(0.09, dtSec || (1 / 60));

        this.anim.energy = lerp(this.anim.energy, liveEnergy, energyEase);
        this.anim.halfW = lerp(this.anim.halfW, tgt.halfW, ease);
        this.anim.peakH = lerp(this.anim.peakH, tgt.peakH + this.anim.energy * 12, ease);
        this.anim.rimAlpha = lerp(this.anim.rimAlpha, tgt.rimAlpha, ease);
        this.anim.horizonAlpha = lerp(this.anim.horizonAlpha, tgt.horizonAlpha, ease);
        this.anim.hoverBoost = lerp(
            this.anim.hoverBoost,
            (this.hovered && !this._shouldHideWhenIdle()) ? 0.08 : 0,
            ease
        );

        for (let i = 0; i < 3; i++) {
            this.anim.cHi[i] = lerp(this.anim.cHi[i], tgt.cHi[i], colorEase);
            this.anim.cLo[i] = lerp(this.anim.cLo[i], tgt.cLo[i], colorEase);
        }

        // Clamp tiny residual tails cleanly to 0 when hidden
        if (this._shouldHideWhenIdle() && this.anim.peakH < 0.12 && this.anim.horizonAlpha < 0.01) {
            this.anim.peakH = 0;
            this.anim.rimAlpha = 0;
            this.anim.horizonAlpha = 0;
            this.anim.energy = 0;
        }

        return { tSec, elapsed };
    }

    isSettled() {
        const tgt = this._getEffectiveTarget();
        if (Math.abs(this.anim.halfW - tgt.halfW) > 0.25)
            return false;
        if (Math.abs(this.anim.peakH - tgt.peakH) > 0.25)
            return false;
        if (Math.abs(this.anim.rimAlpha - tgt.rimAlpha) > 0.004)
            return false;
        if (Math.abs(this.anim.horizonAlpha - tgt.horizonAlpha) > 0.008)
            return false;
        const targetHover = (this.hovered && !this._shouldHideWhenIdle()) ? 0.08 : 0;
        if (Math.abs(this.anim.hoverBoost - targetHover) > 0.004)
            return false;
        for (let i = 0; i < 3; i++) {
            if (Math.abs(this.anim.cHi[i] - tgt.cHi[i]) > 0.6)
                return false;
            if (Math.abs(this.anim.cLo[i] - tgt.cLo[i]) > 0.6)
                return false;
        }
        return true;
    }

    /**
     * Adaptive timer interval in milliseconds, or `null` when timer should be stopped (0% CPU).
     */
    recommendedIntervalMs(nowMs) {
        if (this._shouldHideWhenIdle() && this.isSettled())
            return null;

        if (this.reducedMotion) {
            // In reduced motion, only redraw on active listening audio frames or while decaying
            if (this.state === 'listening') {
                const audioFresh = (nowMs - this._lastAudioMs) <= AUDIO_STALE_MS;
                return audioFresh ? 33 : null;
            }
            return null;
        }

        if (this.state === 'idle') {
            // 60 Hz while transitioning back to idle; gentle 15 Hz for slow sin(t*1.8) breathing
            return this.isSettled() ? 66 : 16;
        }

        // Active states (listening, transcribing, pasted, copied, error): silky 60 Hz
        return 16;
    }

    isVisuallyEmpty() {
        return this.anim.peakH <= 0.15 && this.anim.horizonAlpha <= 0.005;
    }

    /**
     * Tight logical-pixel bounding box of the active bell curve for click-through hit region.
     * Transparent outer corners of the 480x110 canvas remain 100% click-through.
     */
    getHitRect() {
        if (this.isVisuallyEmpty() || this._shouldHideWhenIdle())
            return { x: 0, y: CANVAS_HEIGHT, width: 0, height: 0 };

        const cx = CANVAS_WIDTH / 2;
        const padX = 4;
        const padTop = 4;
        const w = Math.min(CANVAS_WIDTH, Math.ceil((this.anim.halfW + padX) * 2));
        const h = Math.min(CANVAS_HEIGHT, Math.max(18, Math.ceil(this.anim.peakH + padTop)));
        return {
            x: Math.round(cx - w / 2),
            y: Math.round(CANVAS_HEIGHT - h),
            width: w,
            height: h,
        };
    }

    /**
     * Exact point-in-curve check in logical canvas coordinates [0..480, 0..110].
     */
    isPointInsideCurve(lx, ly) {
        if (this.isVisuallyEmpty() || ly < 0 || ly > CANVAS_HEIGHT)
            return false;
        const cx = CANVAS_WIDTH / 2;
        const dx = Math.abs(lx - cx);
        if (dx > this.anim.halfW)
            return false;
        const lut = buildCurveTopYLut(cx, CANVAS_HEIGHT, this.anim.halfW, this.anim.peakH, lx - 0.5, 1, 1);
        return ly >= lut[0] - 2;
    }

    /**
     * Screen-reader accessible name (strictly non-visual; zero text is painted on canvas).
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
            return this.detail
                ? `Inkwisp Dock — Error: ${this.detail}`
                : 'Inkwisp Dock — Dictation error.';
        case 'idle':
        default:
            return 'Inkwisp Dock — Idle. Activate to start speech dictation.';
        }
    }
}
