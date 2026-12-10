document.documentElement.classList.add('js');
const themeKey = 'ao3-reader-theme';
const fontKey = 'ao3-reader-font';
const sizeKey = 'ao3-reader-size';
const widthKey = 'ao3-reader-width';
const densityKey = 'ao3-reader-density';
const railKey = 'ao3-rail-state';
const motionKey = 'ao3-reader-motion';
const themes = ['system', 'day', 'sage', 'lavender', 'sepia', 'crimson', 'night', 'dusk', 'midnight'];
const fonts = ['sans', 'wenkai', 'misans', 'serif', 'kaiti', 'system'];
const sizes = ['small', 'medium', 'large', 'xlarge'];
const widths = ['narrow', 'medium', 'wide'];
const densities = ['compact', 'cozy'];
const railStates = ['open', 'collapsed'];
const motions = ['full', 'reduced'];
const systemTheme = window.matchMedia('(prefers-color-scheme: dark)');

function readPref(key, allowed, fallback) {
  try {
    const saved = localStorage.getItem(key);
    if (allowed.includes(saved)) return saved;
  } catch {
    // Storage may be blocked while keeping defaults for the current view.
  }
  return fallback;
}

function savePref(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // Keep the selected setting on the current page.
  }
}

let theme = readPref(themeKey, themes, 'system');
let fontFamily = readPref(fontKey, fonts, 'sans');
let fontSize = readPref(sizeKey, sizes, 'medium');
let pageWidth = readPref(widthKey, widths, 'medium');
let listDensity = readPref(densityKey, densities, 'compact');
let railState = readPref(railKey, railStates, 'open');
let motionPref = readPref(motionKey, motions, 'full');

function applyPrefs() {
  const preferred = systemTheme.matches ? 'night' : 'day';
  document.documentElement.dataset.readerTheme = theme === 'system' ? preferred : theme;
  document.documentElement.dataset.readerFont = fontFamily;
  document.documentElement.dataset.readerSize = fontSize;
  document.documentElement.dataset.readerWidth = pageWidth;
  document.documentElement.dataset.readerDensity = listDensity;
  document.documentElement.dataset.rail = railState;
  document.documentElement.dataset.readerMotion = motionPref;
}

function switchThemeInstant() {
  const root = document.documentElement;
  root.classList.add('is-theme-switching');
  applyPrefs();
  void root.offsetHeight;
  root.classList.remove('is-theme-switching');
}

applyPrefs();
systemTheme.addEventListener('change', switchThemeInstant);

