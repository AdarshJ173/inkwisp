// All computation, validation and persistence live in the Rust executable.
// This client is never a delivery subscriber and never receives dictated text.
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

for (const [type, async, finish] of [
    [Gio.Subprocess, 'communicate_utf8_async'],
    [Gio.Subprocess, 'wait_async'],
    [Gio.SocketClient, 'connect_async'],
    [Gio.DataInputStream, 'read_line_async', 'read_line_finish_utf8'],
]) Gio._promisify(type.prototype, async, finish);

const F = Gio.SubprocessFlags;
const binary = ARGV[0] ?? 'inkwisp';

export async function run(argv, input = null, register = null) {
    const process = Gio.Subprocess.new(argv,
        F.STDOUT_PIPE | F.STDERR_PIPE | (input === null ? 0 : F.STDIN_PIPE));
    register?.(process);
    const [output, error] = await process.communicate_utf8_async(input, null);
    if (!process.get_successful())
        throw new Error((error || 'The operation did not finish.').trim().split('\n')[0].slice(0, 240));
    return output;
}

export const cli = (...args) => run([binary, ...args]);
export async function readSettings() {
    const data = JSON.parse(await cli('settings'));
    if (!data.configured) {
        // The legacy CLI default isn't a selected model in a clean package.
        for (const pack of data.packs) pack.active = false;
    }
    return data;
}
export const status = async () => JSON.parse(await cli('status', '--json'));
export const apply = async patch => JSON.parse(await run([binary, 'settings', '--apply'], JSON.stringify(patch)));
export const compare = async (args, reference, register) => JSON.parse(
    await run([binary, 'compare', '--reference-stdin', ...args], reference, register));

export async function startService() {
    const image = GLib.getenv('INKWISP_APPIMAGE');
    if (image) {
        // Give the daemon its own mount so closing the window does not remove
        // the binary used by the next TinyASR worker.
        Gio.Subprocess.new([image, 'daemon'], F.STDOUT_SILENCE | F.STDERR_SILENCE);
        return;
    }
    try {
        await run(['systemctl', '--user', 'start', 'inkwisp.service']);
    } catch (error) {
        const unit = GLib.build_filenamev([GLib.get_user_config_dir(), 'systemd/user/inkwisp.service']);
        if (GLib.file_test(unit, GLib.FileTest.EXISTS)) throw error;
        Gio.Subprocess.new([binary, 'daemon'], F.STDOUT_SILENCE | F.STDERR_SILENCE);
    }
}

export async function download(id, update) {
    const process = Gio.Subprocess.new([binary, 'models', 'download', id], F.STDOUT_PIPE | F.STDERR_PIPE);
    const incoming = new Gio.DataInputStream({base_stream: process.get_stdout_pipe()});
    for (;;) {
        const [line] = await incoming.read_line_async(GLib.PRIORITY_DEFAULT, null);
        if (line === null) break;
        update(JSON.parse(line));
    }
    await process.wait_async(null);
    if (!process.get_successful()) {
        const errors = new Gio.DataInputStream({base_stream: process.get_stderr_pipe()});
        const [message] = await errors.read_line_async(GLib.PRIORITY_DEFAULT, null);
        throw new Error(message || 'Download failed. Check the network and free space.');
    }
}

export async function inputs() {
    try {
        const nodes = JSON.parse(await run(['pw-dump']));
        return nodes.map(n => n.info?.props)
            .filter(p => p?.['media.class'] === 'Audio/Source' && p['node.name'])
            .map(p => [p['node.name'], p['node.description'] || p['node.nick'] || p['node.name']]);
    } catch { return []; }
}

export function dockFile(relative) {
    for (const root of [GLib.get_user_data_dir(), ...GLib.get_system_data_dirs()]) {
        const path = GLib.build_filenamev([root, 'gnome-shell/extensions/inkwisp-dock@inkwisp.app', relative]);
        if (GLib.file_test(path, GLib.FileTest.EXISTS)) return path;
    }
    return null;
}

export function dockSettings() {
    const compiled = dockFile('schemas/gschemas.compiled');
    if (!compiled) return null;
    const dir = GLib.path_get_dirname(compiled);
    try {
        const source = Gio.SettingsSchemaSource.new_from_directory(dir,
            Gio.SettingsSchemaSource.get_default(), false);
        const schema = source.lookup('org.gnome.shell.extensions.inkwisp-dock', false);
        if (schema) return new Gio.Settings({settings_schema: schema});
    } catch { /* The window also runs on desktops without GNOME Shell. */ }
    return null;
}

// One passive event stream. No background refresh loop or 40-hz process spawning.
export class Monitor {
    constructor(path, callback) {
        this.path = path;
        this.notify = callback;
        this.cancel = new Gio.Cancellable();
        this.delay = 500;
        this.connect();
    }
    async connect() {
        try {
            const addr = new Gio.UnixSocketAddress({path: this.path});
            this.socket = await new Gio.SocketClient().connect_async(addr, this.cancel);
            const bytes = new TextEncoder().encode(JSON.stringify({
                op: 'subscribe', role: 'window', protocol_version: 1, spectrum_bins: 24,
            }) + '\n');
            this.socket.get_output_stream().write_all(bytes, this.cancel);
            const reader = new Gio.DataInputStream({base_stream: this.socket.get_input_stream()});
            this.delay = 500;
            for (;;) {
                const [line] = await reader.read_line_async(GLib.PRIORITY_DEFAULT, this.cancel);
                if (line === null) break;
                this.notify(JSON.parse(line));
            }
        } catch (e) {
            if (this.cancel.is_cancelled()) return;
            if (!(e instanceof GLib.Error)) console.error(e);
        } finally {
            this.socket?.close(null);
        }
        if (this.cancel.is_cancelled()) return;
        this.notify({event: 'offline'});
        this.retry = GLib.timeout_add(GLib.PRIORITY_DEFAULT, this.delay, () => {
            this.retry = 0;
            this.connect();
            return GLib.SOURCE_REMOVE;
        });
        this.delay = Math.min(this.delay * 2, 5000);
    }
    close() {
        this.cancel.cancel();
        if (this.retry) GLib.source_remove(this.retry);
    }
}
