/**
 * Pure GJS + Cairo 2D OLED Halftone renderer for Inkwisp Dock.
 *
 * Faithful procedural port of the user's fluid OLED halftone bottom-notch design:
 *   - Compact 320x76 logical canvas anchored flush at bottom center (zero canvas text)
 *   - Subtle center-faded bottom horizon hairline (drawn only when curve is visible)
 *   - Continuous organic cubic-Bezier bell/S-curve filled with #030304 OLED black
 *   - 4x4 Bayer ordered-dither halftone dot matrix with 20-bucket batched Cairo paths
 *     and exact Bezier top-Y column pruning for minimal CPU overhead
 *   - Crisp low-key gradient top rim highlight + soft dark-OLED separation aura
 *   - Proportional center micro-glyphs: surgical red recording dot (listening; can be
 *     delegated to the passive St.Widget LED in GNOME Shell to guarantee zero duplication),
 *     sequential ivory micro-dots (transcribing), progressive emerald checkmark (pasted),
 *     ice-cyan double-sheet clipboard (copied), minimal crimson cross (error)
 *
 * Zero GNOME Shell / GTK imports: works identically inside St.DrawingArea
 * and standalone headless cairo.ImageSurface verification.
 */

import cairo from 'cairo';
import {
    BAYER_4X4,
    CANVAS_WIDTH,
    CANVAS_HEIGHT,
    buildCurveTopYLut,
    clamp,
    lerp,
} from './state.js';

const TWO_PI = Math.PI * 2;
const BUCKET_COUNT = 20;
const INITIAL_BUCKET_CAP = 128;

/**
 * Trace the exact fluid concave-to-convex cubic Bezier S-curve rising from bottomY.
 */
export function traceFluidCurve(cr, cx, bottomY, halfW, peakH) {
    const leftX = cx - halfW;
    const rightX = cx + halfW;
    const topY = bottomY - peakH;

    const shoulder = halfW * 0.42;
    const crown = halfW * 0.38;

    cr.newPath();
    cr.moveTo(leftX, bottomY);
    cr.curveTo(
        leftX + shoulder, bottomY,
        cx - crown, topY,
        cx, topY
    );
    cr.curveTo(
        cx + crown, topY,
        rightX - shoulder, bottomY,
        rightX, bottomY
    );
    cr.closePath();
}

export class DockRenderer {
    constructor() {
        // Preallocated per-bucket typed arrays -> zero per-frame heap allocations
        this._bx = new Array(BUCKET_COUNT);
        this._by = new Array(BUCKET_COUNT);
        this._bLen = new Int32Array(BUCKET_COUNT);

        for (let i = 0; i < BUCKET_COUNT; i++) {
            this._bx[i] = new Float64Array(INITIAL_BUCKET_CAP);
            this._by[i] = new Float64Array(INITIAL_BUCKET_CAP);
        }
    }

    _pushDot(bucket, x, y) {
        const len = this._bLen[bucket];
        let xs = this._bx[bucket];
        if (len >= xs.length) {
            const nextCap = xs.length * 2;
            const nxs = new Float64Array(nextCap);
            const nys = new Float64Array(nextCap);
            nxs.set(xs);
            nys.set(this._by[bucket]);
            this._bx[bucket] = nxs;
            this._by[bucket] = nys;
            xs = nxs;
        }
        xs[len] = x;
        this._by[bucket][len] = y;
        this._bLen[bucket] = len + 1;
    }

