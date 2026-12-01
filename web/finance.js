(() => {
  const names = {
    sales: ['营业额', '按支付成功日'],
    refunds: ['退款金额', '按退款成功日'],
    net: ['平台实际净到账', '按店铺余额动账日'],
    withdrawn: ['提现成功', '按平台确认成功日'],
  };
  const choices = { today: '今天', yesterday: '昨天', week: '近 7 天', month: '本月', previous: '上月', custom: '自定义' };
  const fmt = new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'CNY' });
  const money = (amount) => amount == null ? '—' : fmt.format(amount / 100);
  const escape = (value) => String(value ?? '').replace(/[&<>"']/g, (character) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]);
  const shortDay = (value) => value.slice(5).replace('-', '/');
  const time = (value) => value.slice(0, 16).replace('T', ' ');

  function mount(root, request, audit, { submit, mobile = false } = {}) {
    root.classList.add('finance-home');
    root.innerHTML = `
      <div class="finance-periods" aria-label="时间范围">
        ${Object.entries(choices).map(([key, label]) => `<button type="button" data-finance-range="${key}" aria-pressed="${key === 'week'}">${label}</button>`).join('')}
      </div>
      <form class="finance-dates" hidden>
        <label>开始日期<input type="date" name="start" min="2026-04-01" required></label>
        <label>结束日期<input type="date" name="end" min="2026-04-01" required></label>
        <button type="submit">应用</button>
      </form>
      <div class="finance-caption"><span data-finance-caption>正在读取</span><span data-finance-synced></span></div>
      ${submit ? `<div class="finance-sync-tools"><span data-finance-coverage></span>
        ${mobile ? '<details class="finance-more"><summary>更多 · 数据同步</summary><div data-finance-sync></div></details>'
                  : '<div data-finance-sync></div>'}</div>` : ''}
      <p class="finance-error" role="status" hidden></p>
      <div class="finance-cards" aria-label="经营指标">
        ${Object.entries(names).map(([key, [title, note]]) => `<button type="button" class="finance-card" data-finance-metric="${key}" aria-pressed="${key === 'sales'}">
          <span>${title}</span><strong>—</strong><small>${note}</small><small class="finance-coverage"></small>
        </button>`).join('')}
      </div>
      <div class="finance-balance"><span>期末店铺余额 <strong data-finance-balance>—</strong></span>
        <span>本月经营利润 <strong>待核算</strong></span></div>
      <section class="finance-panel" aria-label="经营趋势">
        <div class="finance-section"><h2 data-finance-chart-title>每日营业额</h2><small>金额（元）</small></div>
        <div class="finance-trend" data-finance-trend aria-label="按日期查看明细"></div>
        <p class="finance-tip" data-finance-chart-note aria-live="polite"></p>
      </section>
      <details class="finance-panel finance-details">
        <summary><strong data-finance-detail-title>营业额明细</strong><small data-finance-detail-range></small></summary>
        <p class="finance-tip" data-finance-detail-message></p>
        <ul data-finance-rows></ul>
        <button type="button" data-finance-more hidden>加载更多</button>
      </details>`;
    const find = (selector) => root.querySelector(selector);
    const form = find('form');
    const detail = find('details');
    const state = { range: 'week', start: '', end: '', metric: 'sales', segment: null, summary: null };
    let summaryVersion = 0;
    let detailVersion = 0;
    let offset = 0;
    const sync = submit && SyncCenter.mount(find('[data-finance-sync]'), request, submit, {
      mobile, calendar: mobile, onFinished: () => refresh(),
    });

    function query(selection = state) {
      return new URLSearchParams({ range: selection.range, ...(selection.range === 'custom'
        ? { start: selection.start, end: selection.end } : {}) });
    }

    function error(message = '') {
      const notice = find('.finance-error');
      notice.textContent = message;
      notice.hidden = !message;
    }

    function setMetric(key) {
      state.metric = key;
      state.segment = null;
      for (const button of root.querySelectorAll('[data-finance-metric]')) {
        button.setAttribute('aria-pressed', String(button.dataset.financeMetric === key));
      }
      log(names[key][0] + '明细');
      renderTrend();
      showDetail();
    }

    function log(text) { if (audit) audit(text); }

    function showDetail() {
      if (detail.open) loadDetail();
      else detail.open = true;
    }

    function renderTrend() {
      const area = find('[data-finance-trend]');
      area.replaceChildren();
      if (!state.summary) return;
      const daily = state.summary.days;
      const step = Math.max(1, Math.ceil(daily.length / 7));
      const groups = [];
      for (let index = 0; index < daily.length; index += step) {
        const days = daily.slice(index, index + step);
        const values = days.map((day) => day[state.metric]).filter((value) => value != null);
        groups.push({ start: days[0].date, end: days.at(-1).date,
          total: values.length ? values.reduce((sum, value) => sum + value, 0) : null, missing: days.length - values.length });
      }
      find('[data-finance-chart-title]').textContent = (step === 1 ? '每日' : '分段') + names[state.metric][0];
      const max = Math.max(0, ...groups.map((group) => group.total ?? 0));
      const min = Math.min(0, ...groups.map((group) => group.total ?? 0));
      const scale = max - min || 1;
      area.style.setProperty('--finance-columns', groups.length);
      area.style.setProperty('--finance-above', `${min ? 88 * max / scale : 88}px`);
      area.style.setProperty('--finance-below', `${88 * -min / scale}px`);
      for (const group of groups) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'finance-point';
        const dates = group.start === group.end ? shortDay(group.start) : shortDay(group.start) + ' 至 ' + shortDay(group.end);
        const display = group.total == null ? '待同步' : (group.missing ? '已同步 ' : '') + money(group.total);
        button.setAttribute('aria-label', `${dates} ${names[state.metric][0]} ${display}`);
        button.title = dates + ' · ' + display;
        button.setAttribute('aria-pressed', String(state.segment?.start === group.start));
        button.innerHTML = `<span class="finance-positive"><i></i></span><span class="finance-negative"><i></i></span>
          <small>${shortDay(group.end)}</small>`;
        button.classList.toggle('finance-point-missing', group.total == null);
        if (group.total) {
          const bar = button.querySelector(group.total > 0 ? '.finance-positive i' : '.finance-negative i');
          bar.style.height = `${100 * Math.abs(group.total / (group.total > 0 ? max : min))}%`;
        }
        button.addEventListener('click', () => {
          const active = state.segment?.start === group.start;
          state.segment = active ? null : group;
          for (const node of area.querySelectorAll('button')) node.setAttribute('aria-pressed', 'false');
          button.setAttribute('aria-pressed', String(!active));
          find('[data-finance-chart-note]').textContent = active ? chartHelp() : `${dates} · ${display}`;
          log(`${names[state.metric][0]} · ${dates}`);
          showDetail();
        });
        area.append(button);
      }
      find('[data-finance-chart-note]').textContent = chartHelp();
    }

    function chartHelp() {
      return state.summary?.days.some((day) => day[state.metric] != null) ? '点日期查看该时段明细' : '所选区间暂未取得日数据';
    }

    async function loadDetail(append = false) {
      if (!state.summary || !detail.open) return;
      const version = ++detailVersion;
      const { metric, segment, summary } = state;
      const params = query({ range: 'custom', start: segment?.start || summary.start, end: segment?.end || summary.end });
      if (!append) offset = 0;
      params.set('detail', metric);
      params.set('offset', offset);
      find('[data-finance-detail-title]').textContent = names[metric][0] + '明细';
      find('[data-finance-detail-range]').textContent = `${shortDay(params.get('start'))} 至 ${shortDay(params.get('end'))}`;
      const rows = find('[data-finance-rows]');
      const message = find('[data-finance-detail-message]');
      const more = find('[data-finance-more]');
      more.disabled = true;
      if (!append) {
        rows.replaceChildren();
        message.textContent = '正在读取明细';
      }
      try {
        const report = await request('/api/finance?' + params);
        if (version !== detailVersion) return;
        const items = report.entries.map((item) => `<li><div><strong>${escape(item.name)}</strong>
          <small>${escape(time(item.occurred))}${item.order ? ' · 关联订单 …' + escape(item.order.slice(-8)) : ''}
          ${item.order_date ? ' · 原订单支付日 ' + escape(item.order_date) : ''}${item.count == null ? '' : ' · ' + escape(item.count) + ' 笔'}</small>
          </div><strong>${money(item.amount)}</strong></li>`).join('');
        rows.insertAdjacentHTML('beforeend', items);
        offset += report.entries.length;
        more.hidden = !report.more;
        message.textContent = offset ? (report.metrics[metric].missing ? '仅显示已同步的日期。' :
          report.detail_basis || '') : report.metrics[metric].value ? '已取到汇总，逐项记录待同步。'
          : report.metrics[metric].missing ? '这个时段的数据待同步。' : '这个时段没有记录。';
      } catch (issue) {
        if (version === detailVersion) message.textContent = issue.message;
      } finally {
        if (version === detailVersion) more.disabled = false;
      }
    }

    async function refresh() {
      const version = ++summaryVersion;
      error();
      root.setAttribute('aria-busy', 'true');
      try {
        const data = await request('/api/finance?' + query());
        if (version !== summaryVersion) return;
        state.summary = data;
        state.segment = null;
        for (const button of root.querySelectorAll('[data-finance-range]')) {
          button.setAttribute('aria-pressed', String(button.dataset.financeRange === state.range));
        }
        for (const button of root.querySelectorAll('[data-finance-metric]')) {
          const metric = data.metrics[button.dataset.financeMetric];
          button.querySelector('strong').textContent = money(metric.value);
          button.querySelector('.finance-coverage').textContent = metric.value == null ? '待同步' :
            metric.missing ? `已同步合计 · 缺 ${metric.missing} 天` : metric.partial ? '含今日已同步数据' : '';
        }
        find('[data-finance-caption]').textContent = `${data.shop?.name || '小红书'} · ${data.start} 至 ${data.end}${data.month_verified ? ' · 月度已核对' : ''}`;
        find('[data-finance-synced]').textContent = data.synced_at ? '更新于 ' + time(data.synced_at) : '';
        find('[data-finance-balance]').textContent = money(data.balance);
        if (submit) {
          const closed = data.days.filter((day) => day.date < data.today);
          const complete = closed.filter((day) => Object.keys(names).every((kind) => day[kind] != null)).length;
          find('[data-finance-coverage]').textContent = closed.length
            ? `所选区间日数据齐全 ${complete}/${closed.length} 天` : '今日数据随同步更新';
        }
        form.elements.start.max = data.today;
        form.elements.end.max = data.today;
        renderTrend();
        loadDetail();
      } catch (issue) {
        if (version === summaryVersion) error(issue.message);
      } finally {
        if (version === summaryVersion) root.setAttribute('aria-busy', 'false');
      }
    }

    for (const button of root.querySelectorAll('[data-finance-range]')) {
      button.addEventListener('click', () => {
        const range = button.dataset.financeRange;
        form.hidden = range !== 'custom';
        if (range === 'custom') {
          form.elements.start.value = state.summary?.start || '';
          form.elements.end.value = state.summary?.end || '';
          form.elements.start.focus();
          return;
        }
        state.range = range;
        log(choices[range]);
        refresh();
      });
    }
    form.addEventListener('input', () => form.elements.end.setCustomValidity(''));
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      const start = form.elements.start.value;
      const end = form.elements.end.value;
      if (start > end) {
        form.elements.end.setCustomValidity('结束日期须等于或晚于开始日期');
        form.elements.end.reportValidity();
        return;
      }
      Object.assign(state, { start, end, range: 'custom' });
      form.hidden = true;
      log(start + ' 至 ' + end);
      refresh();
    });
    for (const button of root.querySelectorAll('[data-finance-metric]')) {
      button.addEventListener('click', () => setMetric(button.dataset.financeMetric));
    }
    detail.addEventListener('toggle', () => { if (detail.open) loadDetail(); });
    find('[data-finance-more]').addEventListener('click', () => loadDetail(true));
    return { refresh, refreshSync: () => sync?.refresh() };
  }

  window.FinanceHome = { mount };
})();
