/**
 * dsh-see-now-more — **Client 半侧**：标题栏左上角的一个入口。
 *
 * 点一下 POST 到 Host 半侧的路由（`src/open-window.js`），悬浮窗没起就拉起、
 * 被藏了就显示出来。这样用户不必先让模型调一次 `see_now` 才能看到窗。
 *
 * 不 import 任何 Harness Client 包：按钮是普通 React + 主题 token，
 * 万一 token 改名，最坏结果是样式退化，而不是整块崩掉。
 */

window.__ModuleLoader__.load({
  id: 'dsh-see-now-more',
  factory(require) {
    const React = require('react');
    const h = React.createElement;

    /** 字典命名空间；同一个名字要传给 Slot 注册的 `locale`。 */
    const NS = 'see-now-more';
    const SLOT = 'conversation.header.leading';
    /** 设置页的 Slot 名（和上游 see-now / storyboard 同一个位置，id 不同）。 */
    const SETTINGS_SLOT = 'settings.section';

    /**
     * 两条 Host 路由（和 `src/open-window.js` 的 `OPEN_PATH` / `CURRENT_PATH` 一致）。
     * Client 半侧是独立加载的，不能 import 那边，改路径要两边一起改。
     */
    const OPEN_ROUTE = 'dsh-see-now-window/open';
    const CURRENT_ROUTE = 'dsh-see-now-window/current';

    /**
     * 只读状态 / 档位写回（和 `src/settings-api.mjs` 的 `STATUS_PATH` / `CONFIG_PATH` 一致）。
     * 2026-12-06：第一版只读；同日下午放开两组能说成人话的档位。
     */
    const STATUS_ROUTE = 'api/see-now-more/status';
    const CONFIG_ROUTE = 'api/see-now-more/config';

    /** 渲染层持久化「主窗当前会话」用的键（DSH 的 workspace 服务写的）。 */
    const CURRENT_KEY = 'dsh.sessions.current';

    /** 和 Host / 窗口同一口径的会话 ID 形状。 */
    const SESSION_ID = /^session-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

    const DICT = {
      en: {
        'action.open': 'Open the see-now floating window',
        'hint.idle': 'Open the see-now floating window',
        'state.opening': 'Opening the see-now window…',
        'state.opened': 'see-now window is up',
        'state.bound': 'see-now window is up and bound to this session',
        'state.already': 'see-now window was already up — brought it forward',
        'state.bound-already': 'see-now window was already up — rebound to this session',
        'state.failed': 'Could not open the see-now window',
        'label.error': 'failed',
        'settings.title': 'See Now More',
        'settings.status': 'Status',
        'settings.version': 'Version',
        'settings.config': 'Config',
        'settings.configMissing': 'not created yet',
        'settings.window': 'Window',
        'settings.deps': 'Dependencies',
        'settings.trust': 'Trust',
        'settings.trustPeer': 'core',
        'settings.trustLegacy': 'fallback fence',
        'settings.trustUnknown': 'unknown',
        'settings.windowAlive': 'running',
        'settings.windowHidden': 'running (hidden)',
        'settings.windowGone': 'process is gone',
        'settings.windowNever': 'not opened yet',
        'settings.windowUnknown': 'unknown',
        'settings.windowDisabled': 'disabled by env',
        'settings.inWindow': 'More settings',
        'settings.inWindowHint': 'These live in the floating window → “本插件设置”:',
        'settings.section': 'Settings',
        'settings.save': 'Save',
        'settings.saving': 'Saving…',
        'settings.saved': 'Saved',
        'settings.saveFailed': 'Could not save',
        'settings.noChanges': 'Nothing changed',
        'settings.custom': 'custom',
        'settings.restartHint': 'Items marked “restart” take effect after restarting DSH.',
        'settings.advanced': 'Wake count, stop lines, image offload and listening details stay in see-now.json — restart DSH after editing.',
        'settings.open': 'Open window',
        'settings.opening': 'Opening…',
        'settings.opened': 'Opened',
        'settings.openFailed': 'Could not open',
        'settings.loading': 'Reading…',
        'settings.loadFailed': 'Could not read status',
        'settings.reload': 'Reload',
      },
      zh: {
        'action.open': '打开 see-now 悬浮窗',
        'hint.idle': '打开 see-now 悬浮窗',
        'state.opening': '正在打开 see-now 悬浮窗…',
        'state.opened': 'see-now 悬浮窗已打开',
        'state.bound': '悬浮窗已打开，已关联到当前会话',
        'state.already': '悬浮窗本来就在，已显示出来',
        'state.bound-already': '悬浮窗本来就在，已换绑到当前会话',
        'state.failed': '没能打开 see-now 悬浮窗',
        'label.error': '失败',
        'settings.title': 'See Now More',
        'settings.status': '状态',
        'settings.version': '版本',
        'settings.config': '配置',
        'settings.configMissing': '还没写过',
        'settings.window': '悬浮窗',
        'settings.deps': '依赖',
        'settings.trust': '信任',
        'settings.trustPeer': '内核',
        'settings.trustLegacy': '兜底栅栏',
        'settings.trustUnknown': '未知',
        'settings.windowAlive': '运行中',
        'settings.windowHidden': '运行中（已隐藏）',
        'settings.windowGone': '进程不在了',
        'settings.windowNever': '没开过',
        'settings.windowUnknown': '未知',
        'settings.windowDisabled': '被环境变量关掉',
        'settings.inWindow': '更多设置选项',
        'settings.inWindowHint': '这些项在悬浮窗 →【本插件设置】里改：',
        'settings.section': '设置',
        'settings.save': '保存',
        'settings.saving': '保存中…',
        'settings.saved': '已保存',
        'settings.saveFailed': '没保存成功',
        'settings.noChanges': '没有改动',
        'settings.custom': '自定义',
        'settings.restartHint': '标了「重启生效」的项，改完要重启 DSH。',
        'settings.advanced': '叫醒次数、收工线、图库省略这些参数不在这一页——它们仍写在 see-now.json，改完重启 DSH。',
        'settings.open': '打开悬浮窗',
        'settings.opening': '正在打开…',
        'settings.opened': '已打开',
        'settings.openFailed': '没打开',
        'settings.loading': '读取中…',
        'settings.loadFailed': '状态没读出来',
        'settings.reload': '重新读取',
      },
    };

    const CSS = `
.dsh-see-now-open{display:flex;align-items:center;gap:8px;margin:0 8px 0 0;min-width:0;-webkit-app-region:no-drag}
.dsh-see-now-open__btn{display:inline-flex;align-items:center;gap:6px;height:28px;padding:0 10px 0 8px;border:0;border-radius:8px;background:transparent;color:var(--dsw-alias-label-secondary);font:inherit;font-size:13px;line-height:1;letter-spacing:.01em;cursor:pointer;transition:background-color .12s ease,color .12s ease;max-width:100%}
.dsh-see-now-open__btn:hover{background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-primary)}
.dsh-see-now-open__btn:active{background:var(--dsw-alias-bg-layer-1)}
.dsh-see-now-open__btn:focus-visible{outline:2px solid var(--dsw-alias-brand-primary);outline-offset:1px}
.dsh-see-now-open__btn[disabled]{cursor:progress;color:var(--dsw-alias-state-idle-primary)}
.dsh-see-now-open__btn[data-state=ok]{color:var(--dsw-alias-state-success-primary)}
.dsh-see-now-open__btn[data-state=error]{color:var(--dsw-alias-state-error-primary)}
.dsh-see-now-open__icon{flex:none;display:block}
.dsh-see-now-open__text{white-space:nowrap}
.dsh-see-now-open__note{min-width:0;max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px;color:var(--dsw-alias-label-secondary)}
.dsh-see-now-open__note[data-tone=error]{color:var(--dsw-alias-state-error-primary)}
.dsh-sn-set{display:flex;flex-direction:column;gap:14px;padding:2px 0 10px;font-size:13px;color:var(--dsw-alias-label-primary)}
.dsh-sn-set__title{font-size:15px;font-weight:640;letter-spacing:.01em}
.dsh-sn-set__card{display:flex;flex-direction:column;gap:12px;padding:14px 16px;border-radius:12px;border:1px solid var(--dsw-alias-border-l1);background:color-mix(in srgb,var(--dsw-alias-bg-layer-1) 55%,transparent)}
.dsh-sn-set__h{font-size:12px;font-weight:620;color:var(--dsw-alias-label-secondary)}
.dsh-sn-set__grid{display:grid;grid-template-columns:88px minmax(0,1fr);gap:6px 12px;font-size:12px;line-height:1.6}
.dsh-sn-set__k{color:var(--dsw-alias-label-secondary)}
.dsh-sn-set__v{color:var(--dsw-alias-label-primary);word-break:break-all}
.dsh-sn-set__ok{color:var(--dsw-alias-state-success-primary)}
.dsh-sn-set__bad{color:var(--dsw-alias-state-error-primary)}
.dsh-sn-set__note{font-size:11.5px;line-height:1.6;color:var(--dsw-alias-label-secondary)}
.dsh-sn-set__list{font-size:12px;line-height:1.9;color:var(--dsw-alias-label-primary)}
.dsh-sn-set__row{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.dsh-sn-set__link{border:0;background:none;color:var(--dsw-alias-label-secondary);font:inherit;font-size:12px;cursor:pointer;padding:0}
.dsh-sn-set__link:hover{color:var(--dsw-alias-label-primary)}
.dsh-sn-set__bundle{display:flex;flex-direction:column;gap:7px}
.dsh-sn-set__bundlehead{display:flex;flex-direction:column;gap:2px}
.dsh-sn-set__bundlelabel{font-size:12.5px;font-weight:620}
.dsh-sn-set__pills{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.dsh-sn-set__pill{height:26px;padding:0 13px;border-radius:13px;border:1px solid var(--dsw-alias-border-l1);background:transparent;color:var(--dsw-alias-label-primary);font:inherit;font-size:12px;cursor:pointer;transition:background-color .12s ease}
.dsh-sn-set__pill:hover:not(.is-on){background:var(--dsw-alias-bg-layer-2)}
.dsh-sn-set__pill.is-on{border-color:transparent;background:var(--dsw-alias-state-business-primary);color:#fff}
.dsh-sn-set__custom{font-size:11.5px;color:var(--dsw-alias-label-secondary)}
.dsh-sn-set__btn{height:30px;padding:0 14px;border-radius:8px;font:inherit;font-size:12px;font-weight:620;cursor:pointer;border:1px solid var(--dsw-alias-border-l1);background:color-mix(in srgb,var(--dsw-alias-bg-layer-2) 80%,transparent);color:var(--dsw-alias-label-primary)}
.dsh-sn-set__btn:hover:not(:disabled){background:var(--dsw-alias-bg-layer-3)}
.dsh-sn-set__btn:disabled{cursor:progress;opacity:.7}
.dsh-sn-set__btn.primary{border-color:transparent;color:#fff;background:var(--dsw-alias-state-business-primary)}
`;

    /** 窗格图标：一块带标题栏和圆点的面板，用 currentColor 画。 */
    function WindowIcon() {
      return h('svg', {
        className: 'dsh-see-now-open__icon',
        viewBox: '0 0 16 16', width: 15, height: 15,
        'aria-hidden': true, focusable: 'false',
        fill: 'none', stroke: 'currentColor', strokeWidth: 1.4, strokeLinejoin: 'round',
      },
        h('rect', { x: 1.8, y: 2.9, width: 12.4, height: 10.2, rx: 2 }),
        h('path', { d: 'M1.8 6.1h12.4', strokeLinecap: 'round' }),
        h('circle', { cx: 4.4, cy: 4.5, r: 0.75, fill: 'currentColor', stroke: 'none' }),
      );
    }

    function routeUrl(relative) {
      try { return new URL(relative, document.baseURI).pathname; } catch { return `/${relative}`; }
    }

    /**
     * 主窗当前选中的会话（全 ID）；没选中 / 读不到返回空串。
     *
     * **读渲染层的 `localStorage`，不读磁盘**：`setItem` 同步写进内存，Chromium 再异步
     * 落盘。悬浮窗那边直接扫 leveldb 会读到上一个会话（还可能在压缩后读不到键），
     * 这里读到的一定是眼前这一个。键和值的形状由 DSH 的 workspace 服务维护。
     */
    function currentSessionId() {
      try {
        const raw = window.localStorage.getItem(CURRENT_KEY);
        if (!raw) return '';
        const value = JSON.parse(raw);
        const sid = typeof value?.sessionId === 'string' ? value.sessionId.trim() : '';
        return SESSION_ID.test(sid) ? sid : '';
      } catch { return ''; }
    }

    /**
     * 把主窗当前会话推给 Host（每 2 秒看一眼，变了才发）。
     *
     * 为什么轮询而不是监听事件：同一个文档里的 `localStorage.setItem` 不触发 `storage`
     * 事件（那只在别的标签页之间发）。2 秒只是「切会话 → 开【关联变更】」这一拍的上限，
     * 代价是一个读字符串 + 值变了才发的一次本地 POST。
     */
    function startCurrentSessionReporter() {
      let last = null;
      const tick = async () => {
        const sid = currentSessionId();
        if (sid === last) return;
        try {
          const response = await fetch(routeUrl(CURRENT_ROUTE), {
            method: 'POST',
            headers: { 'content-type': 'application/json' },
            body: JSON.stringify(sid ? { sessionId: sid } : {}),
          });
          // 成功才记下；Host 路由还没挂好时下一拍继续试。
          if (response.ok) last = sid;
        } catch { /* Host 还没起来：下一拍再试 */ }
      };
      const timer = setInterval(tick, 2000);
      tick();
      return () => clearInterval(timer);
    }

    /** idle → busy → ok/error；成功的提示自己消失，失败的信息留着给人看。 */
    function SeeNowOpen({ t }) {
      const [state, setState] = React.useState('idle');
      const [note, setNote] = React.useState('');
      const clearTimer = React.useRef(null);

      React.useEffect(() => () => { if (clearTimer.current) clearTimeout(clearTimer.current); }, []);

      const open = React.useCallback(async () => {
        if (state === 'busy') return;
        if (clearTimer.current) { clearTimeout(clearTimer.current); clearTimer.current = null; }
        setState('busy');
        setNote(t('state.opening'));

        const controller = typeof AbortController === 'function' ? new AbortController() : null;
        const timer = setTimeout(() => { try { controller?.abort(); } catch { /* already settled */ } }, 60_000);
        try {
          const sid = currentSessionId();
          const response = await fetch(routeUrl(OPEN_ROUTE), {
            method: 'POST',
            headers: { 'content-type': 'application/json', accept: 'application/json' },
            // 带上当前会话：Host 会先把它写进 see-now.json 的 session 再开窗，
            // 已经开着的窗 ≤2 秒内自己换绑。
            body: JSON.stringify(sid ? { sessionId: sid } : {}),
            signal: controller ? controller.signal : undefined,
          });
          let body = null;
          try { body = await response.json(); } catch { body = null; }
          if (!response.ok || !body || body.ok !== true) {
            const message = body?.error || `HTTP ${response.status}`;
            setState('error');
            setNote(`${t('state.failed')}：${message}`);
            return;
          }
          setState('ok');
          const bound = body.bound === true;
          setNote(body.already
            ? (bound ? t('state.bound-already') : t('state.already'))
            : (bound ? t('state.bound') : t('state.opened')));
          clearTimer.current = setTimeout(() => { setState('idle'); setNote(''); }, 2600);
        } catch (e) {
          setState('error');
          setNote(`${t('state.failed')}：${String(e?.message ?? e)}`);
        } finally {
          clearTimeout(timer);
        }
      }, [state, t]);

      const label = t('action.open');
      return h(React.Fragment, null,
        h('style', { key: 'css' }, CSS),
        h('div', { className: 'dsh-see-now-open', key: 'wrap' },
          h('button', {
            type: 'button',
            className: 'dsh-see-now-open__btn',
            'data-state': state,
            'data-see-now-open': '',
            'aria-label': label,
            title: note || t('hint.idle'),
            disabled: state === 'busy',
            onClick: open,
          },
            h(WindowIcon),
            h('span', { className: 'dsh-see-now-open__text' }, 'see-now'),
          ),
          note
            ? h('span', {
              className: 'dsh-see-now-open__note',
              'data-tone': state === 'error' ? 'error' : 'normal',
              role: state === 'error' ? 'alert' : 'status',
              title: note,
            }, note)
            : null,
        ),
      );
    }

    /**
     * 设置页的「在悬浮窗里」清单：**只列窗卡上真有的项**。
     *
     * 和 `examples/floating-chat/window.py` 的 `SETTINGS_ROWS` + 声音 / 朗读 / 预设 / 模式
     * 一一对应；v2 每迁走一项就删一行。`test/settings-card.test.mjs` 之外另有一条跨文件
     * 一致性测试（`test/settings-refs.test.mjs`），两个标签缺一个就会红。
     */
    const IN_WINDOW = [
      '屏幕读取', '关窗后', '折叠气泡', '保持置顶', '指针',
      '节奏', '清晰度', '排布容差', '感官模式', '预设',
      '声音', '朗读范围', '音量', '检查当前选项是否生效', '重启 DSH',
    ];

    /** 悬浮窗状态 → 一句中文（`src/window.js` 的 `windowReport()` 形状）。 */
    function windowText(tr, w) {
      if (!w) return tr('settings.windowUnknown');
      if (w.disabled) return tr('settings.windowDisabled');
      if (w.alive) return w.hidden ? tr('settings.windowHidden') : tr('settings.windowAlive');
      return w.pid ? tr('settings.windowGone') : tr('settings.windowNever');
    }

    /** 信任路径 → 一句中文（`/status` 的 `trust.path`）。 */
    function trustText(tr, t) {
      if (!t || !t.path) return tr('settings.trustUnknown');
      return t.path === 'legacy' ? tr('settings.trustLegacy') : tr('settings.trustPeer');
    }

    function depMark(ok) {
      return h('span', { className: ok ? 'dsh-sn-set__ok' : 'dsh-sn-set__bad' }, ok ? '✓' : '✗');
    }

    /**
     * DSH 设置页的 `settings.section` 内容（2026-12-06 改向：**只读**）。
     *
     * 为什么不放键编辑：`see-now.json` 里的阈值 / 门槛是开发者调参面，不是成品用户的
     * 设置。这一页回答三个问题：
     * 现在是什么版本、配置在哪、窗和依赖在不在。
     */
    function SettingsPage({ t }) {
      const tr = typeof t === 'function' ? t : (k) => DICT.zh[k] ?? k;
      const [data, setData] = React.useState(null);
      const [error, setError] = React.useState('');
      const [busy, setBusy] = React.useState(false);
      const [note, setNote] = React.useState('');
      /** 档位草稿：`{bundleId: optionValue | 'custom'}`；保存成功 / 重新读取后对齐到当前值。 */
      const [draft, setDraft] = React.useState({});
      const [saving, setSaving] = React.useState(false);
      const [saveNote, setSaveNote] = React.useState('');
      const [saveError, setSaveError] = React.useState('');

      /** 状态快照 → 页面（含把草稿对齐到新的当前档）。 */
      const applyData = React.useCallback((body) => {
        setData(body);
        const next = {};
        for (const b of body?.bundles ?? []) next[b.id] = b.value ?? 'custom';
        setDraft(next);
      }, []);

      const load = React.useCallback(async () => {
        setError('');
        try {
          const response = await fetch(routeUrl(STATUS_ROUTE), { headers: { accept: 'application/json' } });
          let body = null;
          try { body = await response.json(); } catch { body = null; }
          if (!response.ok || !body || body.ok !== true) {
            setError(body?.error || `HTTP ${response.status}`);
            return;
          }
          applyData(body);
        } catch (e) {
          setError(String(e?.message ?? e));
        }
      }, [applyData]);

      /**
       * 保存：**只提交改过的档**（草稿 ≠ 当前档）。什么都没动时不写文件 ——
       * 点保存不该改配置。提交的是档位名，键名由 Host 展开（`src/settings-bundles.mjs`）。
       */
      const save = React.useCallback(async () => {
        if (saving) return;
        const selection = {};
        for (const b of data?.bundles ?? []) {
          const want = draft[b.id];
          if (!want || want === 'custom' || want === b.value) continue;
          selection[b.id] = want;
        }
        if (!Object.keys(selection).length) {
          setSaveNote(tr('settings.noChanges'));
          setSaveError('');
          return;
        }
        setSaving(true);
        setSaveNote(tr('settings.saving'));
        setSaveError('');
        try {
          const response = await fetch(routeUrl(CONFIG_ROUTE), {
            method: 'POST',
            headers: { 'content-type': 'application/json', accept: 'application/json' },
            body: JSON.stringify({ selection }),
          });
          let body = null;
          try { body = await response.json(); } catch { body = null; }
          if (!response.ok || !body || body.ok !== true) {
            const why = (body?.rejected ?? []).join('；') || body?.error || `HTTP ${response.status}`;
            setSaveError(`${tr('settings.saveFailed')}：${why}`);
            setSaveNote('');
            return;
          }
          // 回包只带配置快照；状态区要的版本 / 窗口 / 依赖得重新读一次
          await load();
          setSaveNote(tr('settings.saved'));
        } catch (e) {
          setSaveError(`${tr('settings.saveFailed')}：${String(e?.message ?? e)}`);
          setSaveNote('');
        } finally {
          setSaving(false);
        }
      }, [data, draft, saving, tr, load]);

      React.useEffect(() => { void load(); }, [load]);

      const open = React.useCallback(async () => {
        if (busy) return;
        setBusy(true);
        setNote(tr('settings.opening'));
        try {
          const response = await fetch(routeUrl(OPEN_ROUTE), {
            method: 'POST',
            headers: { 'content-type': 'application/json', accept: 'application/json' },
            body: '{}',
          });
          let body = null;
          try { body = await response.json(); } catch { body = null; }
          if (!response.ok || !body || body.ok !== true) {
            setNote(`${tr('settings.openFailed')}：${body?.error || `HTTP ${response.status}`}`);
            return;
          }
          setNote(tr('settings.opened'));
        } catch (e) {
          setNote(`${tr('settings.openFailed')}：${String(e?.message ?? e)}`);
        } finally {
          setBusy(false);
        }
      }, [busy, tr]);

      return h('section', { className: 'dsh-sn-set' },
        h('div', { className: 'dsh-sn-set__title' }, tr('settings.title')),
        h('div', { className: 'dsh-sn-set__card' },
          h('div', { className: 'dsh-sn-set__h' }, tr('settings.status')),
          error
            ? h('div', { className: 'dsh-sn-set__note dsh-sn-set__bad' },
              `${tr('settings.loadFailed')}：${error}`)
            : null,
          !data && !error
            ? h('div', { className: 'dsh-sn-set__note' }, tr('settings.loading'))
            : null,
          data
            ? h('div', { className: 'dsh-sn-set__grid' },
              h('span', { className: 'dsh-sn-set__k' }, tr('settings.version')),
              h('span', { className: 'dsh-sn-set__v' }, data.version || '—'),
              h('span', { className: 'dsh-sn-set__k' }, tr('settings.config')),
              h('span', { className: 'dsh-sn-set__v' },
                data.path + (data.exists ? '' : `（${tr('settings.configMissing')}）`)),
              h('span', { className: 'dsh-sn-set__k' }, tr('settings.window')),
              h('span', { className: 'dsh-sn-set__v' }, windowText(tr, data.window)),
              h('span', { className: 'dsh-sn-set__k' }, tr('settings.deps')),
              h('span', { className: 'dsh-sn-set__v' },
                'ffmpeg ', depMark(data.deps?.ffmpeg?.ok), ' · ',
                'ASR ', depMark(data.deps?.asr?.ok), ' · ',
                'Python ', depMark(data.deps?.python?.ok)),
              h('span', { className: 'dsh-sn-set__k' }, tr('settings.trust')),
              h('span', { className: 'dsh-sn-set__v' }, trustText(tr, data.trust)),
            )
            : null,
          data?.warnings?.length
            ? h('div', { className: 'dsh-sn-set__note dsh-sn-set__bad' }, data.warnings.join('；'))
            : null,
          h('div', { className: 'dsh-sn-set__row' },
            h('button', {
              type: 'button',
              className: 'dsh-see-now-open__btn',
              disabled: busy,
              onClick: open,
            }, busy ? tr('settings.opening') : tr('settings.open')),
            h('button', {
              type: 'button',
              className: 'dsh-sn-set__link',
              onClick: () => void load(),
            }, tr('settings.reload')),
            note ? h('span', { className: 'dsh-sn-set__note' }, note) : null,
          ),
        ),
        data?.bundles?.length
          ? h('div', { className: 'dsh-sn-set__card' },
            h('div', { className: 'dsh-sn-set__h' }, tr('settings.section')),
            ...data.bundles.map((b) => h('div', { className: 'dsh-sn-set__bundle', key: b.id },
              h('div', { className: 'dsh-sn-set__bundlehead' },
                h('span', { className: 'dsh-sn-set__bundlelabel' }, b.label),
                b.hint ? h('span', { className: 'dsh-sn-set__note' }, b.hint) : null,
              ),
              h('div', { className: 'dsh-sn-set__pills' },
                ...b.options.map((o) => h('button', {
                  key: o.value,
                  type: 'button',
                  className: `dsh-sn-set__pill${draft[b.id] === o.value ? ' is-on' : ''}`,
                  onClick: () => setDraft((d) => ({ ...d, [b.id]: o.value })),
                }, o.label)),
                draft[b.id] === 'custom'
                  ? h('span', { className: 'dsh-sn-set__custom' }, tr('settings.custom'))
                  : null,
              ),
              b.effect ? h('div', { className: 'dsh-sn-set__note' }, b.effect) : null,
            )),
            h('div', { className: 'dsh-sn-set__row' },
              h('button', {
                type: 'button',
                className: 'dsh-sn-set__btn primary',
                disabled: saving,
                onClick: save,
              }, saving ? tr('settings.saving') : tr('settings.save')),
              h('button', {
                type: 'button',
                className: 'dsh-sn-set__link',
                onClick: () => void load(),
              }, tr('settings.reload')),
              saveNote ? h('span', { className: 'dsh-sn-set__note' }, saveNote) : null,
            ),
            saveError
              ? h('div', { className: 'dsh-sn-set__note dsh-sn-set__bad' }, saveError)
              : null,
            h('div', { className: 'dsh-sn-set__note' }, tr('settings.restartHint')),
          )
          : null,
        h('div', { className: 'dsh-sn-set__card' },
          h('div', { className: 'dsh-sn-set__h' }, tr('settings.inWindow')),
          h('div', { className: 'dsh-sn-set__note' }, tr('settings.inWindowHint')),
          h('div', { className: 'dsh-sn-set__list' }, IN_WINDOW.join(' · ')),
          h('div', { className: 'dsh-sn-set__note' }, tr('settings.advanced')),
        ),
      );
    }

    return {
      inject: ['slots', 'locale'],
      apply(ctx) {
        ctx.effect(() => ctx.locale.register(NS, { en: DICT.en, zh: DICT.zh }), 'see-now-more: dictionaries');
        ctx.effect(
          () => ctx.slots.inject(SLOT, () => ctx.slots.register({ name: SLOT, locale: NS }, SeeNowOpen)),
          'see-now-more: header entry',
        );
        /**
         * DSH 设置页的一栏：只读状态 + 「在悬浮窗里」清单（2026-12-06）。
         * 显示名不翻译：两个语言都用「See Now More」，和插件名一致。
         */
        ctx.effect(
          () => ctx.slots.inject(SETTINGS_SLOT, () => ctx.slots.register({
            name: SETTINGS_SLOT,
            id: 'see-now-more',
            order: 43,
            label: () => 'See Now More',
            locale: NS,
          }, SettingsPage)),
          'see-now-more: settings section',
        );
        // 主窗当前会话 → Host 的小文件；【关联变更】预填靠它对齐（见 src/focused-session.js）。
        ctx.effect(() => startCurrentSessionReporter(), 'see-now-more: current session reporter');
      },
    };
  },
});
