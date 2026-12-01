const $ = (id) => document.getElementById(id);
const form = $('voice-form');
const transcript = $('transcript');
const record = $('record');
const speak = $('speak');
const speechHelp = $('voice-help');
const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
let recording = null, draft = null, busy = false, ready = false;
let attachedExpense = null, attachmentBusy = false;
const currency = new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'CNY' });
const integer = new Intl.NumberFormat('zh-CN');
let mobileView = '', mobileRange = '30', mobileOffset = 0, overviewRequest = 0;
let browseEnabled = false;
let financeHome;

const fragment = new URLSearchParams(location.hash.slice(1));
let token = fragment.get('token') || '';
try {
  if (token) sessionStorage.setItem('minifms-mobile-link', token);
  else token = sessionStorage.getItem('minifms-mobile-link') || '';
} catch { /* The current page can use the in-memory token if storage is unavailable. */ }
if (fragment.has('token')) history.replaceState(null, '', location.pathname + location.search);
if (token) {
  $('desktop-back').removeAttribute('href');
}
const automatic = $('voice-auto');
try { automatic.checked = localStorage.getItem('minifms-voice-auto') !== 'off'; } catch {}
automatic.addEventListener('change', () => {
  try { localStorage.setItem('minifms-voice-auto', automatic.checked ? 'on' : 'off'); } catch {}
});

async function json(path, data) {
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  const options = { headers };
  if (data) {
    headers['Content-Type'] = 'application/json';
    options.method = 'POST';
    options.body = JSON.stringify(data);
  }
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '暂时无法连接');
  return result;
}

function renderExpenseRows(list, rows, append = false) {
  if (!append) list.replaceChildren();
  if (!rows.length && !append) {
    const item = document.createElement('li');
    item.className = 'empty-list';
    item.textContent = '这段时间暂无支出';
    list.append(item);
  }
  for (const row of rows) {
    const item = document.createElement('li');
    const info = document.createElement('div');
    const amounts = document.createElement('div');
    const title = document.createElement('strong');
    const detail = document.createElement('small');
    const amount = document.createElement('strong');
    const payment = document.createElement('small');
    title.textContent = row.description;
    detail.textContent = `${row.occurred.slice(5)} · ${row.category}${row.attachment_count ? ` · ${row.attachment_count} 个附件` : ''}`;
    amount.className = 'expense-amount';
    amount.textContent = currency.format(row.amount / 100);
    payment.textContent = row.paid_amount >= row.amount ? '已付款' : row.paid_amount ? '部分付款' : '未付款';
    info.append(title, detail);
    amounts.append(amount, payment);
    item.append(info, amounts);
    list.append(item);
  }
}

async function loadOverview(offset = 0) {
  const current = ++overviewRequest;
  const error = $('mobile-error');
  error.hidden = true;
  $('mobile-more').disabled = true;
  try {
    const data = await json(`/api/mobile/overview?range=${mobileRange}&offset=${offset}`);
    if (current !== overviewRequest) return;
    const setMoney = (id, value) => { $(id).textContent = value == null ? '—' : currency.format(value / 100); };
    if (!offset) {
      const { metrics, totals } = data;
      const cash = data.cash;
      $('mobile-cash').hidden = !cash;
      if (cash) {
        const period = cash.verified ? '月度已核对' : cash.through ? `余额动账截至 ${cash.through}` : '月度待核对';
        $('mobile-cash-period').textContent = `${cash.month} · ${cash.shop.name} · ${period} · 更新于 ${cash.saved_at.slice(0, 16).replace('T', ' ')}`;
        setMoney('mobile-cash-value', cash.actual);
        if (cash.cash_profit == null) $('mobile-cash-profit').textContent = '待核算';
        else setMoney('mobile-cash-profit', cash.cash_profit);
      }
      for (const label of document.querySelectorAll('[data-range-date]')) label.textContent = `${data.start.slice(5)} 至 ${data.end.slice(5)}`;
      setMoney('mobile-profit', metrics.contribution);
      $('mobile-profit-note').textContent = metrics.profit_orders == null ? '等待订单和退款同步'
        : metrics.profit_orders === 0 ? '暂无成本与平台费用均已匹配的订单'
          : `成本与费用已匹配 ${integer.format(metrics.profit_orders)} / ${integer.format(metrics.orders)} 笔付款订单`;
      setMoney('mobile-sales', metrics.sales);
      $('mobile-orders').textContent = metrics.orders == null ? '—' : integer.format(metrics.orders);
      setMoney('mobile-refund', metrics.refund);
      setMoney('mobile-incurred', totals.incurred);
      setMoney('mobile-unpaid', totals.unpaid);
      setMoney('mobile-expense-total', totals.incurred);
      setMoney('mobile-paid', totals.paid);
      renderExpenseRows($('recent-expenses'), data.expenses.slice(0, 4));
    }
    renderExpenseRows($('all-expenses'), data.expenses, offset > 0);
    $('mobile-more').hidden = !data.more;
    mobileOffset = offset;
  } catch (issue) {
    if (current !== overviewRequest) return;
    error.textContent = issue.message || '暂时无法读取经营数据';
    error.hidden = false;
  } finally {
    if (current === overviewRequest) $('mobile-more').disabled = false;
  }
}

