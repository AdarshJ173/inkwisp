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
const q4 = packs.find(p => p.id === 'native-q4_k_m');
const ref = ratings.reference;
const local = {...ratings, machine: {cpu: ref.cpu, threads: ref.logical_cpus, gib: ref.ram_gib,
    graphics: [{name: 'RTX 4050 Laptop', nvidia: true, exact: true, kind: 'dgpu'}],
    native: {devices: ['cuda', 'vulkan:dgpu'].map((device, i) =>
        ({device, description: ref.reference_gpu, memory_total_mb: i ? ref.reference_vram_mib : 5822}))}}};
const active = {backend: 'native', device: 'cuda', language: 'en', mode: 'clean'};
const cuda = estimate(q4, active, local);
expect(cuda.speed === 84 && cuda.matched && cuda.vramMiB === 6141, 'CUDA, no double-counted VRAM');
expect(estimate(q4, active, local, {device: 'auto'}).profile === 'q4-dgpu', 'native auto order');
expect(!estimate(q4, active, local, {language: 'de'}).matched, 'English clips do not time German');
expect(!estimate(q4, active, local, {mode: 'verbatim'}).matched, 'clean clips do not time verbatim');
expect(!estimate(q4, active, {...local, machine: {...local.machine, gib: 8}}).matched, 'different RAM');
expect(!estimate(q4, active, {...local, machine: {...local.machine, native: {
    devices: [{device: 'cuda', description: ref.reference_gpu, memory_total_mb: 2048}],
}}}).matched, 'different VRAM');
expect(speedIndex(100) === 50 && speedIndex(0) === null && speedIndex(25) > speedIndex(50), 'fixed scale');
print(ratings.machine.title);
print(packs.length, 'packs checked');
