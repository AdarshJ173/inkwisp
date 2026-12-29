/**
 * Deterministic headless GJS + Cairo preview renderer & CPU cost benchmark for Inkwisp Dock.
 *
 * Renders all 6 states (idle, listening, transcribing, pasted, copied, error) + reduced-motion
 * at native 2x HiDPI (960x220 device px) onto a clean neutral OLED backdrop (ZERO personal desktop,
 * ZERO live mic), composes a cropped visual review contact-sheet strip, and benchmarks Cairo
 * frame-time & single-core CPU cost across active 60 Hz, subtle idle 15 Hz, and 0 Hz modes.
 *
 * Run:
 *   gjs -m dock/tests/render_previews.mjs [out_dir]
 */

import cairo from 'cairo';
import GLib from 'gi://GLib';

import {
    CANVAS_HEIGHT,
    CANVAS_WIDTH,
    DockState,
} from '../gnome-extension/inkwisp-dock@inkwisp.app/state.js';
import { DockRenderer } from '../gnome-extension/inkwisp-dock@inkwisp.app/renderer.js';

const outDir = ARGV[0] || '/tmp/inkwisp-dock-previews';
const publishPath = ARGV[1] || '';
GLib.mkdir_with_parents(outDir, 0o755);

const DPR = 2;
const W = CANVAS_WIDTH * DPR;
const H = CANVAS_HEIGHT * DPR;

const renderer = new DockRenderer();

// Deterministic realistic 24-bin speech spectrum for listening preview
const SAMPLE_SPEECH_BINS = [
    0.86, 0.94, 0.78, 0.88, 0.72, 0.65, 0.74, 0.58,
    0.52, 0.44, 0.49, 0.36, 0.31, 0.27, 0.22, 0.18,
    0.15, 0.12, 0.10, 0.08, 0.07, 0.06, 0.05, 0.05,
];

const CASES = [
    {
        id: 'idle',
        publicLabel: 'Idle',
        label: 'IDLE (SUBTLE RESTING NOTCH)',
        state: 'idle',
        reducedMotion: false,
        stepToMs: 1200,
    },
    {
        id: 'listening',
        publicLabel: 'Listening',
        label: 'LISTENING (REAL 24-BIN WAVEFORM)',
        state: 'listening',
        reducedMotion: false,
        bins: SAMPLE_SPEECH_BINS,
        energy: 0.74,
        stepToMs: 1200,
    },
    {
        id: 'transcribing',
        publicLabel: 'Transcribing',
        label: 'TRANSCRIBING (WARM SWEEP BEAM)',
        state: 'transcribing',
        reducedMotion: false,
        stepToMs: 1050,
    },
    {
        id: 'pasted',
        publicLabel: 'Copied and pasted',
        label: 'PASTED + COPIED (EMERALD CHECK)',
        state: 'pasted',
        reducedMotion: false,
        stepToMs: 320,
    },
    {
        id: 'copied',
        publicLabel: 'Copied only',
        label: 'COPIED ONLY (ICE-CYAN CLIPBOARD)',
        state: 'copied',
        reducedMotion: false,
        stepToMs: 320,
    },
    {
        id: 'error',
        publicLabel: 'Error',
        label: 'ERROR (CRIMSON MICRO-CROSS)',
        state: 'error',
        reducedMotion: false,
        stepToMs: 260,
    },
    {
        id: 'listening_reduced',
        label: 'REDUCED MOTION (LISTENING)',
        state: 'listening',
        reducedMotion: true,
        bins: SAMPLE_SPEECH_BINS,
        energy: 0.68,
        stepToMs: 300,
    },
    {
        id: 'pasted_reduced',
        label: 'REDUCED MOTION (PASTED — 0 FPS)',
        state: 'pasted',
        reducedMotion: true,
        stepToMs: 300,
    },
];

function buildSettledState(spec) {
    const s = new DockState({
        nowMs: 0,
        reducedMotion: spec.reducedMotion,
        idleVisibility: 'subtle',
    });
    s.setConnected(true, 0);
    s.setState(spec.state, 0);
    // Snap base geometry for crisp canonical confirmation frames while preserving elapsed animation
    if (spec.state === 'pasted' || spec.state === 'copied' || spec.state === 'error') {
        s.snapToTarget();
        s.stateStartMs = 0;
        s.lastStepMs = 0;
    }

    let timing = { tSec: 0, elapsed: 0 };
    for (let t = 16; t <= spec.stepToMs; t += 16) {
        if (spec.bins) {
            s.setAudioFrame({
                bins: spec.bins,
                rms: spec.energy * 0.6,
                energy: spec.energy,
                speaking: true,
            }, t);
        }
        timing = s.step(t);
    }
    return { s, timing };
}

const renderedSurfaces = [];