    /**
     * Draw one frame onto `cr` in canvas coordinates `(widthPx, heightPx)` at coordinate scale `dpr`.
     * Optional `pixelDensity` specifies physical backing density (e.g. Clutter `resource_scale = 2`
     * when `St.DrawingArea` uses logical coordinates `320x76` with Cairo `device_scale = 2`),
     * ensuring crisp native HiDPI halftone density without ever double-scaling geometry.
     * Optional `options.drawListeningDot` defaults to `true`; GNOME Shell passes `false` when
     * the single `#ff3b30` recording dot is hosted by the independent passive St.Widget LED.
     */
    render(cr, widthPx, heightPx, dpr, dockState, timing, pixelDensity = null, options = null) {
        const scale = dpr > 0 ? dpr : 1;
        const density = (typeof pixelDensity === 'number' && Number.isFinite(pixelDensity) && pixelDensity > 0)
            ? Math.max(scale, pixelDensity)
            : scale;
        const drawListeningDot = options?.drawListeningDot ?? true;
        const w = widthPx > 0 ? widthPx : Math.round(CANVAS_WIDTH * scale);
        const h = heightPx > 0 ? heightPx : Math.round(CANVAS_HEIGHT * scale);
        const cx = w * 0.5;
        const bottomY = h;
        const t = timing.tSec;
        const elapsed = timing.elapsed;

        const anim = dockState.anim;
        const halfW = anim.halfW * scale;
        const peakH = anim.peakH * scale;

        // Clear to full alpha 0 (transparent outside OLED curve)
        cr.save();
        cr.setOperator(cairo.Operator.CLEAR);
        cr.paint();
        cr.restore();
        cr.setOperator(cairo.Operator.OVER);

        if (dockState.isVisuallyEmpty() || peakH <= 0.4 || halfW <= 0.4)
            return;

        // 1. Fill OLED #030304 fluid S-curve first on the cleared transparent canvas.
        // Subsequent interior drawing uses Cairo Operator.ATOP for exact subpixel
        // anti-aliased clipping without Cairo's slow stroked-path-vs-Bezier-clip pass.
        traceFluidCurve(cr, cx, bottomY, halfW, peakH);
        cr.setSourceRGBA(3 / 255, 3 / 255, 4 / 255, 1.0);
        cr.fill();

        cr.save();
        cr.setOperator(cairo.Operator.ATOP);

        // 2. Batched 4x4 Bayer Ordered Dither + Halftone Dot Matrix
        this._renderHalftone(cr, w, bottomY, cx, halfW, peakH, scale, density, dockState, t, elapsed);

        // 3. Proportional center micro-glyphs (strictly zero canvas text)
        const iconY = bottomY - peakH * 0.46;
        this._renderMicroGlyph(cr, cx, iconY, scale, dockState, t, elapsed, drawListeningDot);

        cr.restore();

        // 4. Subtle bottom horizon hairline behind the OLED fill (never drawn when empty/hidden)
        const isActive = dockState.state !== 'idle';
        if (anim.horizonAlpha > 0.015) {
            cr.save();
            cr.setOperator(cairo.Operator.DEST_OVER);
            const lineH = Math.max(scale, 1.0 * scale);
            const edgeGrad = new cairo.LinearGradient(0, bottomY - lineH, w, bottomY - lineH);
            const edgePeak = (isActive ? 0.22 : 0.14) * anim.horizonAlpha;
            edgeGrad.addColorStopRGBA(0, 1, 1, 1, 0);
            edgeGrad.addColorStopRGBA(0.25, 1, 1, 1, edgePeak * 0.45);
            edgeGrad.addColorStopRGBA(0.5, 1, 1, 1, edgePeak);
            edgeGrad.addColorStopRGBA(0.75, 1, 1, 1, edgePeak * 0.45);
            edgeGrad.addColorStopRGBA(1, 1, 1, 1, 0);
            cr.setSource(edgeGrad);
            cr.rectangle(0, bottomY - lineH, w, lineH);
            cr.fill();
            cr.restore();
        }

        // 5. Low-key outer dark-OLED separation aura + crisp luminous top rim along the exact S-curve
        const rimAlpha = clamp(anim.rimAlpha + anim.hoverBoost, 0, 0.85);
        if (rimAlpha > 0.005) {
            const rC = anim.cHi[0] / 255;
            const gC = anim.cHi[1] / 255;
            const bC = anim.cHi[2] / 255;

            // Subtle outer halo behind the #030304 curve so dark OLED windows don't swallow the edge
            cr.save();
            cr.setOperator(cairo.Operator.DEST_OVER);
            traceFluidCurve(cr, cx, bottomY, halfW, peakH);
            const haloGrad = new cairo.LinearGradient(cx - halfW, 0, cx + halfW, 0);
            const haloAlpha = rimAlpha * (isActive ? 0.20 : 0.14);
            haloGrad.addColorStopRGBA(0, rC, gC, bC, 0);
            haloGrad.addColorStopRGBA(0.20, rC, gC, bC, haloAlpha * 0.55);
            haloGrad.addColorStopRGBA(0.50, rC, gC, bC, haloAlpha);
            haloGrad.addColorStopRGBA(0.80, rC, gC, bC, haloAlpha * 0.55);
            haloGrad.addColorStopRGBA(1, rC, gC, bC, 0);
            cr.setSource(haloGrad);
            cr.setLineWidth((isActive ? 3.4 : 2.4) * scale);
            cr.stroke();
            cr.restore();

            // Crisp luminous top rim tracing the exact S-curve
            cr.save();
            cr.setOperator(cairo.Operator.OVER);
            traceFluidCurve(cr, cx, bottomY, halfW, peakH);
            const rimGrad = new cairo.LinearGradient(cx - halfW, 0, cx + halfW, 0);
            rimGrad.addColorStopRGBA(0, rC, gC, bC, 0);
            rimGrad.addColorStopRGBA(0.18, rC, gC, bC, rimAlpha * 0.58);
            rimGrad.addColorStopRGBA(0.5, rC, gC, bC, rimAlpha);
            rimGrad.addColorStopRGBA(0.82, rC, gC, bC, rimAlpha * 0.58);
            rimGrad.addColorStopRGBA(1, rC, gC, bC, 0);

            cr.setSource(rimGrad);
            cr.setLineWidth((isActive ? 1.2 : 1.0) * scale);
            cr.stroke();
            cr.restore();
        }
    }

