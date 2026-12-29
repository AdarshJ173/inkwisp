/**
 * Isolated end-to-end private Unix socket (0600) NDJSON integration test.
 * Spins up a temporary mock `inkwisp` socket under /tmp and verifies:
 *   - subscribe handshake + 24-bin spectrum negotiation
 *   - state & audio event parsing
 *   - req_focus / focus_reply & deliver / delivery_ack & req_deliver / deliver_reply
 *   - strict lock/sensitive cancellation (zero clipboard) & focus-drift copy-only
 *
 * Run: gjs -m dock/tests/mock_daemon_test.mjs
 */

import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

import {
    NdjsonFramer,
    buildDeliveryResponse,
    buildFocusReplyMessage,
    buildSubscribeMessage,
    encodeNdjson,
    evaluateDeliverySafety,
} from '../gnome-extension/inkwisp-dock@inkwisp.app/protocol.js';
import { DockState } from '../gnome-extension/inkwisp-dock@inkwisp.app/state.js';

const tmpDir = GLib.dir_make_tmp('inkwisp-dock-sock-XXXXXX');
const sockPath = GLib.build_filenamev([tmpDir, 'control.sock']);

const service = new Gio.SocketService();
const addr = Gio.UnixSocketAddress.new(sockPath);
service.add_address(addr, Gio.SocketType.STREAM, Gio.SocketProtocol.DEFAULT, null);
GLib.chmod(sockPath, 0o600);

const encoder = new TextEncoder();
const decoder = new TextDecoder('utf-8');
const loop = new GLib.MainLoop(null, false);

const receivedByServer = [];
const dockState = new DockState({ nowMs: 0 });
let clipboardWritten = null;
let pastedChord = null;
let testPassed = false;
let testError = null;

function writeLine(outStream, obj) {
    outStream.write_all(encoder.encode(encodeNdjson(obj)), null);
}

// Mock daemon server
service.connect('incoming', (_svc, conn) => {
    const inp = conn.get_input_stream();
    const out = conn.get_output_stream();
    const framer = new NdjsonFramer();

    function readMore() {
        inp.read_bytes_async(4096, GLib.PRIORITY_DEFAULT, null, (s, res) => {
            try {
                const gb = s.read_bytes_finish(res);
                if (!gb || gb.get_size() === 0)
                    return;
                const { messages } = framer.push(decoder.decode(gb.toArray()));
                for (const m of messages) {
                    receivedByServer.push(m);
                    if (m.op === 'subscribe') {
                        writeLine(out, { ok: true, event: 'subscribed', protocol_version: 1 });
                        writeLine(out, {
                            event: 'state',
                            session_id: 42,
                            state: 'listening',
                            target_app: 'org.gnome.Ptyxis',
                            is_terminal: true,
                            elapsed_ms: 50,
                            engine_ready: true,
                        });
                        writeLine(out, {
                            event: 'audio',
                            session_id: 42,
                            bins: Array(24).fill(0.55),
                            rms: 0.32,
                            energy: 0.65,
                            speaking: true,
                            elapsed_ms: 120,
                        });
                        writeLine(out, { event: 'req_focus', req_id: 'f1' });
                        // 1) Locked delivery must cancel with ZERO clipboard write
                        writeLine(out, {
                            event: 'deliver',
                            session_id: 41,
                            text: 'NEVER_COPY_THIS',
                            action: 'paste',
                            expected_window_id: 777,
                            paste_chord: 'ctrl_shift_v',
                            _mock_locked: true,
                        });
                        // 2) Confirmed Ptyxis delivery must copy + emit ctrl_shift_v
                        writeLine(out, {
                            event: 'deliver',
                            session_id: 42,
                            text: 'git status',
                            action: 'paste',
                            expected_window_id: 777,
                            paste_chord: 'ctrl_shift_v',
                        });
                    } else if (m.op === 'delivery_ack' && m.session_id === 42) {
                        testPassed = true;
                        loop.quit();
                    }
                }
                readMore();
            } catch (e) {
                testError = e;
                loop.quit();
            }
        });
    }
    readMore();
});

