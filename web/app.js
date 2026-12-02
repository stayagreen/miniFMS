const $ = (selector) => document.querySelector(selector);
const buttons = (selector) => document.querySelectorAll(selector);
const content = $('#content');
const selection = { page: 'overview', period: '14', shop: '', kind: 'orders', category: '', offset: 0 };
const names = { overview: '经营总览', settlement: '结算核对', records: '账目明细', expenses: '经营支出', tax: '税务申报', invoices: '发票管理', sources: '数据同步', activity: '操作日志' };
const descriptions = {
  overview: '查看店铺营业、退款和平台资金。',
  settlement: '按店铺余额动账确认到账，逐笔核对订单、退款和平台扣费。',
  records: '按来源查看订单、退款、账单与采购匹配。',
  expenses: '归集人员、厂房、办公和运营等非平台费用。',
  tax: '按纳税主体归集季度资料，核对税费测算与缺项。',
  sources: '查看每家店铺的同步进度和异常。',
  invoices: '进入电子税务局开票，查看已同步的发票。',
  activity: '查看操作记录和修改前后的内容。',
};
const feedNames = { orders: '订单', items: '商品明细', refunds: '退款', bills: '平台账单', costs: '采购匹配' };
const columns = {
  orders: [['number', '平台订单号'], ['shop', '店铺'], ['products', '商品'], ['paid_at', '付款时间'],
    ['paid', '已付金额'], ['cost', '已匹配成本'], ['contribution', '贡献利润']],
  items: [['number', '子订单号'], ['order_no', '平台订单号'], ['shop', '店铺'], ['name', '商品'],
    ['sku', 'SKU'], ['quantity', '数量'], ['paid', '已付金额']],
  refunds: [['number', '退款单号'], ['order_no', '平台订单号'], ['shop', '店铺'], ['occurred', '退款时间'],
    ['status', '状态'], ['amount', '退款金额']],
  bills: [['number', '来源账单 ID'], ['shop', '店铺'], ['occurred', '记账时间'], ['order_no', '关联订单号'],
    ['item_name', '账务类型'], ['income', '流入'], ['expense', '流出'], ['status', '匹配状态']],
  costs: [['number', '采购明细编号'], ['shop', '店铺'], ['order_no', '平台订单号'], ['item_no', '子订单号'],
    ['amount', '采购金额'], ['shipping', '采购运费'], ['status', '匹配状态']],
};
const platformNames = { 1: '淘宝', 56: '小红书' };
const moneyFields = new Set(['paid', 'cost', 'contribution', 'amount', 'income', 'expense', 'shipping']);
const integer = new Intl.NumberFormat('zh-CN');
const currency = new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'CNY' });
const expenseCategories = ['人员', '厂房', '办公', '运营', '物流', '水电物业', '其他'];
const expenseDialog = $('#expense-dialog');
const expenseForm = $('#expense-form');
const attachmentDialog = $('#attachment-dialog');
const attachmentForm = $('#attachment-form');
const auditDialog = $('#audit-dialog');
const activityActions = { view: '浏览', open: '打开入口', create: '登记支出', edit: '编辑支出', delete: '移到回收站',
  restore: '恢复', upload: '上传附件', preview: '预览附件', download: '下载', sync: '自动同步', review: '待补充' };
let expenseDraft, expenseFlash = '', attachmentExpense, attachmentBusy = false;
let currentStatus, currentReport, currentRecords, currentTax, currentExpenses, currentActivity, currentInvoices, currentSettlement, currentTaobaoSettlement;
let requestId = 0, chartObserver, auditSelection, auditFlash = '', mobileLanLink;
let settlementMonth = '', settlementShop = null, settlementKind = 'wallet', settlementOffset = 0, settlementAction = '', settlementError = '';
let settlementOrder = '', settlementOrderHash = '';
let settlementPlatform = 'all', settlementFeeCategory = '', settlementFeeOffset = 0, settlementDepositOffset = 0;
let settlementDepositPaging = false;
let financeHome, syncCalendar;

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (symbol) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[symbol]);
}

function money(value) {
  return value === null || value === undefined ? '—' : currency.format(value / 100);
}

function displayTime(value) {
  return value ? value.slice(0, 16).replace('T', ' ') : '—';
}

function dateOffset(date, days) {
  const value = new Date(`${date}T00:00:00Z`);
  value.setUTCDate(value.getUTCDate() + days);
  return value.toISOString().slice(0, 10);
}

function dateRange(today) {
  if (selection.period === 'custom') return [selection.start, selection.end];
  if (selection.period === 'month') return [`${today.slice(0, 7)}-01`, today];
  if (selection.period === 'quarter') {
    const month = Math.floor((Number(today.slice(5, 7)) - 1) / 3) * 3 + 1;
    return [`${today.slice(0, 5)}${String(month).padStart(2, '0')}-01`, today];
  }
  return [dateOffset(today, 1 - Number(selection.period)), today];
}

async function json(url, options) {
  const response = await fetch(url, options);
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || '无法读取本地服务');
  return value;
}

function post(path, data) {
  return json(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) });
}

function recordView(detail) {
  return post('/api/activity', { view: selection.page, detail }).catch(() => {});
}

async function load({ quiet = false } = {}) {
  const id = ++requestId;
  if (!quiet) content.setAttribute('aria-busy', 'true');
  try {
    const status = await json('/api/status');
    const [start, end] = dateRange(status.today);
    const query = new URLSearchParams({ start, end, shop: selection.shop });
    const reportCall = json(`/api/dashboard?${query}`);
    const recordsCall = selection.page === 'records'
      ? json(`/api/records?${query}&kind=${selection.kind}&offset=${selection.offset}`) : null;
    const taxQuery = new URLSearchParams();
    if (selection.taxYear) {
      taxQuery.set('year', selection.taxYear);
      taxQuery.set('quarter', selection.taxQuarter);
    }
    const taxCall = selection.page === 'tax' ? json(`/api/tax?${taxQuery}`) : null;
    const expenseQuery = new URLSearchParams({ start, end });
    if (selection.page === 'expenses') {
      expenseQuery.set('category', selection.category);
      expenseQuery.set('offset', selection.offset);
    }
    const expenseCall = ['expenses', 'overview'].includes(selection.page) ? json(`/api/expenses?${expenseQuery}`) : null;
    const auditCall = selection.page === 'activity' ? json(`/api/activity?offset=${selection.offset}`) : null;
    const invoiceCall = selection.page === 'invoices' ? json(`/api/invoices?${expenseQuery}&offset=${selection.offset}`) : null;
    const openingSettlement = selection.page === 'settlement';
    if (openingSettlement && !settlementMonth) {
      const previous = dateOffset(status.today.slice(0, 7) + '-01', -1).slice(0, 7);
      settlementMonth = previous < '2026-04' ? status.today.slice(0, 7) : previous;
    }
    const settlementQuery = new URLSearchParams(selection.page === 'overview' ? { summary: 1 }
      : { month: settlementMonth, shop: settlementShop || '', summary: settlementPlatform === 'all' ? 1 : 0 });
    const settlementCall = selection.page === 'overview' || (openingSettlement && settlementPlatform !== '1')
      ? json(`/api/settlement?${settlementQuery}`) : null;
    const taobaoQuery = new URLSearchParams({ month: settlementMonth, fee: settlementFeeCategory, fee_offset: settlementFeeOffset,
      deposit_offset: settlementDepositOffset });
    const taobaoCall = openingSettlement && settlementPlatform !== '56' ? json(`/api/taobao/reconciliation?${taobaoQuery}`)
      .catch((error) => ({ error: error.message })) : null;
    const [report, records, tax, expenses, activity, invoices, settlement, taobaoSettlement] = await Promise.all(
      [reportCall, recordsCall, taxCall, expenseCall, auditCall, invoiceCall, settlementCall, taobaoCall]);
    if (id !== requestId) return;
    currentStatus = status;
    currentReport = report;
    currentRecords = records;
    currentTax = tax;
    currentExpenses = expenses;
    currentActivity = activity;
    currentInvoices = invoices;
    currentSettlement = settlement;
    currentTaobaoSettlement = taobaoSettlement;
    $('#range-caption').textContent = `${start} 至 ${end}`;
    for (const field of $('#date-form').querySelectorAll('input')) {
      field.value = field.name === 'start' ? start : end;
      field.max = status.today;
    }
    drawPage();
    $('#download').href = tax ? `/api/tax.xlsx?year=${tax.year}&quarter=${tax.quarter}` : selection.page === 'expenses'
      ? '/api/expenses-template.xlsx' : `/api/report.xlsx?${query}`;
  } catch (error) {
    if (id !== requestId) return;
    showNotice(error.message);
    if (!quiet) content.innerHTML = `<p class="panel empty">${esc(error.message)}</p>`;
  } finally {
    if (id === requestId) content.setAttribute('aria-busy', 'false');
  }
}

function showNotice(message, tone = 'warning') {
  const notice = $('#notice');
  notice.textContent = message;
  notice.dataset.tone = tone;
  notice.hidden = !message;
}

function sourceGroups() {
  const groups = new Map();
  for (const feed of currentReport.feeds) {
    if (!groups.has(feed.number)) groups.set(feed.number, { ...feed, parts: [] });
    if (feed.kind) groups.get(feed.number).parts.push(feed);
  }
  return [...groups.values()];
}

