import Gtk from 'gi://Gtk?version=4.0';
import * as api from './client.js';
import {box, button, center, duration, group, hint, icon, label, language, linkRow, page, style, tool} from './widgets.js';

function paint(cr, width, height, bins) {
    // The resting wave is a static mark. During capture only received audio
    // drives the display; no animation timers or microphone probes at rest.
    const count = Math.max(10, Math.floor((width / 2 - 61) / 6));
    for (let side of [-1, 1]) {
        for (let i = 0; i < count; i++) {
            const p = i / count;
            const pos = width / 2 + side * (51 + i * 6);
            const envelope = Math.pow(1 - p, 0.7);
            const peak = Math.sin(i * 0.4 + side * 0.25);
            const value = bins ? bins[Math.floor(p * bins.length)] ?? 0 :
                0.13 + (0.25 + 0.4 * peak * peak) * (0.57 + 0.39 * Math.sin(i * 1.98));
            const h = Math.max(2, Math.min(height - 4, 2 + envelope * height * value));
            cr.setSourceRGBA(0.64 + 0.27 * p, 0.74 + 0.14 * p, 1, (0.98 - 0.64 * p));
            cr.setLineWidth(2.5);
            cr.setLineCap(1);
            cr.moveTo(pos, height / 2 - h / 2);
            cr.lineTo(pos, height / 2 + h / 2);
            cr.stroke();
        }
    }
}

const outcomes = {pasted: 'Pasted', copied: 'Copied', cancelled: 'Cancelled', user_cancel: 'Cancelled',
    no_speech_recognized: 'No speech detected', microphone_silent: 'Microphone silent',
    asr_failed: 'Transcription failed', sensitive_focus: 'Protected input', screen_locked: 'Screen locked'};

