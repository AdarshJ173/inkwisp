/**
 * Pure GJS + Cairo renderer for Inkwisp Dock's compact 120x16 pure-black tapered tab.
 *
 * - Inside GNOME Shell (`extension.js`), the persistent pure-black tapered silhouette
 *   (`tab-shape.svg`) and 5 white vertical equalizer bars are native `St.Widget` actors
 *   completely independent of Cairo repaints; `renderGlyph()` renders only the compact
 *   centered status micro-glyph (`pasted` emerald checkmark, `copied` ice-cyan clipboard,
 *   `error` crimson cross) on a tiny `28x14` `St.DrawingArea`.
 * - For offline unit tests and headless preview generation, `render()` draws the exact
 *   identical `120x16` tapered pure-black tab, 5 white equalizer bars, and status glyphs.
 *
 * Zero GNOME Shell / GTK imports.
 */

import cairo from 'cairo';
import {
    BAR_COUNT,
    CANVAS_HEIGHT,
    CANVAS_WIDTH,
    clamp,
} from './state.js';

export const BAR_X_CENTERS = Object.freeze([48, 54, 60, 66, 72]);
export const BAR_WIDTH = 1.2;

/**
 * Trace the exact 120x16 pure-black tapered-shoulder flat-top silhouette matching tab-shape.svg.
 */
export function traceTabSilhouette(cr, w, h) {
    const sx = w / CANVAS_WIDTH;
    const sy = h / CANVAS_HEIGHT;

    cr.newPath();
    cr.moveTo(0 * sx, 16 * sy);
    cr.curveTo(8 * sx, 16 * sy, 11.5 * sx, 10.5 * sy, 16 * sx, 4.5 * sy);
    cr.curveTo(18.2 * sx, 1.4 * sy, 20.6 * sx, 0 * sy, 24.5 * sx, 0 * sy);
    cr.lineTo(95.5 * sx, 0 * sy);
    cr.curveTo(99.4 * sx, 0 * sy, 101.8 * sx, 1.4 * sy, 104 * sx, 4.5 * sy);
    cr.curveTo(108.5 * sx, 10.5 * sy, 112 * sx, 16 * sy, 120 * sx, 16 * sy);
    cr.closePath();
}

export class DockRenderer {
    /**
     * Draw ONLY the centered compact status micro-glyph (`pasted`, `copied`, `error`)
     * onto a small transparent `St.DrawingArea` centered inside the 120x16 native tab.
     */
    renderGlyph(cr, widthPx, heightPx, dpr, state) {
        const scale = dpr > 0 ? dpr : 1;
        const cx = widthPx * 0.5;
        const cy = heightPx * 0.5;

        cr.save();
        cr.setOperator(cairo.Operator.CLEAR);
        cr.paint();
        cr.restore();
        cr.setOperator(cairo.Operator.OVER);

        this._drawStatusGlyph(cr, cx, cy, scale, state);
    }

