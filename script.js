{
  const REPO = 'hasbilh/Eruha-Auto-Mastering';
  const root = document.documentElement;
  const $ = (id) => document.getElementById(id);
  const all = (sel) => [...document.querySelectorAll(sel)];
  const store = {
    get(k) { try { return localStorage.getItem(k); } catch (_) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (_) {} },
  };

  /* Bahasa: teks Indonesia ada di HTML, EN dan JP di data/translations.js */
  const T = window.TRANSLATIONS;
  T.id = { 'i.copied': 'Tersalin', 'r.latest': 'Terbaru' };
  all('[data-i18n]').forEach((el) => { T.id[el.dataset.i18n] = el.textContent; });
  all('[data-i18n-alt]').forEach((el) => { T.id[el.dataset.i18nAlt] = el.alt; });
  let lang = 'id';
  const t = (key) => T[lang][key] ?? T.id[key] ?? '';
  const fmtDate = (iso) => new Date(iso.length === 10 ? iso + 'T12:00:00' : iso)
    .toLocaleDateString({ id: 'id-ID', en: 'en-GB', ja: 'ja-JP' }[lang], { day: 'numeric', month: 'long', year: 'numeric' });

  function setLang(next) {
    lang = T[next] ? next : 'id';
    root.lang = lang;
    all('[data-i18n]').forEach((el) => { el.textContent = t(el.dataset.i18n); });
    all('[data-i18n-alt]').forEach((el) => { el.alt = t(el.dataset.i18nAlt); });
    all('.release time').forEach((el) => { el.textContent = fmtDate(el.dateTime); });
    all('.lang-btn').forEach((b) => b.setAttribute('aria-pressed', b.dataset.lang === lang));
  }
  all('.lang-btn').forEach((b) => b.addEventListener('click', () => { setLang(b.dataset.lang); store.set('eam_lang', lang); }));

  /* Tema: memakai kunci yang sama dengan hasbilh.github.io */
  $('theme-toggle').addEventListener('click', () => {
    const next = root.dataset.theme === 'light' ? 'dark' : 'light';
    root.dataset.theme = next;
    $('theme-color-meta').content = next === 'light' ? '#f4f7fc' : '#070b16';
    store.set('site_theme', next);
  });

  /* Menu HP */
  const toggle = $('nav-toggle');
  const setMenu = (open) => { $('nav-links').classList.toggle('open', open); toggle.setAttribute('aria-expanded', open); };
  toggle.addEventListener('click', () => setMenu(toggle.getAttribute('aria-expanded') !== 'true'));
  $('nav-links').addEventListener('click', (e) => { if (e.target.closest('a')) setMenu(false); });
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') setMenu(false); });
  document.addEventListener('click', (e) => { if (!e.target.closest('nav')) setMenu(false); });

  addEventListener('scroll', () => {
    const max = root.scrollHeight - innerHeight;
    $('progress-bar').style.transform = `scaleX(${max > 0 ? scrollY / max : 0})`;
  }, { passive: true });

  /* Preset */
  const F0 = 30, F1 = 18000, LIM = 5;
  let current = window.PRESETS.find((p) => p.name === 'Lo-Fi Chill');
  const buttons = window.PRESETS.map((p) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'filter-btn';
    b.textContent = p.name;
    b.addEventListener('click', () => { current = p; showPreset(); });
    $('preset-buttons').append(b);
    return b;
  });
  function showPreset() {
    buttons.forEach((b, i) => b.setAttribute('aria-pressed', window.PRESETS[i] === current));
    $('preset-name').textContent = current.name;
    $('preset-lufs').textContent = current.lufs.toFixed(1) + ' LUFS';
    $('preset-width').textContent = Math.round(current.width * 100) + '%';
    drawChart();
  }
  function drawChart() {
    const svg = $('preset-chart'), W = svg.clientWidth, H = svg.clientHeight;
    if (!W) return;
    const L = 30, R = 8, top = 10, bottom = 28;
    const x = (f) => L + (W - L - R) * Math.log(f / F0) / Math.log(F1 / F0);
    const y = (d) => top + (H - top - bottom) * (LIM - d) / (2 * LIM);
    const pts = current.curve.map((d, i, a) => `${x(F0 * (F1 / F0) ** (i / (a.length - 1))).toFixed(1)},${y(d).toFixed(1)}`);
    const grid = [-4, -2, 0, 2, 4].map((d) => `<line class="${d ? 'g' : 'z'}" x1="${L}" x2="${W - R}" y1="${y(d)}" y2="${y(d)}"/><text x="${L - 7}" y="${y(d) + 4}" text-anchor="end">${d > 0 ? '+' + d : d}</text>`).join('');
    const freq = [[60, '60'], [250, '250'], [1000, '1k'], [4000, '4k'], [12000, '12k Hz']].map(([f, s]) => `<text x="${x(f)}" y="${H - 6}" text-anchor="middle">${s}</text>`).join('');
    svg.innerHTML = `${grid}${freq}<polygon class="a" points="${x(F0)},${y(0)} ${pts.join(' ')} ${x(F1)},${y(0)}"/><polyline class="l" points="${pts.join(' ')}"/>`;
  }
  const chartObserver = new ResizeObserver(drawChart);
  chartObserver.observe($('preset-chart'));

  /* Salin SHA-256 */
  $('copy-hash').addEventListener('click', async (e) => {
    const btn = e.currentTarget;
    try {
      await navigator.clipboard.writeText($('hash').textContent);
      btn.textContent = t('i.copied');
      setTimeout(() => { btn.textContent = t('i.copy'); }, 1800);
    } catch (_) {
      getSelection().selectAllChildren($('hash'));
    }
  });

  /* Ambil rilis terbaru dari GitHub. Kalau gagal, data v0.3 di HTML tetap dipakai. */
  async function syncReleases() {
    const res = await fetch(`https://api.github.com/repos/${REPO}/releases?per_page=20`);
    if (!res.ok) return;
    const list = (await res.json()).filter((r) => !r.draft && !r.prerelease);
    const latest = list[0];
    const exe = latest?.assets.find((a) => a.name.toLowerCase().endsWith('.exe'));
    if (!exe) return;
    all('[data-version]').forEach((el) => { el.textContent = latest.tag_name; });
    all('[data-download]').forEach((el) => { el.href = exe.browser_download_url; });
    all('[data-size]').forEach((el) => { el.textContent = (exe.size / 1048576).toFixed(1) + ' MB'; });
    const sha = /^sha256:([0-9a-f]{64})$/.exec(exe.digest || '');
    $('hash-box').hidden = !sha;
    if (sha) $('hash').textContent = sha[1];

    const known = new Set(all('.release').map((el) => el.dataset.tag));
    const fresh = list.filter((r) => !known.has(r.tag_name)).map(releaseCard);
    $('releases').prepend(...fresh);
    if (fresh.length) {
      all('.release').forEach((el) => { el.classList.remove('latest'); el.querySelector('.badge')?.remove(); });
      const first = all('.release').find((el) => el.dataset.tag === latest.tag_name);
      first.classList.add('latest');
      const badge = make('span', 'badge', t('r.latest'));
      badge.dataset.i18n = 'r.latest';
      first.querySelector('h3').after(badge);
    }
  }
  function make(tag, cls, text) {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text) el.textContent = text;
    return el;
  }
  function releaseCard(r) {
    const card = make('article', 'release'), head = make('header'), body = make('div', 'release-body'), ul = make('ul'), time = make('time'), link = make('a', 'text-link', t('r.full'));
    card.dataset.tag = r.tag_name;
    time.dateTime = r.published_at;
    time.textContent = fmtDate(r.published_at);
    head.append(make('h3', '', r.tag_name), time);
    (r.body || '').split('\n').map((s) => /^[-*]\s+(.+)/.exec(s)?.[1]).filter(Boolean).slice(0, 6)
      .forEach((s) => ul.append(make('li', '', s.replace(/\[([^\]]+)\]\([^)]*\)/g, '$1').replace(/\*\*|`/g, ''))));
    link.href = r.html_url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.dataset.i18n = 'r.full';
    if (ul.children.length) body.append(ul);
    body.append(link);
    card.append(head, body);
    return card;
  }

  setLang(store.get('eam_lang') || 'id');
  showPreset();
  {
    const box = $('preset-buttons'), b = buttons[window.PRESETS.indexOf(current)];
    box.scrollLeft = b.offsetLeft - box.offsetLeft - 20;
  }
  syncReleases().catch(() => {});
}