export class Dictation {
    constructor(ctx) {
        this.ctx = ctx;
        const badge = style(box(false, 6, icon('system-lock-screen', 14), label('On device', 'caption-heading')), 'private');
        this.mic = label('Microphone off', 'caption-heading');
        const space = new Gtk.Box({hexpand: true});
        const line = box(false, 6, this.mic, space, badge);
        this.wave = new Gtk.DrawingArea({hexpand: true, content_height: 90});
        this.wave.set_draw_func((_area, cr, w, h) => paint(cr, w, h, this.bins));
        this.action = style(tool('audio-input-microphone', 'Start dictation',
            () => ctx.tryAction(() => this.act())), 'record');
        this.action.halign = center;
        const overlay = new Gtk.Overlay({child: this.wave});
        overlay.add_overlay(this.action);
        this.title = label('Ready to dictate', 'title-1');
        this.subtitle = label('', 'hero-hint');
        this.cancel = button('Cancel', () => ctx.tryAction(() => api.cli('cancel')), 'flat', 'pill');
        for (const w of [this.title, this.subtitle, this.cancel]) w.halign = center;
        this.subtitle.justify = Gtk.Justification.CENTER;
        this.subtitle.max_width_chars = 70;
        this.hero = style(box(true, 5, line, overlay, this.title, this.subtitle, this.cancel), 'hero');
        this.model = linkRow('Speech model', '', 'drive-harddisk', () => ctx.visit(1));
        this.input = linkRow('Microphone', '', 'audio-input-microphone', () => ctx.visit(4));
        this.keys = linkRow('Dictation shortcut', '', 'preferences-desktop-keyboard', () => ctx.visit(4));
        this.receipt = hint('No dictation in this session');
        this.receipt.halign = center;
        this.page = page(this.hero, group('Your setup', this.model, this.input, this.keys), this.receipt);
    }
    async act() {
        const ctx = this.ctx;
        if (ctx.busy || ctx.testing) return ctx.toast('Finish the current operation first.');
        this.action.sensitive = false;
        try {
            if (!ctx.data.configured) ctx.visit(1);
            else if (!ctx.status) await api.startService();
            else if (ctx.status.state === 'listening') await api.cli('stop');
            else if (ctx.active && !ctx.active.installed) ctx.visit(1);
            else await api.cli('start');
        } finally {
            await ctx.refresh();
        }
    }
    audio(msg) {
        if (this.ctx.status?.state !== 'listening') return;
        this.bins = msg.bins;
        this.wave.queue_draw();
        const time = duration(msg.elapsed_ms);
        if (this.title.label !== time) this.title.label = time;
    }
    update() {
        const {status: s, data, dock, active, mics} = this.ctx;
        const listening = s?.state === 'listening';
        const transcribing = s?.state === 'transcribing';
        const missing = !data.configured || (active && !active.installed);
        const hardware = s?.dock_connected && dock?.get_boolean('copilot-key-enabled');
        const shortcut = dock?.get_strv('toggle-shortcut')[0];
        const binding = shortcut ? shortcut.replace(/</g, '').replace(/>/g, ' + ').replace(/v$/, 'V') : '';
        const action = listening ? 'Finish dictation' : missing ? 'Choose a model' : !s ? 'Start service' : 'Start dictation';
        this.action.set_tooltip_text(action);
        this.action.update_property([Gtk.AccessibleProperty.LABEL], [action]);
        this.action.sensitive = !transcribing && !this.ctx.testing;
        this.action.child = icon(!s ? 'media-playback-start' : listening ? 'media-playback-stop'
            : transcribing ? 'content-loading' : missing ? 'folder-download' : 'audio-input-microphone', 31);
        this.mic.label = listening ? 'Listening' : this.ctx.testing ? 'Voice check active' : 'Microphone off';
        if (listening) {
            this.hero.add_css_class('listening');
            if (!this.title.label.includes(':')) this.title.label = '00:00';
            this.subtitle.label = 'Finish to transcribe, or press Escape to discard.';
        } else {
            this.hero.remove_css_class('listening');
            this.bins = null;
            this.wave.queue_draw();
            this.title.label = missing ? 'Choose a speech model' : !s ? 'Start the local service' : transcribing ? 'Transcribing…'
                : s.state === 'error' ? 'Could not dictate'
                : s.state === 'pasted' ? 'Pasted' : s.state === 'copied' ? 'Copied to clipboard'
                : s.state === 'cancelled' ? 'Cancelled' : s.engine_ready ? 'Ready to dictate' : 'Model on standby';
            this.subtitle.label = missing ? 'Click to open the model library.' : !s ? 'Click to start Inkwisp in the background.'
                : s.state === 'error' ? outcomes[s.last_session?.outcome] ?? 'Check your input and model.'
                : transcribing ? 'Processing speech locally.' : hardware ? 'Hold Copilot to speak, or double-tap for hands-free.'
                : 'Click the microphone to start. Click again to copy.';
        }
        this.cancel.visible = listening || transcribing;
        const e = data.engine;
        this.model.title = e.backend === 'tinyasr' ? 'Telegram TinyASR' : active ? 'Cohere Transcribe 2 Nano' : 'Speech model';
        const device = s?.device_name || s?.device || e.device;
        this.model.subtitle = [language(e.language), e.quantization.toUpperCase(), device === 'cpu' ? 'CPU' : device].join('  ·  ');
        this.input.subtitle = mics.find(m => m[0] === data.audio.input_device)?.[1] || data.audio.input_device || 'System default';
        this.keys.subtitle = s?.dock_connected ? [hardware && 'Copilot', binding].filter(Boolean).join('  ·  ') || 'No shortcut set'
            : 'Bind “inkwisp toggle” in your desktop settings';
        const last = s?.last_session;
        this.receipt.label = last ? ['Last dictation', duration(last.recording_ms), outcomes[last.outcome] ?? last.outcome.replaceAll('_', ' '),
            s.last_delivery_ms != null ? s.last_delivery_ms + ' ms to deliver' : ''].filter(Boolean).join('  ·  ')
            : 'No recordings or transcript history are saved.';
    }
    dispose() { this.wave.set_draw_func(null); }
}