for (const spec of CASES) {
    const { s, timing } = buildSettledState(spec);

    // 1. Render pure transparent dock surface
    const dockSurf = new cairo.ImageSurface(cairo.Format.ARGB32, W, H);
    const dcr = new cairo.Context(dockSurf);
    renderer.render(dcr, W, H, DPR, s, timing);
    dcr.$dispose();

    // 2. Composite onto neutral OLED backdrop (no personal desktop) for standalone inspection
    const cardSurf = new cairo.ImageSurface(cairo.Format.ARGB32, W, H);
    const ccr = new cairo.Context(cardSurf);
    ccr.setSourceRGB(0, 0, 0);
    ccr.paint();
    ccr.setSourceSurface(dockSurf, 0, 0);
    ccr.paint();
    ccr.$dispose();

    const filePath = GLib.build_filenamev([outDir, `dock_${spec.id}.png`]);
    cardSurf.writeToPNG(filePath);
    renderedSurfaces.push({ spec, surface: dockSurf, filePath });
}

// 3. Compose a crisp 2-column visual review contact sheet on neutral dark backdrop
const COLS = 2;
const ROWS = Math.ceil(renderedSurfaces.length / COLS);
const PAD = 28;
const LABEL_H = 34;
const CELL_W = W;
const CELL_H = H + LABEL_H;
const SHEET_W = PAD + COLS * (CELL_W + PAD);
const SHEET_H = PAD + ROWS * (CELL_H + PAD);

const sheet = new cairo.ImageSurface(cairo.Format.ARGB32, SHEET_W, SHEET_H);
const scr = new cairo.Context(sheet);

// Neutral dark slate backdrop around OLED black cards so boundaries & hairline are clearly visible
scr.setSourceRGB(14 / 255, 15 / 255, 19 / 255);
scr.paint();

for (let i = 0; i < renderedSurfaces.length; i++) {
    const col = i % COLS;
    const row = Math.floor(i / COLS);
    const x = PAD + col * (CELL_W + PAD);
    const y = PAD + row * (CELL_H + PAD);
    const { spec, surface } = renderedSurfaces[i];

    // Label (strictly on the test sheet, NEVER on the dock itself)
    scr.setSourceRGBA(0.72, 0.74, 0.80, 1.0);
    scr.selectFontFace('monospace', cairo.FontSlant.NORMAL, cairo.FontWeight.BOLD);
    scr.setFontSize(17);
    scr.moveTo(x + 4, y + 22);
    scr.showText(spec.label);

    // Pure OLED #000000 card showing exact flush bottom-edge dock
    const cardY = y + LABEL_H;
    scr.setSourceRGB(0, 0, 0);
    scr.rectangle(x, cardY, CELL_W, H);
    scr.fill();

    scr.setSourceSurface(surface, x, cardY);
    scr.paint();

    // Subtle 1px card border
    scr.setSourceRGBA(1, 1, 1, 0.12);
    scr.setLineWidth(1);
    scr.rectangle(x + 0.5, cardY + 0.5, CELL_W - 1, H - 1);
    scr.stroke();
}
scr.$dispose();

const stripPath = GLib.build_filenamev([outDir, 'preview_strip.png']);
sheet.writeToPNG(stripPath);