function drawPage() {
  const page = selection.page;
  const status = currentStatus;
  const financeRoot = $('#finance-home');
  const showFinance = page === 'overview' && (status.demo || status.settlement_available || status.taobao_available || !status.configured);
  const financeWasVisible = !financeRoot.hidden;
  financeRoot.hidden = !showFinance;
  const calendarRoot = $('#sync-calendar-root');
  const calendarWasVisible = !calendarRoot.hidden;
  calendarRoot.hidden = page !== 'sources' || (!status.demo && !status.settlement_job?.enabled && !status.taobao_job?.enabled);
  content.hidden = showFinance;
  const problem = currentReport.feeds.some((feed) => feed.last_error) || status.error;
  $('#crumb').textContent = names[page];
  $('#page-title').textContent = names[page];
  $('#page-description').textContent = descriptions[page];
  for (const link of buttons('nav [data-page]')) {
    if (link.dataset.page === page) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  const top = $('#top-status');
  const settlement = status.settlement_job || {};
  top.dataset.tone = status.demo ? 'quiet' : problem || settlement.login_required ? 'warning'
    : status.configured || settlement.enabled ? 'ok' : 'quiet';
  const label = status.demo ? '演示数据' : settlement.login_required ? '千帆等待登录' : problem ? '同步有异常'
    : status.running || settlement.running || status.taobao_running ? '正在同步' : status.configured || settlement.enabled ? '自动同步已开启' : '等待平台授权';
  top.innerHTML = `<span class="dot"></span>${label}`;
  const shopFilter = page === 'overview' || page === 'records';
  const filters = shopFilter || page === 'expenses' || page === 'invoices';
  $('#expense-create').hidden = page !== 'expenses';
  $('#mobile-entry').hidden = !['overview', 'expenses'].includes(page);
  const lan = $('#mobile-lan-entry');
  lan.hidden = true;
  if (page === 'expenses' && status.mobile_lan) {
    mobileLanLink ||= json('/api/mobile-link');
    mobileLanLink.then(({ url }) => {
      if (url && selection.page === 'expenses') { lan.href = url; lan.hidden = false; }
    }).catch(() => { mobileLanLink = null; });
  }
  $('#invoice-open').hidden = !['tax', 'invoices'].includes(page);
  const download = $('#download');
  const exportReady = currentReport.feeds.some((feed) => feed.last_success)
    || (page === 'overview' && !selection.shop && (status.expense_at || status.expense_records));
  download.hidden = page !== 'tax' && page !== 'expenses' && (!filters || !exportReady);
  download.innerHTML = `<span aria-hidden="true">↓</span> ${page === 'tax' ? '下载申报辅助资料' : page === 'expenses' ? '下载支出表模板' : '下载核对表'}`;
  $('#filters').hidden = !filters;
  $('#shop').closest('label').hidden = !shopFilter;
  $('#range-caption').hidden = !filters;
  $('#shop').innerHTML = '<option value="">全部店铺</option>' + currentReport.shops.map((shop) =>
    `<option value="${esc(shop.number)}">${esc(shop.platform)} · ${esc(shop.name)}</option>`).join('');
  $('#shop').value = selection.shop;
  for (const button of buttons('[data-period]')) {
    button.setAttribute('aria-pressed', button.dataset.period === selection.period);
  }
  const warnings = [];
  if (status.demo) warnings.push(page === 'tax' ? '演示环境。税务口径和金额为独立示例。' : '演示环境，金额为模拟数据。');
  else if (['overview', 'records', 'sources'].includes(page)) {
    if (!status.configured && (page === 'records' || !settlement.enabled)) warnings.push('连接授权来源后，系统会自动同步账目明细。');
    else if (status.error) warnings.push(status.error);
    else if (problem) warnings.push('有同步任务需要关注。可在「数据同步」查看时间范围与错误原因。');
  }
  if (status.purchase_error) warnings.push(status.purchase_error);
  if (status.expense_error && ['expenses', 'sources'].includes(page)) warnings.push(status.expense_error);
  if (status.archive_error) warnings.push(status.archive_error);
  showNotice(warnings.join(' '), status.demo ? 'quiet' : 'warning');

  chartObserver?.disconnect();
  if (showFinance) {
    $('#filters').hidden = $('#range-caption').hidden = $('#download').hidden = true;
    financeHome ||= FinanceHome.mount(financeRoot, json, recordView, { submit: status.demo ? null : post });
    if (!financeWasVisible) {
      financeHome.refresh();
      financeHome.refreshSync();
    }
  } else if (page === 'overview') overview();
  else if (page === 'settlement') settlementPage();
  else if (page === 'records') recordsPage();
  else if (page === 'expenses') expensesPage();
  else if (page === 'tax') taxPage();
  else if (page === 'activity') activityPage();
  else if (page === 'invoices') invoicesPage();
  else {
    sourcesPage();
    if (!calendarRoot.hidden && !calendarWasVisible) {
      syncCalendar ||= SyncCenter.mount(calendarRoot, json, post, { calendar: true });
      syncCalendar.refresh();
    }
  }
}

function metricCard(label, value, note, emphasis = false) {
  return `<article class="card${emphasis ? ' emphasis' : ''}"><div class="card-label">${label}</div>
    <div class="card-value">${value}</div><p>${note}</p></article>`;
}

function groupStatus(group) {
  if (group.parts.some((part) => part.last_error)) return ['有异常', 'warning'];
  if (group.parts.length < 3 || group.parts.some((part) => !part.last_success)) return ['等待数据', 'quiet'];
  const yesterday = dateOffset(currentStatus.today, -1);
  if (group.parts.some((part) => part.through !== yesterday)) return ['正在补采', 'quiet'];
  return ['已同步', ''];
}

function overview() {
  const report = currentReport;
  const m = report.metrics;
  const groups = sourceGroups().filter((group) => !selection.shop || group.number === selection.shop);
  const ready = (kind) => groups.length && groups.every((group) => group.parts.some((p) => p.kind === kind && p.last_success));
  const shown = (kind, value) => ready(kind) ? money(value) : '—';
  const fees = m.missing_fee ? ` · ${integer.format(m.missing_fee)} 单缺平台费用` : '';
  const fullEnd = report.end === currentStatus.today ? dateOffset(report.end, -1) : report.end;
  const selected = groups.length && groups.every((group) => group.parts.length === 3 && group.parts.every((part) =>
    part.coverage_from && part.coverage_from <= report.start && part.through && part.through >= fullEnd));
  const sourceRows = groups.map((group) => {
    const [label, tone] = groupStatus(group);
    return `<div class="source-row"><div><strong>${esc(platformNames[group.platform])}</strong><small>${esc(group.name)}</small></div>
      <span class="chip ${tone}">${label}</span></div>`;
  }).join('');
  const cash = currentSettlement?.check;
  const cashNote = cash ? `${esc(cash.month)} · ${esc(cash.shop.name)} · ${settlementLabel(cash)} · 更新于 ${esc(displayTime(cash.saved_at))}`
    : '按店铺余额动账日统计';
  content.innerHTML = `<section class="panel cash-preview" aria-label="平台结算到账">
      <div><h2>平台结算到账</h2><p>${cashNote}</p></div>
      <div><span>实际净到账</span><strong>${money(cash?.actual)}</strong></div>
      <div><span>到账口径经营净额</span><strong>${cash?.cash_profit == null ? '待核算' : money(cash.cash_profit)}</strong></div>
      <a class="button secondary" href="#settlement">查看结算核对</a>
    </section><section class="cards" aria-label="经营指标">
      ${metricCard('订单实付', shown('orders', m.paid), ready('orders') ? `${integer.format(m.orders)} 笔已付订单` : '等待订单数据', true)}
      ${metricCard('成功退款', shown('refunds', m.refund), '按退款成功日期统计')}
      ${metricCard('平台账单净额', shown('bills', m.platform_net), '平台账单流入减流出')}
      ${metricCard('订单贡献利润（经营参考）', ready('refunds') ? money(m.contribution) : '—', `${integer.format(m.profit_orders)} 单成本与费用已匹配${fees}`)}
    </section>
    <div class="columns">
      <section class="panel">
        <div class="section-title"><h2>每日经营趋势</h2><span class="legend"><span><b class="paid"></b>实付</span><span><b class="refund"></b>退款</span></span></div>
        ${ready('orders') ? '<div class="chart-wrap"><canvas id="trend" role="img" aria-label="每日订单实付与成功退款走势，可在核对表中查看每日明细"></canvas></div>'
          : '<p class="empty">等待店铺同步，订单数据将在这里显示。</p>'}
        <p class="tip">${selected ? '按付款与退款各自的发生日期展示。今日数据随同步更新。' : '当前区间可能尚未同步完整，请查看各来源的覆盖日期。'}</p>
      </section>
      <div>
        <section class="panel"><div class="section-title"><h2>待关注</h2></div>
          <ul class="list"><li><span>缺采购成本的订单</span><strong>${ready('orders') ? integer.format(m.missing_cost) : '—'}</strong></li>
            <li><span>未匹配采购记录</span><strong>${currentStatus.purchase_at ? integer.format(m.unmatched_cost) : '—'}</strong></li>
            <li><span>待匹配账单</span><a href="#records/bills">${ready('bills') ? integer.format(m.unmatched_bill) : '查看账单'} →</a></li></ul>
        </section>
        <section class="panel"><div class="section-title"><h2>经营支出</h2><a class="chip" href="#expenses">查看支出</a></div>
          <p class="tip">${(currentStatus.expense_at || currentStatus.expense_records) && !selection.shop
            ? `本期发生 ${money(currentExpenses.totals.incurred)} · 实际付款 ${money(currentExpenses.totals.paid)}`
            : selection.shop ? '人员、厂房等费用按经营主体汇总。' : '等待同步非平台支出台账。'}</p></section>
        <section class="panel"><div class="section-title"><h2>店铺同步</h2><a class="chip" href="#sources">查看进度</a></div>
          ${sourceRows || '<p class="tip">连接数据来源后自动识别店铺。</p>'}</section>
      </div>
    </div>`;
  const canvas = $('#trend');
  if (canvas) {
    chartObserver = new ResizeObserver(() => drawChart(canvas, report.daily, ready('refunds')));
    chartObserver.observe(canvas);
  }
}

function drawChart(canvas, days, hasRefunds) {
  const width = canvas.clientWidth, height = canvas.clientHeight;
  if (!width || !height) return;
  const ratio = window.devicePixelRatio || 1;
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const ctx = canvas.getContext('2d');
  ctx.scale(ratio, ratio);
  ctx.font = '11px system-ui';
  const max = Math.max(100, ...days.map((d) => Math.max(d.paid, hasRefunds ? d.refund : 0)));
  const step = 10 ** Math.floor(Math.log10(max / 4));
  const tick = Math.ceil(max / (4 * step)) * step;
  const maximum = tick * 4;
  const left = ctx.measureText(integer.format(maximum / 100)).width + 15;
  const right = width - 13, bottom = height - 27, top = 11;
  const x = (index) => days.length <= 1 ? (left + right) / 2 : left + (right - left) * index / (days.length - 1);
  const y = (amount) => bottom - (bottom - top) * amount / maximum;
  ctx.fillStyle = '#596b75';
  ctx.strokeStyle = '#e2ebec';
  ctx.textAlign = 'right';
  for (let line = 0; line <= 4; line++) {
    const level = y(line * tick);
    ctx.fillText(integer.format(line * tick / 100), left - 8, level + 4);
    ctx.beginPath(); ctx.moveTo(left, level); ctx.lineTo(right, level); ctx.stroke();
  }
  const labels = Math.min(days.length, width < 410 ? 4 : 6);
  for (let label = 0; label < labels; label++) {
    const index = labels === 1 ? 0 : Math.round(label * (days.length - 1) / (labels - 1));
    ctx.textAlign = label === 0 ? 'left' : label === labels - 1 ? 'right' : 'center';
    ctx.fillText(days[index].date.slice(5).replace('-', '/'), x(index), height - 7);
  }
  for (const [key, ink, fill] of [['paid', '#0b8771', '#dbf3e8'], ['refund', '#c27b40', null]]) {
    if (key === 'refund' && !hasRefunds) continue;
    ctx.beginPath();
    days.forEach((day, index) => index ? ctx.lineTo(x(index), y(day[key])) : ctx.moveTo(x(index), y(day[key])));
    ctx.strokeStyle = ink;
    ctx.lineWidth = 2.25;
    ctx.lineJoin = 'round';
    ctx.stroke();
    if (fill) {
      ctx.lineTo(x(days.length - 1), bottom); ctx.lineTo(x(0), bottom); ctx.closePath();
      ctx.fillStyle = fill; ctx.globalAlpha = .5; ctx.fill(); ctx.globalAlpha = 1;
    }
    if (days.length < 20) {
      ctx.fillStyle = ink;
      days.forEach((day, index) => { ctx.beginPath(); ctx.arc(x(index), y(day[key]), 2.5, 0, Math.PI * 2); ctx.fill(); });
    }
  }
}

function recordValue(row, key) {
  if (moneyFields.has(key)) return money(row[key]);
  if (key === 'paid_at' || key === 'occurred') return displayTime(row[key]);
  if (key === 'status' && selection.kind === 'refunds') return row.status === 5 ? '退款成功' : `状态 ${row.status}`;
  return row[key] || '—';
}

function recordsPage() {
  const entries = currentRecords.rows;
  const active = selection.kind;
  const fields = columns[active];
  const table = entries.length ? `<div class="table-wrap"><table aria-label="${feedNames[active]}">
    <thead><tr>${fields.map(([key, label]) => `<th scope="col"${moneyFields.has(key) ? ' class="money"' : ''}>${label}</th>`).join('')}</tr></thead>
    <tbody>${entries.map((row) => `<tr>${fields.map(([key]) => `<td${moneyFields.has(key) ? ' class="money"' : ''}>${esc(recordValue(row, key))}</td>`).join('')}</tr>`).join('')}</tbody>
    </table></div>` : '<p class="empty">这个日期范围内没有可显示的明细。</p>';
  content.innerHTML = `<section class="panel"><div class="segmented tabs" aria-label="明细类型">
    ${Object.entries(feedNames).map(([kind, label]) => `<button type="button" data-kind="${kind}" aria-pressed="${kind === active}">${label}</button>`).join('')}
    </div>${table}
    <div class="pager"${!selection.offset && !currentRecords.more ? ' hidden' : ''}><button type="button" class="button secondary" data-offset="-50"${!selection.offset ? ' disabled' : ''}>上一页</button>
    <span>第 ${selection.offset / 50 + 1} 页</span><button type="button" class="button secondary" data-offset="50"${!currentRecords.more ? ' disabled' : ''}>下一页</button></div></section>`;
}

function expensesPage() {
  const { totals, categories, rows, more } = currentExpenses;
  const ready = Boolean(currentStatus.expense_at || currentStatus.expense_records);
  const options = [...expenseCategories, '待分类'];
  const status = currentStatus.demo ? '演示台账' : currentStatus.expense_at ? `最近读取 ${displayTime(currentStatus.expense_at)}`
    : currentStatus.expense_records ? '已保存页面登记 · 可同时连接 Excel 台账' : '等待本地支出表';
  const table = rows.length ? `<div class="table-wrap"><table aria-label="非平台经营支出"><thead><tr>
    <th scope="col">发生日期</th><th scope="col">分类</th><th scope="col">摘要</th><th scope="col" class="money">费用金额</th>
    <th scope="col">付款日期</th><th scope="col" class="money">已付金额</th><th scope="col">凭证</th><th scope="col">来源</th>
    </tr></thead><tbody>${rows.map((row) => `<tr><td class="nowrap">${esc(row.occurred)}</td>
    <td><span class="chip ${row.category === '待分类' ? 'warning' : 'quiet'}">${esc(row.category)}</span></td>
    <td><strong>${esc(row.description)}</strong><small class="expense-payee">${esc(row.payee || row.number)}</small></td>
    <td class="money">${money(row.amount)}</td><td class="nowrap">${esc(row.paid_on || '—')}</td><td class="money">${money(row.paid_amount)}</td>
    <td><button type="button" class="chip edit-expense" data-attach-expense="${esc(row.number)}" aria-label="${esc(row.description)}的附件">附件${row.attachment_count ? ` ${row.attachment_count}` : ''}</button>
    ${row.voucher ? `<small class="expense-payee">${esc(row.voucher)}</small>` : !row.attachment_count ? '<small class="expense-payee">待补凭证</small>' : ''}</td>
    <td><button type="button" class="chip edit-expense" data-edit-expense="${esc(row.number)}" aria-label="编辑${esc(row.description)}">编辑</button>
    <small class="expense-payee">${row.origin === 'workbook' ? (row.local_override ? 'Excel · 已本地调整' : 'Excel 台账') : '页面登记'}</small></td></tr>`).join('')}</tbody></table></div>`
    : `<p class="empty">${ready ? '这个日期和分类下没有经营支出。' : '可以先登记一笔支出，也可以连接现有 Excel 台账。'}</p>`;
  content.innerHTML = `${expenseFlash ? `<p class="notice expense-flash" role="status">${esc(expenseFlash)}</p>` : ''}
    <section class="cards" aria-label="支出指标">
    ${metricCard('本期发生费用', ready ? money(totals.incurred) : '—', ready ? `${integer.format(totals.count)} 笔费用` : '等待数据来源', true)}
    ${metricCard('本期实际付款', ready ? money(totals.paid) : '—', '按付款日期统计')}
    ${metricCard('本期费用未付', ready ? money(totals.unpaid) : '—', '截至所选区间结束日')}
    ${metricCard('待补凭证', ready ? `${integer.format(totals.missing_voucher)} 笔` : '—', ready ? `${integer.format(totals.uncategorized)} 笔待分类` : '等待数据来源')}
    </section>
    <section class="panel"><div class="section-title"><h2>支出明细</h2>
      <label class="shop-select"><span class="sr-only">支出分类</span><select id="expense-category"><option value="">全部分类</option>
      ${options.map((name) => `<option value="${name}"${selection.category === name ? ' selected' : ''}>${name}</option>`).join('')}</select></label></div>
      ${categories.length ? `<div class="expense-categories">${categories.map((item) => `<button type="button" class="chip quiet" data-expense-category="${esc(item.category)}"
        aria-pressed="${selection.category === item.category}">${esc(item.category)} <strong>${money(item.amount)}</strong></button>`).join('')}</div>` : ''}
      ${table}<div class="pager"${!selection.offset && !more ? ' hidden' : ''}><button type="button" class="button secondary" data-offset="-50"${!selection.offset ? ' disabled' : ''}>上一页</button>
      <span>第 ${selection.offset / 50 + 1} 页</span><button type="button" class="button secondary" data-offset="50"${!more ? ' disabled' : ''}>下一页</button></div>
      <p class="tip">${esc(status)}${currentStatus.expense_source ? ` · ${esc(currentStatus.expense_source)}` : ''}</p>
    </section>`;
}

function updateExpensePayment() {
  const paid = expenseForm.elements.payment.value === 'paid';
  $('#expense-paid-date').hidden = !paid;
  $('#expense-paid-amount').hidden = !paid;
  expenseForm.elements.paid_on.disabled = expenseForm.elements.paid_amount.disabled = !paid;
  expenseForm.elements.paid_on.required = paid;
  if (paid && !expenseForm.elements.paid_on.value) expenseForm.elements.paid_on.value = expenseForm.elements.occurred.value;
}

function openExpense(row) {
  const fields = expenseForm.elements;
  expenseForm.reset();
  expenseDraft = row ? { number: row.number, revision: row.revision } : { id: crypto.randomUUID(), revision: 0 };
  $('#expense-remove').hidden = !row;
  $('#expense-remove-check').hidden = true;
  $('#expense-dialog-title').textContent = row ? '编辑支出' : '登记支出';
  $('#expense-form-note').hidden = !currentStatus.demo;
  $('#expense-form-error').hidden = true;
  fields.occurred.value = row?.occurred || currentStatus.today;
  fields.occurred.max = fields.paid_on.max = currentStatus.today;
  fields.description.value = row?.description || '';
  fields.amount.value = row ? (row.amount / 100).toFixed(2) : '';
  fields.category.value = row?.origin === 'workbook' ? row.category : row?.source_category || '';
  fields.payee.value = row?.payee || '';
  fields.voucher.value = row?.voucher || '';
  fields.payment.value = row?.paid_on ? 'paid' : 'unpaid';
  fields.paid_on.value = row?.paid_on || '';
  fields.paid_amount.value = row?.paid_on && row.paid_amount !== row.amount ? (row.paid_amount / 100).toFixed(2) : '';
  updateExpensePayment();
  expenseDialog.showModal();
}

$('#expense-entry-category').insertAdjacentHTML('beforeend', [...expenseCategories, '待分类'].map((name) => `<option>${name}</option>`).join(''));
$('#expense-create').addEventListener('click', () => openExpense());
$('#expense-close').addEventListener('click', () => expenseDialog.close());
expenseForm.elements.payment.addEventListener('change', updateExpensePayment);
expenseDialog.addEventListener('cancel', (event) => {
  if ($('#expense-save').disabled) event.preventDefault();
});
$('#expense-remove').addEventListener('click', () => {
  $('#expense-remove-check').hidden = false;
  $('#expense-remove-cancel').focus();
});
$('#expense-remove-cancel').addEventListener('click', () => {
  $('#expense-remove-check').hidden = true;
  $('#expense-remove').focus();
});
$('#expense-remove-confirm').addEventListener('click', async () => {
  const controls = ['expense-remove', 'expense-remove-confirm', 'expense-remove-cancel', 'expense-save',
    'expense-save-attachment', 'expense-close'].map((id) => $(`#${id}`));
  for (const control of controls) control.disabled = true;
  try {
    await post('/api/expenses/delete', expenseDraft);
    expenseDialog.close();
    expenseFlash = '支出已移到回收站，可在「操作日志」恢复。';
    selection.offset = 0;
    load();
  } catch (error) {
    $('#expense-form-error').textContent = error.message;
    $('#expense-form-error').hidden = false;
  } finally {
    for (const control of controls) control.disabled = false;
  }
});
expenseForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const save = $('#expense-save');
  if (save.disabled) return;
  const attach = event.submitter === $('#expense-save-attachment');
  const error = $('#expense-form-error');
  const input = Object.fromEntries(new FormData(expenseForm));
  if (input.payment === 'unpaid') input.paid_on = input.paid_amount = '';
  delete input.payment;
  error.hidden = true;
  save.disabled = $('#expense-save-attachment').disabled = $('#expense-close').disabled = $('#expense-remove').disabled = true;
  $('#expense-remove-check').hidden = true;
  save.textContent = '正在保存…';
  try {
    const result = await post('/api/expenses', { ...input, ...expenseDraft });
    expenseFlash = expenseDraft.revision ? '支出已更新。' : '支出已登记。';
    expenseDialog.close();
    const [start, end] = dateRange(currentStatus.today);
    if (result.occurred < start || result.occurred > end) {
      Object.assign(selection, { period: 'custom', start: result.occurred, end: result.occurred });
    }
    Object.assign(selection, { category: '', offset: 0 });
    load();
    if (attach) openAttachments(result.number, input.description);
  } catch (issue) {
    error.textContent = issue.message;
    error.hidden = false;
  } finally {
    save.disabled = $('#expense-save-attachment').disabled = $('#expense-close').disabled = $('#expense-remove').disabled = false;
    save.textContent = '保存支出';
  }
});