function showMobileView(view, refresh = false) {
  const previous = mobileView;
  mobileView = view;
  for (const section of document.querySelectorAll('.mobile-view')) section.hidden = section.id !== `view-${view}`;
  for (const button of document.querySelectorAll('#mobile-nav button')) {
    if (button.dataset.mobileView === view) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  }
  document.title = `${$(`${view}-heading`).textContent} · miniFMS`;
  if (previous !== view) {
    window.scrollTo(0, 0);
    json('/api/mobile/activity', { view }).catch(() => {});
  }
  if ((previous !== view || refresh) && view !== 'entry') {
    if (view === 'overview' && financeHome) {
      financeHome.refresh();
      financeHome.refreshSync();
    }
    else loadOverview();
  }
}

for (const button of document.querySelectorAll('[data-mobile-view]')) {
  button.addEventListener('click', () => showMobileView(button.dataset.mobileView));
}
for (const select of document.querySelectorAll('[data-mobile-range]')) {
  select.value = mobileRange;
  select.addEventListener('change', () => {
    mobileRange = select.value;
    for (const control of document.querySelectorAll('[data-mobile-range]')) control.value = mobileRange;
    json('/api/mobile/activity', { view: mobileView, detail: mobileRange === 'month' ? '本月' : '近 30 天' }).catch(() => {});
    loadOverview();
  });
}
$('mobile-more').addEventListener('click', () => loadOverview(mobileOffset + 50));
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && browseEnabled && mobileView !== 'entry') {
    if (mobileView === 'overview' && financeHome) financeHome.refresh();
    else loadOverview();
  }
});

function output(title, detail, state, amount, note) {
  const receipt = $('receipt');
  receipt.hidden = false;
  receipt.dataset.state = state;
  const label = document.createElement('h2');
  label.textContent = title;
  receipt.replaceChildren(label);
  if (amount !== undefined) {
    const money = document.createElement('span');
    money.className = 'receipt-amount';
    money.textContent = currency.format(amount / 100);
    label.append(money);
  }
  const body = document.createElement('p');
  body.textContent = detail;
  receipt.append(body);
  if (note) {
    const hint = document.createElement('p');
    hint.className = 'help';
    hint.textContent = note;
    receipt.append(hint);
  }
}

async function save() {
  const text = transcript.value.trim();
  if (!ready || busy || attachmentBusy || !text) return;
  if (!draft || draft.text !== text) draft = { text, id: crypto.randomUUID() };
  busy = record.disabled = speak.disabled = transcript.readOnly = true;
  record.textContent = '正在识别…';
  $('receipt').hidden = true;
  try {
    const result = await json('/api/mobile/expense', draft);
    if (result.state === 'saved') {
      output('已登记', `${result.description} · ${result.occurred} · ${result.category} · ${result.paid_on ? '已付款' : '未付款'}`,
        'saved', result.amount, [result.engine, result.warning].filter(Boolean).join(' · '));
      attachedExpense = { number: result.number, key: result.attachment_key };
      $('mobile-attachments').hidden = false;
      $('mobile-file-status').textContent = '文件会关联到刚登记的这笔支出。';
      $('mobile-file-list').replaceChildren();
      $('mobile-photo').value = $('mobile-files').value = '';
      transcript.value = '';
      draft = null;
    } else {
      output('请补充一句', result.reason, 'review');
    }
  } catch (error) {
    output('暂未登记', error.message === 'Failed to fetch' ? '连接中断，可以用同一句重试。' : error.message, 'error');
  } finally {
    busy = transcript.readOnly = record.disabled = speak.disabled = false;
    record.textContent = '识别并登记';
    if (speechHelp.textContent === '已转成文字，正在登记。') speechHelp.textContent = '语音识别已结束。';
  }
}

