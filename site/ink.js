'use strict';

const one = selector => document.querySelector(selector);
const all = selector => [...document.querySelectorAll(selector)];
const reduced = matchMedia('(prefers-reduced-motion: reduce)');

// Real RMS envelope of LibriSpeech 6930-75918-0000 and saved TinyASR output.
// No audio decoding, animation loop or network request before a click.
function speechSample() {
  const sample = one('#sample'), audio = one('#audio'), output = one('#words');
  const peaks = [2,3,4,5,4,3,2,18,32,20,13,15,21,18,9,15,2,26,18,16,9,11,15,17,6,20,24,13,7,17,11,18,8,8,16,5,19,19,13,3,24,20,2,4];
  const bars = peaks.map(h => {
    const bar = document.createElement('i');
    bar.style.height = h + 'px';
    one('#wave').append(bar);
    return bar;
  });
  const words = 'Concord returned to its place amidst the tents.'.split(' ');
  const at = [.47, 1.12, 1.62, 1.79, 1.96, 2.27, 2.7, 2.85];
  let spoken = 0, position = 0, frame;
  function paint() {
    const t = audio.currentTime;
    const next = Math.round(bars.length * t / (audio.duration || 3.505));
    while (position < Math.min(bars.length, next)) bars[position++].classList.add('heard');
    while (spoken < at.length && t >= at[spoken]) {
      const word = document.createElement('span');
      word.textContent = words[spoken++];
      output.append(word, ' ');
    }
    one('#time').textContent = '0:0' + Math.max(0, Math.ceil((audio.duration || 3.505) - t));
    if (!audio.paused) frame = requestAnimationFrame(paint);
  }
  function playing(active) {
    sample.classList.toggle('playing', active);
    sample.title = active ? 'Pause sample' : (audio.ended ? 'Replay sample' : 'Play sample');
    sample.setAttribute('aria-label', sample.title);
    cancelAnimationFrame(frame);
  }
  sample.onclick = async () => {
    if (!audio.paused) return audio.pause();
    if (audio.ended || audio.currentTime === 0) {
      output.replaceChildren();
      bars.forEach(bar => bar.classList.remove('heard'));
      position = spoken = 0;
      sample.classList.add('started');
    }
    try { await audio.play(); }
    catch {
      output.textContent = 'Playback unavailable. Transcript: ' + words.join(' ');
      playing(false);
    }
  };
  audio.onplay = () => { playing(true); paint(); };
  audio.onpause = () => playing(false);
  audio.onended = () => {
    playing(false);
    output.textContent = words.join(' ');
    sample.classList.remove('started');
    one('#time').textContent = '0:04';
  };
  sample.hidden = false;
}

function windowPreview() {
  const tabs = all('.views button'), screen = one('#screen'), modal = one('dialog');
  const shot = one('#screen img');
  let request = 0;
  for (const tab of tabs) {
    tab.onclick = async () => {
      const key = ++request;
      const next = new Image();
      next.src = 'assets/' + tab.dataset.view + '.webp';
      try { await next.decode(); } catch { return; }
      if (key !== request) return;
      tabs.forEach(btn => btn.setAttribute('aria-pressed', btn === tab));
      shot.src = screen.href = next.src;
      shot.alt = 'Inkwisp: ' + tab.textContent;
      screen.setAttribute('aria-label', 'Enlarge the ' + tab.textContent + ' window');
      if (!reduced.matches) shot.animate([{opacity:.45}, {opacity:1}], {duration:240});
    };
  }
  screen.onclick = event => {
    if (!modal.showModal || event.metaKey || event.ctrlKey) return;
    event.preventDefault();
    one('dialog img').src = shot.src;
    one('dialog img').alt = shot.alt;
    modal.showModal();
  };
  modal.addEventListener('click', e => { if (e.target === modal) modal.close(); });
}