async function listAttachments(number) {
  const query = new URLSearchParams({ expense: number });
  const { files } = await json(`/api/expense-attachments?${query}`);
  if (number !== attachmentExpense || !attachmentDialog.open) return;
  $('#attachment-list').innerHTML = files.length ? files.map((item) => {
    const url = `/api/expense-attachments/file?id=${encodeURIComponent(item.id)}`;
    const size = item.size >= 1024 * 1024 ? `${(item.size / 1024 ** 2).toFixed(1)} MB` : `${Math.ceil(item.size / 1024)} KB`;
    return `<li><div class="attachment-file"><strong>${esc(item.name)}</strong><small>${item.kind === 'invoice' ? '发票' : '附件'} · ${size}</small></div>
      <div class="attachment-actions">${item.preview_type ? `<a href="${url}&amp;preview=1" target="_blank" rel="noopener">预览</a>` : ''}<a href="${url}">下载</a></div></li>`;
  }).join('') : '<li>暂无附件。</li>';
}

function openAttachments(number, description) {
  attachmentExpense = number;
  attachmentForm.reset();
  $('#attachment-expense').textContent = description;
  $('#attachment-status').textContent = '';
  $('#attachment-list').innerHTML = '<li>正在读取附件…</li>';
  attachmentDialog.showModal();
  listAttachments(number).catch((error) => { $('#attachment-status').textContent = error.message; });
}