async function attachPhoneFiles(event) {
  const source = event.target;
  if (!attachedExpense || busy || attachmentBusy || !source.files.length) return;
  const controls = ['mobile-photo-button', 'mobile-file-button', 'mobile-file-kind'].map($);
  attachmentBusy = record.disabled = speak.disabled = true;
  for (const control of controls) control.disabled = true;
  const status = $('mobile-file-status');
  status.textContent = '正在上传…';
  try {
    const headers = token ? { Authorization: `Bearer ${token}` } : {};
    headers['X-Expense-Key'] = attachedExpense.key;
    const { saved, errors } = await uploadExpenseFiles('/api/mobile/attachment', attachedExpense.number,
      $('mobile-file-kind').value, source.files, headers);
    const list = $('mobile-file-list');
    for (const item of saved) {
      if ([...list.children].some((row) => row.dataset.fileId === item.id)) continue;
      const row = document.createElement('li');
      row.dataset.fileId = item.id;
      row.textContent = `${item.kind === 'invoice' ? '发票' : '附件'} · ${item.name}`;
      list.append(row);
    }
    status.textContent = errors.length ? errors.join('；') : `已保存 ${saved.length} 个文件。`;
  } catch (error) {
    status.textContent = error.message;
  } finally {
    source.value = '';
    attachmentBusy = record.disabled = speak.disabled = false;
    for (const control of controls) control.disabled = false;
  }
}

for (const [button, input] of [['mobile-photo-button', 'mobile-photo'], ['mobile-file-button', 'mobile-files']]) {
  $(button).addEventListener('click', () => $(input).click());
  $(input).addEventListener('change', attachPhoneFiles);
}

function voiceState(active) {
  speak.setAttribute('aria-pressed', active);
  $('speak-label').textContent = active ? '正在听 · 点一下结束' : '点一下，说笔支出';
  record.disabled = active;
}

speak.addEventListener('click', () => {
  if (busy || !ready) return;
  if (recording) {
    recording.stop();
    return;
  }
  if (!Recognition || !window.isSecureContext) {
    speechHelp.textContent = '当前浏览器的网页语音不可用。可点手机键盘的麦克风听写。';
    transcript.focus();
    return;
  }
  const input = new Recognition();
  let final = '', failed = false;
  input.lang = 'zh-CN';
  input.interimResults = true;
  input.continuous = false;
  input.onresult = (event) => {
    const parts = Array.from(event.results);
    final = parts.filter((part) => part.isFinal).map((part) => part[0].transcript).join('');
    speechHelp.textContent = parts.map((part) => part[0].transcript).join('') || '正在听…';
  };
  input.onerror = (event) => {
    failed = true;
    speechHelp.textContent = event.error === 'not-allowed' ? '请允许麦克风，或使用手机键盘听写。' : '这次未听清，可再说一次或使用键盘听写。';
  };
  input.onend = () => {
    recording = null;
    voiceState(false);
    if (!failed && final.trim()) {
      transcript.value = final.trim().slice(0, 500);
      draft = null;
      if (automatic.checked) {
        speechHelp.textContent = '已转成文字，正在登记。';
        save();
      } else {
        speechHelp.textContent = '已转成文字。核对后点「识别并登记」。';
      }
    } else if (!failed) {
      speechHelp.textContent = '没有识别到文字，请再试一次。';
    }
  };
  try {
    input.start();
    recording = input;
    voiceState(true);
    speechHelp.textContent = '正在听…';
  } catch {
    speechHelp.textContent = '无法启动语音输入，可使用手机键盘听写。';
  }
});

form.addEventListener('submit', (event) => {
  event.preventDefault();
  save();
});
$('example').addEventListener('click', () => {
  transcript.value = '昨天买了办公用品，花了128元';
  draft = null;
  transcript.focus();
});

json('/api/mobile/status').then((state) => {
  ready = true;
  browseEnabled = state.browse;
  record.disabled = speak.disabled = false;
  $('connection').textContent = state.demo ? '演示数据' : '已连接';
  $('mobile-nav').hidden = !browseEnabled;
  if (browseEnabled && state.finance_home) {
    const root = $('mobile-finance-home');
    root.hidden = false;
    $('mobile-legacy-home').hidden = true;
    $('legacy-range').hidden = true;
    $('view-overview').querySelector('.range-select').hidden = true;
    financeHome = FinanceHome.mount(root, json, (detail) => json('/api/mobile/activity', { view: 'overview', detail }).catch(() => {}),
      { submit: state.demo ? null : json, mobile: true });
  }
  showMobileView(browseEnabled && new URLSearchParams(location.search).get('view') !== 'entry' ? 'overview' : 'entry');
  $('example').hidden = !state.demo;
  if (!Recognition || !window.isSecureContext) speechHelp.textContent = '可以使用手机键盘上的麦克风听写。';
}).catch((error) => {
  $('connection').textContent = '连接不可用';
  $('mobile-error').textContent = error.message;
  $('mobile-error').hidden = false;
});
