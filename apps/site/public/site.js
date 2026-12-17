'use strict';

// 译 / 查 / 留 on the sample passage.
const demo = document.getElementById('demo');
demo.addEventListener('click', (event) => {
  const button = event.target.closest('button');
  if (!button) return;
  if (button.dataset.jump) {
    const target = document.getElementById(button.dataset.jump);
    target.classList.remove('is-found');
    void target.offsetWidth; // restart the animation on a second click
    target.classList.add('is-found');
    target.scrollIntoView({ block: 'nearest' });
    return;
  }
  demo.dataset.actNow = button.dataset.act;
  for (const other of demo.querySelectorAll('[data-act]')) {
    other.setAttribute('aria-pressed', String(other === button));
  }
  for (const answer of demo.querySelectorAll('[data-for]')) {
    answer.hidden = answer.dataset.for !== button.dataset.act;
  }
});

// The download list is the same file the desktop app reads to find updates.
const KINDS = [
  { match: /_win_x64-setup\.exe$/, name: 'Windows 安装版', os: 'windows' },
  { match: /_win_x64_portable\.zip$/, name: 'Windows 便携版（不能自动更新）' },
  { match: /_mac_arm64\.dmg$/, name: 'macOS，Apple 芯片' },
  { match: /_mac_x64\.dmg$/, name: 'macOS，Intel' },
  { match: /_amd64\.deb$/, name: 'Linux deb（Debian、Ubuntu）', os: 'linux' },
  { match: /\.AppImage$/, name: 'Linux AppImage' },
  { match: /_linux_x86_64\.tar\.gz$/, name: 'Linux 便携版（不能自动更新）' },
];

// macOS does not tell a page which chip it has, so no Mac download is singled out.
function thisComputer() {
  const ua = navigator.userAgent;
  if (/Windows/.test(ua)) return 'windows';
  if (/Linux/.test(ua) && !/Android/.test(ua)) return 'linux';
  return null;
}

async function showRelease() {
  const response = await fetch('/updates/latest.yml', { cache: 'no-cache' });
  if (!response.ok) return; // nothing published yet: the link to GitHub stays
  const release = await response.json();
  const os = thisComputer();
  const list = document.getElementById('files');
  for (const kind of KINDS) {
    const file = release.files.find(({ url }) => kind.match.test(url));
    if (!file) continue;
    const link = document.createElement('a');
    link.href = `/updates/${file.url}`;
    link.textContent = kind.name;
    const size = document.createElement('span');
    size.textContent = `${Math.round(file.size / 1e6)} MB`;
    const item = document.createElement('li');
    item.append(link, size);
    if (kind.os && kind.os === os) {
      item.className = 'is-yours';
      const hero = document.getElementById('hero-download');
      hero.href = link.href;
      hero.textContent = os === 'windows' ? '下载 Windows 版' : '下载 Linux 版';
    }
    list.append(item);
  }
  if (!list.children.length) return;
  list.hidden = false;
  const day = release.releaseDate.slice(0, 10);
  document.getElementById('release-line').textContent = `当前版本 ${release.version}，${day} 发布。`;
  document.getElementById('hero-version').textContent = `${release.version}，免费开源`;
}

showRelease().catch(() => {
  // Offline or blocked: the static link to GitHub Releases still works.
});
