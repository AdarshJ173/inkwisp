import Adw from 'gi://Adw?version=1';
import Gtk from 'gi://Gtk?version=4.0';
import * as api from './client.js';
import {estimate, snapshot} from './ratings.js';
import {box, button, center, choice, confirm, deviceNames, family, group, hint, icon,
    intro, label, language, mib, packName, page, row, style, tool} from './widgets.js';

function meter(name, value, color) {
    const title = label(name, 'caption', 'dim-label');
    title.wrap = false;
    title.hexpand = true;
    const number = label(value == null ? 'N/A' : value.toFixed(name === 'Accuracy' ? 1 : 0), 'caption-heading', 'digits');
    number.wrap = false;
    const line = style(new Gtk.ProgressBar({fraction: (value ?? 0) / 100}), 'meter', color);
    const score = box(true, 6, box(false, 6, title, number), line);
    score.width_request = 92;
    score.hexpand = true;
    return score;
}

function gauges(rating, open) {
    const pair = box(false, 18, meter('Accuracy', rating.accuracy.score, 'accuracy'),
        meter('Speed', rating.speed, 'speed'));
    pair.homogeneous = true;
    const action = style(new Gtk.Button({child: pair, valign: center,
        tooltip_text: 'Scores out of 100. Click for timings, languages and benchmark coverage.'}), 'flat', 'gauge-pair');
    action.connect('clicked', open);
    action.update_property([Gtk.AccessibleProperty.LABEL], [
        'Benchmark details. Accuracy ' + (rating.accuracy.score?.toFixed(1) ?? 'unknown') +
        ' out of 100. Speed ' + (rating.speed ?? 'unknown') + ' out of 100.']);
    return action;
}

function scoreDetails(parent, pack, rating) {
    const d = new Adw.Dialog({title: 'Benchmark details', content_width: 528, content_height: 665});
    const {accuracy, sample, reason, unavailable, hardware} = rating;
    const value = text => style(new Gtk.Label({label: text, xalign: 1}), 'heading', 'digits');
    const byLang = group('Accuracy by language');
    for (const {code, metric, sets, points} of accuracy.rows) {
        byLang.add(row(language(code), points == null ? 'No published tests' :
            sets + (sets === 1 ? ' dataset' : ' datasets') + '  ·  ' + (100 - points).toFixed(1) + '% ' + metric.toUpperCase(),
        value(points == null ? 'N/A' : points.toFixed(1))));
    }
    const specs = [hardware.threads + ' logical processors'];
    if (rating.vramMiB) specs.push((rating.vramMiB / 1024).toFixed(1) + ' GiB dedicated GPU memory');
    const speed = group('Speed on this computer',
        row(hardware.title, specs.join('  ·  '), null, 'computer'),
        row(unavailable ? 'Requires a compatible GPU' : rating.matched ? 'Matching hardware' : 'Reference estimate',
            [reason, sample?.provider].filter(Boolean).join('  ·  '), value((rating.speed ?? 'N/A') + ' / 100')));
    if (sample) {
        speed.add(row('Short speech', 'Median and slow end (95th percentile)',
            value(Math.round(sample.short_ms) + ' / ' + Math.round(sample.short_p95_ms) + ' ms')));
        speed.add(row('Model load', 'Separate from warm recognition',
            value(Math.round(sample.load_ms) + ' ms')));
        speed.add(row('Peak worker memory', 'Resident RAM, not GPU memory',
            value(Math.round(sample.engine_rss_mib) + ' MiB')));
    }
    const caption = rating.matched ? 'Benchmarked on matching hardware, not live.' :
        'Closest available profile, not a measurement of this exact configuration.';
    const source = label('', 'caption');
    source.set_markup('<a href="https://dkaraush.github.io/tinyasr/benchmark.html">Published language benchmarks</a>');
    const scroll = page(intro(packName(pack), 'Accuracy ' + (accuracy.score?.toFixed(1) ?? 'N/A') +
        ' / 100  ·  ' + accuracy.tests + ' tests  ·  ' + accuracy.covered + ' of ' + accuracy.rows.length + ' language groups'),
        speed, hint(caption + ' Based on 10 English clips under 4 seconds, repeated twice. A 100 ms median scores 50; faster scores higher. No microphone, loading or paste time.'),
        byLang, hint('100 minus the average error rate, first across tests, then across languages. WER counts word errors, CER counts character errors. Unscored languages are excluded. Published scores are for the model family, not each precision or your voice.'),
        source);
    d.child = new Adw.ToolbarView({content: scroll});
    d.child.add_top_bar(new Adw.HeaderBar());
    d.present(parent);
}

