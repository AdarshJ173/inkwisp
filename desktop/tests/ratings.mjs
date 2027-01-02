// Run directly with gjs, without starting a desktop, microphone or daemon.
import {detect, estimate, recognition, snapshot, speedIndex} from '../ratings.js';
import GLib from 'gi://GLib';

function expect(what, why) { if (!what) throw new Error(why); }
const runtime = ARGV[0] ?? 'target/release/inkwisp';
const [ok, data] = GLib.spawn_sync(null, [runtime, 'settings'], null, 0, null);
expect(ok, 'settings');
const {packs, engine} = JSON.parse(new TextDecoder().decode(data));
const ratings = snapshot();
expect(snapshot() === ratings, 'one in-memory snapshot, never re-probe');
expect(ratings.accuracy.size === 87, 'published per-family language coverage');
const cpu = detect(path => path === '/proc/cpuinfo' ? 'model name : Unseen CPU' : '');
expect(cpu.graphics.length === 0, 'no GPU in CPU-only fixture');
const noGPU = {...ratings, machine: cpu};
for (const pack of packs) {
    const r = estimate(pack, engine, ratings);
    expect(r.speed > 0 && r.speed <= 100, 'missing speed: ' + pack.id);
    expect(r.accuracy.score > 0 && r.accuracy.score <= 100, 'missing accuracy: ' + pack.id);
    const fallback = estimate(pack, {...engine, device: 'auto'}, noGPU);
    expect(!fallback.matched, 'different machine is not a measurement');
    if (pack.backend === 'native') expect(fallback.profile.endsWith('-cpu'), 'CPU fallback');
    if (pack.backend === 'tinyasr') expect(r.device === 'CPU', 'TinyASR is CPU only');
    if (pack.id === 'onnx-fp16') expect(fallback.unavailable, 'CUDA requirement');
    if (pack.id === 'native-q4_k_m' || pack.id === 'tinyasr-en-ru-uk')
        print(pack.id, r.device, r.accuracy.score.toFixed(1), r.speed, r.ms, r.matched);
}
const sparse = recognition({backend: 'tinyasr', languages: ['si', 'hi', 'hi-Deva']}, ratings.accuracy);
expect(sparse.covered === 1 && sparse.rows.length === 2, 'do not invent or double-count script scores');
expect(speedIndex(100) === 50 && speedIndex(0) === null && speedIndex(25) > speedIndex(50), 'fixed scale');
print(ratings.machine.title);
print(packs.length, 'packs checked');
