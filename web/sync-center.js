(() => {
  const sources = { sales: '营业额', refunds: '退款金额', net: '平台实际净到账', withdrawn: '提现成功' };
  const states = {
    done: ['✓', '已同步'], partial: ['◐', '部分完成'], missing: ['○', '待同步'],
    waiting: ['○', '等平台发布'], error: ['!', '需处理'],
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
        <button type="button" data-sync-login hidden>登录千帆</button>
      </div>
      <p class="sync-message" data-sync-message role="status" hidden></p>
      ${calendar ? `
        <section class="sync-calendar" aria-label="同步日历">
          <div class="sync-calendar-heading">
            <div><h2>同步日历</h2><p class="sync-muted" data-sync-summary>正在查看小红书覆盖</p></div>
            <label>查看月份 <input type="month" data-sync-month min="2026-04"></label>
          </div>
          <div class="sync-legend" aria-label="日历图例">${Object.entries(states).filter(([key]) => key !== 'waiting')
            .map(([key, [symbol, label]]) => `<span data-state="${key}"><b aria-hidden="true">${symbol}</b> ${label}</span>`).join('')}</div>
          <div class="sync-month-grid" data-sync-grid aria-label="按日期查看同步状态"></div>
          <p class="sync-muted" data-sync-month-check></p>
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
    const loginButton = find('[data-sync-login]');
    const monthInput = find('[data-sync-month]');
    let current, selectedDay, watched = 'latest', finished, version = 0, timer, sending = false;

    function present(text) {
      message.textContent = text;
      message.hidden = !text;
    }

    function describe(job, status) {
      if (!job) {
        if (status.login_required) return '请在电脑端登录千帆。';
        return calendar ? (status.running ? `后台正在同步 ${status.target || ''}` : '自动同步已开启') : '';
      }
      const scope = job.key === 'latest' ? '' : `${job.key} · `;
      if (job.state === 'login') return scope + '请在电脑端登录千帆，登录后会继续。';
      if (job.state === 'queued' && status.running) return scope + '已排队，正在处理 ' + (status.target || '已有任务');
      const details = [];
      if (job.updated?.length) details.push('已读取 ' + job.updated.map((kind) => sources[kind]).join('、'));
      if (job.missing?.length) details.push('待补齐 ' + job.missing.map((kind) => sources[kind]).join('、'));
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
      find('[data-sync-rows]').innerHTML = Object.entries(sources).map(([key, title]) => {
        const item = day.metrics[key];
        const [symbol, state] = states[item.state];
        return `<li><div><strong>${title}</strong><small>${escape(item.message)}</small></div>
          <span data-state="${item.state}">${symbol} ${state}</span></li>`;
      }).join('');
      find('[data-sync-day-job]').disabled = !current.status.enabled || sending;
      for (const button of root.querySelectorAll('[data-sync-date]')) {
        button.setAttribute('aria-pressed', String(button.dataset.syncDate === selectedDay));
      }
    }

    function renderCalendar(data) {
      const { month, today, shop, days, complete, closed_days: closed, month_verified: verified } = data;
      monthInput.max = today.slice(0, 7);
      const history = month < monthInput.max;
      find('[data-sync-summary]').textContent = `${shop?.name || '小红书'} · 日数据齐全 ${complete}/${closed} 天`;
      find('[data-sync-month-check]').textContent = (verified ? '月度已核对' : history ? '月度待核对' : '本月进行中')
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
        let data = await request('/api/sync' + (monthInput?.value ? '?month=' + encodeURIComponent(monthInput.value) : ''));
        if (serial !== version) return;
        if (calendar && !data.calendar) {
          monthInput.value = data.today.slice(0, 7);
          data = await request('/api/sync?month=' + monthInput.value);
          if (serial !== version) return;
        }
        current = data;
        const job = data.jobs.find((item) => item.key === watched);
        const login = job?.state === 'login' || data.status.login_required;
        loginButton.hidden = mobile || !login;
        manualButton.disabled = !data.status.enabled || sending;
        present(data.status.enabled ? describe(job, data.status) : '演示模式显示样例覆盖');
        if (data.calendar) renderCalendar(data.calendar);
        if (job?.finished_at && job.finished_at !== finished) {
          finished = job.finished_at;
          if (onFinished) onFinished();
        }
        if (working(job) || data.status.running || login) timer = setTimeout(refresh, 3000);
      } catch (error) {
        if (serial === version) present(error.message);
      }
    }

    async function start(mode, target) {
      if (sending) return;
      sending = true;
      manualButton.disabled = true;
      present('正在提交同步请求');
      try {
        const response = await submit('/api/sync', { mode, target });
        watched = response.job.key;
        present(response.job.message);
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
    loginButton.addEventListener('click', async () => {
      try {
        await submit('/api/settlement/browser', {});
        present('请在千帆浏览器完成登录。');
        timer = setTimeout(refresh, 3000);
      } catch (error) { present(error.message); }
    });
    if (calendar) {
      monthInput.addEventListener('change', () => {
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
    return { refresh };
  }

  window.SyncCenter = { mount };
})();