document.addEventListener('DOMContentLoaded', () => {
  const bindSelect = (selector, current, setter, key, onApply = applyPrefs) => {
    const el = document.querySelector(selector);
    if (!el) return;
    el.value = current;
    el.addEventListener('change', () => {
      setter(el.value);
      onApply();
      savePref(key, el.value);
    });
  };
  bindSelect('#reader-theme', theme, v => { theme = v; }, themeKey, switchThemeInstant);
  bindSelect('#reader-font', fontFamily, v => { fontFamily = v; }, fontKey);
  bindSelect('#reader-size', fontSize, v => { fontSize = v; }, sizeKey);
  bindSelect('#reader-width', pageWidth, v => { pageWidth = v; }, widthKey);

  // Overview list density switcher (compact / cozy).
  const densityBtns = Array.from(document.querySelectorAll('.density-switch [data-density]'));
  if (densityBtns.length) {
    const syncDensityBtns = () => {
      for (const btn of densityBtns) {
        btn.classList.toggle('is-active', btn.dataset.density === listDensity);
      }
    };
    for (const btn of densityBtns) {
      btn.addEventListener('click', () => {
        const val = btn.dataset.density;
        if (densities.includes(val)) {
          listDensity = val;
          applyPrefs();
          savePref(densityKey, val);
          syncDensityBtns();
        }
      });
    }
    syncDensityBtns();
  }

  // Collapsible desktop navigation rail.
  const railToggle = document.querySelector('#app-rail-toggle');
  if (railToggle) {
    const syncRailBtn = () => {
      const collapsed = railState === 'collapsed';
      railToggle.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
      railToggle.title = collapsed ? '展开左侧导航栏' : '折叠左侧导航栏';
    };
    railToggle.addEventListener('click', () => {
      railState = railState === 'collapsed' ? 'open' : 'collapsed';
      applyPrefs();
      savePref(railKey, railState);
      syncRailBtn();
    });
    syncRailBtn();
  }

  // Generic inline password / secret visibility toggle.
  for (const eyeBtn of document.querySelectorAll('[data-pw-toggle]')) {
    eyeBtn.addEventListener('click', () => {
      const wrap = eyeBtn.closest('.input-adorn');
      const input = wrap ? wrap.querySelector('input') : null;
      if (!input) return;
      const show = input.type === 'password';
      input.type = show ? 'text' : 'password';
      eyeBtn.setAttribute('aria-pressed', show ? 'true' : 'false');
      const openSvg = eyeBtn.querySelector('[data-eye-open]');
      const closedSvg = eyeBtn.querySelector('[data-eye-closed]');
      if (openSvg) openSvg.hidden = show;
      if (closedSvg) closedSvg.hidden = !show;
    });
  }

  // Tabbed system settings navigation.
  const settingsTabs = Array.from(document.querySelectorAll('[data-settings-tab]'));
  const settingsPanels = Array.from(document.querySelectorAll('[data-settings-panel]'));
  if (settingsTabs.length && settingsPanels.length) {
    const activateTab = key => {
      for (const t of settingsTabs) {
        const active = t.dataset.settingsTab === key;
        t.classList.toggle('is-active', active);
        t.setAttribute('aria-selected', active ? 'true' : 'false');
      }
      for (const p of settingsPanels) {
        p.hidden = p.dataset.settingsPanel !== key;
      }
    };
    for (const t of settingsTabs) {
      t.addEventListener('click', () => {
        const key = t.dataset.settingsTab;
        activateTab(key);
        if (window.history && window.history.replaceState) {
          const url = new URL(window.location.href);
          url.searchParams.set('tab', key);
          url.searchParams.delete('saved');
          window.history.replaceState(null, '', url.pathname + url.search);
        }
      });
    }
  }

  const progressBar = document.querySelector('#reading-progress');
  const chapterEls = Array.from(document.querySelectorAll('.article-chapter[id]'));
  const tocLinks = new Map(
    Array.from(document.querySelectorAll('.toc-list a[href^="#"]')).map(a => [a.getAttribute('href').slice(1), a])
  );
  const prevChapterBtn = document.querySelector('#reader-prev-btn');
  const nextChapterBtn = document.querySelector('#reader-next-btn');
  const chapterIndicator = document.querySelector('#reader-chapter-indicator');
  if (progressBar || chapterEls.length > 1) {
    let scrollTick = false;
    const setNavLinkState = (btn, targetEl, enabled) => {
      if (!btn || !targetEl) return;
      btn.setAttribute('href', `#${targetEl.id}`);
      btn.classList.toggle('is-disabled', !enabled);
      btn.setAttribute('aria-disabled', enabled ? 'false' : 'true');
      if (enabled) {
        btn.removeAttribute('tabindex');
      } else {
        btn.setAttribute('tabindex', '-1');
      }
    };
    const updateReadingProgress = () => {
      scrollTick = false;
      const docEl = document.documentElement;
      const maxScroll = Math.max(1, docEl.scrollHeight - window.innerHeight);
      const ratio = Math.min(1, Math.max(0, window.scrollY / maxScroll));
      if (progressBar) {
        progressBar.style.width = `${(ratio * 100).toFixed(1)}%`;
      }
      if (chapterEls.length > 1) {
        let activeIdx = 0;
        for (let i = 0; i < chapterEls.length; i += 1) {
          if (chapterEls[i].getBoundingClientRect().top <= 140) {
            activeIdx = i;
          } else {
            break;
          }
        }
        const activeId = chapterEls[activeIdx].id;
        for (const [id, link] of tocLinks.entries()) {
          link.classList.toggle('is-current', id === activeId);
        }
        setNavLinkState(prevChapterBtn, chapterEls[Math.max(0, activeIdx - 1)], activeIdx > 0);
        setNavLinkState(
          nextChapterBtn,
          chapterEls[Math.min(chapterEls.length - 1, activeIdx + 1)],
          activeIdx < chapterEls.length - 1
        );
        if (chapterIndicator) {
          chapterIndicator.textContent = `${activeIdx + 1} / ${chapterEls.length}`;
        }
      }
    };
    window.addEventListener('scroll', () => {
      if (!scrollTick) {
        scrollTick = true;
        window.requestAnimationFrame(updateReadingProgress);
      }
    }, { passive: true });
    updateReadingProgress();
  }
  for (const navBtn of [prevChapterBtn, nextChapterBtn]) {
    if (!navBtn) continue;
    navBtn.addEventListener('click', event => {
      if (navBtn.classList.contains('is-disabled')) {
        event.preventDefault();
        return;
      }
      const href = navBtn.getAttribute('href') || '';
      if (!href.startsWith('#')) return;
      const target = document.getElementById(href.slice(1));
      if (!target) return;
      event.preventDefault();
      target.scrollIntoView({ behavior: 'smooth', block: 'start' });
      if (window.history && window.history.replaceState) {
        window.history.replaceState(null, '', href);
      }
    });
  }

  // Auto-apply overview sort selection and search clear without requiring a separate button.
  for (const sel of document.querySelectorAll('select[data-auto-submit]')) {
    sel.addEventListener('change', () => {
      if (sel.form) sel.form.submit();
    });
  }
  const searchInput = document.querySelector('.search input[type="search"]');
  const ao3FilterQ = document.querySelector('#ao3-filter-q');
  const searchScope = document.querySelector('#search-scope');
  const ao3FilterScope = document.querySelector('#ao3-filter-scope');
  if (searchInput && searchInput.form) {
    const initialQuery = searchInput.value;
    searchInput.addEventListener('search', () => {
      if (searchInput.value !== initialQuery) searchInput.form.submit();
    });
    if (ao3FilterQ) {
      searchInput.addEventListener('input', () => { ao3FilterQ.value = searchInput.value; });
      ao3FilterQ.addEventListener('input', () => { searchInput.value = ao3FilterQ.value; });
    }
  }
  if (searchScope && ao3FilterScope) {
    searchScope.addEventListener('change', () => { ao3FilterScope.value = searchScope.value; });
    ao3FilterScope.addEventListener('change', () => { searchScope.value = ao3FilterScope.value; });
  }

  // Download dropdown menus: keep only one open and close on outside click / Escape / pick.
  const menus = Array.from(document.querySelectorAll('.download-menu'));
  if (menus.length) {
    for (const menu of menus) {
      menu.addEventListener('toggle', () => {
        if (!menu.open) return;
        for (const other of menus) {
          if (other !== menu) other.open = false;
        }
      });
      menu.addEventListener('click', event => {
        if (event.target.closest('a[role="menuitem"]')) {
          menu.open = false;
        }
      });
    }
    document.addEventListener('click', event => {
      if (!event.target.closest('.download-menu')) {
        for (const menu of menus) menu.open = false;
      }
    });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape') {
        for (const menu of menus) menu.open = false;
      }
    });
  }

  // Reader floating chapter jumper & typography popovers.
  const tocPopover = document.querySelector('#reader-toc-popover');
  const tocBtn = document.querySelector('#reader-toc-btn');
  const tocCloseBtn = document.querySelector('#reader-toc-close');
  const tocSearch = document.querySelector('#reader-toc-search');
  const tocListEl = document.querySelector('#reader-toc-list');
  const prefsPopover = document.querySelector('#reader-prefs-popover');
  const prefsTopBtn = document.querySelector('#reader-prefs-top-btn');
  const prefsDockBtn = document.querySelector('#reader-prefs-dock-btn');
  const prefsCloseBtn = document.querySelector('#reader-prefs-close');

  const setTocOpen = open => {
    if (!tocPopover) return;
    if (open && prefsPopover && !prefsPopover.hidden) {
      setPrefsOpen(false);
    }
    tocPopover.hidden = !open;
    if (tocBtn) tocBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) {
      if (tocListEl) {
        const currentLink = tocListEl.querySelector('a.is-current');
        if (currentLink) currentLink.scrollIntoView({ block: 'center' });
      }
      if (tocSearch) tocSearch.focus();
    }
  };
  const setPrefsOpen = open => {
    if (!prefsPopover) return;
    if (open && tocPopover && !tocPopover.hidden) {
      setTocOpen(false);
    }
    prefsPopover.hidden = !open;
    if (prefsTopBtn) prefsTopBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (prefsDockBtn) prefsDockBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
  };

  if (tocBtn && tocPopover) {
    tocBtn.addEventListener('click', () => setTocOpen(tocPopover.hidden));
  }
  if (tocCloseBtn) tocCloseBtn.addEventListener('click', () => setTocOpen(false));
  if (tocListEl) {
    tocListEl.addEventListener('click', event => {
      const link = event.target.closest('a[href^="#"]');
      if (!link) return;
      const target = document.getElementById(link.getAttribute('href').slice(1));
      if (!target) return;
      event.preventDefault();
      setTocOpen(false);
      target.scrollIntoView({ behavior: 'smooth', block: 'start' });
      if (window.history && window.history.replaceState) {
        window.history.replaceState(null, '', link.getAttribute('href'));
      }
    });
  }
  if (tocSearch && tocListEl) {
    tocSearch.addEventListener('input', () => {
      const q = tocSearch.value.trim().toLowerCase();
      for (const li of tocListEl.querySelectorAll('li')) {
        const txt = (li.textContent || '').toLowerCase();
        li.hidden = Boolean(q) && !txt.includes(q);
      }
    });
  }
  if (prefsTopBtn && prefsPopover) {
    prefsTopBtn.addEventListener('click', () => setPrefsOpen(prefsPopover.hidden));
  }
  if (prefsDockBtn && prefsPopover) {
    prefsDockBtn.addEventListener('click', () => setPrefsOpen(prefsPopover.hidden));
  }
  if (prefsCloseBtn) prefsCloseBtn.addEventListener('click', () => setPrefsOpen(false));

  if (tocPopover || prefsPopover) {
    document.addEventListener('click', event => {
      if (tocPopover && !tocPopover.hidden) {
        if (!tocPopover.contains(event.target) && !(tocBtn && tocBtn.contains(event.target))) {
          setTocOpen(false);
        }
      }
      if (prefsPopover && !prefsPopover.hidden) {
        const onBtns = (prefsTopBtn && prefsTopBtn.contains(event.target)) || (prefsDockBtn && prefsDockBtn.contains(event.target));
        if (!prefsPopover.contains(event.target) && !onBtns) {
          setPrefsOpen(false);
        }
      }
    });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape') {
        if (tocPopover && !tocPopover.hidden) setTocOpen(false);
        if (prefsPopover && !prefsPopover.hidden) setPrefsOpen(false);
      }
    });
  }

  const topBtn = document.querySelector('#reader-top-btn');
  if (topBtn) {
    topBtn.addEventListener('click', () => {
      window.scrollTo({ top: 0, behavior: 'smooth' });
    });
  }

  // Diff expand/collapse all button.
  const diffToggle = document.querySelector('.diff-toggle-all');
  if (diffToggle) {
    const diffs = Array.from(document.querySelectorAll('.diffs details.diff'));
    if (diffs.length > 1) {
      diffToggle.hidden = false;
      const syncLabel = () => {
        const allOpen = diffs.every(d => d.open);
        diffToggle.textContent = allOpen ? '收起全部差异' : '展开全部差异';
      };
      diffToggle.addEventListener('click', () => {
        const openNext = diffs.some(d => !d.open);
        for (const d of diffs) d.open = openNext;
        syncLabel();
      });
      for (const d of diffs) d.addEventListener('toggle', syncLabel);
      syncLabel();
    }
  }

  // Backup schedule dynamic panel + real-time next-runs preview.
  const schedForm = document.querySelector('#backup-settings-form');
  if (schedForm) {
    const modeRadios = Array.from(schedForm.querySelectorAll('input[name="schedule_mode"]'));
    const panels = Array.from(schedForm.querySelectorAll('[data-schedule-panel]'));
    const runAtWrap = document.querySelector('#backup-run-at-wrap');
    const runAtTitle = document.querySelector('#backup-run-at-title');
    const runAtInput = document.querySelector('#backup-run-at');
    const runAtHint = document.querySelector('#backup-run-at-hint');
    const intervalVal = document.querySelector('#backup-interval-value');
    const intervalUnit = document.querySelector('#backup-interval-unit');
    const anchorMode = document.querySelector('#backup-anchor-mode');
    const anchorHint = document.querySelector('#backup-anchor-hint');
    const monthDay = document.querySelector('#backup-month-day');
    const weekdayBoxes = Array.from(schedForm.querySelectorAll('input[name="weekdays"]'));
    const previewEl = document.querySelector('#backup-schedule-preview');
    const syncHistoryCheck = document.querySelector('#backup-sync-history');
    const historyOptions = document.querySelector('#backup-history-options');
    if (syncHistoryCheck && historyOptions) {
      const syncHistoryPanel = () => {
        historyOptions.hidden = !syncHistoryCheck.checked;
      };
      syncHistoryCheck.addEventListener('change', syncHistoryPanel);
      syncHistoryPanel();
    }

    const unitSec = { minute: 60, hour: 3600, day: 86400 };
    const runAtTitles = {
      interval: ['基准时刻', '固定按此时刻对齐间隔网格，避免越跑越晚'],
      daily: ['每日执行时间', '每天固定在此时刻启动扫描'],
      weekly: ['执行时间', '所选星期几的此时刻启动扫描'],
      monthly: ['执行时间', '每月所选日期的此时刻启动扫描'],
      manual: ['基准时刻', ''],
    };

    const parseHHMM = raw => {
      const m = /^(\d{1,2}):(\d{2})$/.exec((raw || '').trim());
      if (!m) return [3, 30];
      const h = Number(m[1]);
      const min = Number(m[2]);
      if (h < 0 || h > 23 || min < 0 || min > 59) return [3, 30];
      return [h, min];
    };

    const fmtRun = (dt, now) => {
      const pad = n => String(n).padStart(2, '0');
      const hhmm = `${pad(dt.getHours())}:${pad(dt.getMinutes())}`;
      const todayUtc = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
      const dtUtc = Date.UTC(dt.getFullYear(), dt.getMonth(), dt.getDate());
      const dayDiff = Math.round((dtUtc - todayUtc) / 86400000);
      if (dayDiff === 0) return `今天 ${hhmm}`;
      if (dayDiff === 1) return `明天 ${hhmm}`;
      if (dt.getFullYear() === now.getFullYear()) {
        return `${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${hhmm}`;
      }
      return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())} ${hhmm}`;
    };

    const computePreview = mode => {
      const now = new Date();
      const [hh, mm] = parseHHMM(runAtInput ? runAtInput.value : '03:30');
      if (mode === 'manual') {
        return '当前已关闭自动定时，仅通过「立即刷新」或「重试失败或缺失项」手动触发。';
      }
      const runs = [];
      if (mode === 'daily') {
        for (let offset = 0; runs.length < 3 && offset < 10; offset += 1) {
          const cand = new Date(now.getFullYear(), now.getMonth(), now.getDate() + offset, hh, mm, 0, 0);
          if (cand > now) runs.push(cand);
        }
      } else if (mode === 'weekly') {
        const activeDays = new Set(
          weekdayBoxes.filter(box => box.checked).map(box => Number(box.value))
        );
        if (!activeDays.size) {
          return '请至少选择一个星期，即可预览接下来的执行时间。';
        }
        for (let offset = 0; runs.length < 3 && offset < 28; offset += 1) {
          const cand = new Date(now.getFullYear(), now.getMonth(), now.getDate() + offset, hh, mm, 0, 0);
          const pyDay = (cand.getDay() + 6) % 7;
          if (activeDays.has(pyDay) && cand > now) runs.push(cand);
        }
      } else if (mode === 'monthly') {
        const targetDay = Math.min(31, Math.max(1, Number(monthDay ? monthDay.value : 1) || 1));
        let year = now.getFullYear();
        let month = now.getMonth();
        for (let i = 0; runs.length < 3 && i < 12; i += 1) {
          const lastDay = new Date(year, month + 1, 0).getDate();
          const day = Math.min(targetDay, lastDay);
          const cand = new Date(year, month, day, hh, mm, 0, 0);
          if (cand > now) runs.push(cand);
          month += 1;
          if (month > 11) {
            year += 1;
            month = 0;
          }
        }
      } else if (mode === 'interval') {
        const val = Number(intervalVal ? intervalVal.value : 0);
        const unit = intervalUnit ? intervalUnit.value : 'hour';
        const anchor = anchorMode ? anchorMode.value : 'fixed';
        if (!Number.isFinite(val) || val <= 0) {
          return '请输入大于 0 的间隔数字以预览计划时间。';
        }
        const seconds = val * (unitSec[unit] || 3600);
        if (seconds < 60 || seconds > 366 * 86400) {
          return '抓取间隔应在 1 分钟至 366 天之间。';
        }
        const stepMs = seconds * 1000;
        if (anchor === 'after') {
          for (let i = 1; i <= 3; i += 1) {
            runs.push(new Date(now.getTime() + stepMs * i));
          }
        } else if (unit === 'day' && Number.isInteger(val) && Math.round(seconds) % 86400 === 0) {
          const stepDays = Math.max(1, val);
          const originUtc = Date.UTC(2026, 0, 1);
          const nowUtc = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
          let k = Math.max(0, Math.floor((nowUtc - originUtc) / 86400000 / stepDays));
          while (runs.length < 3) {
            const cand = new Date(2026, 0, 1 + k * stepDays, hh, mm, 0, 0);
            if (cand > now) runs.push(cand);
            k += 1;
          }
        } else {
          const base = seconds <= 86400 && Number.isInteger(seconds) && 86400 % seconds === 0
            ? new Date(now.getFullYear(), now.getMonth(), now.getDate(), hh, mm, 0, 0)
            : new Date(2026, 0, 1, hh, mm, 0, 0);
          let k = Math.floor((now.getTime() - base.getTime()) / stepMs) + 1;
          while (new Date(base.getTime() + k * stepMs) <= now) {
            k += 1;
          }
          for (let i = 0; i < 3; i += 1) {
            runs.push(new Date(base.getTime() + (k + i) * stepMs));
          }
        }
      }
      if (!runs.length) return '';
      return `按当前计划，预计接下来 ${runs.length} 次：${runs.map(r => fmtRun(r, now)).join(' · ')}`;
    };

    const syncScheduleForm = () => {
      const checked = modeRadios.find(r => r.checked);
      const mode = checked ? checked.value : 'daily';
      const anchor = anchorMode ? anchorMode.value : 'fixed';
      for (const panel of panels) {
        panel.hidden = panel.dataset.schedulePanel !== mode;
      }
      if (runAtWrap) {
        runAtWrap.hidden = mode === 'manual' || (mode === 'interval' && anchor === 'after');
      }
      if (runAtTitle && runAtHint && runAtTitles[mode]) {
        runAtTitle.textContent = runAtTitles[mode][0];
        runAtHint.textContent = runAtTitles[mode][1];
      }
      if (anchorHint) {
        anchorHint.textContent = anchor === 'fixed'
          ? '以基准时刻切分固定周期，不受单轮耗时影响'
          : '待上轮完成后再等待对应间隔，起始点逐次顺延';
      }
      if (previewEl) {
        previewEl.textContent = computePreview(mode);
      }
    };

    schedForm.addEventListener('change', syncScheduleForm);
    schedForm.addEventListener('input', syncScheduleForm);
    syncScheduleForm();
  }

  // Overview card summary: auto-detect overflow for fade clamp + expand toggle.
  const summaryWraps = Array.from(document.querySelectorAll('.card-summary-wrap'));
  if (summaryWraps.length) {
    const syncSummary = wrap => {
      const text = wrap.querySelector('.card-summary');
      const btn = wrap.querySelector('.summary-toggle');
      if (!text || !btn) return;
      if (wrap.dataset.expanded === '1') {
        wrap.classList.remove('is-collapsed');
        btn.hidden = false;
        btn.setAttribute('aria-expanded', 'true');
        btn.setAttribute('aria-label', '收起简介');
        btn.title = '收起简介';
        return;
      }
      wrap.classList.add('is-collapsed');
      const overflows = text.scrollHeight > text.clientHeight + 3;
      if (overflows) {
        btn.hidden = false;
        btn.setAttribute('aria-expanded', 'false');
        btn.setAttribute('aria-label', '展开简介');
        btn.title = '展开简介';
      } else {
        wrap.classList.remove('is-collapsed');
        btn.hidden = true;
      }
    };

    for (const wrap of summaryWraps) {
      const btn = wrap.querySelector('.summary-toggle');
      if (btn) {
        btn.addEventListener('click', () => {
          wrap.dataset.expanded = wrap.dataset.expanded === '1' ? '0' : '1';
          syncSummary(wrap);
        });
      }
      syncSummary(wrap);
    }

    let resizeTimer = 0;
    window.addEventListener('resize', () => {
      window.cancelAnimationFrame(resizeTimer);
      resizeTimer = window.requestAnimationFrame(() => {
        for (const wrap of summaryWraps) {
          if (wrap.dataset.expanded !== '1') syncSummary(wrap);
        }
      });
    });
  }

  // AO3 auth mode slider & async credential verification in /account.
  let runAo3Logout = null;
  for (const scope of document.querySelectorAll('[data-ao3-auth-scope]')) {
    const slider = scope.querySelector('.auth-slider');
    const radios = Array.from(scope.querySelectorAll('input[name="ao3_auth_mode"]'));
    const fieldsBox = scope.querySelector('[data-ao3-cred-fields]');
    const userInput = scope.querySelector('input[name="ao3_user"]');
    const pwInput = scope.querySelector('input[name="ao3_password"]');
    const modeHint = scope.querySelector('[data-ao3-mode-hint]');
    const pwHint = scope.querySelector('[data-ao3-pw-hint]');

    const form = scope.closest('[data-ao3-cred-form]');
    const liveBox = document.querySelector('#ao3-cred-live');
    const liveText = document.querySelector('[data-cred-live-text]');
    const submitBtn = form ? form.querySelector('[data-cred-submit]') : null;
    const cancelBtn = form ? form.querySelector('[data-cred-cancel]') : null;
    const ao3LogoutBtn = form ? form.querySelector('[data-ao3-logout-btn]') : null;
    const statusBadge = document.querySelector('#ao3-cred-badge');
    const envTip = document.querySelector('#ao3-env-tip');
    const flashMsg = document.querySelector('#account-flash-msg');

    const hints = {
      public: '不登录 AO3，仅备份目标用户的公开书签与公开作品。',
      encrypted: '使用密钥文件（/data/.credentials.key）加密存库并支持自动重登；保存前必须联网校验。',
      cookie: '现场向 AO3 登录换取 Cookie 保存，密码不入库；Cookie 过期后需回此页重登。',
    };

    const syncAuth = () => {
      const idx = Math.max(0, radios.findIndex(r => r.checked));
      const mode = radios[idx] ? radios[idx].value : 'public';
      const isPublic = mode === 'public';
      if (slider) slider.dataset.activeIndex = String(idx);
      if (fieldsBox) fieldsBox.hidden = isPublic;
      if (modeHint) modeHint.textContent = hints[mode] || '';
      if (userInput) userInput.required = !isPublic;
      if (pwInput) {
        const hasSaved = pwInput.dataset.hasSaved === '1';
        if (mode === 'cookie') {
          pwInput.placeholder = '输入 AO3 密码用于本次在线登录';
          pwInput.required = true;
          if (pwHint) pwHint.textContent = '仅用于即时登录换取 Cookie，不写入数据库';
        } else if (mode === 'encrypted') {
          pwInput.placeholder = hasSaved ? '已加密保存（留空沿用原密码）' : '输入 AO3 登录密码';
          pwInput.required = !hasSaved;
          if (pwHint) pwHint.textContent = hasSaved ? '更换密码请直接输入；留空则使用已保存密码联网重验' : '通过 Fernet 加密存储并用于自动重登';
        } else {
          pwInput.required = false;
          if (pwHint) pwHint.textContent = '';
        }
      }
      if (submitBtn && !submitBtn.disabled) {
        submitBtn.textContent = isPublic ? '保存设置' : '保存并校验';
      }
    };

    scope.addEventListener('change', syncAuth);
    syncAuth();

    if (form && liveBox && liveText && submitBtn) {
      let pollTimer = 0;
      let pollErrors = 0;
      let pollBusy = false;

      const stopPolling = () => {
        if (pollTimer) {
          window.clearInterval(pollTimer);
          pollTimer = 0;
        }
      };

      const renderJob = data => {
        const state = data.state || 'idle';
        const isRunning = state === 'running';
        const tone = data.tone || (state === 'failed' ? 'error' : state === 'succeeded' ? 'ok' : 'info');
        const msg = data.message || '';

        if (msg) {
          liveBox.hidden = false;
          liveText.textContent = msg;
          liveBox.classList.remove('is-info', 'is-warn', 'is-error', 'is-ok', 'is-running');
          liveBox.classList.add(`is-${tone}`);
          if (isRunning) liveBox.classList.add('is-running');
          liveBox.setAttribute('role', tone === 'error' ? 'alert' : 'status');
        } else {
          liveBox.hidden = true;
        }

        if (data.status_text && statusBadge) {
          statusBadge.textContent = data.status_text;
          statusBadge.className = data.status_class ? `cred-badge ${data.status_class}` : 'cred-badge';
        }
        if (data.configured && envTip) {
          envTip.hidden = true;
        }

        if (isRunning) {
          submitBtn.disabled = true;
          submitBtn.textContent = '校验中…';
          if (cancelBtn) {
            cancelBtn.hidden = false;
            cancelBtn.disabled = false;
          }
          if (ao3LogoutBtn) ao3LogoutBtn.hidden = true;
        } else {
          submitBtn.disabled = false;
          if (cancelBtn) cancelBtn.hidden = true;
          if (ao3LogoutBtn && 'ao3_logged_in' in data) {
            ao3LogoutBtn.hidden = !data.ao3_logged_in;
          }
          if (state === 'succeeded') {
            if (pwInput) {
              pwInput.dataset.hasSaved = (data.auth_mode === 'encrypted' && data.has_password) ? '1' : '0';
              pwInput.value = '';
            }
            if (data.auth_mode === 'public' && data._fromAo3Logout) {
              const pubRadio = radios.find(r => r.value === 'public');
              if (pubRadio) pubRadio.checked = true;
              if (userInput) userInput.value = '';
            }
          }
          syncAuth();
        }
      };

      const fetchStatus = async () => {
        if (pollBusy) return;
        pollBusy = true;
        try {
          const res = await fetch('/account/credentials/status', { headers: { 'X-Requested-With': 'fetch' } });
          const data = await res.json();
          pollErrors = 0;
          if (!res.ok) {
            stopPolling();
            renderJob({ state: 'failed', tone: 'error', message: data.message || '登录状态已失效，请刷新页面重新登录' });
            return;
          }
          renderJob(data);
          if (data.state !== 'running') {
            stopPolling();
          }
        } catch {
          pollErrors += 1;
          if (pollErrors >= 6) {
            stopPolling();
            renderJob({ state: 'failed', tone: 'error', message: '无法获取后台校验进度，请检查网络连接或刷新页面确认结果。' });
          }
        } finally {
          pollBusy = false;
        }
      };

      const startPolling = () => {
        stopPolling();
        pollErrors = 0;
        pollTimer = window.setInterval(fetchStatus, 700);
        fetchStatus();
      };

      form.addEventListener('submit', async event => {
        event.preventDefault();
        if (flashMsg) flashMsg.hidden = true;
        stopPolling();
        submitBtn.disabled = true;
        submitBtn.textContent = '提交中…';
        renderJob({ state: 'running', tone: 'info', message: '正在提交校验任务到后台…' });

        try {
          const body = new URLSearchParams(new FormData(form));
          const res = await fetch(form.getAttribute('action') || '/account', {
            method: 'POST',
            headers: { 'X-Requested-With': 'fetch' },
            body,
          });
          let data = {};
          try {
            data = await res.json();
          } catch {
            data = { state: 'failed', tone: 'error', message: `服务器响应异常（HTTP ${res.status}）` };
          }
          if (!res.ok && data.state !== 'running') {
            renderJob({ state: 'failed', tone: 'error', message: data.message || `请求失败（HTTP ${res.status}）` });
            return;
          }
          renderJob(data);
          if (data.state === 'running') {
            startPolling();
          }
        } catch {
          renderJob({ state: 'failed', tone: 'error', message: '提交校验请求失败：无法连接服务或连接中断，请重试。' });
        }
      });

      if (cancelBtn) {
        cancelBtn.addEventListener('click', async () => {
          cancelBtn.disabled = true;
          stopPolling();
          try {
            const proofInput = form.querySelector('input[name="proof"]');
            const body = new URLSearchParams({ proof: proofInput ? proofInput.value : '' });
            const res = await fetch('/account/credentials/cancel', {
              method: 'POST',
              headers: { 'X-Requested-With': 'fetch' },
              body,
            });
            const data = await res.json();
            renderJob(data);
          } catch {
            renderJob({ state: 'failed', tone: 'error', message: '取消请求发送失败，请刷新页面查看状态。' });
          }
        });
      }

      if (form.dataset.credJobState === 'running') {
        startPolling();
      }

      runAo3Logout = async targetForm => {
        if (flashMsg) flashMsg.hidden = true;
        stopPolling();
        try {
          const res = await fetch(targetForm.getAttribute('action') || '/account/ao3-logout', {
            method: 'POST',
            headers: { 'X-Requested-With': 'fetch' },
            body: new URLSearchParams(new FormData(targetForm)),
          });
          const data = await res.json();
          if (!res.ok) {
            renderJob({ state: 'failed', tone: 'error', message: data.message || '退出 AO3 账号失败，请重试。' });
            return;
          }
          renderJob({ ...data, _fromAo3Logout: true });
        } catch {
          renderJob({ state: 'failed', tone: 'error', message: '无法连接服务端执行退出操作，请刷新后重试。' });
        }
      };
    }
  }

  // Global floating secondary confirmation popover (top-right site logout & card AO3 logout).
  const popover = document.querySelector('#confirm-popover');
  const popTitle = popover ? popover.querySelector('#confirm-title') : null;
  const popBody = popover ? popover.querySelector('#confirm-body') : null;
  const popCancel = popover ? popover.querySelector('[data-confirm-cancel]') : null;
  const popAccept = popover ? popover.querySelector('[data-confirm-accept]') : null;
  if (popover && popTitle && popBody && popCancel && popAccept) {
    let activeTrigger = null;

    const closePopover = () => {
      popover.hidden = true;
      if (activeTrigger) activeTrigger.setAttribute('aria-expanded', 'false');
      activeTrigger = null;
    };

    const positionPopover = trigger => {
      const btnRect = trigger.getBoundingClientRect();
      popover.hidden = false;
      const popRect = popover.getBoundingClientRect();
      const margin = 12;
      let left = btnRect.right > window.innerWidth / 2
        ? btnRect.right - popRect.width
        : btnRect.left;
      left = Math.max(margin, Math.min(left, window.innerWidth - popRect.width - margin));
      let top = btnRect.bottom + 8;
      if (top + popRect.height > window.innerHeight - margin && btnRect.top - popRect.height - 8 >= margin) {
        top = btnRect.top - popRect.height - 8;
      }
      popover.style.left = `${Math.round(left)}px`;
      popover.style.top = `${Math.round(top)}px`;
    };

    for (const trigger of document.querySelectorAll('[data-confirm-trigger]')) {
      trigger.setAttribute('aria-haspopup', 'dialog');
      trigger.setAttribute('aria-expanded', 'false');
      trigger.addEventListener('click', event => {
        event.preventDefault();
        event.stopPropagation();
        if (!popover.hidden && activeTrigger === trigger) {
          closePopover();
          return;
        }
        if (activeTrigger) activeTrigger.setAttribute('aria-expanded', 'false');
        activeTrigger = trigger;
        trigger.setAttribute('aria-expanded', 'true');
        popTitle.textContent = trigger.dataset.confirmTitle || '确认执行操作？';
        popBody.textContent = trigger.dataset.confirmBody || '';
        popAccept.textContent = trigger.dataset.confirmOk || '确认';
        popAccept.disabled = false;
        positionPopover(trigger);
        popCancel.focus();
      });
    }

    popCancel.addEventListener('click', () => {
      const prev = activeTrigger;
      closePopover();
      if (prev) prev.focus();
    });

    popAccept.addEventListener('click', async () => {
      const trigger = activeTrigger;
      if (!trigger) return;
      const targetForm = trigger.form || document.getElementById(trigger.getAttribute('form') || '');
      if (!targetForm) {
        closePopover();
        return;
      }
      if (targetForm.id === 'ao3-logout-form' && runAo3Logout) {
        popAccept.disabled = true;
        closePopover();
        await runAo3Logout(targetForm);
        return;
      }
      closePopover();
      HTMLFormElement.prototype.submit.call(targetForm);
    });

    document.addEventListener('click', event => {
      if (popover.hidden) return;
      if (popover.contains(event.target)) return;
      if (activeTrigger && activeTrigger.contains(event.target)) return;
      closePopover();
    });
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !popover.hidden) {
        const prev = activeTrigger;
        closePopover();
        if (prev) prev.focus();
      }
    });
    window.addEventListener('resize', closePopover);
  }

  // Settings mirrors & reader quick eye-care pills.
  const themeSelectTop = document.querySelector('#reader-theme');
  const eyePills = Array.from(document.querySelectorAll('[data-eye-theme]'));
  const syncEyePills = () => {
    const effective = document.documentElement.dataset.readerTheme;
    for (const pill of eyePills) {
      pill.classList.toggle('is-active', pill.dataset.eyeTheme === effective);
    }
  };
  for (const pill of eyePills) {
    pill.addEventListener('click', () => {
      theme = pill.dataset.eyeTheme || 'day';
      savePref(themeKey, theme);
      switchThemeInstant();
      if (themeSelectTop) themeSelectTop.value = theme;
      syncEyePills();
    });
  }
  if (themeSelectTop) {
    themeSelectTop.addEventListener('change', syncEyePills);
  }
  syncEyePills();

  const themeMirror = document.querySelector('#settings-theme-mirror');
  if (themeMirror) {
    themeMirror.value = theme;
    themeMirror.addEventListener('change', () => {
      theme = themeMirror.value;
      savePref(themeKey, theme);
      switchThemeInstant();
      if (themeSelectTop) themeSelectTop.value = theme;
    });
  }
  const fontMirror = document.querySelector('#settings-font-mirror');
  if (fontMirror) {
    fontMirror.value = fontFamily;
    fontMirror.addEventListener('change', () => {
      if (fonts.includes(fontMirror.value)) {
        fontFamily = fontMirror.value;
        savePref(fontKey, fontFamily);
        applyPrefs();
      }
    });
  }
  const motionMirror = document.querySelector('#settings-motion-pref');
  if (motionMirror) {
    motionMirror.value = motionPref;
    motionMirror.addEventListener('change', () => {
      if (motions.includes(motionMirror.value)) {
        motionPref = motionMirror.value;
        savePref(motionKey, motionPref);
        applyPrefs();
      }
    });
  }

  // AO3-style incremental multi-tag token/chip picker (inc_tags / exc_tags).
  const tagPickers = Array.from(document.querySelectorAll('[data-tag-picker]'));
  if (tagPickers.length) {
    const splitTags = raw => String(raw || '').split(/[,，\n]+/).map(s => s.trim()).filter(Boolean);
    const pickerCommitHooks = [];

    for (const picker of tagPickers) {
      const chipsWrap = picker.querySelector('[data-tag-chips]');
      const inputEl = picker.querySelector('.ao3-tag-input');
      const hiddenEl = picker.querySelector('[data-tag-hidden]');
      const dropdownEl = picker.querySelector('.ao3-tag-dropdown');
      if (!chipsWrap || !inputEl || !hiddenEl || !dropdownEl) continue;

      let selected = splitTags(hiddenEl.value);
      let currentItems = [];
      let activeIdx = -1;
      let timerId = 0;
      let reqSeq = 0;

      const syncHidden = () => {
        hiddenEl.value = selected.join(', ');
      };

      const renderChips = () => {
        chipsWrap.replaceChildren();
        for (const tag of selected) {
          const chip = document.createElement('span');
          chip.className = 'ao3-tag-chip';
          chip.dataset.tagValue = tag;
          const label = document.createElement('span');
          label.textContent = tag;
          const rmBtn = document.createElement('button');
          rmBtn.type = 'button';
          rmBtn.className = 'ao3-tag-chip-rm';
          rmBtn.setAttribute('aria-label', `移除标签 ${tag}`);
          rmBtn.textContent = '×';
          rmBtn.addEventListener('click', () => {
            selected = selected.filter(item => item.toLowerCase() !== tag.toLowerCase());
            syncHidden();
            renderChips();
            if (!dropdownEl.hidden) fetchSuggestions(inputEl.value.trim());
          });
          chip.append(label, rmBtn);
          chipsWrap.appendChild(chip);
        }
      };

      const addTag = rawTag => {
        const clean = String(rawTag || '').trim();
        if (!clean) return false;
        const cf = clean.toLowerCase();
        if (!selected.some(t => t.toLowerCase() === cf)) {
          selected.push(clean);
          syncHidden();
          renderChips();
        }
        return true;
      };

      const closeDropdown = () => {
        dropdownEl.hidden = true;
        dropdownEl.replaceChildren();
        currentItems = [];
        activeIdx = -1;
        inputEl.setAttribute('aria-expanded', 'false');
      };

      const appendHighlightedText = (parent, text, query) => {
        if (!query) {
          parent.textContent = text;
          return;
        }
        const idx = text.toLowerCase().indexOf(query.toLowerCase());
        if (idx < 0) {
          parent.textContent = text;
          return;
        }
        if (idx > 0) parent.appendChild(document.createTextNode(text.slice(0, idx)));
        const mark = document.createElement('mark');
        mark.textContent = text.slice(idx, idx + query.length);
        parent.appendChild(mark);
        const rest = text.slice(idx + query.length);
        if (rest) parent.appendChild(document.createTextNode(rest));
      };

      const setActiveIndex = nextIdx => {
        activeIdx = nextIdx;
        const opts = dropdownEl.querySelectorAll('.ao3-tag-option');
        opts.forEach((opt, i) => {
          opt.classList.toggle('is-active', i === activeIdx);
          opt.setAttribute('aria-selected', i === activeIdx ? 'true' : 'false');
        });
      };

      const renderDropdown = (items, query) => {
        currentItems = Array.isArray(items) ? items : [];
        activeIdx = -1;
        dropdownEl.replaceChildren();
        if (!currentItems.length) {
          if (query) {
            const emptyLi = document.createElement('li');
            emptyLi.className = 'ao3-tag-empty';
            emptyLi.textContent = `无已存匹配，按回车可直接添加 “${query}”`;
            dropdownEl.appendChild(emptyLi);
            dropdownEl.hidden = false;
            inputEl.setAttribute('aria-expanded', 'true');
          } else {
            closeDropdown();
          }
          return;
        }
        currentItems.forEach((item, idx) => {
          const li = document.createElement('li');
          li.className = 'ao3-tag-option';
          li.setAttribute('role', 'option');
          li.setAttribute('aria-selected', 'false');

          const nameSpan = document.createElement('span');
          nameSpan.className = 'ao3-tag-name';
          appendHighlightedText(nameSpan, String(item.tag || ''), query);

          const metaSpan = document.createElement('span');
          metaSpan.className = 'ao3-tag-meta';
          if (item.group) {
            const grp = document.createElement('span');
            grp.className = 'ao3-tag-group';
            grp.textContent = String(item.group);
            metaSpan.appendChild(grp);
          }
          const cnt = document.createElement('span');
          cnt.className = 'ao3-tag-count';
          cnt.textContent = `(${Number(item.count || 0)})`;
          metaSpan.appendChild(cnt);

          li.append(nameSpan, metaSpan);
          li.addEventListener('mouseenter', () => setActiveIndex(idx));
          li.addEventListener('mousedown', event => {
            event.preventDefault();
            addTag(item.tag);
            inputEl.value = '';
            fetchSuggestions('');
            inputEl.focus();
          });
          dropdownEl.appendChild(li);
        });
        dropdownEl.hidden = false;
        inputEl.setAttribute('aria-expanded', 'true');
      };

      const fetchSuggestions = async query => {
        const mySeq = ++reqSeq;
        const url = `/api/tags/suggest?q=${encodeURIComponent(query)}&exclude=${encodeURIComponent(selected.join(','))}&limit=20`;
        try {
          const res = await fetch(url, { headers: { 'X-Requested-With': 'fetch' } });
          if (!res.ok || mySeq !== reqSeq) return;
          const data = await res.json();
          if (mySeq !== reqSeq) return;
          if (document.activeElement === inputEl) {
            renderDropdown(data.items || [], query);
          }
        } catch (_err) {
          // Keep UI functional even if network request aborts.
        }
      };

      const scheduleFetch = query => {
        window.clearTimeout(timerId);
        timerId = window.setTimeout(() => fetchSuggestions(query), 120);
      };

      const commitRawInput = () => {
        const parts = splitTags(inputEl.value);
        let added = false;
        for (const p of parts) {
          if (addTag(p)) added = true;
        }
        if (added) inputEl.value = '';
        return added;
      };
      pickerCommitHooks.push(commitRawInput);

      inputEl.addEventListener('focus', () => {
        fetchSuggestions(inputEl.value.trim());
      });

      inputEl.addEventListener('input', () => {
        const raw = inputEl.value;
        if (raw.includes(',') || raw.includes('，')) {
          const chunks = raw.split(/[,，]/);
          const tail = chunks.pop() || '';
          for (const ch of chunks) addTag(ch);
          inputEl.value = tail.trimStart();
        }
        scheduleFetch(inputEl.value.trim());
      });

      inputEl.addEventListener('keydown', event => {
        if (event.key === 'ArrowDown' && !dropdownEl.hidden && currentItems.length) {
          event.preventDefault();
          setActiveIndex((activeIdx + 1) % currentItems.length);
          return;
        }
        if (event.key === 'ArrowUp' && !dropdownEl.hidden && currentItems.length) {
          event.preventDefault();
          setActiveIndex(activeIdx <= 0 ? currentItems.length - 1 : activeIdx - 1);
          return;
        }
        if (event.key === 'Enter') {
          if (activeIdx >= 0 && currentItems[activeIdx]) {
            event.preventDefault();
            addTag(currentItems[activeIdx].tag);
            inputEl.value = '';
            fetchSuggestions('');
            return;
          }
          if (inputEl.value.trim()) {
            event.preventDefault();
            commitRawInput();
            fetchSuggestions('');
          }
          return;
        }
        if (event.key === 'Backspace' && !inputEl.value && selected.length) {
          selected.pop();
          syncHidden();
          renderChips();
          if (!dropdownEl.hidden) fetchSuggestions('');
          return;
        }
        if (event.key === 'Escape' && !dropdownEl.hidden) {
          event.preventDefault();
          event.stopPropagation();
          closeDropdown();
        }
      });

      inputEl.addEventListener('blur', () => {
        window.setTimeout(() => {
          if (!picker.contains(document.activeElement)) closeDropdown();
        }, 120);
      });

      renderChips();
      syncHidden();
    }

    document.addEventListener('click', event => {
      for (const picker of tagPickers) {
        if (!picker.contains(event.target)) {
          const dd = picker.querySelector('.ao3-tag-dropdown');
          const inp = picker.querySelector('.ao3-tag-input');
          if (dd) dd.hidden = true;
          if (inp) inp.setAttribute('aria-expanded', 'false');
        }
      }
    });

    const ao3Form = document.querySelector('#ao3-filter-form');
    if (ao3Form) {
      ao3Form.addEventListener('submit', () => {
        for (const commitFn of pickerCommitHooks) commitFn();
      });
    }
  }

  // Log console level filtering.
  const logPreEl = document.querySelector('#backup-log');
  const logBtns = Array.from(document.querySelectorAll('.log-level-btn'));
  if (logPreEl && logBtns.length) {
    logPreEl.dataset.rawLog = logPreEl.textContent || '';
    let activeLogLevel = 'ALL';
    const applyLogFilter = () => {
      const raw = logPreEl.dataset.rawLog ?? logPreEl.textContent ?? '';
      if (activeLogLevel === 'ALL') {
        logPreEl.textContent = raw;
        return;
      }
      const lines = raw.split(/\r?\n/);
      const filtered = lines.filter(line => {
        if (activeLogLevel === 'WARNING') return line.includes('WARNING') || line.includes('WARN');
        return line.includes(activeLogLevel);
      });
      logPreEl.textContent = filtered.length ? filtered.join('\n') : `（暂无 ${activeLogLevel} 级别日志）`;
    };
    for (const btn of logBtns) {
      btn.addEventListener('click', () => {
        activeLogLevel = btn.dataset.logLevel || 'ALL';
        for (const b of logBtns) b.classList.toggle('is-active', b === btn);
        applyLogFilter();
      });
    }
    logPreEl.addEventListener('ao3:log-updated', applyLogFilter);
  }

  // Simplified 7-field multi-profile AI translation settings manager.
  const aiRoot = document.querySelector('#ai-settings-root');
  if (aiRoot) {
    const proofVal = aiRoot.dataset.proof || '';
    const defaultPrompt = aiRoot.dataset.aiDefaultPrompt || '';
    let state = JSON.parse(aiRoot.dataset.aiConfig || '{}');
    if (!Array.isArray(state.profiles)) state.profiles = [];
    if (!state.profiles.length) {
      state.profiles.push({
        id: 'default_openai',
        name: '默认配置',
        protocol: 'openai_compatible',
        base_url: 'https://api.openai.com/v1',
        has_api_key: false,
        model: 'gpt-4o-mini',
        thinking_level: 'off',
        system_prompt: '',
      });
      state.active_profile_id = 'default_openai';
    }
    let editingId = state.active_profile_id || state.profiles[0].id;
    const rawKeys = {};
    const clearKeys = {};
    let fetchedModels = [];
    let modelIdx = -1;

    const $ = id => document.getElementById(id);
    const listEl = $('ai-profiles-list');
    const feedbackEl = $('ai-settings-feedback');
    const clearKeyBtn = $('ai-prof-clear-key-btn');
    const modelInput = $('ai-prof-model');
    const modelDropdown = $('ai-model-dropdown');

    const defaultBaseUrls = {
      openai_compatible: 'https://api.openai.com/v1',
      anthropic: 'https://api.anthropic.com',
      gemini: 'https://generativelanguage.googleapis.com',
    };

    const showFeedback = (msg, tone = 'is-info') => {
      if (!feedbackEl) return;
      feedbackEl.hidden = !msg;
      feedbackEl.textContent = msg || '';
      feedbackEl.className = `notice ${tone}`;
    };

    const currentProfile = () => state.profiles.find(p => p.id === editingId) || state.profiles[0];

    const syncClearKeyUi = p => {
      if (!clearKeyBtn) return;
      clearKeyBtn.hidden = !p.has_api_key;
      const marked = Boolean(clearKeys[p.id]);
      clearKeyBtn.classList.toggle('is-active', marked);
      clearKeyBtn.setAttribute('aria-pressed', marked ? 'true' : 'false');
      if (marked) {
        $('ai-prof-key-hint').textContent = '已标记清除该配置保存的 API Key（保存配置后生效）。';
      } else if (p.has_api_key) {
        $('ai-prof-key-hint').textContent = '已加密保存 API Key（留空沿用原密钥，输入新值则覆盖）。';
      } else {
        $('ai-prof-key-hint').textContent = '未设置密钥（输入后将在服务端加密存储）。';
      }
    };

    const saveEditorToMemory = () => {
      const p = currentProfile();
      if (!p) return;
      p.name = ($('ai-prof-name').value || '').trim() || '未命名配置';
      p.protocol = $('ai-prof-protocol').value || 'openai_compatible';
      p.base_url = ($('ai-prof-url').value || '').trim();
      p.model = ($('ai-prof-model').value || '').trim();
      p.thinking_level = $('ai-prof-thinking').value || 'off';
      p.system_prompt = $('ai-prof-prompt').value || '';
      const keyVal = ($('ai-prof-apikey').value || '').trim();
      if (keyVal) rawKeys[p.id] = keyVal;
      else delete rawKeys[p.id];
    };

    const loadEditorFromProfile = () => {
      const p = currentProfile();
      if (!p) return;
      $('ai-prof-name').value = p.name || '';
      $('ai-prof-protocol').value = p.protocol || 'openai_compatible';
      $('ai-prof-url').value = p.base_url || '';
      $('ai-prof-model').value = p.model || '';
      $('ai-prof-thinking').value = p.thinking_level || 'off';
      $('ai-prof-prompt').value = p.system_prompt || '';
      $('ai-prof-apikey').value = rawKeys[p.id] || '';
      syncClearKeyUi(p);
    };

    const renderProfiles = () => {
      listEl.replaceChildren();
      for (const p of state.profiles) {
        const chip = document.createElement('div');
        chip.className = 'ai-prof-item' + (p.id === editingId ? ' is-editing' : '');
        chip.setAttribute('role', 'option');
        chip.setAttribute('tabindex', '0');
        chip.setAttribute('aria-selected', p.id === editingId ? 'true' : 'false');

        const title = document.createElement('span');
        title.textContent = p.name || '未命名';
        chip.appendChild(title);

        if (p.id === state.active_profile_id) {
          const badge = document.createElement('span');
          badge.className = 'ai-prof-badge';
          badge.textContent = '生效中';
          chip.appendChild(badge);
        } else {
          const useBtn = document.createElement('button');
          useBtn.type = 'button';
          useBtn.className = 'ai-prof-use';
          useBtn.textContent = '启用';
          useBtn.addEventListener('click', ev => {
            ev.stopPropagation();
            saveEditorToMemory();
            state.active_profile_id = p.id;
            editingId = p.id;
            renderProfiles();
            loadEditorFromProfile();
          });
          chip.appendChild(useBtn);
        }

        const selectChip = () => {
          saveEditorToMemory();
          editingId = p.id;
          fetchedModels = [];
          closeModelDropdown();
          renderProfiles();
          loadEditorFromProfile();
        };
        chip.addEventListener('click', selectChip);
        chip.addEventListener('keydown', ev => {
          if (ev.key === 'Enter' || ev.key === ' ') {
            ev.preventDefault();
            selectChip();
          }
        });
        listEl.appendChild(chip);
      }
    };

    const closeModelDropdown = () => {
      if (!modelDropdown) return;
      modelDropdown.hidden = true;
      modelDropdown.replaceChildren();
      modelIdx = -1;
      if (modelInput) modelInput.setAttribute('aria-expanded', 'false');
    };

    const renderModelDropdown = () => {
      if (!modelDropdown || !modelInput) return;
      const q = modelInput.value.trim().toLowerCase();
      const items = fetchedModels.filter(m => !q || m.toLowerCase().includes(q));
      modelDropdown.replaceChildren();
      modelIdx = -1;
      if (!items.length) {
        closeModelDropdown();
        return;
      }
      items.slice(0, 60).forEach((m, idx) => {
        const li = document.createElement('li');
        li.className = 'ai-model-option';
        li.setAttribute('role', 'option');
        li.setAttribute('aria-selected', m === modelInput.value ? 'true' : 'false');
        li.textContent = m;
        li.addEventListener('mouseenter', () => {
          modelIdx = idx;
          modelDropdown.querySelectorAll('.ai-model-option').forEach((el, i) => {
            el.classList.toggle('is-active', i === modelIdx);
          });
        });
        li.addEventListener('mousedown', ev => {
          ev.preventDefault();
          modelInput.value = m;
          closeModelDropdown();
        });
        modelDropdown.appendChild(li);
      });
      modelDropdown.hidden = false;
      modelInput.setAttribute('aria-expanded', 'true');
    };

    if (modelInput && modelDropdown) {
      modelInput.addEventListener('focus', () => {
        if (fetchedModels.length) renderModelDropdown();
      });
      modelInput.addEventListener('input', () => {
        if (fetchedModels.length) renderModelDropdown();
      });
      modelInput.addEventListener('keydown', ev => {
        const opts = Array.from(modelDropdown.querySelectorAll('.ai-model-option'));
        if (ev.key === 'ArrowDown' && !modelDropdown.hidden && opts.length) {
          ev.preventDefault();
          modelIdx = (modelIdx + 1) % opts.length;
          opts.forEach((el, i) => el.classList.toggle('is-active', i === modelIdx));
          opts[modelIdx].scrollIntoView({ block: 'nearest' });
        } else if (ev.key === 'ArrowUp' && !modelDropdown.hidden && opts.length) {
          ev.preventDefault();
          modelIdx = modelIdx <= 0 ? opts.length - 1 : modelIdx - 1;
          opts.forEach((el, i) => el.classList.toggle('is-active', i === modelIdx));
          opts[modelIdx].scrollIntoView({ block: 'nearest' });
        } else if (ev.key === 'Enter' && !modelDropdown.hidden && modelIdx >= 0 && opts[modelIdx]) {
          ev.preventDefault();
          modelInput.value = opts[modelIdx].textContent || '';
          closeModelDropdown();
        } else if (ev.key === 'Escape' && !modelDropdown.hidden) {
          ev.preventDefault();
          closeModelDropdown();
        }
      });
      modelInput.addEventListener('blur', () => {
        window.setTimeout(() => closeModelDropdown(), 120);
      });
    }

    $('ai-prof-protocol').addEventListener('change', () => {
      const nextProto = $('ai-prof-protocol').value;
      const curUrl = $('ai-prof-url').value.trim();
      if (!curUrl || Object.values(defaultBaseUrls).includes(curUrl)) {
        $('ai-prof-url').value = defaultBaseUrls[nextProto] || '';
      }
      saveEditorToMemory();
    });

    if (clearKeyBtn) {
      clearKeyBtn.addEventListener('click', () => {
        const p = currentProfile();
        if (!p) return;
        clearKeys[p.id] = !clearKeys[p.id];
        if (clearKeys[p.id]) {
          delete rawKeys[p.id];
          $('ai-prof-apikey').value = '';
        }
        syncClearKeyUi(p);
      });
    }

    const newId = () => 'p_' + Math.random().toString(36).slice(2, 10);

    $('ai-prof-add').addEventListener('click', () => {
      saveEditorToMemory();
      const id = newId();
      state.profiles.push({
        id,
        name: `配置 ${state.profiles.length + 1}`,
        protocol: 'openai_compatible',
        base_url: 'https://api.openai.com/v1',
        has_api_key: false,
        model: '',
        thinking_level: 'off',
        system_prompt: '',
      });
      editingId = id;
      fetchedModels = [];
      closeModelDropdown();
      renderProfiles();
      loadEditorFromProfile();
    });

    $('ai-prof-clone').addEventListener('click', () => {
      saveEditorToMemory();
      const cur = currentProfile();
      if (!cur) return;
      const id = newId();
      state.profiles.push({ ...cur, id, name: `${cur.name} 副本`, has_api_key: false });
      editingId = id;
      renderProfiles();
      loadEditorFromProfile();
    });

    $('ai-prof-del').addEventListener('click', () => {
      if (state.profiles.length <= 1) {
        showFeedback('至少需保留一套服务商配置。', 'is-warn');
        return;
      }
      state.profiles = state.profiles.filter(p => p.id !== editingId);
      delete rawKeys[editingId];
      delete clearKeys[editingId];
      editingId = state.profiles[0].id;
      if (!state.profiles.some(p => p.id === state.active_profile_id)) {
        state.active_profile_id = editingId;
      }
      renderProfiles();
      loadEditorFromProfile();
    });

    $('ai-reset-prompt-btn').addEventListener('click', () => {
      $('ai-prof-prompt').value = defaultPrompt;
    });

    const buildProfilePayload = p => ({
      ...p,
      raw_api_key: rawKeys[p.id] || '',
      clear_api_key: Boolean(clearKeys[p.id]),
    });

    $('ai-fetch-models-btn').addEventListener('click', async () => {
      saveEditorToMemory();
      const btn = $('ai-fetch-models-btn');
      btn.disabled = true;
      btn.classList.add('is-loading');
      showFeedback('正在拉取可用模型列表…', 'is-info');
      try {
        const res = await fetch('/api/ai/models', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'fetch' },
          body: JSON.stringify({ proof: proofVal, profile: buildProfilePayload(currentProfile()) }),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || '拉取模型失败');
        fetchedModels = Array.isArray(data.models) ? data.models : [];
        if (modelInput) modelInput.focus();
        renderModelDropdown();
        showFeedback(`已获取 ${fetchedModels.length} 个模型，点击下方列表即可选择。`, 'is-ok');
      } catch (err) {
        showFeedback(`拉取模型失败：${err.message}`, 'is-error');
      } finally {
        btn.disabled = false;
        btn.classList.remove('is-loading');
      }
    });

    $('ai-test-btn').addEventListener('click', async () => {
      saveEditorToMemory();
      const btn = $('ai-test-btn');
      btn.disabled = true;
      showFeedback('正在测试连接与模型响应…', 'is-info');
      try {
        const res = await fetch('/api/ai/test', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'fetch' },
          body: JSON.stringify({ proof: proofVal, profile: buildProfilePayload(currentProfile()) }),
        });
        const data = await res.json();
        if (!data.ok) throw new Error(data.error || '测试失败');
        showFeedback(`连接成功（耗时 ${data.latency_ms} ms）：${data.reply || 'OK'}`, 'is-ok');
      } catch (err) {
        showFeedback(`连接测试失败：${err.message}`, 'is-error');
      } finally {
        btn.disabled = false;
      }
    });

    $('ai-save-btn').addEventListener('click', async () => {
      saveEditorToMemory();
      const btn = $('ai-save-btn');
      btn.disabled = true;
      showFeedback('正在保存配置…', 'is-info');
      const modeRadio = aiRoot.querySelector('input[name="ai_mode"]:checked');
      const payload = {
        proof: proofVal,
        enabled: $('ai-enabled').checked,
        mode: modeRadio ? modeRadio.value : 'on_demand',
        target_lang: ($('ai-target-lang').value || '简体中文').trim(),
        active_profile_id: state.active_profile_id,
        profiles: state.profiles.map(buildProfilePayload),
      };
      try {
        const res = await fetch('/api/ai/settings', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'fetch' },
          body: JSON.stringify(payload),
        });
        const data = await res.json();
        if (!res.ok || !data.ok) throw new Error(data.error || '保存失败');
        state = data.settings;
        for (const k of Object.keys(rawKeys)) delete rawKeys[k];
        for (const k of Object.keys(clearKeys)) delete clearKeys[k];
        if (!state.profiles.some(p => p.id === editingId) && state.profiles.length) {
          editingId = state.profiles[0].id;
        }
        renderProfiles();
        loadEditorFromProfile();
        showFeedback('AI 翻译配置已保存。', 'is-ok');
      } catch (err) {
        showFeedback(`保存失败：${err.message}`, 'is-error');
      } finally {
        btn.disabled = false;
      }
    });

    renderProfiles();
    loadEditorFromProfile();
  }

  // Reader AI translation controller.
  const trBar = document.querySelector('#ai-translate-bar');
  const articleRoot = document.querySelector('#reader-article-root');
  if (trBar && articleRoot) {
    const wid = trBar.dataset.wid;
    const vid = trBar.dataset.vid;
    const proofVal = trBar.dataset.proof || '';
    const totalChapters = parseInt(trBar.dataset.totalChapters || '1', 10) || 1;
    let aiMode = trBar.dataset.mode || 'on_demand';
    let targetLang = trBar.dataset.targetLang || '简体中文';
    let providerInfo = '';
    let hasUnsaved = false;
    let currentView = 'original';
    let abortCtrl = null;
    let translationState = { meta: {}, chapters: {} };

    const statusEl = document.querySelector('#ai-tr-status');
    const progressEl = document.querySelector('#ai-tr-progress');
    const chBtn = document.querySelector('#ai-tr-chapter-btn');
    const allBtn = document.querySelector('#ai-tr-all-btn');
    const stopBtn = document.querySelector('#ai-tr-stop-btn');
    const saveBtn = document.querySelector('#ai-tr-save-btn');
    const delBtn = document.querySelector('#ai-tr-delete-btn');
    const exportsEl = document.querySelector('#ai-tr-exports');
    const glossaryEl = document.querySelector('#ai-tr-glossary');
    const viewBtns = Array.from(trBar.querySelectorAll('[data-tr-view]'));

    const setView = mode => {
      currentView = mode;
      articleRoot.dataset.trView = mode;
      for (const b of viewBtns) b.classList.toggle('is-active', b.dataset.trView === mode);
    };
    for (const b of viewBtns) {
      b.addEventListener('click', () => setView(b.dataset.trView || 'original'));
    }

    const applyBlockTranslation = (tkey, translatedText) => {
      if (!translatedText) return;
      const el = articleRoot.querySelector(`[data-tkey="${tkey}"]`);
      if (!el) return;
      let origSpan = el.querySelector(':scope > .tr-orig');
      let trSpan = el.querySelector(':scope > .tr-text');
      if (!origSpan) {
        origSpan = document.createElement('span');
        origSpan.className = 'tr-orig';
        while (el.firstChild) origSpan.appendChild(el.firstChild);
        el.appendChild(origSpan);
      }
      if (!trSpan) {
        trSpan = document.createElement('span');
        trSpan.className = 'tr-text';
        el.appendChild(trSpan);
      }
      trSpan.textContent = translatedText;
      el.classList.add('tr-has-translation');
    };

    const clearAllRenderedTranslations = () => {
      for (const el of articleRoot.querySelectorAll('.tr-has-translation')) {
        el.classList.remove('tr-has-translation');
        const trSpan = el.querySelector(':scope > .tr-text');
        if (trSpan) trSpan.textContent = '';
      }
    };

    const renderTranslationState = () => {
      const meta = translationState.meta || {};
      if (meta.title) applyBlockTranslation('meta.title', meta.title);
      for (const sec of ['summary', 'start_notes', 'end_notes']) {
        const list = meta[sec] || [];
        list.forEach((txt, idx) => applyBlockTranslation(`meta.${sec}.${idx}`, txt));
      }
      const chs = translationState.chapters || {};
      for (const [idxStr, ch] of Object.entries(chs)) {
        if (!ch) continue;
        if (ch.title) applyBlockTranslation(`ch.${idxStr}.title`, ch.title);
        for (const sec of ['summary', 'start_notes', 'body', 'end_notes']) {
          const arr = ch[sec] || [];
          arr.forEach((txt, bIdx) => applyBlockTranslation(`ch.${idxStr}.${sec}.${bIdx}`, txt));
        }
      }
    };

    const syncButtons = (busy = false) => {
      if (chBtn) chBtn.disabled = busy;
      if (allBtn) allBtn.disabled = busy;
      if (stopBtn) stopBtn.hidden = !busy;
      if (saveBtn) saveBtn.hidden = busy || !(hasUnsaved && aiMode === 'on_demand');
    };

    const detectCurrentChapterIndex = () => {
      if (chapterEls.length <= 1) return 0;
      let active = 0;
      for (let i = 0; i < chapterEls.length; i += 1) {
        if (chapterEls[i].getBoundingClientRect().top <= 180) active = i;
        else break;
      }
      return active;
    };

    const translateChapterReq = async (chIdx, prevContext, includeFront, signal) => {
      const res = await fetch('/api/translate/chapter', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'fetch' },
        signal,
        body: JSON.stringify({
          proof: proofVal,
          wid,
          vid,
          chapter_index: chIdx,
          include_front_matter: includeFront,
          prev_context: prevContext,
          glossary_notes: glossaryEl ? glossaryEl.value : '',
        }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) throw new Error(data.error || `翻译请求失败 (${res.status})`);
      if (data.meta && Object.keys(data.meta).length) {
        translationState.meta = { ...(translationState.meta || {}), ...data.meta };
      }
      translationState.chapters[String(chIdx)] = data.chapter;
      if (data.provider_info) providerInfo = data.provider_info;
      if (data.target_lang) targetLang = data.target_lang;
      renderTranslationState();
      if (data.persisted) {
        hasUnsaved = false;
        if (delBtn) delBtn.hidden = false;
        if (exportsEl) exportsEl.hidden = false;
        if (statusEl) statusEl.textContent = `已存库（${targetLang}）`;
      } else {
        hasUnsaved = true;
        if (statusEl) statusEl.textContent = `临时译文（${targetLang} · 未保存）`;
      }
      if (currentView === 'original') setView('bilingual');
      return data.tail_context || [];
    };

    const runTranslation = async indices => {
      if (abortCtrl) abortCtrl.abort();
      abortCtrl = new AbortController();
      syncButtons(true);
      if (progressEl) {
        progressEl.hidden = false;
        progressEl.textContent = '准备开始 AI 翻译…';
      }
      let prevCtx = [];
      try {
        for (let i = 0; i < indices.length; i += 1) {
          const chIdx = indices[i];
          if (progressEl) {
            progressEl.textContent = `正在翻译第 ${chIdx + 1} / ${totalChapters} 章…`;
          }
          const needFront = i === 0 && !Object.keys(translationState.meta || {}).length;
          prevCtx = await translateChapterReq(chIdx, prevCtx, needFront, abortCtrl.signal);
        }
        if (progressEl) progressEl.textContent = '翻译完成。';
      } catch (err) {
        if (err.name === 'AbortError') {
          if (progressEl) progressEl.textContent = '已停止翻译。';
        } else if (progressEl) {
          progressEl.textContent = `翻译中断：${err.message}`;
        }
      } finally {
        abortCtrl = null;
        syncButtons(false);
      }
    };

    if (chBtn) {
      chBtn.addEventListener('click', () => runTranslation([detectCurrentChapterIndex()]));
    }
    if (allBtn) {
      allBtn.addEventListener('click', () => {
        const all = Array.from({ length: totalChapters }, (_, i) => i);
        runTranslation(all);
      });
    }
    if (stopBtn) {
      stopBtn.addEventListener('click', () => {
        if (abortCtrl) abortCtrl.abort();
      });
    }
    if (saveBtn) {
      saveBtn.addEventListener('click', async () => {
        saveBtn.disabled = true;
        try {
          const res = await fetch('/api/translate/save', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'fetch' },
            body: JSON.stringify({
              proof: proofVal,
              wid,
              vid,
              target_lang: targetLang,
              provider_info: providerInfo,
              body: translationState,
            }),
          });
          const data = await res.json();
          if (!res.ok || !data.ok) throw new Error(data.error || '保存失败');
          hasUnsaved = false;
          if (delBtn) delBtn.hidden = false;
          if (exportsEl) exportsEl.hidden = false;
          if (statusEl) statusEl.textContent = `本地译文已保存（${targetLang}）`;
          if (progressEl) {
            progressEl.hidden = false;
            progressEl.textContent = '译文已持久化保存到本地归档。';
          }
        } catch (err) {
          if (progressEl) {
            progressEl.hidden = false;
            progressEl.textContent = `保存译文失败：${err.message}`;
          }
        } finally {
          saveBtn.disabled = false;
          syncButtons(false);
        }
      });
    }
    if (delBtn) {
      delBtn.addEventListener('click', async () => {
        delBtn.disabled = true;
        try {
          const res = await fetch('/api/translate/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'fetch' },
            body: JSON.stringify({ proof: proofVal, wid, vid, target_lang: targetLang }),
          });
          const data = await res.json();
          if (!res.ok || !data.ok) throw new Error(data.error || '清除失败');
          translationState = { meta: {}, chapters: {} };
          hasUnsaved = false;
          clearAllRenderedTranslations();
          setView('original');
          delBtn.hidden = true;
          if (exportsEl) exportsEl.hidden = true;
          if (statusEl) statusEl.textContent = '已清除本地译文';
        } catch (err) {
          if (progressEl) {
            progressEl.hidden = false;
            progressEl.textContent = `清除译文失败：${err.message}`;
          }
        } finally {
          delBtn.disabled = false;
          syncButtons(false);
        }
      });
    }

    // Load saved translation (if any) on page open.
    fetch(`/api/translate/work/${wid}/${vid}`, { headers: { 'X-Requested-With': 'fetch' } })
      .then(r => (r.ok ? r.json() : null))
      .then(data => {
        if (!data) return;
        if (data.settings) {
          aiMode = data.settings.mode || aiMode;
          targetLang = data.settings.target_lang || targetLang;
        }
        if (data.translation && data.translation.body) {
          translationState = {
            meta: data.translation.body.meta || {},
            chapters: data.translation.body.chapters || {},
          };
          providerInfo = data.translation.provider_info || '';
          targetLang = data.translation.target_lang || targetLang;
          renderTranslationState();
          if (delBtn) delBtn.hidden = false;
          if (exportsEl) exportsEl.hidden = false;
          setView('bilingual');
        }
      })
      .catch(() => {});
  }
});
