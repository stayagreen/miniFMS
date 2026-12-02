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
  function metricLabel(key) {
    if (key === 'aggregate_net') return '聚合账户净动账';
    if (key === 'net') return { all: '实际净到账', '1': '货款净到账' }[SyncCenter.platform()] || names.net[0];
    return names[key][0];
  }

  function mount(root, request, audit, { submit, mobile = false } = {}) {
    root.classList.add('finance-home');
    root.innerHTML = `
      <div class="finance-periods" aria-label="时间范围">
        ${submit ? SyncCenter.platformSelector() : ''}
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
          <span>${title}</span><strong>—</strong><small data-metric-note>${note}</small><small class="finance-coverage"></small>
        </button>`).join('')}
      </div>
      <div class="finance-balance"><span><span data-finance-balance-label>期末店铺余额</span> <strong data-finance-balance>—</strong></span>
        <span data-finance-other-balance hidden><span></span> <strong>—</strong></span>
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
    const detail = find('.finance-details');
    const state = { range: 'week', start: '', end: '', metric: 'sales', segment: null, summary: null };
    let summaryVersion = 0;
    let detailVersion = 0;
    let offset = 0;
    const sync = submit && SyncCenter.mount(find('[data-finance-sync]'), request, submit, {
      mobile, calendar: mobile, onFinished: () => refresh(),
    });

    function query(selection = state) {
      return new URLSearchParams({ range: selection.range, platform: SyncCenter.platform(), ...(selection.range === 'custom'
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
      log(metricLabel(key) + '明细');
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
      if (state.summary.metrics[state.metric].reconciliation_pending) {
        find('[data-finance-chart-title]').textContent = metricLabel(state.metric);
        find('[data-finance-chart-note]').textContent = chartHelp();
        return;
      }
      const daily = state.summary.days;
      const step = Math.max(1, Math.ceil(daily.length / 7));
      const groups = [];
      for (let index = 0; index < daily.length; index += step) {
        const days = daily.slice(index, index + step);
        const values = days.map((day) => day[state.metric]).filter((value) => value != null);
        groups.push({ start: days[0].date, end: days.at(-1).date,
          total: values.length ? values.reduce((sum, value) => sum + value, 0) : null,
          incomplete: days.some((day) => day[state.metric] == null || day.incomplete?.includes(state.metric)) });
      }
      find('[data-finance-chart-title]').textContent = (step === 1 ? '每日' : '分段') + metricLabel(state.metric);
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
        const display = group.total == null ? '待同步' : (group.incomplete ? '已同步 ' : '') + money(group.total);
        button.setAttribute('aria-label', `${dates} ${metricLabel(state.metric)} ${display}`);
        button.title = dates + ' · ' + display;
        button.setAttribute('aria-pressed', String(state.segment?.start === group.start));
        button.innerHTML = `<span class="finance-positive"><i></i></span><span class="finance-negative"><i></i></span>
          <small>${shortDay(group.end)}</small>`;
        button.classList.toggle('finance-point-missing', group.total == null);
        button.classList.toggle('finance-point-partial', group.incomplete && group.total != null);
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
          log(`${metricLabel(state.metric)} · ${dates}`);
          showDetail();
        });
        area.append(button);
      }
      find('[data-finance-chart-note]').textContent = chartHelp();
    }

    function chartHelp() {
      if (state.summary?.metrics[state.metric].reconciliation_pending) return '等待淘宝费用与资金流水核对，可查看已取得的平台明细';
      const days = state.summary?.days || [];
      if (!days.some((day) => day[state.metric] != null)) return '所选区间暂未取得日数据';
      return days.some((day) => day.incomplete?.includes(state.metric))
        ? '浅色为部分平台数据，点日期查看明细' : '点日期查看该时段明细';
    }

    async function loadDetail(append = false) {
      if (!state.summary || !detail.open) return;
      const version = ++detailVersion;
      const { metric, segment, summary } = state;
      const params = query({ range: 'custom', start: segment?.start || summary.start, end: segment?.end || summary.end });
      if (!append) offset = 0;
      params.set('detail', metric);
      params.set('offset', offset);
      find('[data-finance-detail-title]').textContent = metricLabel(metric) + '明细';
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
          <small>${item.platform ? escape(item.platform) + ' · ' : ''}${escape(time(item.occurred))}${item.order ? ' · 关联订单 …' + escape(item.order_label || item.order.slice(-8)) : ''}
          ${item.order_date ? ' · 原订单支付日 ' + escape(item.order_date) : ''}${item.count == null ? '' : ' · ' + escape(item.count) + ' 笔'}</small>
          ${item.chain ? '<small>' + Object.entries(item.chain).map(([kind, amount]) => escape(metricLabel(kind)) + ' ' + money(amount)).join(' · ') + '</small>' : ''}
          ${item.income == null ? '' : `<small>账单收入 ${money(item.income)} · 账单退款 ${money(item.refund)}</small>`}
          </div><strong>${money(item.amount)}</strong></li>`).join('');
        rows.insertAdjacentHTML('beforeend', items);
        offset += report.entries.length;
        more.hidden = !report.more;
        message.textContent = report.metrics[metric].reconciliation_pending ? report.detail_basis :
          offset ? (report.metrics[metric].missing ? '仅显示已同步的日期。' :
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
          const key = button.dataset.financeMetric;
          const metric = data.metrics[key];
          button.querySelector('span').textContent = metricLabel(key);
          button.querySelector('[data-metric-note]').textContent = key === 'net'
            ? metric.reconciliation_pending ? metric.components.map((part) => part.label + ' ' + money(part.value)).join(' · ')
              : data.shop?.platform === 1 ? '货款日账单已扣账单退款' : names.net[1]
            : key === 'refunds' && metric.posted_value != null
              ? `${names[key][1]} · 淘宝聚合账户已入账退款 ${money(metric.posted_value)}（${metric.posted_days}/${metric.posted_total_days} 天）`
              : names[key][1];
          button.querySelector('strong').textContent = metric.reconciliation_pending ? '待核对' : money(metric.value);
          const coverage = [];
          if (metric.limited) coverage.push(metric.limited_note || '仅已覆盖渠道');
          if (metric.missing) coverage.push(`缺 ${metric.missing} 天${metric.missing_platforms?.length
            ? '（' + metric.missing_platforms.join('、') + '）' : ''}`);
          button.querySelector('.finance-coverage').textContent = metric.reconciliation_pending ? '淘宝平台费用待核对' : metric.value == null ? (key === 'refunds' ? '退款成功金额待核实' : '待同步') :
            coverage.join(' · ') || (metric.partial ? '含今日已同步数据' : '');
        }
        find('[data-finance-caption]').textContent = `${data.shop?.name || '小红书'} · ${data.start} 至 ${data.end}${data.month_verified ? ' · 月度已核对' : ''}`;
        find('[data-finance-synced]').textContent = data.synced_at ? '更新于 ' + time(data.synced_at) : '';
        const primaryBalance = data.balances?.[0] || (data.shop?.platform === 1
          ? { label: '当前可提现余额', value: data.current_balance } : { label: '期末店铺余额', value: data.balance });
        find('[data-finance-balance-label]').textContent = primaryBalance.label;
        find('[data-finance-balance]').textContent = money(primaryBalance.value);
        const other = find('[data-finance-other-balance]');
        other.hidden = !data.balances?.[1];
        if (!other.hidden) {
          other.querySelector('span').textContent = data.balances[1].label;
          other.querySelector('strong').textContent = money(data.balances[1].value);
        }
        if (submit) {
          const closed = data.days.filter((day) => day.date < data.today);
          const complete = closed.filter((day) => Object.keys(names).every((kind) => day[kind] != null)).length;
          find('[data-finance-coverage]').textContent = [data.coverage_note, data.month_note].filter(Boolean).join(' · ') || (closed.length
            ? `所选区间日数据齐全 ${complete}/${closed.length} 天` : '今日数据随同步更新');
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
    SyncCenter.bindPlatform(root, () => {
      ++detailVersion;
      state.summary = null;
      find('[data-finance-rows]').replaceChildren();
      if (!root.hidden) log('切换至' + ({ all: '全平台', '1': '淘宝', '56': '小红书' })[SyncCenter.platform()]);
      refresh();
    });
    return { refresh, refreshSync: () => sync?.refresh() };
  }

  window.FinanceHome = { mount };
})();