$('#attachment-close').addEventListener('click', () => attachmentDialog.close());
attachmentDialog.addEventListener('cancel', (event) => { if (attachmentBusy) event.preventDefault(); });
attachmentForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (attachmentBusy) return;
  const fileInput = $('#attachment-files');
  const kind = $('#attachment-kind');
  const status = $('#attachment-status');
  const number = attachmentExpense;
  attachmentBusy = $('#attachment-close').disabled = $('#attachment-save').disabled = fileInput.disabled = kind.disabled = true;
  status.textContent = '正在上传…';
  try {
    const result = await uploadExpenseFiles('/api/expense-attachments', number, kind.value, fileInput.files);
    if (!result.errors.length) fileInput.value = '';
    status.textContent = result.errors.length ? result.errors.join('；') : `已保存 ${result.saved.length} 个文件。`;
    if (result.saved.length) {
      await listAttachments(number);
      load({ quiet: true });
    }
  } catch (error) {
    status.textContent = error.message;
  } finally {
    attachmentBusy = $('#attachment-close').disabled = $('#attachment-save').disabled = fileInput.disabled = kind.disabled = false;
  }
});

function sourcesPage() {
  const status = currentStatus;
  const taobao = status.taobao_job;
  const latest = taobao?.last_manual;
  const metricNames = { sales: '营业额', refunds: '退款金额', net: '货款净到账', withdrawn: '提现成功' };
  const taobaoState = taobao?.running ? `正在同步 ${taobao.target}`
    : taobao?.login_required ? '等待登录千牛' : taobao?.message || '每日自动同步，月单发布后核对';
  const taobaoResult = [latest?.target, latest?.message,
    latest?.missing?.length ? `待补齐 ${latest.missing.map((kind) => metricNames[kind]).join('、')}` : ''].filter(Boolean).join(' · ');
  const groups = sourceGroups();
  const syncSections = groups.map((group) => `<section class="panel"><div class="section-title">
      <h2>${esc(platformNames[group.platform])} · ${esc(group.name)}</h2></div>
      ${['orders', 'refunds', 'bills'].map((kind) => {
        const feed = group.parts.find((part) => part.kind === kind);
        return `<div class="source-row"><div><strong>${feedNames[kind]}</strong>
          <small>${feed?.last_success ? `最近成功 ${esc(displayTime(feed.last_success))}` : '等待首次成功同步'}</small>
          ${feed?.last_error ? `<small class="source-error">${esc(feed.last_error)}</small>` : ''}</div>
          <span class="chip ${feed?.last_error ? 'warning' : feed?.through ? '' : 'quiet'}">${feed?.through ? `完整至 ${esc(feed.through)}` : '待同步'}</span></div>`;
      }).join('')}</section>`).join('');
  content.innerHTML = `<p class="sources-intro">${status.settlement_job?.enabled || taobao?.enabled
    ? '查看各平台的同步状态与本地数据来源。' : status.configured
    ? `程序每 ${status.interval} 分钟同步一次，启动后自动补采。` : '平台取数需要配置已授权的连接。'}</p>
    <div class="columns warehouse">${status.settlement_job?.enabled ? `<section class="panel"><h2>小红书 · 千帆自动同步</h2>
      ${settlementSyncNotice(status.settlement_job)}<p class="tip"><a href="#settlement">查看结算核对 →</a></p></section>` : ''}
    ${taobao?.enabled ? `<section class="panel"><h2>淘宝 · 千牛自动同步</h2>
      <p class="tip" role="status">${esc(taobaoState)} · ${taobao.last_success
        ? `最近成功 ${esc(displayTime(taobao.last_success))}` : '等待首次后台同步'}</p>
      ${taobaoResult ? `<p class="tip">${esc(taobaoResult)}</p>` : ''}
      <p class="tip"><a href="?platform=1#sources">查看淘宝同步日历 →</a></p></section>` : ''}
    ${syncSections}
    <section class="panel"><h2>本地采购表</h2><p class="tip">${status.purchase_at ? `最近成功读取 ${esc(displayTime(status.purchase_at))}`
      : status.purchase ? '等待程序读取采购表。' : '可从启动配置指定现用的采购 Excel。'}</p></section>
    <section class="panel"><h2>经营支出台账</h2><p class="tip">${status.expense_at ? `最近成功读取 ${esc(displayTime(status.expense_at))}`
      : '等待本地经营支出表。'}</p><p class="tip"><a href="#expenses">查看经营支出 →</a></p></section>
    ${status.quarter_archived ? `<section class="panel"><h2>季度核对表</h2><p class="tip">最近归档于 ${esc(status.quarter_archived)}，保存在本地 reports 目录。</p></section>` : ''}</div>`;
}

