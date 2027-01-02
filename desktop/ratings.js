// Loaded only by the model library. No telemetry, timers, driver queries,
// network, recognition or writes. Reuse the same CPU/GPU snapshot until exit.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

const base = Gio.File.new_for_uri(import.meta.url).get_parent();
const decode = bytes => new TextDecoder().decode(bytes).trim();
function read(path) {
    try { return decode(GLib.file_get_contents(path)[1]); } catch { return ''; }
}
function bundled(name) {
    return decode(base.get_child(name).load_contents(null)[1]);
}

export function detect(readText = read) {
    const info = readText('/proc/cpuinfo');
    const cpu = info.match(/^(?:model name|Hardware)\s*:\s*(.+)/mi)?.[1] ?? 'CPU';
    const threads = GLib.get_num_processors();
    const gib = Number(readText('/proc/meminfo').match(/MemTotal:\s*(\d+)/)?.[1] ?? 0) / 1048576;
    const graphics = [];
    for (let i = 0; i < 16; i++) {
        const dir = '/sys/class/drm/card' + i + '/device/';
        const vendor = readText(dir + 'vendor');
        if (!vendor) continue;
        const id = readText(dir + 'device');
        const nvidia = vendor === '0x10de';
        const exact = nvidia && id === '0x28a1' ? 'RTX 4050 Laptop' :
            vendor === '0x1002' && id === '0x150e' && cpu.includes('Ryzen AI 9 365') ? 'Radeon 880M' : '';
        const generic = {'0x1002': 'AMD GPU', '0x8086': 'Intel GPU', '0x10de': 'NVIDIA GPU'}[vendor];
        if (!generic) continue;
        const integrated = !nvidia && (exact === 'Radeon 880M' || vendor === '0x8086' ||
            readText(dir + 'boot_vga') === '1' && /Radeon|APU/.test(cpu));
        graphics.push({name: exact || generic, exact: !!exact, nvidia, kind: integrated ? 'igpu' : 'dgpu'});
    }
    const title = [cpu.replace(/ w\/ Radeon.*/, ''), ...graphics.map(g => g.name),
        gib ? gib.toFixed(1) + ' GiB RAM' : ''].filter(Boolean).join('  ·  ');
    return {cpu, threads, gib, graphics, title};
}

let cache = null;
export function snapshot() {
    if (cache) return cache;
    const accuracy = new Map();
    for (const line of bundled('accuracy.tsv').split('\n')) {
        const [model, language, metric, sets, basis] = line.split('\t');
        accuracy.set(model + ':' + language, {metric, sets: Number(sets), points: Number(basis) / 100});
    }
    const reference = JSON.parse(bundled('profiles.json'));
    const machine = detect();
    try {
        // Installer snapshot. No GPU process, serial number or driver wake-up.
        machine.native = JSON.parse(bundled('accelerators.json'));
    } catch { /* TinyASR-only and ONNX installs have no native worker. */ }
    cache = {machine, accuracy, reference};
    return cache;
}

// Do not count scripts or regional tags as independent datasets. Two Kurdish
// varieties are independently benchmarked; Nynorsk is not Bokmål.
function sampleCode(lang) {
    return ({'no-Bokmål': 'nb', 'no-Nynorsk': 'nn',
        'ku-Kurmanji': 'kmr', 'ku-Sorani': 'ckb'})[lang] ?? lang.split('-')[0];
}
export function recognition(pack, scores) {
    const family = pack.backend === 'tinyasr' ? 'tinyasr' : 'cohere_nano';
    const codes = [...new Set(pack.languages.map(sampleCode))];
    const rows = codes.map(code => ({code, ...scores.get(family + ':' + code)}));
    const known = rows.filter(r => Number.isFinite(r.points));
    return {
        score: known.length ? known.reduce((sum, r) => sum + r.points, 0) / known.length : null,
        tests: known.reduce((sum, r) => sum + r.sets, 0), covered: known.length, rows,
    };
}

export function speedIndex(ms) {
    // A fixed perceptual scale, not a rank that changes when more packs arrive.
    return ms > 0 && Number.isFinite(ms) ? Math.round(10000 / (100 + ms)) : null;
}

export function estimate(pack, e, catalog = snapshot(), override = {}) {
    const {machine: hw, accuracy, reference} = catalog;
    const pref = e.backend === pack.backend && pack.devices.includes(e.device) ? e.device : pack.devices[0];
    const dev = override.device ?? pref;
    const beam = override.beam ?? e.tiny_beam ?? 4;
    const dgpu = hw.graphics.find(g => g.kind === 'dgpu');
    const igpu = hw.graphics.find(g => g.kind === 'igpu');
    const cuda = hw.graphics.find(g => g.nvidia);
    const cpuMatch = hw.cpu === reference.cpu && hw.threads === reference.logical_cpus;
    let gpu, profile, reason = '';
    if (pack.backend === 'tinyasr') {
        const nearest = beam <= 2 ? 1 : beam <= 5 ? 4 : 6;
        profile = 'tiny-b' + nearest;
        if (pack.id !== 'tinyasr-en-ru-uk' || beam !== nearest || (e.threads && e.threads !== 4))
            reason = 'English TinyASR, 4 threads, beam ' + nearest;
    } else if (pack.backend === 'native') {
        if (dev !== 'cpu')
            gpu = dev === 'cuda' ? cuda : dev === 'vulkan:igpu' ? igpu :
                dev === 'vulkan:dgpu' ? dgpu : (dgpu ?? igpu);
        const supported = hw.native?.devices?.map(d => d.device);
        let accelerator = dev;
        if (dev === 'auto' && supported) {
            accelerator = ['vulkan:dgpu', 'cuda', 'vulkan:igpu', 'cpu'].find(d => supported.includes(d)) ?? 'cpu';
            gpu = {'vulkan:dgpu': dgpu, 'vulkan:igpu': igpu, cuda}[accelerator];
        }
        const format = pack.quantization === 'q4_k_m' ? 'q4' : 'q8';
        const engine = accelerator === 'cuda' ? 'cuda' : accelerator === 'vulkan:igpu' ? 'igpu' :
            accelerator === 'vulkan:dgpu' ? 'dgpu' : gpu?.kind ?? 'cpu';
        profile = format + '-' + engine;
        if (!['q4_k_m', 'q8_0'].includes(pack.quantization)) reason = 'Q8 GGUF, not this precision';
    } else {
        if (dev !== 'cpu') gpu = cuda;
        profile = dev === 'hybrid' ? 'onnx-hybrid' : dev === 'cuda' ? 'onnx-fp16' : 'onnx-int8';
        if (pack.quantization === 'fp32') reason = 'Closest timed ONNX format, not FP32';
    }
    const sample = reference.profiles[profile];
    const needsGPU = ['cuda', 'hybrid', 'vulkan:dgpu', 'vulkan:igpu', 'vulkan'].includes(dev);
    const unavailable = needsGPU && !gpu;
    const exact = !unavailable && cpuMatch && (!gpu || gpu.exact) &&
        !reason && (!e.threads || pack.backend === 'tinyasr' || (pack.backend === 'onnx' && e.threads === 6));
    const device = unavailable ? 'GPU required' : gpu?.name ?? 'CPU';
    return {
        accuracy: recognition(pack, accuracy), device, profile, reason, sample, unavailable,
        matched: exact && !!sample, ms: sample?.short_ms ?? null, speed: speedIndex(sample?.short_ms),
        hardware: hw,
    };
}