export function configure(ctx, pack) {
    const e = ctx.data.engine;
    const dialog = new Adw.Dialog({title: 'Speech model', content_width: 516, content_height: 645});
    const langs = pack.languages.map(l => [l, language(l)]);
    if (pack.backend !== 'tinyasr') langs.unshift(['auto', 'Detect automatically']);
    const tag = pack.languages.includes(e.language) || e.language === 'auto' ? e.language : pack.languages[0];
    const lang = choice('Language', langs, tag);
    const known = snapshot().machine.native?.devices?.map(d => d.device);
    const devices = pack.backend !== 'native' || !known?.length ? pack.devices :
        pack.devices.filter(d => ['auto', 'cpu'].includes(d) || known.includes(d) ||
            (d === 'vulkan' && known.some(v => v.startsWith('vulkan:'))));
    const device = choice('Processor', devices.map(d => [d, deviceNames[d]]),
        pack.backend === e.backend ? e.device : pack.devices[0]);
    const options = group('Recognition', lang, device);
    const tiny = pack.backend === 'tinyasr';
    const quality = tiny ? choice('Decoding', [
        [1, 'Fastest'], [4, 'Balanced'], [6, 'Thorough'],
        ...[2, 3, 5, 7, 8].map(n => [n, 'Beam ' + n]),
    ], e.tiny_beam) : choice('Style', [['clean', 'Clean'], ['verbatim', 'Verbatim']], e.mode);
    options.add(quality);
    const scores = box(true, 4);
    function preview() {
        const rating = estimate(pack, e, snapshot(), {
            device: device.valueOfSelection(), beam: tiny ? quality.valueOfSelection() : null,
            language: lang.valueOfSelection(), mode: tiny ? 'clean' : quality.valueOfSelection(),
        });
        while (scores.get_first_child()) scores.remove(scores.get_first_child());
        scores.append(gauges(rating, () => scoreDetails(dialog, pack, rating)));
        scores.append(hint([rating.device, timing(rating), 'Short, warm dictation'].join('  ·  ')));
    }
    lang.connect('notify::selected', preview);
    device.connect('notify::selected', preview);
    quality.connect('notify::selected', preview);
    preview();
    const help = hint(tiny ? 'One language at a time. A wider beam tries more possible word sequences, at a cost in CPU time.'
        : 'GPU support depends on the installed worker and drivers. A failed switch keeps the previous model.');
    const verify = button('Verify files', () => {
        dialog.close();
        ctx.change(async () => { await api.cli('models', 'verify', pack.id); }, 'All files match their checksums.');
    }, 'flat');
    const remove = button('Remove', () => confirm(dialog, 'Remove this model?',
        'You can download it again. Files shared with other packs stay installed.', 'Remove', () => {
            dialog.close();
            ctx.change(async () => { await api.cli('models', 'remove', pack.id); }, 'Model removed.');
        }), 'destructive-action', 'flat');
    remove.visible = !pack.active;
    const apply = button(pack.active ? 'Apply changes' : 'Use model', async () => {
        dialog.close();
        const first = !ctx.data.configured;
        const saved = await ctx.save({model: pack.id, language: lang.valueOfSelection(), device: device.valueOfSelection(),
            [tiny ? 'tiny_beam' : 'mode']: quality.valueOfSelection()}, 'Speech model updated.');
        if (first && saved && !ctx.closed) {
            ctx.visit(0);
            if (!ctx.status) await ctx.tryAction(api.startService);
        }
    }, 'suggested-action', 'pill');
    apply.sensitive = pack.worker;
    const actions = box(true, 8, apply, box(false, 6, verify, new Gtk.Box({hexpand: true}), remove));
    const body = page(intro(packName(pack), family(pack) + '  ·  ' + mib(pack.size_bytes)), scores, options,
        pack.worker ? help : hint('Install the ' + pack.backend + ' worker with ./install.sh --backend ' + pack.backend), actions);
    const content = new Adw.ToolbarView({content: body});
    content.add_top_bar(new Adw.HeaderBar());
    dialog.child = content;
    dialog.present(ctx.win);
}

function timing(rating, brief = false) {
    if (rating.ms == null) return 'Not timed';
    const time = Math.round(rating.ms) + ' ms';
    if (brief) return (rating.matched ? '' : '≈') + time;
    return rating.matched ? time + ' median' : '≈' + time + ' estimate';
}