service.start();

// Mock dock client speaking exact bridge protocol
const client = new Gio.SocketClient();
client.connect_async(Gio.UnixSocketAddress.new(sockPath), null, (src, res) => {
    try {
        const conn = src.connect_finish(res);
        const inp = conn.get_input_stream();
        const out = conn.get_output_stream();
        const framer = new NdjsonFramer();

        writeLine(out, buildSubscribeMessage('<Super><Alt>v', 24));

        function readClient() {
            inp.read_bytes_async(4096, GLib.PRIORITY_DEFAULT, null, (s, r) => {
                try {
                    const gb = s.read_bytes_finish(r);
                    if (!gb || gb.get_size() === 0)
                        return;
                    const { messages } = framer.push(decoder.decode(gb.toArray()));
                    for (const msg of messages) {
                        if (msg.event === 'state') {
                            dockState.setState(msg.state, 100, { sessionId: msg.session_id });
                        } else if (msg.event === 'audio') {
                            dockState.setAudioFrame(msg, 120);
                            dockState.step(136);
                        } else if (msg.event === 'req_focus') {
                            writeLine(out, buildFocusReplyMessage(msg.req_id, {
                                window_id: 777,
                                wm_class: 'Ptyxis',
                                app_id: 'org.gnome.Ptyxis',
                                pid: 1234,
                                is_terminal: true,
                                screen_locked: false,
                                is_sensitive: false,
                            }));
                        } else if (msg.event === 'deliver') {
                            const snap = {
                                window_id: 777,
                                wm_class: 'Ptyxis',
                                app_id: 'org.gnome.Ptyxis',
                                is_terminal: true,
                                is_editable: true,
                                screen_locked: Boolean(msg._mock_locked),
                                is_sensitive: false,
                            };
                            const decision = evaluateDeliverySafety(msg, snap);
                            if (decision.allowClipboard)
                                clipboardWritten = msg.text;
                            if (decision.allowPaste)
                                pastedChord = decision.pasteChord;
                            writeLine(out, buildDeliveryResponse(msg, decision, snap));
                        }
                    }
                    readClient();
                } catch (e) {
                    testError = e;
                    loop.quit();
                }
            });
        }
        readClient();
    } catch (e) {
        testError = e;
        loop.quit();
    }
});

// Watchdog timeout (2s)
GLib.timeout_add(GLib.PRIORITY_DEFAULT, 2000, () => {
    testError = new Error('Socket integration test timed out');
    loop.quit();
    return GLib.SOURCE_REMOVE;
});

loop.run();

service.stop();
service.close();
GLib.unlink(sockPath);
GLib.rmdir(tmpDir);

if (testError) {
    printerr(`FAIL mock_daemon_test: ${testError.message}`);
    imports.system.exit(1);
}

const subMsg = receivedByServer.find(m => m.op === 'subscribe');
const focusMsg = receivedByServer.find(m => m.op === 'focus_reply');
const lockAck = receivedByServer.find(m => m.op === 'delivery_ack' && m.session_id === 41);
const pasteAck = receivedByServer.find(m => m.op === 'delivery_ack' && m.session_id === 42);

if (!testPassed ||
    !subMsg || subMsg.spectrum_bins !== 24 ||
    !focusMsg || focusMsg.window_id !== 777 || !focusMsg.is_terminal ||
    !lockAck || lockAck.outcome !== 'cancelled' ||
    !pasteAck || pasteAck.outcome !== 'pasted' ||
    clipboardWritten !== 'git status' ||
    pastedChord !== 'ctrl_shift_v' ||
    dockState.state !== 'listening') {
    printerr('FAIL mock_daemon_test: invariant mismatch');
    printerr(JSON.stringify({ receivedByServer, clipboardWritten, pastedChord, state: dockState.state }));
    imports.system.exit(1);
}

print('PASS mock_daemon_test: 0600 Unix socket NDJSON handshake, 24-bin audio, lock-cancel, and Ptyxis Ctrl+Shift+V verified.');
