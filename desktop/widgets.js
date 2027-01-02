import Adw from 'gi://Adw?version=1';
import Gtk from 'gi://Gtk?version=4.0';
import Pango from 'gi://Pango';

export const center = Gtk.Align.CENTER;
export function style(widget, ...classes) {
    for (const name of classes) if (name) widget.add_css_class(name);
    return widget;
}
export function box(vertical = true, spacing = 0, ...children) {
    const widget = new Gtk.Box({orientation: vertical ? Gtk.Orientation.VERTICAL : Gtk.Orientation.HORIZONTAL, spacing});
    for (const child of children) widget.append(child);
    return widget;
}
export function clear(container) {
    for (let child = container.get_first_child(); child; child = container.get_first_child())
        container.remove(child);
}
export function label(text, ...classes) {
    return style(new Gtk.Label({label: text, xalign: 0, wrap: true, wrap_mode: Pango.WrapMode.WORD_CHAR,
        max_width_chars: 36, natural_wrap_mode: Gtk.NaturalWrapMode.INHERIT}), ...classes);
}
export const hint = text => label(text, 'dim-label', 'caption');
export function icon(name, size = 16) {
    return new Gtk.Image({icon_name: name + '-symbolic', pixel_size: size});
}
export function button(title, clicked, ...classes) {
    const widget = style(new Gtk.Button({label: title, valign: center}), ...classes);
    widget.connect('clicked', () => clicked(widget));
    return widget;
}
export function tool(name, title, clicked) {
    const widget = button('', clicked, 'flat', 'circular');
    widget.set_icon_name(name + '-symbolic');
    widget.set_tooltip_text(title);
    widget.update_property([Gtk.AccessibleProperty.LABEL], [title]);
    return widget;
}
export function row(title, subtitle = '', suffix = null, prefix = null) {
    const widget = new Adw.ActionRow({title, subtitle, use_markup: false});
    if (prefix) widget.add_prefix(icon(prefix, 18));
    if (suffix) widget.add_suffix(suffix);
    return widget;
}
export function linkRow(title, subtitle, name, action) {
    const widget = row(title, subtitle, icon('go-next'), name);
    widget.activatable = true;
    widget.connect('activated', action);
    return widget;
}
export function group(title, ...rows) {
    const widget = new Adw.PreferencesGroup({title});
    for (const child of rows) widget.add(child);
    return widget;
}
export function page(...children) {
    const content = style(box(true, 22, ...children), 'contents');
    const clamp = new Adw.Clamp({maximum_size: 730, tightening_threshold: 570, child: content});
    const scroll = new Gtk.ScrolledWindow({child: clamp, vexpand: true, hexpand: true,
        hscrollbar_policy: Gtk.PolicyType.NEVER});
    return scroll;
}
export function intro(title, text) {
    return box(true, 5, label(title, 'title-1'), label(text, 'dim-label'));
}
export function choice(name, options, current, changed) {
    const widget = new Adw.ComboRow({title: name, use_markup: false,
        model: Gtk.StringList.new(options.map(pair => pair[1]))});
    widget.selected = Math.max(0, options.findIndex(pair => pair[0] === current));
    widget.valueOfSelection = () => options[widget.selected]?.[0];
    if (changed) widget.connect('notify::selected', () => changed(widget.valueOfSelection()));
    return widget;
}
export function confirm(parent, title, body, action, accepted) {
    const dialog = new Adw.AlertDialog({heading: title, body});
    dialog.add_response('cancel', 'Cancel');
    dialog.add_response('yes', action);
    dialog.set_response_appearance('yes', Adw.ResponseAppearance.DESTRUCTIVE);
    dialog.set_default_response('cancel');
    dialog.set_close_response('cancel');
    dialog.connect('response', (_, result) => { if (result === 'yes') accepted(); });
    dialog.present(parent);
}
const display = new Intl.DisplayNames(['en'], {type: 'language'});
const variants = {
    'no-Bokmål': 'Norwegian (Bokmål)', 'no-Nynorsk': 'Norwegian (Nynorsk)',
    'ku-Kurmanji': 'Kurdish (Kurmanji)', 'ku-Sorani': 'Kurdish (Sorani)',
    'ar-Levantine': 'Arabic (Levantine)', 'ar-Gulf': 'Arabic (Gulf)',
    'uz-Latin-Russian': 'Uzbek (Latin & Russian)', auto: 'Detect automatically',
    'hi-Deva': 'Hindi (Devanagari)', 'mr-Deva': 'Marathi (Devanagari)',
};
export function language(code) {
    try { return variants[code] ?? display.of(code) ?? code; } catch { return code; }
}
export function packName(pack) {
    if (!pack) return 'Custom engine';
    if (pack.backend === 'tinyasr') {
        const base = [...new Set(pack.languages.map(l => l.split('-')[0]))];
        return base.map(language).join(', ');
    }
    return 'Cohere Nano · ' + pack.quantization.toUpperCase().replaceAll('_', ' ');
}
export const family = p => ({native: 'Cohere · GGUF', onnx: 'Cohere · ONNX', tinyasr: 'Telegram · TinyASR'})[p.backend];
export const mib = bytes => (bytes / 1048576).toFixed(1) + ' MiB';
export const deviceNames = {auto: 'Automatic', cpu: 'CPU', cuda: 'NVIDIA CUDA', hybrid: 'CUDA + CPU',
    vulkan: 'Vulkan', 'vulkan:dgpu': 'Dedicated GPU', 'vulkan:igpu': 'Integrated GPU'};
export function duration(ms) {
    const secs = Math.floor(ms / 1000);
    return String(Math.floor(secs / 60)).padStart(2, '0') + ':' + String(secs % 60).padStart(2, '0');
}