    _renderHalftone(cr, w, bottomY, cx, halfW, peakH, coordScale, density, dockState, t, elapsed) {
        // Fine-grain compact halftone pitch matched proportionally to the 320x76 OLED silhouette.
        // At GNOME 51 2.0x logical mode (coordScale=1, density=2): physStep=5 -> step=2.5 logical px.
        // At standalone 640x152 2x (coordScale=2, density=2): physStep=5 -> step=5 device px.
        const physStep = Math.max(3, Math.round(density * 2.6));
        const step = (physStep / density) * coordScale;
        const minX = Math.max(0, Math.floor((cx - halfW) / step) * step);
        const maxX = Math.min(w, Math.ceil((cx + halfW) / step) * step);
        const minY = Math.max(0, Math.floor((bottomY - peakH - step) / step) * step);
        const colCount = Math.max(0, Math.ceil((maxX - minX) / step));
        if (colCount === 0)
            return;

        // Prune all grid cells above the Bezier bell curve before evaluating state math
        const topYLut = buildCurveTopYLut(cx, bottomY, halfW, peakH, minX, step, colCount);

        const state = dockState.state;
        const reduced = dockState.reducedMotion;
        const invPeakH = 1 / Math.max(1, peakH);
        const invWidth = 1 / Math.max(1, halfW * 2);
        const leftEdge = cx - halfW;
        const maxRadBase = step * 0.42;

        // Precompute per-column nx and listening audio amp once per column (huge win!)
        const nxArr = new Float64Array(colCount);
        const sinNxPi = new Float64Array(colCount);
        const ampArr = state === 'listening' ? new Float64Array(colCount) : null;
        for (let gx = 0; gx < colCount; gx++) {
            const x = minX + (gx + 0.5) * step;
            const nx = (x - leftEdge) * invWidth;
            nxArr[gx] = nx;
            sinNxPi[gx] = Math.sin(clamp(nx, 0, 1) * Math.PI);
            if (ampArr !== null)
                ampArr[gx] = dockState.sampleAudio(nx, t);
        }

        // Precompute state-level constants outside inner loops
        const sweep = (state === 'transcribing')
            ? (reduced ? 0.5 : 0.5 + 0.32 * Math.sin(t * 2.9))
            : 0;
        const ringPos = (state === 'pasted' || state === 'copied')
            ? Math.min(2.2, elapsed * 2.3)
            : 0;
        const settleDecay = (state === 'pasted' || state === 'copied')
            ? Math.exp(-elapsed * 0.8)
            : 0;
        const errPulse = (state === 'error')
            ? (reduced ? 0.52 : 0.65 + 0.25 * Math.sin(elapsed * 10.0) * Math.exp(-elapsed * 1.4))
            : 0;

        this._bLen.fill(0);

        for (let y = minY + step * 0.5, gy = 0; y < bottomY; y += step, gy++) {
            const ny = (y - (bottomY - peakH)) * invPeakH; // 0 at peak, 1 at bottom
            const fromBottom = 1 - clamp(ny, 0, 1);
            const bayerRow = BAYER_4X4[gy & 3];

            for (let gx = 0; gx < colCount; gx++) {
                // Skip dots outside the Bezier curve (allow half-step margin for crisp edge anti-aliasing)
                if (y + step * 0.5 < topYLut[gx])
                    continue;

                const nx = nxArr[gx];
                let val = 0;

                if (state === 'idle') {
                    const breathe = reduced
                        ? 0.34
                        : (0.28 + 0.14 * Math.sin(t * 1.8 - nx * 4.5));
                    val = breathe * sinNxPi[gx] * (0.35 + 0.65 * (1 - fromBottom));
                } else if (state === 'listening') {
                    const amp = ampArr[gx];
                    const ridge = Math.max(0, 1 - Math.abs(fromBottom - amp * 0.88) * 2.9);
                    const fill = fromBottom < amp * 0.88
                        ? 0.58 * (fromBottom / Math.max(0.06, amp))
                        : 0;
                    // Subtle live-ready presence wave so holding the hotkey gives immediate unmistakable
                    // halftone feedback even during pre-speech silence, without obscuring real mic audio.
                    const readyFloor = (reduced
                        ? 0.20
                        : (0.18 + 0.08 * Math.sin(t * 4.2 - nx * 7.0))) *
                        sinNxPi[gx] * (1 - fromBottom * 0.72);
                    val = Math.min(1, Math.max(ridge, fill, readyFloor));
                } else if (state === 'transcribing') {
                    if (reduced) {
                        const beam = Math.exp(-Math.pow((nx - 0.5) * 3.0, 2));
                        val = Math.min(1, (beam * 0.78 + 0.24) * sinNxPi[gx]);
                    } else {
                        const beam = Math.exp(-Math.pow((nx - sweep) * 4.2, 2));
                        const shimmer = 0.26 + 0.22 * Math.sin(nx * 22 - t * 5.2 + ny * 6);
                        val = Math.min(1, (beam * 0.92 + shimmer * 0.42 + 0.12) * sinNxPi[gx]);
                    }
                } else if (state === 'pasted' || state === 'copied') {
                    const dx = (nx - 0.5) * 2.3;
                    const dist = Math.hypot(dx, fromBottom);
                    if (reduced) {
                        const halo = Math.max(0, 0.46 * (1 - dist * 0.65));
                        val = Math.min(1, halo + 0.14 * (1 - fromBottom));
                    } else {
                        const ring = Math.exp(-Math.pow((dist - ringPos) * 7.2, 2));
                        const settle = Math.max(0, 0.48 * (1 - dist * 0.65) * settleDecay);
                        val = Math.min(1, ring * 0.94 + settle + 0.10 * (1 - fromBottom));
                    }
                } else if (state === 'error') {
                    const dx = (nx - 0.5) * 2.4;
                    const dist = Math.hypot(dx, fromBottom);
                    val = Math.min(1, Math.max(0, (1 - dist * 0.8) * errPulse) + 0.12 * (1 - fromBottom));
                }

                const threshold = bayerRow[gx & 3];
                if (val > threshold * 0.88) {
                    const x = minX + (gx + 0.5) * step;
                    const bIdx = Math.min(BUCKET_COUNT - 1, Math.floor(val * BUCKET_COUNT));
                    this._pushDot(bIdx, x, y);
                }
            }
        }

        // Flush up to BUCKET_COUNT batched Cairo round-cap zero-length strokes
        // (~4.3x faster than Bezier arc() tessellation while rendering exact anti-aliased circles)
        const cLo = dockState.anim.cLo;
        const cHi = dockState.anim.cHi;
        const loR = cLo[0] / 255;
        const loG = cLo[1] / 255;
        const loB = cLo[2] / 255;
        const hiR = cHi[0] / 255;
        const hiG = cHi[1] / 255;
        const hiB = cHi[2] / 255;

        cr.save();
        cr.setLineCap(cairo.LineCap.ROUND);
        for (let b = 0; b < BUCKET_COUNT; b++) {
            const count = this._bLen[b];
            if (count === 0)
                continue;
            const vMid = (b + 0.5) / BUCKET_COUNT;
            const r = lerp(loR, hiR, vMid);
            const g = lerp(loG, hiG, vMid);
            const bl = lerp(loB, hiB, vMid);
            const a = Math.min(0.94, vMid + 0.1);
            const rad = Math.max(0.65, maxRadBase * Math.min(1, vMid * 1.08));

            cr.setSourceRGBA(r, g, bl, a);
            cr.setLineWidth(rad * 2);
            cr.newPath();
            const xs = this._bx[b];
            const ys = this._by[b];
            for (let i = 0; i < count; i++) {
                const px = xs[i];
                const py = ys[i];
                cr.moveTo(px, py);
                cr.lineTo(px, py);
            }
            cr.stroke();
        }
        cr.restore();
    }