function taxPage() {
  const tax = currentTax;
  const vat = tax.vat;
  const income = tax.income;
  const surtax = vat?.surcharges;
  const thisYear = Number(currentStatus.today.slice(0, 4));
  const thisQuarter = Math.ceil(Number(currentStatus.today.slice(5, 7)) / 3);
  const quarters = Array.from({ length: 4 }, (_, index) => index + 1);
  const yearValues = [...new Set([thisYear, thisYear - 1, thisYear - 2, tax.year])].sort((a, b) => b - a);
  const asOf = tax.as_of ? `测算数据截至 ${tax.as_of}` : '等待已核对的税务数据';
  const excess = (vat?.excess_prepaid || 0) + (income?.excess_prepaid || 0);
  const rows = [
    ['合计不含税销售额', vat?.total_sales],
    ['起征点免税销售额', vat?.exempt_sales],
    ['已预缴增值税', vat?.prepaid],
    ['本年累计应纳税所得额', income?.taxable_ytd],
    ['经营所得个税减半优惠', income?.relief],
    ['本年累计已预缴经营所得个税', income?.prepaid_ytd],
  ];
  content.innerHTML = `<div class="filters tax-filter">
    <div class="filter-right"><label class="shop-select"><span class="sr-only">申报年度</span>
    <select id="tax-year">${yearValues.map((year) => `<option value="${year}"${year === tax.year ? ' selected' : ''}>${year} 年</option>`).join('')}</select></label>
    <div class="segmented" aria-label="申报季度">${quarters.map((quarter) => `<button type="button" data-quarter="${quarter}"
      aria-pressed="${tax.quarter === quarter}"${tax.year === thisYear && quarter > thisQuarter ? ' disabled' : ''}>第 ${quarter} 季度</button>`).join('')}</div></div>
    <span class="chip ${tax.closed ? 'quiet' : ''}">${tax.closed ? '季度已结束' : '季度进行中'}</span></div>
    <p class="range-caption">${tax.start} 至 ${tax.end} · ${tax.taxpayer ? esc(tax.taxpayer) : '纳税主体待确认'} · ${asOf}</p>
    <section class="cards" aria-label="税费测算">
    ${metricCard('本期预计应补', money(tax.total), tax.total === null ? '待各税种数据齐全' : '仅供申报复核', true)}
    ${metricCard('增值税', money(vat?.due), '按主体汇总不含税销售额')}
    ${metricCard('附加税费', money(surtax?.total), '城建税与教育费附加')}
    ${metricCard('经营所得个税', money(income?.due), '按本年累计所得扣除已预缴')}
    </section>
    ${excess ? '<p class="notice">有税种的已预缴金额高于测算额，请核对历史预缴与税务局记录。</p>' : ''}
    <div class="columns tax-columns">
      <section class="panel"><div class="section-title"><h2>申报前核对</h2><span class="chip quiet">${tax.checks.filter((item) => !item.ready).length} 项待核对</span></div>
      ${tax.checks.map((item) => `<div class="source-row tax-check"><div><strong>${esc(item.label)}</strong><small>${esc(item.detail)}</small></div>
        <span class="chip ${item.ready ? '' : 'warning'}">${item.ready ? '已就绪' : '待核对'}</span></div>`).join('')}</section>
      <div><section class="panel"><div class="section-title"><h2>测算依据</h2></div><ul class="list tax-amounts">
        ${rows.map(([label, value]) => `<li><span>${label}</span><strong>${money(value)}</strong></li>`).join('')}</ul>
        <p class="tip">平台付款、退款用于经营核对。纳税测算读取已核对的税务口径。</p></section>
      <section class="panel"><div class="section-title"><h2>申报资料</h2></div>
        <p class="tip">辅助表用于小规模增值税及附加税费、经营所得预缴复核。年度汇算另按适用表单办理。</p>
        <p class="tip">正式申报在电子税务局复核并提交。</p>
        <details class="tax-policy"><summary>查看政策依据</summary><ul class="list">${tax.policy.map((rule) =>
          `<li><a href="${esc(rule.url)}" target="_blank" rel="noopener noreferrer">${esc(rule.name)}</a></li>`).join('')}</ul></details>
      </section></div>
    </div>`;
}

function pageButtons(more) {
  return !more && !selection.offset ? '' : `<div class="pager"><button type="button" class="button secondary" data-offset="-50"${!selection.offset ? ' disabled' : ''}>上一页</button>
    <span>第 ${selection.offset / 50 + 1} 页</span><button type="button" class="button secondary" data-offset="50"${!more ? ' disabled' : ''}>下一页</button></div>`;
}

function invoicesPage() {
  const data = currentInvoices;
  const guide = '登录后选择「我要办税 → 发票使用 → 发票开具」。';
  if (!data.configured) {
    content.innerHTML = `<section class="panel invoice-empty"><h2>开具发票</h2><p>${guide}</p><hr>
      <h2>已开发票</h2><p>尚未连接授权的发票数据接口。连接后，已开发票会自动同步到这里。</p></section>`;
    return;
  }
  const list = data.rows.length ? `<div class="table-wrap"><table aria-label="已开发票"><thead><tr>
    <th scope="col">开票日期</th><th scope="col">发票号码</th><th scope="col">开票主体</th><th scope="col">购买方</th>
    <th scope="col">票种</th><th scope="col">状态</th><th scope="col" class="money">价税合计</th><th scope="col" class="money">税额</th>
    </tr></thead><tbody>${data.rows.map((item) => `<tr><td class="nowrap">${esc(item.issued)}</td><td>${esc(item.number)}</td>
    <td>${esc(item.taxpayer)}</td><td>${esc(item.buyer || '—')}</td><td>${esc(item.kind)}</td><td>${esc(item.status)}</td>
    <td class="money">${money(item.total)}</td><td class="money">${money(item.tax)}</td></tr>`).join('')}</tbody></table></div>`
    : '<p class="empty">所选日期内暂无已同步的发票。</p>';
  content.innerHTML = `<p class="tip">${guide}</p>${data.error ? `<p class="notice">${esc(data.error)}</p>` : ''}
    <section class="cards invoice-cards" aria-label="发票指标">
      ${metricCard('发票张数', integer.format(data.totals.count), '已同步的发票', true)}
      ${metricCard('价税合计', money(data.totals.total), '按开票日期统计')}
    </section><section class="panel"><div class="section-title"><h2>已开发票</h2>
      <span class="chip quiet">${data.syncing ? '历史记录同步中' : data.at ? `更新于 ${esc(displayTime(data.at))}` : '等待首次同步'}</span></div>
     ${list}${pageButtons(data.more)}<p class="tip">同步范围从 ${esc(data.from)} 起。</p></section>`;
}

function activityPage() {
  const { rows, more } = currentActivity;
  const list = rows.length ? `<div class="table-wrap"><table aria-label="操作日志"><thead><tr><th scope="col">时间</th>
    <th scope="col">操作人</th><th scope="col">操作</th><th scope="col">内容</th><th scope="col">详情</th></tr></thead>
    <tbody>${rows.map((entry) => `<tr><td class="nowrap">${esc(entry.occurred_at.slice(0, 19).replace('T', ' '))}</td>
    <td>${esc(entry.actor)}</td><td>${esc(activityActions[entry.action] || entry.action)}</td><td>${esc(entry.label)}</td>
    <td>${entry.after ? `<button type="button" class="chip edit-expense" data-audit-event="${entry.id}">查看变更</button>` : '—'}</td></tr>`).join('')}</tbody></table></div>`
    : '<p class="empty">暂无操作记录。</p>';
  content.innerHTML = `${auditFlash ? `<p class="notice expense-flash" role="status">${esc(auditFlash)}</p>` : ''}
    <section class="panel">${list}${pageButtons(more)}</section>`;
}

function openAudit(entry) {
  auditSelection = entry;
  const before = entry.before || {};
  const after = entry.after || {};
  const fields = entry.entity === 'expense' ? { description: '摘要', occurred: '发生日期', category: '分类', payee: '收款方',
    amount: '费用金额', paid_on: '付款日期', paid_amount: '已付金额', voucher: '凭证', deleted: '记录状态' }
    : { name: '文件名', kind: '用途', deleted: '文件状态' };
  const value = (key, data) => data[key] == null ? '—' : key === 'deleted' ? (data[key] ? '已移除' : '保留')
    : ['amount', 'paid_amount'].includes(key) ? money(data[key]) : key === 'kind' ? (data[key] === 'invoice' ? '发票' : '附件') : data[key] || '—';
  const changes = Object.entries(fields).filter(([key]) => before[key] !== after[key]);
  $('#audit-label').textContent = `${entry.label} · ${entry.actor}`;
  $('#audit-changes').innerHTML = changes.length ? `<div class="table-wrap"><table aria-label="修改前后"><thead><tr>
    <th scope="col">字段</th><th scope="col">操作前</th><th scope="col">操作后</th></tr></thead><tbody>
    ${changes.map(([key, label]) => `<tr><th scope="row">${label}</th><td>${esc(value(key, before))}</td><td>${esc(value(key, after))}</td></tr>`).join('')}</tbody></table></div>`
    : '<p class="tip">没有可显示的字段变更。</p>';
  $('#audit-error').hidden = true;
  $('#audit-restore').hidden = !entry.can_restore;
  $('#audit-restore-check').hidden = true;
  auditDialog.showModal();
}