// This is a static release index. No tracking or system fingerprinting.
function downloads() {
  const version = '0.1.0';
  const url = 'https://github.com/AdarshJ173/inkwisp/releases/download/v' + version + '/';
  const formats = [
    ['Flatpak', 'flatpak', [8430576, 7744904], 'Clipboard mode on Wayland or X11 with PipeWire. No GNOME extension. Flatpak downloads the GNOME 50 runtime if needed. Run in your download folder:'],
    ['Ubuntu, Debian, Mint', 'deb', [18007718, 17564456], 'For Ubuntu 24.04+, Debian 13+ or Mint 22+. Includes the optional GNOME extension. Run in your download folder:'],
    ['Fedora', 'rpm', [18388279, 17869360], 'For recent Fedora desktops with glibc 2.39 or newer. Includes the optional GNOME extension. Run in your download folder:'],
    ['openSUSE Tumbleweed', 'rpm', [18388279, 17869360], 'Install the local RPM with Zypper. If a dependency is unavailable, use Flatpak instead. Run in your download folder:'],
    ['Arch, CachyOS', 'pkg.tar.zst', [12730989, 12314249], 'For Arch-based desktops, including CachyOS and EndeavourOS. Includes the optional GNOME extension. Run in your download folder:'],
    ['AppImage', 'AppImage', [15129080, 14674440], 'No system install. Requires glibc 2.39+, GJS, GTK 4.10+, libadwaita 1.5+, PipeWire and clipboard tools. Run in your download folder:'],
    ['Per-user archive', 'tar.gz', [17989282, 17433149], 'No sudo. Requires recent GTK, GJS, PipeWire and Python 3.11+. Installs TinyASR and its 33.7 MiB starter pack. Run in your download folder:']
  ];
  let processor = 'x86_64', current = 0, timer;
  const feedback = one('#copied');
  function update() {
    const [label, ext, sizes, description] = formats[current];
    const arm = processor === 'aarch64';
    const dir = 'inkwisp-' + version + '-linux-' + processor;
    const image = 'Inkwisp-' + version + '-' + processor;
    const file = {
      flatpak: image + '.flatpak',
      deb: 'inkwisp_' + version + '-1_' + (arm ? 'arm64' : 'amd64') + '.deb',
      rpm: 'inkwisp-' + version + '-1.' + processor + '.rpm',
      'pkg.tar.zst': 'inkwisp-' + version + '-1-' + processor + '.pkg.tar.zst',
      AppImage: image + '.AppImage',
      'tar.gz': dir + '.tar.gz'
    }[ext];
    const command = {
      flatpak: 'flatpak install --user ./' + file + '\nflatpak run app.inkwisp.Inkwisp',
      deb: 'sudo apt install ./' + file,
      rpm: (label === 'Fedora' ? 'sudo dnf install ./' : 'sudo zypper install ./') + file,
      'pkg.tar.zst': 'sudo pacman -U ./' + file,
      AppImage: 'chmod +x ' + file + '\n./' + file,
      'tar.gz': 'tar -xzf ' + file + '\n./' + dir + '/install.sh'
    }[ext];
    one('#file').href = url + file;
    one('#file').title = file;
    one('#file span').textContent = 'Download ' + (ext === 'AppImage' ? ext : '.' + ext);
    one('#size').textContent = (sizes[Number(arm)] / 1048576).toFixed(1) + ' MiB';
    one('#requirements').textContent = description;
    one('#command').textContent = command;
    one('#first-run').hidden = ext === 'tar.gz';
    feedback.textContent = '';
    all('#packages button').forEach((btn, i) => btn.setAttribute('aria-pressed', i === current));
    all('#architecture button').forEach(btn => btn.setAttribute('aria-pressed', processor === btn.dataset.arch));
  }
  for (const btn of all('#architecture button')) {
    btn.onclick = () => { processor = btn.dataset.arch; update(); };
  }
  formats.forEach(([name], i) => {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.innerHTML = name + '<svg class="icon" aria-hidden="true"><use href="#arrow"/></svg>';
    btn.onclick = () => {
      current = i;
      update();
      if (matchMedia('(max-width:720px)').matches) one('.instructions').scrollIntoView({block:'nearest'});
    };
    one('#packages').append(btn);
  });
  one('#copy-command').onclick = async () => {
    clearTimeout(timer);
    try {
      await navigator.clipboard.writeText(one('#command').textContent);
      feedback.textContent = 'Copied';
    } catch {
      const range = document.createRange();
      range.selectNodeContents(one('#command'));
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      feedback.textContent = 'Selected. Use Copy to copy the command.';
    }
    timer = setTimeout(() => { feedback.textContent = ''; }, 2600);
  };
  update();
  one('.installer').hidden = one('#architecture').hidden = false;
}

downloads();
windowPreview();
speechSample();