// 3b. Optional clean human-facing 6-state contact sheet on neutral gray backdrop
// (shows exact OLED black silhouette emerging flush from the bottom edge, zero debug jargon)
if (publishPath) {
    const pubDir = GLib.path_get_dirname(publishPath);
    GLib.mkdir_with_parents(pubDir, 0o755);

    const publicItems = renderedSurfaces.filter(item => Boolean(item.spec.publicLabel));
    const pCols = 2;
    const pRows = Math.ceil(publicItems.length / pCols);
    const pPad = 32;
    const pLabelH = 38;
    const pRadius = 14;
    const pCardW = W;
    const pCardH = H;
    const pSheetW = pPad + pCols * (pCardW + pPad);
    const pSheetH = pPad + pRows * (pCardH + pLabelH + pPad);

    const pubSurf = new cairo.ImageSurface(cairo.Format.ARGB32, pSheetW, pSheetH);
    const pcr = new cairo.Context(pubSurf);

    // Clean neutral studio gray outer backdrop
    pcr.setSourceRGB(24 / 255, 25 / 255, 29 / 255);
    pcr.paint();

    const traceRoundRect = (ctx, rx, ry, rw, rh, rad) => {
        ctx.newPath();
        ctx.moveTo(rx + rad, ry);
        ctx.lineTo(rx + rw - rad, ry);
        ctx.arc(rx + rw - rad, ry + rad, rad, -Math.PI / 2, 0);
        ctx.lineTo(rx + rw, ry + rh - rad);
        ctx.arc(rx + rw - rad, ry + rh - rad, rad, 0, Math.PI / 2);
        ctx.lineTo(rx + rad, ry + rh);
        ctx.arc(rx + rad, ry + rh - rad, rad, Math.PI / 2, Math.PI);
        ctx.lineTo(rx, ry + rad);
        ctx.arc(rx + rad, ry + rad, rad, Math.PI, Math.PI * 1.5);
        ctx.closePath();
    };

    for (let i = 0; i < publicItems.length; i++) {
        const col = i % pCols;
        const row = Math.floor(i / pCols);
        const x = pPad + col * (pCardW + pPad);
        const y = pPad + row * (pCardH + pLabelH + pPad);
        const { spec, surface } = publicItems[i];

        // Simple readable human label above each state card
        pcr.setSourceRGBA(0.88, 0.89, 0.92, 1.0);
        pcr.selectFontFace('sans-serif', cairo.FontSlant.NORMAL, cairo.FontWeight.NORMAL);
        pcr.setFontSize(22);
        pcr.moveTo(x + 4, y + 25);
        pcr.showText(spec.publicLabel);

        const cardY = y + pLabelH;

        // Neutral medium-dark gray viewport backdrop inside card so the true OLED #030304 curved
        // silhouette emerging flush from the bottom edge is unmistakably visible
        pcr.save();
        traceRoundRect(pcr, x, cardY, pCardW, pCardH, pRadius);
        pcr.clip();

        const bgGrad = new cairo.LinearGradient(x, cardY, x, cardY + pCardH);
        bgGrad.addColorStopRGB(0, 44 / 255, 46 / 255, 52 / 255);
        bgGrad.addColorStopRGB(1, 34 / 255, 36 / 255, 42 / 255);
        pcr.setSource(bgGrad);
        pcr.rectangle(x, cardY, pCardW, pCardH);
        pcr.fill();

        // Composite actual untouched transparent OLED dock surface flush at bottom of card
        pcr.setSourceSurface(surface, x, cardY);
        pcr.paint();
        pcr.restore();

        // Subtle crisp card hairline border
        traceRoundRect(pcr, x + 0.5, cardY + 0.5, pCardW - 1, pCardH - 1, pRadius);
        pcr.setSourceRGBA(1, 1, 1, 0.14);
        pcr.setLineWidth(1.5);
        pcr.stroke();
    }
    pcr.$dispose();

    pubSurf.writeToPNG(publishPath);
    print(`Published human-facing 6-state preview: ${publishPath}`);
}

// 4. Real GJS + Cairo CPU / frame-time benchmark at 2x HiDPI (960x220 device px)
function benchState(name, spec, iterations = 300) {
    const { s } = buildSettledState(spec);
    const surf = new cairo.ImageSurface(cairo.Format.ARGB32, W, H);
    const cr = new cairo.Context(surf);

    // Warmup
    for (let i = 0; i < 20; i++) {
        const timing = s.step(2000 + i * 16);
        renderer.render(cr, W, H, DPR, s, timing);
    }

    const timesMs = new Float64Array(iterations);
    for (let i = 0; i < iterations; i++) {
        const tNow = 3000 + i * 16;
        if (spec.bins) {
            s.setAudioFrame({
                bins: spec.bins,
                rms: spec.energy * 0.6,
                energy: spec.energy,
                speaking: true,
            }, tNow);
        }
        const t0 = GLib.get_monotonic_time();
        const timing = s.step(tNow);
        renderer.render(cr, W, H, DPR, s, timing);
        const t1 = GLib.get_monotonic_time();
        timesMs[i] = (t1 - t0) / 1000;
    }
    cr.$dispose();

    const sorted = Array.from(timesMs).sort((a, b) => a - b);
    const avg = sorted.reduce((a, b) => a + b, 0) / sorted.length;
    const p95 = sorted[Math.floor(sorted.length * 0.95)];
    const interval = s.recommendedIntervalMs(3000 + iterations * 16);
    const fps = interval ? (1000 / interval) : 0;
    const cpuPct = (avg * fps) / 10; // avg_ms * fps / 1000ms * 100%

    return { name, avg, p95, fps, cpuPct };
}

print(`Rendered ${renderedSurfaces.length} states + contact sheet to: ${outDir}`);
print(`Preview strip: ${stripPath}`);
print(`\n=== 2x HiDPI (${W}x${H} px) Cairo Frame-Time & Single-Core CPU Benchmark ===`);
for (const idx of [0, 1, 2, 3, 4, 5, 7]) {
    const spec = CASES[idx];
    const b = benchState(spec.id, spec, 250);
    print(
        `  ${b.name.padEnd(16)} avg=${b.avg.toFixed(3)} ms  p95=${b.p95.toFixed(3)} ms  ` +
        `paced=${b.fps.toFixed(1).padStart(4)} FPS  est_cpu=${b.cpuPct.toFixed(2)}% (1 core)`
    );
}
