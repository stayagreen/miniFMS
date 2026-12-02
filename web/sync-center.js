(() => {
  const queryPlatform = new URLSearchParams(location.search).get('platform');
  let platform = ['1', '56'].includes(queryPlatform) ? queryPlatform : 'all';
  const merchants = { '56': '千帆', '1': '千牛' };
  const platformSelector = () => `<label>平台 <select data-merchant-platform>
    <option value="all">全平台</option><option value="56">小红书</option><option value="1">淘宝</option></select></label>`;

  function bindPlatform(root, update) {
    const select = root.querySelector('[data-merchant-platform]');
    if (select) {
      select.value = platform;
      select.addEventListener('change', () => {
        platform = select.value;
        const url = new URL(location.href);
        if (platform !== 'all') url.searchParams.set('platform', platform);
        else url.searchParams.delete('platform');
        history.replaceState(history.state, '', url);
        window.dispatchEvent(new Event('minifms-platform-change'));
      });
    }
    window.addEventListener('minifms-platform-change', () => {
      if (select) select.value = platform;
      update();
    });
  }

  const sources = { sales: '营业额', refunds: '退款金额', net: '平台实际净到账', withdrawn: '提现成功' };
  const sourceLabel = (key) => key === 'net' && platform === '1' ? '货款净到账' : sources[key];
  const states = {
    done: ['✓', '已同步'], partial: ['◐', '部分完成'], missing: ['○', '待同步'],
    waiting: ['○', '等平台发布'], error: ['!', '需处理'], unavailable: ['–', '超出可查范围'],
  };
  const ranks = ['一', '二', '三', '四', '五', '六', '日'];
  const escape = (value) => String(value ?? '').replace(/[&<>"']/g, (character) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]);
  const stamp = (value) => value?.slice(0, 16).replace('T', ' ') || '';
  const working = (job) => ['queued', 'working'].includes(job?.state);

  function mount(root, request, submit, { calendar = false, mobile = false, onFinished } = {}) {
    root.classList.add('sync-center');
    root.innerHTML = `
      <div class="sync-actions">
        <button type="button" data-sync-latest>立即同步</button>
        ${calendar ? '' : '<a href="#sources">同步日历</a>'}
        <button type="button" data-sync-login="56" hidden>登录千帆</button>
        <button type="button" data-sync-login="1" hidden>登录千牛</button>
      </div>
      <p class="sync-message" data-sync-message role="status" hidden></p>
      ${calendar ? `
        <section class="sync-calendar" aria-label="同步日历">
          <div class="sync-calendar-heading">
            <div><h2>同步日历</h2><p class="sync-muted" data-sync-summary>正在读取同步覆盖</p></div>
            ${mobile ? '' : platformSelector()}
            <label>查看月份 <input type="month" data-sync-month min="2026-04"></label>
          </div>
          <div class="sync-legend" aria-label="日历图例">${Object.entries(states).filter(([key]) => key !== 'waiting')
            .map(([key, [symbol, label]]) => `<span data-state="${key}"><b aria-hidden="true">${symbol}</b> ${label}</span>`).join('')}</div>
          <div class="sync-month-grid" data-sync-grid aria-label="按日期查看同步状态"></div>
          <p class="sync-muted" data-sync-month-check></p>
          ${mobile ? '' : `<details data-taobao-reconciliation hidden>
            <summary>查看淘宝月度差额和待归类流水</summary>
            <div data-taobao-reconciliation-lines></div>
            <button type="button" data-taobao-more hidden>加载更多流水</button>
          </details>`}
          <div class="sync-actions"><button type="button" data-sync-month-job>补采本月缺失</button></div>
          <section class="sync-day" data-sync-day hidden>
            <h3 data-sync-day-title></h3>
            <ul data-sync-rows></ul>
            <button type="button" data-sync-day-job>补采这天</button>
          </section>
        </section>` : ''}`;
    const find = (selector) => root.querySelector(selector);
    const message = find('[data-sync-message]');
    const manualButton = find('[data-sync-latest]');
    const loginButtons = root.querySelectorAll('[data-sync-login]');
    const monthInput = find('[data-sync-month]');
    const reconciliation = find('[data-taobao-reconciliation]');
    let reconciliationVersion = 0;
    let reconciliationOffset = 0;
    const amount = new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'CNY' });
    const money = (value) => value == null ? '待取得' : amount.format(value / 100);
    let current, selectedDay, watched = 'latest', finished, version = 0, timer, sending = false;

    function present(text) {
      message.textContent = text;
      message.hidden = !text;
    }

    function describe(job, status, merchant) {
      if (!job) {
        if (status.login_required) return status.message || `请在电脑端登录${merchant}。`;
        return calendar ? (status.running ? `后台正在同步 ${status.target || ''}` : '自动同步已开启') : '';
      }
      const scope = job.key === 'latest' ? '' : `${job.key} · `;
      if (job.state === 'login') return scope + `请在电脑端登录${merchant}，登录后会继续。`;
      if (job.state === 'queued' && status.running) return scope + '已排队，正在处理 ' + (status.target || '已有任务');
      const details = [];
      if (job.updated?.length) details.push('已读取 ' + job.updated.map(sourceLabel).join('、'));
      if (job.missing?.length) details.push('待补齐 ' + job.missing.map(sourceLabel).join('、'));
      const errors = [...new Set((job.errors || []).map((issue) => issue.message))];
      if (errors[0]) details.push(errors[0]);
      if (job.month_error) details.push(job.month_error);
      return scope + job.message + (details.length ? ' · ' + details.join(' · ') : '');
    }

    function renderDay() {
      const panel = find('[data-sync-day]');
      const day = current?.calendar?.days.find((item) => item.date === selectedDay);
      panel.hidden = !day;
      if (!day) return;
      find('[data-sync-day-title]').textContent = day.date + ' · ' + states[day.state][1];
      find('[data-sync-rows]').innerHTML = Object.keys(sources).map((key) => {
        const item = day.metrics[key];
        const [symbol, state] = states[item.state];
        return `<li><div><strong>${sourceLabel(key)}</strong><small>${escape(item.message)}</small></div>
          <span data-state="${item.state}">${symbol} ${state}</span></li>`;
      }).join('');
      find('[data-sync-day-job]').disabled = !current.status.enabled || sending;
      for (const button of root.querySelectorAll('[data-sync-date]')) {
        button.setAttribute('aria-pressed', String(button.dataset.syncDate === selectedDay));
      }
    }

    function renderCalendar(data) {
      if (reconciliation) reconciliation.hidden = platform !== '1';
      const { month, today, shop, days, complete, closed_days: closed, month_verified: verified } = data;
      monthInput.max = today.slice(0, 7);
      const history = month < monthInput.max;
      const partial = days.filter((day) => day.state === 'partial' && day.date < today).length;
      const coverage = platform !== '56' && partial ? `已读取 ${complete + partial}/${closed} 天 · 部分数据待补齐`
        : `日数据齐全 ${complete}/${closed} 天`;
      find('[data-sync-summary]').textContent = `${shop?.name || (platform === '1' ? '淘宝' : '小红书')} · ${coverage}`;
      find('[data-sync-month-check]').textContent = (data.month_note || (verified ? '月度已核对' : history ? '月度待核对' : '本月进行中'))
        + (data.synced_at ? ' · 更新于 ' + stamp(data.synced_at) : '');
      const monthJob = find('[data-sync-month-job]');
      monthJob.textContent = history ? '补采历史月份' : '补采本月缺失';
      monthJob.disabled = !current.status.enabled || sending || (!history && complete === closed);
      const date = new Date(`${month}-01T00:00:00Z`);
      const pad = (date.getUTCDay() + 6) % 7;
      date.setUTCMonth(date.getUTCMonth() + 1, 0);
      const size = date.getUTCDate();
      const blank = '<span class="sync-placeholder" aria-hidden="true"></span>';
      const grid = find('[data-sync-grid]');
      const gridKey = month + '|' + days.map((day) => day.state).join(',');
      if (gridKey !== grid.dataset.stateKey) {
        grid.dataset.stateKey = gridKey;
        grid.innerHTML = ranks.map((name) => `<span class="sync-weekday">${name}</span>`).join('') +
          blank.repeat(pad) + days.map(({ date: day, state }) => {
            const [symbol, name] = states[state];
            return `<button type="button" data-sync-date="${day}" data-state="${state}" aria-label="${day} ${name}" aria-pressed="false">
              <span>${Number(day.slice(-2))}</span><b aria-hidden="true">${symbol}</b></button>`;
          }).join('') + Array.from({ length: size - days.length }, (_, index) =>
            `<span class="sync-future" aria-hidden="true">${days.length + index + 1}</span>`).join('');
      }
      renderDay();
    }

    async function refresh() {
      clearTimeout(timer);
      if (root.closest('[hidden], details:not([open])')) return;
      const serial = ++version;
      try {
        const params = new URLSearchParams({ platform });
        if (monthInput?.value) params.set('month', monthInput.value);
        let data = await request('/api/sync?' + params);
        if (serial !== version) return;
        if (calendar && !data.calendar) {
          monthInput.value = data.today.slice(0, 7);
          params.set('month', monthInput.value);
          data = await request('/api/sync?' + params);
          if (serial !== version) return;
        }
        current = data;
        const parts = data.platforms || { [platform]: data };
        const tracked = Object.entries(parts).map(([id, part]) => {
          const job = part.jobs.find((item) => item.key === watched);
          return { id, part, job, login: job?.state === 'login' || part.status.login_required };
        });
        for (const button of loginButtons) {
          button.hidden = mobile || !tracked.some((item) => item.id === button.dataset.syncLogin && item.login);
        }
        manualButton.disabled = !data.status.enabled || sending;
        const descriptions = tracked.filter(({ part }) => part.status.enabled)
          .map(({ id, part, job }) => {
            const description = describe(job, part.status, merchants[id]);
            return description && (data.platforms ? `${part.name} · ${description}` : description);
          }).filter(Boolean);
        present(data.status.enabled ? descriptions.join('　') : '演示模式显示样例覆盖');
        if (data.calendar) renderCalendar(data.calendar);
        const completed = tracked.filter(({ job }) => job?.finished_at)
          .map(({ id, job }) => id + ':' + job.finished_at).join('|');
        if (completed && completed !== finished) {
          finished = completed;
          if (onFinished) onFinished();
        }
        if (tracked.some(({ job, part, login }) => working(job) || part.status.running || login)) {
          timer = setTimeout(refresh, 3000);
        }
      } catch (error) {
        if (serial === version) present(error.message);
      }
    }

    async function start(mode, target) {
      if (sending) return;
      sending = true;
      manualButton.disabled = true;
      present('正在提交同步请求');
      const requestedPlatform = platform;
      try {
        const response = await submit('/api/sync', { mode, target, platform: requestedPlatform });
        if (platform === requestedPlatform) {
          if (response.jobs) {
            watched = Object.values(response.jobs)[0].key;
            present('已提交全平台同步');
          } else {
            watched = response.job.key;
            present(response.job.message);
          }
        }
      } catch (error) {
        present(error.message);
        sending = false;
        manualButton.disabled = false;
        return;
      }
      sending = false;
      refresh();
    }

    manualButton.addEventListener('click', () => start('latest', ''));
    for (const button of loginButtons) {
      button.addEventListener('click', async () => {
        const id = button.dataset.syncLogin;
        try {
          await submit('/api/settlement/browser', { platform: id });
          present(`请在${merchants[id]}专用浏览器完成登录。`);
          timer = setTimeout(refresh, 3000);
        } catch (error) { present(error.message); }
      });
    }
    if (calendar) {
      async function loadReconciliation(append = false) {
        if (!reconciliation?.open || platform !== '1' || !monthInput.value) return;
        const serial = ++reconciliationVersion;
        const content = find('[data-taobao-reconciliation-lines]');
        const more = find('[data-taobao-more]');
        if (!append) reconciliationOffset = 0;
        more.hidden = true;
        try {
          const params = new URLSearchParams({ month: monthInput.value, offset: reconciliationOffset });
          const data = await request('/api/taobao/reconciliation?' + params);
          if (serial !== reconciliationVersion) return;
          if (!append) {
            const amounts = [['货款账单收入', data.goods_income], ['货款账单退款', data.goods_refund], ['货款净到账', data.goods],
              ['聚合账户经营入账', data.operating_income], ['聚合账户经营扣款', data.operating_expense],
              ['聚合账户经营动账', data.operating], ['提现与划转净额', data.transfers],
              ['货款与聚合经营动账差额', data.scope_gap], ['聚合账户期初余额', data.opening],
              ['聚合账户期末余额', data.closing], ['余额核对差额', data.balance_gap]];
            const expenseStatus = { empty: '已确认无支出', pending: '待平台确认', error: data.expense_error || '查询失败' };
            content.innerHTML = `<p>${escape(data.message)}</p><p>货款日报 ${data.goods_days}/${data.month_days} 天 · 聚合流水 ${data.movement_days}/${data.month_days} 天</p>
              <ul>${amounts.map(([label, value]) => `<li>${label} ${money(value)}</li>`).join('')}</ul>
              <p>货款与聚合账户的差额含渠道和记账时点差异，费用匹配待核对。</p>
              ${data.statement ? `<p>聚合月汇总 ${data.statement.count} 笔 · 收入 ${money(data.statement.income)} · 支出 ${money(data.statement.expense)}</p>` : ''}
              <p>千牛支出账单</p>${data.expense_state === 'available' ? `<ul>${data.expenses.map(row => `<li>${escape(row.name)} · 扣费 ${money(row.charge)} · 退费 ${money(row.refund)}</li>`).join('')}</ul>` : `<p>${escape(expenseStatus[data.expense_state] || '待平台确认')}</p>`}
              ${data.refund_clue_count ? `<p>待核实退款成功时间 ${data.refund_clue_count} 笔${data.refund_clue_count > 30 ? ' · 显示最近 30 笔' : ''}</p>
                <ul>${data.refund_clues.map(row => `<li>账单日期 ${escape(row.occurred)} · ${money(row.amount)} · 订单尾号 ${escape(row.order_label)} · 退款记录 …${escape(row.reference?.slice(-8))}</li>`).join('')}</ul>` : ''}
              <p>待归类流水 ${data.unknown_count} 笔 · 净额 ${money(data.unknown_total)}</p><ul data-unknown-rows></ul>`;
          }
          content.querySelector('[data-unknown-rows]').insertAdjacentHTML('beforeend', data.entries.map(row =>
            `<li>${escape(stamp(row.occurred))} · ${escape(row.name)} · ${money(row.amount)}
            ${row.description ? ' · ' + escape(row.description) : ''}${row.order_label ? ' · 订单尾号 ' + escape(row.order_label) : ''} · 流水 …${escape(row.reference?.slice(-8))}</li>`).join(''));
          reconciliationOffset += data.entries.length;
          more.hidden = !data.more;
        } catch (error) {
          if (serial === reconciliationVersion) content.textContent = error.message;
        }
      }
      reconciliation?.addEventListener('toggle', () => loadReconciliation());
      find('[data-taobao-more]')?.addEventListener('click', () => loadReconciliation(true));
      monthInput.addEventListener('change', () => {
        reconciliationVersion++;
        if (reconciliation) reconciliation.open = false;
        selectedDay = null;
        watched = monthInput.value;
        refresh();
      });
      find('[data-sync-grid]').addEventListener('click', (event) => {
        const day = event.target.closest('[data-sync-date]');
        if (!day) return;
        selectedDay = day.dataset.syncDate;
        renderDay();
      });
      find('[data-sync-month-job]').addEventListener('click', () => start('month', monthInput.value));
      find('[data-sync-day-job]').addEventListener('click', () => start('day', selectedDay));
    }
    root.closest('details')?.addEventListener('toggle', refresh);
    bindPlatform(root, () => {
      reconciliationVersion++;
      if (reconciliation) reconciliation.open = false;
      current = null;
      selectedDay = null;
      watched = 'latest';
      finished = null;
      refresh();
    });
    return { refresh };
  }

  window.SyncCenter = { mount, bindPlatform, platformSelector, platform: () => platform };
})();