$('#audit-close').addEventListener('click', () => auditDialog.close());
auditDialog.addEventListener('cancel', (event) => { if ($('#audit-restore').disabled) event.preventDefault(); });
$('#audit-restore').addEventListener('click', () => {
  const entry = auditSelection;
  const operation = entry.before ? '恢复到这次操作前的状态？' : '这次操作前没有这条记录。要把它移到回收站吗？';
  const newer = entry.current_revision > entry.after.revision ? '这条记录还有后续变更。本次恢复会覆盖这些变更。' : '';
  $('#audit-restore-note').textContent = `${operation}${newer}恢复也会记入操作日志。`;
  $('#audit-restore-check').hidden = false;
  $('#audit-restore').hidden = true;
  $('#audit-restore-cancel').focus();
});
$('#audit-restore-cancel').addEventListener('click', () => {
  $('#audit-restore-check').hidden = true;
  $('#audit-restore').hidden = false;
  $('#audit-restore').focus();
});
$('#audit-restore-confirm').addEventListener('click', async () => {
  const entry = auditSelection;
  const restore = $('#audit-restore');
  const error = $('#audit-error');
  restore.disabled = $('#audit-close').disabled = $('#audit-restore-confirm').disabled = $('#audit-restore-cancel').disabled = true;
  try {
    await post('/api/activity/restore', { event: entry.id, revision: entry.current_revision });
    auditDialog.close();
    auditFlash = '已恢复，恢复操作已记录。';
    selection.offset = 0;
    load();
  } catch (issue) {
    error.textContent = issue.message;
    error.hidden = false;
  } finally {
    restore.disabled = $('#audit-close').disabled = $('#audit-restore-confirm').disabled = $('#audit-restore-cancel').disabled = false;
  }
});

const settlementTabs = {
  wallet: ['余额流水', [['occurred', '动账时间'], ['kind', '交易类型'], ['label', '分项'], ['input', '收入'],
    ['output', '支出'], ['balance', '动账后余额'], ['order', '关联订单']]],
  orders: ['订单结算', [['occurred', '平台结算时间'], ['kind', '类型'], ['order', '关联订单'],
    ['gross', '货款／退款'], ['charges', '扣费／冲回'], ['net', '结算净额']]],
  services: ['其他服务款', [['occurred', '平台结算时间'], ['kind', '费用项目'], ['order', '关联订单'],
    ['net', '净额'], ['linked', '余额关联']]],
};

function settlementValue(row, key) {
  if (key === 'linked') return row.linked ? '已匹配' : '待核对';
  if (key === 'order') return row.order ? `…${esc(row.order.slice(-8))}` : '—';
  if (key === 'input') return money(row.income);
  if (key === 'output') return money(row.expense);
  if (['gross', 'charges', 'net', 'balance'].includes(key)) return money(row[key]);
  return esc(row[key]);
}

function settlementLabel(item) {
  return item.verified ? '月度已核对' : item.through ? `余额动账截至 ${item.through}` : '月度待核对';
}

function settlementSyncNotice(job) {
  if (!job.enabled) return '';
  const last = job.last_success ? `最近成功 ${displayTime(job.last_success)}` : '等待首次后台同步';
  const state = job.running ? `正在同步 ${job.target}` : job.error ? `${job.period || ''} ${job.error}`
    : '每日自动采集，平台月单发布后自动核对';
  return `<p class="tip" role="status">${esc(state)} · ${esc(last)}
    ${job.next && !job.login_required && !job.running ? ` · 将于 ${esc(displayTime(job.next))} 后重试` : ''}</p>
    ${job.login_required ? `<button type="button" class="button secondary" data-settlement-action="browser"${settlementAction || job.running ? ' disabled' : ''}>登录千帆</button>` : ''}`;
}

function settlementLine(label, value) {
  return `<li><span>${esc(label)}</span><strong>${money(value)}</strong></li>`;
}

function taobaoDailyExpenses(data) {
  const [general, logistics] = data.daily_expenses;
  const status = !general.days ? '待同步' : general.days < data.month_days ? '部分日期已采集'
    : data.expense_state === 'available' || data.expense_state === 'empty' ? '可与月账单复核' : '已采集 · 待月账单复核';
  return `<section class="panel"><div class="section-title"><h2>支出日账单</h2><span class="chip quiet">${status}</span></div>
    <ul class="list">${settlementLine('结算通用账单扣费', general.charge)}${settlementLine('结算通用账单退费', general.refund)}
      ${settlementLine('物流费用通用账单金额', logistics.amount)}</ul>
    <p class="tip">结算通用 ${general.days}/${data.month_days} 天 · 物流费用 ${logistics.days}/${data.month_days} 天</p>
    ${general.groups.length ? `<div class="table-wrap"><table aria-label="日账单费用分类"><thead><tr><th>费用类型</th><th>扣费</th><th>退费</th><th>日月差额</th></tr></thead>
      <tbody>${general.groups.map(row => `<tr><td>${esc(row.name)}</td><td>${money(row.charge)}</td><td>${money(row.refund)}</td>
        <td>${row.charge_gap == null ? '待复核' : `扣费 ${money(row.charge_gap)} · 退费 ${money(row.refund_gap)}`}</td></tr>`).join('')}</tbody></table></div>` : ''}
    ${data.daily_expenses.filter(source => source.days).map(source => `<details class="settlement-detail"><summary>按日查看${esc(source.label)}</summary>
      <div class="table-wrap"><table aria-label="${esc(source.label)}按日查看"><thead><tr><th>日期</th>${source.logistics ? '<th>账单金额</th>' : '<th>扣费</th><th>退费</th>'}</tr></thead>
      <tbody>${source.daily.map(row => `<tr><td>${esc(row.date)}</td>${source.logistics ? `<td>${money(row.amount)}</td>` : `<td>${money(row.charge)}</td><td>${money(row.refund)}</td>`}</tr>`).join('')}</tbody></table></div></details>`).join('')}
  </section>`;
}

function taobaoDeposit(data) {
  const deposit = data.deposit;
  const labels = { compensation: '平台赔付', refund: '售后退款出账', transfer: '资金划转', unclassified: '待归类' };
  const rows = deposit.entries.map(row => `<tr><td>${esc(displayTime(row.occurred))}</td><td>${esc(row.name)}</td>
    <td>${esc(row.linked_refund ? '已关联退款' : labels[row.classification])}</td><td>${money(row.amount)}</td><td>${money(row.balance)}</td>
    <td>${row.order_label ? '…' + esc(row.order_label) : '—'}</td></tr>`).join('');
  return `<section class="panel"><div class="section-title"><h2>保证金流水</h2><span class="chip quiet">${deposit.days ? `${deposit.count} 笔` : '待同步'}</span></div>
    <ul class="list">${settlementLine('赔付支出', deposit.compensation)}${settlementLine('赔付退回', deposit.compensation_returns)}
      ${settlementLine('售后出账', deposit.refunds)}${settlementLine('其中已关联退款成功记录', deposit.matched_refunds)}
      ${settlementLine('充值划入', deposit.recharge)}${settlementLine('退回等划出', deposit.returned)}
      ${deposit.unclassified_out ? settlementLine('待归类支出', deposit.unclassified_out) : ''}
      ${settlementLine('最后一笔流水后余额', deposit.closing)}</ul>
    <p class="tip">已采 ${deposit.days}/${data.month_days} 天。售后出账与退款成功记录关联，退款金额只计一次。</p>
    ${rows ? `<details class="settlement-detail"${settlementDepositPaging ? ' open' : ''}><summary>查看保证金逐笔明细</summary><div class="table-wrap"><table aria-label="保证金逐笔明细">
      <thead><tr><th>完成时间</th><th>原因</th><th>分类</th><th>收支</th><th>余额</th><th>订单尾号</th></tr></thead><tbody>${rows}</tbody></table></div>
      ${settlementDepositOffset || deposit.more ? `<div class="pager"><button type="button" class="button secondary" data-settlement-deposit-step="-30"${settlementDepositOffset ? '' : ' disabled'}>上一页</button><button type="button" class="button secondary" data-settlement-deposit-step="30"${deposit.more ? '' : ' disabled'}>下一页</button></div>` : ''}</details>` : ''}</section>`;
}