    /**
     * Draw a full standalone 120x16 tab frame (for offline tests & 2x preview rendering)
     * matching the live GNOME Shell `tab-shape.svg` + 5 native white `St.Widget` bars.
     */
    render(cr, widthPx, heightPx, dpr, dockState, _timing = null) {
        const scale = dpr > 0 ? dpr : 1;
        const w = widthPx > 0 ? widthPx : Math.round(CANVAS_WIDTH * scale);
        const h = heightPx > 0 ? heightPx : Math.round(CANVAS_HEIGHT * scale);

        cr.save();
        cr.setOperator(cairo.Operator.CLEAR);
        cr.paint();
        cr.restore();
        cr.setOperator(cairo.Operator.OVER);

        if (dockState.isVisuallyEmpty())
            return;

        // 1. Pure #000000 tapered-shoulder flat-top hardware tab silhouette
        traceTabSilhouette(cr, w, h);
        cr.setSourceRGBA(0, 0, 0, 1.0);
        cr.fill();

        // Whisper-subtle dark-window edge hairline (zero glow, zero big outline)
        const sx = w / CANVAS_WIDTH;
        const sy = h / CANVAS_HEIGHT;
        cr.save();
        cr.newPath();
        cr.moveTo(0.5 * sx, 15.8 * sy);
        cr.curveTo(8.3 * sx, 15.8 * sy, 11.8 * sx, 10.4 * sy, 16.2 * sx, 4.6 * sy);
        cr.curveTo(18.3 * sx, 1.6 * sy, 20.6 * sx, 0.35 * sy, 24.5 * sx, 0.35 * sy);
        cr.lineTo(95.5 * sx, 0.35 * sy);
        cr.curveTo(99.4 * sx, 0.35 * sy, 101.7 * sx, 1.6 * sy, 103.8 * sx, 4.6 * sy);
        cr.curveTo(108.2 * sx, 10.4 * sy, 111.7 * sx, 15.8 * sy, 119.5 * sx, 15.8 * sy);
        cr.setSourceRGBA(1, 1, 1, 0.11);
        cr.setLineWidth(0.7 * scale);
        cr.stroke();
        cr.restore();

        const st = dockState.state;
        const cy = h * 0.5;

        // 2. Five crisp thin white vertical equalizer bars (listening / transcribing / subtle idle)
        if (st === 'listening' || st === 'transcribing' || st === 'idle') {
            const alpha = st === 'listening' ? 1.0 : (st === 'transcribing' ? 0.86 : 0.36);
            const bars = dockState.getBarHeights();
            const bw = BAR_WIDTH * scale;
            cr.save();
            cr.setSourceRGBA(1, 1, 1, alpha);
            cr.setLineCap(cairo.LineCap.ROUND);
            cr.setLineWidth(bw);
            for (let i = 0; i < BAR_COUNT; i++) {
                const bh = clamp(bars[i] ?? 0, 1, CANVAS_HEIGHT - 2) * scale;
                const x = BAR_X_CENTERS[i] * sx;
                const halfH = Math.max(0.5 * scale, (bh - bw) * 0.5);
                cr.newPath();
                cr.moveTo(x, cy - halfH);
                cr.lineTo(x, cy + halfH);
                cr.stroke();
            }
            cr.restore();
            return;
        }

        // 3. Compact status micro-glyph (pasted / copied / error)
        this._drawStatusGlyph(cr, w * 0.5, cy, scale, st);
    }

    _drawStatusGlyph(cr, cx, cy, scale, state) {
        if (state === 'pasted') {
            // Crisp compact emerald checkmark (#30d158)
            const s = 3.2 * scale;
            cr.save();
            cr.setLineCap(cairo.LineCap.ROUND);
            cr.setLineJoin(cairo.LineJoin.ROUND);
            cr.setSourceRGBA(48 / 255, 209 / 255, 88 / 255, 1.0);
            cr.setLineWidth(1.5 * scale);
            cr.newPath();
            cr.moveTo(cx - s, cy + 0.15 * s);
            cr.lineTo(cx - 0.2 * s, cy + 0.9 * s);
            cr.lineTo(cx + 1.15 * s, cy - 0.75 * s);
            cr.stroke();
            cr.restore();
        } else if (state === 'copied') {
            // Crisp compact ice-cyan double-sheet clipboard (#5ac8fa)
            const s = 2.6 * scale;
            const fx = cx - s * 0.85;
            const fy = cy - s * 0.45;
            const fw = s * 1.3;
            const fh = s * 1.5;
            const r = 0.8 * scale;
            const ox = s * 0.48;
            const oy = -s * 0.48;

            cr.save();
            cr.setLineCap(cairo.LineCap.ROUND);
            cr.setLineJoin(cairo.LineJoin.ROUND);
            cr.setSourceRGBA(90 / 255, 200 / 255, 250 / 255, 1.0);
            cr.setLineWidth(1.25 * scale);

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
            cr.moveTo(bx, fy - 0.1 * scale);
            cr.lineTo(bx, by + r);
            cr.arc(bx + r, by + r, r, Math.PI, Math.PI * 1.5);
            cr.lineTo(bx + fw - r, by);
            cr.arc(bx + fw - r, by + r, r, -Math.PI / 2, 0);
            cr.lineTo(bx + fw, by + fh - r);
            cr.arc(bx + fw - r, by + fh - r, r, 0, Math.PI / 2);
            cr.lineTo(fx + fw + 0.1 * scale, by + fh);
            cr.stroke();
            cr.restore();
        } else if (state === 'error') {
            // Crisp compact surgical crimson cross (#ff453a)
            const s = 2.7 * scale;
            cr.save();
            cr.setLineCap(cairo.LineCap.ROUND);
            cr.setSourceRGBA(1.0, 69 / 255, 58 / 255, 1.0);
            cr.setLineWidth(1.5 * scale);
            cr.newPath();
            cr.moveTo(cx - s, cy - s);
            cr.lineTo(cx + s, cy + s);
            cr.moveTo(cx + s, cy - s);
            cr.lineTo(cx - s, cy + s);
            cr.stroke();
            cr.restore();
        }
    }
}