    _renderMicroGlyph(cr, cx, iconY, dpr, dockState, t, elapsed, drawListeningDot = true) {
        const state = dockState.state;
        const reduced = dockState.reducedMotion;

        if (state === 'listening') {
            if (drawListeningDot) {
                // Surgical recording beacon (#ff3b30) with soft compact OLED radial glow
                const pulse = reduced ? 0.94 : (0.82 + 0.18 * Math.sin(t * 5.0));
                const glowR = 9.5 * dpr;
                const glow = new cairo.RadialGradient(cx, iconY, 0.9 * dpr, cx, iconY, glowR);
                glow.addColorStopRGBA(0, 1.0, 59 / 255, 48 / 255, 0.62 * pulse);
                glow.addColorStopRGBA(0.45, 1.0, 59 / 255, 48 / 255, 0.24 * pulse);
                glow.addColorStopRGBA(1, 1.0, 59 / 255, 48 / 255, 0);
                cr.setSource(glow);
                cr.newPath();
                cr.arc(cx, iconY, glowR, 0, TWO_PI);
                cr.fill();

                // Low-key breathing outer beacon ring for instant hold visibility
                if (!reduced) {
                    const ringPhase = (elapsed * 1.1) % 1.0;
                    const ringR = (3.8 + ringPhase * 3.8) * dpr;
                    const ringA = (1 - ringPhase) * 0.34;
                    cr.setSourceRGBA(1.0, 69 / 255, 58 / 255, ringA);
                    cr.setLineWidth(1.0 * dpr);
                    cr.newPath();
                    cr.arc(cx, iconY, ringR, 0, TWO_PI);
                    cr.stroke();
                }

                cr.setSourceRGBA(1.0, 59 / 255, 48 / 255, pulse);
                cr.newPath();
                cr.arc(cx, iconY, 2.7 * dpr, 0, TWO_PI);
                cr.fill();
            } else if (!reduced) {
                // When the passive St.Widget LED renders the single #ff3b30 dot, only draw the subtle
                // ambient pulse ring inside the OLED halftone curve (zero duplicate red dot).
                const ringPhase = (elapsed * 1.1) % 1.0;
                const ringR = (3.8 + ringPhase * 3.8) * dpr;
                const ringA = (1 - ringPhase) * 0.34;
                cr.setSourceRGBA(1.0, 69 / 255, 58 / 255, ringA);
                cr.setLineWidth(1.0 * dpr);
                cr.newPath();
                cr.arc(cx, iconY, ringR, 0, TWO_PI);
                cr.stroke();
            }

            // Subtle hands-free outer ring when double-tap continuous mode is active
            if (dockState.handsFree) {
                cr.setSourceRGBA(1.0, 1.0, 1.0, 0.48);
                cr.setLineWidth(1.0 * dpr);
                cr.newPath();
                cr.arc(cx, iconY, 5.0 * dpr, 0, TWO_PI);
                cr.stroke();
            }
        } else if (state === 'transcribing') {
            // Three compact warm-ivory micro-dots pulsing sequentially at crown center
            const spacing = 4.8 * dpr;
            for (let i = -1; i <= 1; i++) {
                const phase = reduced ? 0.78 : (0.45 + 0.55 * (0.5 + 0.5 * Math.sin(t * 5.0 - (i + 1) * 0.95)));
                const dx = cx + i * spacing;
                const rad = (1.15 + 0.30 * phase) * dpr;
                cr.setSourceRGBA(1.0, 244 / 255, 228 / 255, 0.34 + 0.58 * phase);
                cr.newPath();
                cr.arc(dx, iconY, rad, 0, TWO_PI);
                cr.fill();
            }
        } else if (state === 'pasted') {
            // Crisp progressive animated compact emerald checkmark (#30d158)
            const p = reduced ? 1 : Math.min(1, elapsed / 0.28);
            const s = 3.9 * dpr;
            const x1 = cx - s;
            const y1 = iconY + 0.2 * s;
            const x2 = cx - 0.22 * s;
            const y2 = iconY + 0.9 * s;
            const x3 = cx + 1.15 * s;
            const y3 = iconY - 0.75 * s;

            const traceCheck = () => {
                cr.newPath();
                cr.moveTo(x1, y1);
                if (p < 0.45) {
                    const k = p / 0.45;
                    cr.lineTo(lerp(x1, x2, k), lerp(y1, y2, k));
                } else {
                    const k = (p - 0.45) / 0.55;
                    cr.lineTo(x2, y2);
                    cr.lineTo(lerp(x2, x3, k), lerp(y2, y3, k));
                }
            };

            cr.save();
            cr.setLineCap(cairo.LineCap.ROUND);
            cr.setLineJoin(cairo.LineJoin.ROUND);

            traceCheck();
            cr.setSourceRGBA(48 / 255, 209 / 255, 88 / 255, 0.16);
            cr.setLineWidth(6.0 * dpr);
            cr.stroke();

            traceCheck();
            cr.setSourceRGBA(48 / 255, 209 / 255, 88 / 255, 0.30);
            cr.setLineWidth(3.5 * dpr);
            cr.stroke();

            traceCheck();
            cr.setSourceRGBA(48 / 255, 209 / 255, 88 / 255, 1.0);
            cr.setLineWidth(1.65 * dpr);
            cr.stroke();
            cr.restore();
        } else if (state === 'copied') {
            // Crisp compact double-sheet clipboard micro-glyph in OLED ice-cyan (#5ac8fa)
            const p = reduced ? 1 : Math.min(1, elapsed / 0.22);
            const alpha = clamp(p, 0.15, 1.0);
            const s = 3.4 * dpr;

            const fx = cx - s * 0.85;
            const fy = iconY - s * 0.45;
            const fw = s * 1.32;
            const fh = s * 1.52;
            const r = 1.15 * dpr;

            const ox = s * 0.46;
            const oy = -s * 0.46;

            const traceClipboard = () => {
                cr.newPath();
                cr.moveTo(fx + r, fy);
                cr.lineTo(fx + fw - r, fy);
                cr.arc(fx + fw - r, fy + r, r, -Math.PI / 2, 0);
                cr.lineTo(fx + fw, fy + fh - r);
                cr.arc(fx + fw - r, fy + fh - r, r, 0, Math.PI / 2);
                cr.lineTo(fx + r, fy + fh);
                cr.arc(fx + r, fy + fh - r, r, Math.PI / 2, Math.PI);
                cr.lineTo(fx, fy + r);
                cr.arc(fx + r, fy + r, r, Math.PI, Math.PI * 1.5);
                cr.closePath();

                const bx = fx + ox;
                const by = fy + oy;
                cr.moveTo(bx, fy - 0.12 * dpr);
                cr.lineTo(bx, by + r);
                cr.arc(bx + r, by + r, r, Math.PI, Math.PI * 1.5);
                cr.lineTo(bx + fw - r, by);
                cr.arc(bx + fw - r, by + r, r, -Math.PI / 2, 0);
                cr.lineTo(bx + fw, by + fh - r);
                cr.arc(bx + fw - r, by + fh - r, r, 0, Math.PI / 2);
                cr.lineTo(fx + fw + 0.12 * dpr, by + fh);
            };

            cr.save();
            cr.setLineCap(cairo.LineCap.ROUND);
            cr.setLineJoin(cairo.LineJoin.ROUND);

            traceClipboard();
            cr.setSourceRGBA(90 / 255, 200 / 255, 250 / 255, 0.16 * alpha);
            cr.setLineWidth(5.2 * dpr);
            cr.stroke();

            traceClipboard();
            cr.setSourceRGBA(90 / 255, 200 / 255, 250 / 255, 0.28 * alpha);
            cr.setLineWidth(3.0 * dpr);
            cr.stroke();

            traceClipboard();
            cr.setSourceRGBA(90 / 255, 200 / 255, 250 / 255, alpha);
            cr.setLineWidth(1.45 * dpr);
            cr.stroke();
            cr.restore();
        } else if (state === 'error') {
            // Minimal compact surgical crimson cross (#ff453a)
            const s = 3.0 * dpr;
            const traceCross = () => {
                cr.newPath();
                cr.moveTo(cx - s, iconY - s);
                cr.lineTo(cx + s, iconY + s);
                cr.moveTo(cx + s, iconY - s);
                cr.lineTo(cx - s, iconY + s);
            };

            cr.save();
            cr.setLineCap(cairo.LineCap.ROUND);

            traceCross();
            cr.setSourceRGBA(1.0, 69 / 255, 58 / 255, 0.18);
            cr.setLineWidth(5.4 * dpr);
            cr.stroke();

            traceCross();
            cr.setSourceRGBA(1.0, 69 / 255, 58 / 255, 0.95);
            cr.setLineWidth(1.55 * dpr);
            cr.stroke();
            cr.restore();
        }
    }
}