function packRow(ctx, pack) {
    const installed = pack.installed;
    const rating = estimate(pack, ctx.data.engine);
    const size = mib(installed ? pack.size_bytes : pack.download_bytes);
    const subtitle = [pack.backend === 'tinyasr' ? 'Telegram TinyASR' : pack.backend === 'native' ? 'GGUF' : 'ONNX',
        size, rating.device.replace(' Laptop', ''), timing(rating, true)].join(' · ');
    const action = installed ? button(pack.active ? 'Configure' : 'Use…', () => configure(ctx, pack))
        : button('Download', () => get());
    const name = label(packName(pack), 'model-name');
    const sub = hint(subtitle);
    const heading = box(false, 6, name);
    if (pack.active) heading.append(style(icon('object-select', 14), 'success'));
    const text = box(true, 4, heading, sub);
    text.hexpand = true;
    text.valign = center;
    const score = gauges(rating, () => scoreDetails(ctx.win, pack, rating));
    const header = box(false, 8, text);
    const contents = style(box(true, 6, header), 'model-row');
    const line = new Gtk.ListBoxRow({activatable: false, selectable: false, child: contents});
    const slot = box(false, 0, action);
    slot.width_request = 122;
    slot.hexpand = false;
    action.hexpand = true;
    header.append(slot);
    line.adapt = small => {
        if (score.get_parent()) score.get_parent().remove(score);
        // Wide rows share fixed measure and action columns even when names wrap.
        score.hexpand = small;
        if (small) contents.append(score);
        else header.insert_child_after(score, text);
    };
    line.adapt(ctx.narrowModels);
    if (installed) {
        action.tooltip_text = 'Configure ' + packName(pack);
    } else if (!pack.worker) {
        sub.label += ' · Needs ' + pack.backend + ' worker';
        action.label = 'Setup';
        action.connect('clicked', () => ctx.toast('Install the worker with ./install.sh --backend ' + pack.backend));
    }
    const progress = new Gtk.ProgressBar({valign: center, width_request: 76, visible: false, show_text: true});
    slot.append(progress);
    async function get() {
        if (!pack.worker || ctx.busy || ctx.testing) return;
        action.visible = false;
        progress.visible = true;
        const ok = await ctx.change(async () => {
            await api.download(pack.id, ({percent}) => {
                progress.fraction = percent / 100;
                progress.text = percent < 100 ? percent + '%' : 'Checking';
            });
        }, 'Downloaded and verified. Select the model to use it.');
        if (ok && !ctx.data.configured && !ctx.closed) {
            configure(ctx, ctx.data.packs.find(p => p.id === pack.id));
        } else if (!ok) {
            action.visible = true;
            progress.visible = false;
        }
    }
    return line;
}

export function models(ctx) {
    const search = new Gtk.SearchEntry({placeholder_text: 'Find a language, model or processor'});
    const installed = group('On this computer');
    const available = group('Available to download');
    const empty = new Adw.StatusPage({icon_name: 'system-search-symbolic', title: 'No matches',
        description: 'Try a language name or code, such as Telugu or te.'});
    const records = ctx.data.packs.slice().sort((a, b) =>
        Number(b.active) - Number(a.active) ||
        Number(b.worker) - Number(a.worker) ||
        (!ctx.data.configured && (Number(b.id === 'tinyasr-en-ru-uk') - Number(a.id === 'tinyasr-en-ru-uk'))) ||
        Number(b.languages.includes(ctx.data.engine.language)) - Number(a.languages.includes(ctx.data.engine.language)) ||
        packName(a).localeCompare(packName(b)));
    const rows = records.map(pack => {
        const line = packRow(ctx, pack);
        (pack.installed ? installed : available).add(line);
        const match = [packName(pack), family(pack), pack.id, ...pack.languages, ...pack.languages.map(language),
            ...pack.devices, ...pack.devices.map(d => deviceNames[d])].join(' ').toLowerCase();
        return {pack, line, match};
    });
    function filter() {
        let local = false, remote = false;
        const terms = search.text.trim().toLowerCase().split(/\s+/);
        for (const {line, pack, match} of rows) {
            line.visible = terms.every(term => match.includes(term));
            if (!line.visible) continue;
            if (pack.installed) local = true;
            else remote = true;
        }
        installed.visible = local;
        available.visible = remote;
        empty.visible = !local && !remote;
    }
    search.connect('search-changed', filter);
    filter();
    const heading = intro(ctx.data.configured ? 'Model library' : 'Choose your first model', snapshot().machine.title);
    if (!ctx.data.configured)
        heading.append(hint('Choose a language pack, then select Use model. TinyASR runs on the CPU without a GPU or an account.'));
    const info = hint('Scores out of 100  ·  Median for short, warm clips  ·  ≈ Estimate  ·  Click scores for details');
    const scroll = page(heading, box(true, 9, search, info), installed, available, empty,
        hint('TinyASR packs share a Silero speech detector. Sizes show what is still needed. Downloads come from Hugging Face and are verified before use.'));
    scroll.adapt = small => rows.forEach(({line}) => line.adapt(small));
    return scroll;
}