function taobaoSettlementPage(data) {
  if (!data || data.error) return `<p class="panel empty" role="status">${esc(data?.error || '暂未取得淘宝结算数据')}</p>`;
  const fees = data.fees;
  const expenseState = { empty: '已确认无支出', pending: '支出账单待确认', error: '支出账单查询失败' };
  const balance = data.account;
  const summary = [['期初余额', balance.opening], ['本月入账', balance.income], ['本月扣款', balance.expense],
    ['本月提现成功（单列）', balance.withdrawn], ['期末余额', balance.closing], ['余额差额', balance.gap]];
  const selected = fees.groups.find((row) => row.name === settlementFeeCategory);
  const rows = fees.entries.map((row) => `<tr><td>${esc(row.name)}</td><td>${row.direction === 'refund' ? '退费' : '扣费'}</td>
    <td>${esc(row.bill_day || row.bill_month)}</td><td>${esc(row.channel || '—')}</td><td>${esc(displayTime(row.posted_at))}</td><td>${money(row.amount)}</td>
    <td>${row.matched ? `已匹配 · ${esc(row.match_basis)}` : '待核对'}${row.reference ? ` · …${esc(row.reference)}` : ''}</td></tr>`).join('');
  return `<p class="range-caption">${esc(data.shop || '淘宝')} · ${esc(data.month)}</p>
    <div class="columns settlement-columns">
      <section class="panel"><div class="section-title"><h2>余额核对</h2><span class="chip quiet">聚合结算账户</span></div>
        <p class="tip">${esc(data.message)}</p><ul class="list">${summary.map(([label, value]) => settlementLine(label, value)).join('')}</ul>
        <p class="tip">每日流水 ${data.movement_days}/${data.month_days} 天 · 提现记录 ${balance.withdrawal_days}/${data.month_days} 天</p></section>
      <section class="panel"><div class="section-title"><h2>费用核对</h2><span class="chip quiet">${esc(expenseState[data.expense_state] || fees.label)}</span></div>
        <ul class="list">${settlementLine('账单扣费', fees.charge)}${settlementLine('账单退费', fees.refund)}
          ${settlementLine('已匹配扣费', fees.matched_charge)}${settlementLine('已匹配退费', fees.matched_refund)}
          ${settlementLine('待核对扣费', fees.pending_charge)}${settlementLine('待核对退费', fees.pending_refund)}</ul>
        ${fees.message ? `<p class="tip">${esc(fees.message)}</p>` : ''}</section>
    </div>
    <div class="columns settlement-columns">${taobaoDailyExpenses(data)}${taobaoDeposit(data)}</div>
    ${fees.groups.length ? `<section class="panel"><div class="section-title"><h2>费用明细</h2></div>
      <div class="table-wrap"><table aria-label="淘宝费用分类"><thead><tr><th scope="col">费用类型</th><th scope="col">扣费</th><th scope="col">退费</th><th scope="col">核对状态</th></tr></thead>
      <tbody>${fees.groups.map(row => `<tr><td><button type="button" class="button secondary" data-settlement-fee="${esc(row.name)}" aria-pressed="${row.name === settlementFeeCategory}">${esc(row.name)}</button></td>
        <td>${money(row.charge)}</td><td>${money(row.refund)}</td><td>${esc(row.label)}</td></tr>`).join('')}</tbody></table></div>
      ${selected ? `<h3>${esc(selected.name)}</h3>${rows ? `<div class="table-wrap"><table aria-label="费用逐笔核对"><thead><tr><th scope="col">费用</th><th scope="col">方向</th><th scope="col">账单日期</th><th scope="col">支付渠道</th><th scope="col">实际扣款或退费时间</th><th scope="col">金额</th><th scope="col">核对状态</th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p class="tip">暂未取得可查看的逐笔明细。</p>'}
        ${settlementFeeOffset || fees.more ? `<div class="pager"><button type="button" class="button secondary" data-settlement-fee-step="-30"${settlementFeeOffset ? '' : ' disabled'}>上一页</button><button type="button" class="button secondary" data-settlement-fee-step="30"${fees.more ? '' : ' disabled'}>下一页</button></div>` : ''}` : ''}</section>` : ''}
    <section class="panel"><div class="section-title"><h2>货款与账户差额</h2></div>
      <ul class="list">${settlementLine('货款净到账', data.goods)}${settlementLine('聚合账户经营动账', data.operating)}${settlementLine('口径差额', data.scope_gap)}</ul>
      <p class="tip">其他结算渠道待核对。<a href="?platform=1#sources">查看同步日历和待归类流水</a></p></section>`;
}

function settlementPage() {
  const data = currentSettlement;
  const item = data?.check;
  const taobao = currentTaobaoSettlement;
  const latestMonth = currentStatus.today.slice(0, 7);
  const chosenMonth = settlementMonth || data?.month || latestMonth;
  settlementMonth = chosenMonth;
  settlementShop ??= item?.shop.id || '';
  const shops = new Map((data?.options || []).map((entry) => [entry.id, entry.name]));
  const shopOptions = [...shops].map(([id, name]) =>
    `<option value="${esc(id)}"${id === settlementShop ? ' selected' : ''}>${esc(name)}</option>`).join('');
  const controls = `<div class="filters settlement-controls">
    <div class="segmented" aria-label="结算平台">${[['all', '全平台'], ['56', '小红书'], ['1', '淘宝']].map(([key, label]) =>
      `<button type="button" data-settlement-platform="${key}" aria-pressed="${settlementPlatform === key}">${label}</button>`).join('')}</div>
    <label>结算月份 <input id="settlement-month" type="month" value="${esc(chosenMonth)}" min="2026-04" max="${latestMonth}"></label>
    ${settlementPlatform === '56' && shops.size > 1 ? `<label class="shop-select">店铺 <select id="settlement-shop"><option value="">当前千帆店铺</option>${shopOptions}</select></label>` : ''}
    </div>`;
  if (settlementPlatform === 'all') {
    content.innerHTML = `${controls}<div class="columns settlement-columns">
      <section class="panel"><div class="section-title"><h2>小红书</h2><span class="chip quiet">${item ? settlementLabel(item) : '暂无结算记录'}</span></div>
        <ul class="list">${settlementLine('结算净到账', item?.actual)}${settlementLine('余额差额', item?.gap)}</ul>
        <button class="button secondary" data-settlement-platform="56">查看小红书核对</button></section>
      <section class="panel"><div class="section-title"><h2>淘宝</h2><span class="chip quiet">${taobao?.state === 'matched' ? '聚合账户已对平' : '聚合账户待核对'}</span></div>
        <ul class="list">${settlementLine('货款净到账', taobao?.goods)}${settlementLine('聚合账户余额差额', taobao?.balance_gap)}</ul>
        <button class="button secondary" data-settlement-platform="1">查看淘宝核对</button></section>
      </div><p class="tip">全平台实际净到账待核对。淘宝各结算渠道仍需核实。</p>`;
    return;
  }
  if (settlementPlatform === '1') {
    content.innerHTML = controls + taobaoSettlementPage(taobao);
    return;
  }
  const notice = settlementSyncNotice(data.job) + (settlementError ? `<p class="notice" role="status">${esc(settlementError)}</p>` : '');
  if (!item) {
    content.innerHTML = `${controls}${notice}<section class="panel"><p class="empty">这个月还没有结算记录。</p></section>`;
    return;
  }
  const [tabName, fields] = settlementTabs[settlementKind];
  const details = settlementOrderHash ? item[settlementKind].filter(row => row.order === settlementOrderHash) : item[settlementKind];
  const maxOffset = Math.max(0, Math.floor((details.length - 1) / 50) * 50);
  settlementOffset = Math.min(settlementOffset, maxOffset);
  const shown = details.slice(settlementOffset, settlementOffset + 50);
  const table = shown.length ? `<div class="table-wrap"><table aria-label="${tabName}"><thead><tr>${fields.map(([, label]) =>
    `<th scope="col">${label}</th>`).join('')}</tr></thead><tbody>${shown.map(row => `<tr>${fields.map(([key]) =>
    `<td class="${['occurred', 'order'].includes(key) ? 'nowrap' : ''}">${settlementValue(row, key)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`
    : `<p class="empty">${settlementOrderHash ? '该订单在这一类没有明细。' : '这一类没有明细。'}</p>`;
  const orderRows = Object.entries(item.order_groups).sort(([a], [b]) => Number(a === '退款') - Number(b === '退款'));
  const categories = [...orderRows.map(([kind, group]) => [kind === '结算入账' ? '订单结算' : kind, group]),
    ...Object.entries(item.service_groups)];
  const profitNote = item.cost_error ? esc(item.cost_error) : item.through ? '月单核对后结合当月实付款计算' : !item.verified ? '等待结算差额处理'
    : !item.costs ? '等待核实该店实付采购和经营支出' : '实际到账扣除已核实实付款';
  const line = (label, value, style = '') =>
    `<li class="${style}"><span>${label}</span><strong>${money(value)}</strong></li>`;
  content.innerHTML = `${controls}${notice}
    <p class="range-caption">${esc(item.shop.name)} · ${esc(item.month)} · CDP 采集于 ${esc(displayTime(item.saved_at))}</p>
    <section class="cards" aria-label="结算核对指标">
      ${metricCard('店铺实际净到账', money(item.actual), '结算动账收入减支出', true)}
      ${metricCard('逐笔复算净额', money(item.calculated), item.through ? '待平台发布月单' : `平台月单 ${money(item.statement_net)}`)}
      ${metricCard('余额核对差额', money(item.gap), settlementLabel(item))}
      ${metricCard('到账口径经营净额', item.cash_profit == null ? '待核算' : money(item.cash_profit), profitNote)}
    </section>
    <div class="columns settlement-columns">
      <section class="panel"><div class="section-title"><h2>结算构成</h2><span class="chip quiet">${item.counts[0] + item.counts[1]} 条结算明细</span></div>
        <ul class="list">${categories.map(([label, group]) => line(`${esc(label)} · ${group.count} 条`, group.net)).join('')}
          ${line('逐笔净额', item.calculated, 'settlement-total')}</ul>
        <p class="tip">订单结算栏已包含平台扣费，退款栏含费用冲回。服务款按独立流水加减。</p>
      </section>
      <section class="panel"><div class="section-title"><h2>余额和营业额</h2><span class="chip ${item.verified || item.through ? 'quiet' : 'warning'}">${settlementLabel(item)}</span></div>
        <ul class="list">
          ${line('期初余额', item.opening)}${line('非营业资金划转', item.transfers)}
          ${item.unknown_count ? line(`未归类动账（${item.unknown_count} 笔）`, item.unclassified) : ''}
          ${line('期末余额', item.closing)}${line(`营业额（支付日 · ${item.sales.order_count} 笔）`, item.sales.paid)}
          ${line('当月退款（退款发生日）', item.sales.refund_by_date)}
          ${item.costs ? line('实付采购', item.costs.procurement_paid) + line('实付经营支出', item.costs.operating_paid) : ''}
        </ul>
      </section>
    </div>
    <details class="panel settlement-checks"><summary>核对依据 · ${item.checks.filter(check => check.ready).length}／${item.checks.length} 项通过</summary>
      <ul class="list">${item.checks.map(check => `<li><span>${esc(check.name)}</span><span class="chip ${check.ready || item.through ? 'quiet' : 'warning'}">${check.ready ? '通过' : item.through ? '待发布月单' : '待核对'}</span></li>`).join('')}</ul>
      <p class="tip">服务款已匹配 ${item.service_links}／${item.counts[1]} 笔。<a href="https://ark.xiaohongshu.com/app-finance/bill/settle" target="_blank" rel="noopener">千帆结算单</a> · <a href="https://ark.xiaohongshu.com/app-merchant/third-settle/account" target="_blank" rel="noopener">余额动账明细</a></p>
    </details>
    <section class="panel"><div class="section-title"><h2>逐笔明细</h2><span class="chip quiet">${details.length} 条</span></div>
      <form id="settlement-search" class="settlement-search">
        <input type="search" name="order" aria-label="平台订单号" placeholder="输入平台订单号" inputmode="numeric" pattern="[0-9]{12,64}"
          maxlength="64" value="${esc(settlementOrder)}"><button type="submit" class="button secondary">查找订单</button>
      </form>
      <div class="segmented settlement-tabs">${Object.entries(settlementTabs).map(([key, [label]]) =>
        `<button type="button" data-settlement-kind="${key}" aria-pressed="${key === settlementKind}">${label}</button>`).join('')}</div>
      ${table}
      ${details.length > 50 ? `<div class="pager"><button class="button secondary" type="button" data-settlement-step="-50"${!settlementOffset ? ' disabled' : ''}>上一页</button>
      <span>第 ${1 + settlementOffset / 50} 页</span><button class="button secondary" type="button" data-settlement-step="50"${settlementOffset >= maxOffset ? ' disabled' : ''}>下一页</button></div>` : ''}
    </section>`;
}

async function settlementCommand() {
  if (settlementAction) return;
  settlementAction = 'browser';
  settlementError = '';
  if (selection.page === 'settlement') settlementPage();
  try {
    await post('/api/settlement/browser', {});
    settlementError = '千帆采集浏览器已打开。登录后程序会自动同步。';
  } catch (error) {
    settlementError = error.message;
  } finally {
    settlementAction = '';
    if (selection.page === 'settlement') load({ quiet: true });
    else if (selection.page === 'sources' && settlementError) {
      const message = document.createElement('p');
      message.className = 'notice';
      message.setAttribute('role', 'status');
      message.textContent = settlementError;
      content.prepend(message);
    }
  }
}

content.addEventListener('submit', async (event) => {
  if (event.target.id !== 'settlement-search') return;
  event.preventDefault();
  const number = event.target.elements.order.value.trim();
  const hash = number ? await crypto.subtle.digest('SHA-256', new TextEncoder().encode(number)) : null;
  settlementOrder = number;
  settlementOrderHash = hash ? Array.from(new Uint8Array(hash).slice(0, 12), n => n.toString(16).padStart(2, '0')).join('') : '';
  settlementOffset = 0;
  if (selection.page === 'settlement') settlementPage();
});

function route() {
  const [page, kind] = location.hash.slice(1).split('/');
  selection.page = Object.hasOwn(names, page) ? page : 'overview';
  if (selection.page === 'settlement' && /^\d{4}-(0[1-9]|1[0-2])$/.test(kind || '')) {
    settlementMonth = kind;
    settlementOffset = 0;
  }
  if (Object.hasOwn(columns, kind)) selection.kind = kind;
  selection.offset = 0;
  recordView(Object.hasOwn(columns, kind) ? feedNames[kind] : '').then(() => load());
}

$('#filters').addEventListener('click', (event) => {
  const button = event.target.closest('[data-period]');
  if (!button) return;
  selection.period = button.dataset.period;
  selection.offset = 0;
  recordView(button.textContent.trim());
  load();
});
$('#shop').addEventListener('change', (event) => {
  selection.shop = event.target.value;
  selection.offset = 0;
  recordView(event.target.selectedOptions[0]?.textContent.trim().slice(0, 100));
  load();
});
$('#date-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const fields = new FormData(event.target);
  const start = fields.get('start'), end = fields.get('end');
  if (start > end || (new Date(end) - new Date(start)) / 86400000 >= 366) {
    showNotice('请选择不超过 366 天的有效日期范围。');
    return;
  }
  Object.assign(selection, { period: 'custom', start, end, offset: 0 });
  $('#dates').open = false;
  recordView(`${start} 至 ${end}`);
  load();
});
content.addEventListener('click', (event) => {
  const target = event.target.closest('button');
  if (!target) return;
  if (target.dataset.settlementAction === 'browser') {
    settlementCommand();
    return;
  }
  if (selection.page === 'settlement') {
    if (target.dataset.settlementPlatform) {
      if (target.dataset.settlementPlatform !== settlementPlatform) {
        settlementPlatform = target.dataset.settlementPlatform;
        settlementFeeOffset = 0;
        settlementDepositOffset = 0;
        settlementDepositPaging = false;
        load();
      }
    } else if (target.dataset.settlementFee) {
      settlementFeeCategory = settlementFeeCategory === target.dataset.settlementFee ? '' : target.dataset.settlementFee;
      settlementFeeOffset = 0;
      load();
    } else if (target.dataset.settlementFeeStep) {
      settlementFeeOffset += Number(target.dataset.settlementFeeStep);
      load();
    } else if (target.dataset.settlementDepositStep) {
      settlementDepositOffset += Number(target.dataset.settlementDepositStep);
      settlementDepositPaging = true;
      load();
    } else if (target.dataset.settlementKind) {
      settlementKind = target.dataset.settlementKind;
      settlementOffset = 0;
      settlementPage();
    } else if (target.dataset.settlementStep) {
      settlementOffset += Number(target.dataset.settlementStep);
      settlementPage();
    }
    return;
  }
  if (target.dataset.kind) {
    location.hash = `records/${target.dataset.kind}`;
  } else if (target.dataset.editExpense) {
    const row = currentExpenses.rows.find((item) => item.number === target.dataset.editExpense);
    if (row) { recordView('查看支出记录'); openExpense(row); }
  } else if (target.dataset.attachExpense) {
    const row = currentExpenses.rows.find((item) => item.number === target.dataset.attachExpense);
    if (row) { recordView('查看支出附件'); openAttachments(row.number, row.description); }
  } else if (target.dataset.expenseCategory) {
    selection.category = selection.category === target.dataset.expenseCategory ? '' : target.dataset.expenseCategory;
    selection.offset = 0;
    recordView(selection.category || '全部分类');
    load();
  } else if (target.dataset.quarter) {
    Object.assign(selection, { taxYear: currentTax.year, taxQuarter: Number(target.dataset.quarter) });
    recordView(`${selection.taxYear} 年第 ${selection.taxQuarter} 季`);
    load();
  } else if (target.dataset.auditEvent) {
    const entry = currentActivity.rows.find((row) => row.id === Number(target.dataset.auditEvent));
    if (entry) openAudit(entry);
  } else if (target.dataset.offset) {
    selection.offset += Number(target.dataset.offset);
    load();
  }
});
content.addEventListener('change', (event) => {
  if (['settlement-month', 'settlement-shop'].includes(event.target.id)) {
    if (!event.target.checkValidity() || (event.target.id === 'settlement-month' && !event.target.value)) return;
    if (event.target.id === 'settlement-month') settlementMonth = event.target.value;
    else settlementShop = event.target.value;
    settlementOffset = 0;
    settlementFeeCategory = '';
    settlementFeeOffset = 0;
    settlementDepositOffset = 0;
    settlementDepositPaging = false;
    settlementError = '';
    load();
    return;
  }
  if (event.target.id === 'expense-category') {
    selection.category = event.target.value;
    selection.offset = 0;
    recordView(selection.category || '全部分类');
    load();
    return;
  }
  if (event.target.id !== 'tax-year') return;
  const year = Number(event.target.value);
  const latestQuarter = Math.ceil(Number(currentStatus.today.slice(5, 7)) / 3);
  Object.assign(selection, { taxYear: year, taxQuarter: year === Number(currentStatus.today.slice(0, 4))
    ? Math.min(currentTax.quarter, latestQuarter) : currentTax.quarter });
  recordView(`${selection.taxYear} 年第 ${selection.taxQuarter} 季`);
  load();
});
window.addEventListener('hashchange', route);
window.setInterval(() => {
  if (!document.hidden && selection.page === 'settlement' && currentSettlement?.job.running) load({ quiet: true });
}, 3500);
window.setInterval(() => {
  const finance = $('#finance-home');
  if (!document.hidden && !finance.hidden && !finance.querySelector('details[open]') && !finance.contains(document.activeElement)) {
    financeHome.refresh();
  }
}, 180000);
window.setInterval(() => {
  if (!document.hidden && !expenseDialog.open && !attachmentDialog.open && !auditDialog.open && !$('#dates').open
      && !document.activeElement.closest('select, #content')) load({ quiet: true });
}, 30000);
route();
