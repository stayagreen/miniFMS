type SessionUser = {
  username: string;
  role: "admin" | "employee";
  permissions: string[];
};

type Shop = {
  id: number;
  name: string;
  platform: string;
  remark?: string;
};

type Category = {
  id: number;
  type: "income" | "expense";
  name: string;
};

type RecordTab = "dailySales" | "settlements" | "refunds" | "transactions";
type EntryTab = "daily-sales" | "settlements" | "refunds" | "transactions";
type OrderStatus = "未交付" | "已交付" | "已取消";

type OrderSchedule = {
  id: number;
  order_date: string;
  shop_id: number;
  shop_name: string;
  platform: string;
  user_info: string;
  product_image: string;
  order_no: string;
  unit_price: number;
  quantity: number;
  total_amount: number;
  delivery_date: string;
  status: OrderStatus;
  remark: string;
};

type State = {
  user: SessionUser | null;
  bootstrapped: boolean;
  shops: Shop[];
  categories: Category[];
  platforms: { platform: string }[];
  summary: Record<string, number | string>;
  daily: Record<string, number | string>[];
  records: {
    dailySales: Record<string, unknown>[];
    settlements: Record<string, unknown>[];
    refunds: Record<string, unknown>[];
    transactions: Record<string, unknown>[];
  };
  recordsUi: {
    activeTab: RecordTab;
    pageSize: number;
    pages: Record<RecordTab, number>;
  };
  orderSchedules: OrderSchedule[];
  entryUi: {
    activeTab: EntryTab;
  };
  view: string;
};

const state: State = {
  user: null,
  bootstrapped: false,
  shops: [],
  categories: [],
  platforms: [],
  summary: {},
  daily: [],
  records: {
    dailySales: [],
    settlements: [],
    refunds: [],
    transactions: [],
  },
  recordsUi: {
    activeTab: "dailySales",
    pageSize: 10,
    pages: {
      dailySales: 1,
      settlements: 1,
      refunds: 1,
      transactions: 1,
    },
  },
  orderSchedules: [],
  entryUi: {
    activeTab: "daily-sales",
  },
  view: "dashboard",
};

const today = new Date().toISOString().slice(0, 10);
const monthStart = today.slice(0, 8) + "01";
const app = document.querySelector<HTMLDivElement>("#app")!;

async function api<T>(path: string, options: RequestInit = {}) {
  let res: Response;
  try {
    res = await fetch(path, {
      headers: { "Content-Type": "application/json", ...(options.headers ?? {}) },
      credentials: "include",
      cache: "no-store",
      ...options,
    });
  } catch {
    throw new Error("无法连接到服务，当前页面可能还在使用旧版本。请重启服务并刷新页面。");
  }
  const contentType = res.headers.get("content-type") ?? "";
  const data = contentType.includes("application/json") ? await res.json() : await res.text();
  if (!res.ok) throw new Error(data.error ?? "请求失败");
  return data as T;
}

function money(value: unknown) {
  return Number(value ?? 0).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function h(value: unknown) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function can(permission: string) {
  return state.user?.permissions.includes(permission);
}

function toast(message: string, tone: "success" | "error" = "success") {
  const item = document.createElement("div");
  item.className = `toast ${tone}`;
  item.textContent = message;
  document.querySelector(".toast-stack")?.appendChild(item);
  window.setTimeout(() => item.remove(), 2600);
}

function setButtonBusy(button: HTMLButtonElement | null, busy: boolean, text = "处理中") {
  if (!button) return;
  if (busy) {
    button.dataset.originalText = button.textContent ?? "";
    button.textContent = text;
    button.disabled = true;
  } else {
    button.textContent = button.dataset.originalText ?? button.textContent;
    button.disabled = false;
  }
}

function field(name: string, label: string, type = "text", value = "", placeholder = "") {
  const attrs = type === "number" ? ` step="${name === "order_count" || name === "quantity" ? "1" : "0.01"}"` : "";
  return `<label><span>${label}</span><input name="${name}" type="${type}" value="${value}" placeholder="${placeholder}"${attrs}></label>`;
}

function shopOptions(includeEmpty = false) {
  return `${includeEmpty ? '<option value="">全局/不绑定店铺</option>' : ""}${state.shops.map((shop) => `<option value="${shop.id}">${shop.platform} - ${shop.name}</option>`).join("")}`;
}

function categoryOptions(type: "income" | "expense") {
  return state.categories.filter((category) => category.type === type).map((category) => `<option value="${category.id}">${category.name}</option>`).join("");
}

function formPayload(form: HTMLFormElement) {
  const payload: Record<string, FormDataEntryValue | FormDataEntryValue[]> = {};
  for (const [key, value] of new FormData(form).entries()) {
    if (key in payload) {
      const current = payload[key];
      payload[key] = Array.isArray(current) ? [...current, value] : [current, value];
    } else {
      payload[key] = value;
    }
  }
  return payload;
}

function navButton(view: string, label: string, icon = "📁") {
  return `<button class="${state.view === view ? "active" : ""}" data-view="${view}"><span></span> ${icon} ${label}</button>`;
}

function shell(content: string) {
  app.innerHTML = `
    <div class="toast-stack" aria-live="polite"></div>
    <div class="layout">
      <aside class="sidebar">
        <div class="brand-row">
          <div class="brand">
            <b>miniFMS</b>
            <small>RECONCILIATION HUB</small>
          </div>
          <button id="mobileLogoutBtn" class="icon-logout" aria-label="退出登录" title="退出登录">退出</button>
        </div>
        <nav>
          ${navButton("dashboard", "统计看板", "📊")}
          ${navButton("entries", "数据录入", "📝")}
          ${navButton("orderSchedule", "订单排期", "📅")}
          ${navButton("settings", "基础设置", "⚙️")}
          ${can("users") ? navButton("users", "用户权限", "👥") : ""}
        </nav>
        <div class="user-card">
          <span>当前用户</span>
          <strong>${state.user?.username ?? ""}</strong>
          <span class="role-badge">${state.user?.role === "admin" ? "管理员" : "普通员工"}</span>
          <button id="logoutBtn">安全退出</button>
        </div>
      </aside>
      <main>
        <div class="page-shell">${content}</div>
      </main>
    </div>
  `;
  document.querySelectorAll<HTMLButtonElement>("[data-view]").forEach((button) => {
    button.onclick = () => render(button.dataset.view ?? "dashboard");
  });
  document.querySelector<HTMLButtonElement>("#logoutBtn")!.onclick = async () => {
    await api("/api/logout", { method: "POST" });
    state.user = null;
    state.bootstrapped = false;
    renderLogin();
  };
  document.querySelector<HTMLButtonElement>("#mobileLogoutBtn")!.onclick = async () => {
    await api("/api/logout", { method: "POST" });
    state.user = null;
    state.bootstrapped = false;
    renderLogin();
  };
}

function filters() {
  return `
    <div class="toolbar glass">
      ${field("start", "开始日期", "date", monthStart)}
      ${field("end", "结束日期", "date", today)}
      <label><span>店铺</span><select name="shopId"><option value="">全部店铺</option>${shopOptions()}</select></label>
      <label><span>平台</span><select name="platform"><option value="">全部平台</option>${state.platforms.map((p) => `<option value="${p.platform}">${p.platform}</option>`).join("")}</select></label>
      <button id="queryBtn" class="primary">查询统计</button>
      ${can("export") ? '<button id="exportReport" class="secondary">导出报表</button>' : ""}
    </div>
  `;
}

async function loadBootstrap() {
  const data = await api<{ user: SessionUser; shops: Shop[]; categories: Category[]; platforms: { platform: string }[] }>("/api/bootstrap");
  state.user = data.user;
  state.shops = data.shops;
  state.categories = data.categories;
  state.platforms = data.platforms;
  state.bootstrapped = true;
}

async function loadSummary(form?: HTMLFormElement) {
  const params = new URLSearchParams();
  const data = new FormData(form ?? document.querySelector<HTMLFormElement>("#filterForm")!);
  for (const [key, value] of data.entries()) if (String(value)) params.set(key, String(value));
  const result = await api<{ summary: State["summary"]; daily: State["daily"] }>(`/api/summary?${params}`);
  state.summary = result.summary;
  state.daily = result.daily;
}

async function loadRecords(form?: HTMLFormElement) {
  const params = new URLSearchParams();
  const source = form ?? document.querySelector<HTMLFormElement>("#recordsFilterForm")!;
  const data = new FormData(source);
  for (const [key, value] of data.entries()) if (String(value)) params.set(key, String(value));
  state.records = await api<State["records"]>(`/api/records?${params}`);
}

async function loadOrderSchedules(form?: HTMLFormElement) {
  const params = new URLSearchParams();
  if (form) {
    const data = new FormData(form);
    for (const [key, value] of data.entries()) if (String(value)) params.set(key, String(value));
  }
  const result = await api<{ orders: OrderSchedule[] }>(`/api/order-schedules?${params}`);
  state.orderSchedules = result.orders;
}

function summaryCards() {
  const items = [
    ["营业额", "grossSales", "💰 经营表现"],
    ["成功前退款", "refundBefore", "🔄 不影响账面"],
    ["成功后退款", "refundAfter", "📉 扣减利润"],
    ["经营净销售额", "operatingNetSales", "📊 销售口径"],
    ["实际到账", "settlements", "🏦 利润收入"],
    ["其他收入", "otherIncome", "➕ 额外收入"],
    ["支出", "expenses", "💸 成本费用"],
    ["实际利润", "actualProfit", "🏆 账面结果"],
  ];
  return `
    <section class="cards">
      ${items.map(([label, key, hint]) => `
        <article class="${key === "actualProfit" ? "featured" : ""}">
          <span>${label}</span>
          <strong>${money(state.summary[key])}</strong>
          <em>${hint}</em>
        </article>
      `).join("")}
    </section>
  `;
}

function dailyTable() {
  return `
    <div class="table-card">
      <div class="table-head">
        <h2>每日明细</h2>
        <span>${state.daily.length} 天</span>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>日期</th><th>营业额</th><th>成功前退款</th><th>成功后退款</th><th>实际到账</th><th>其他收入</th><th>支出</th><th>实际利润</th></tr></thead>
          <tbody>${state.daily.map((row) => `<tr><td>${row.start}</td><td>${money(row.grossSales)}</td><td>${money(row.refundBefore)}</td><td>${money(row.refundAfter)}</td><td>${money(row.settlements)}</td><td>${money(row.otherIncome)}</td><td>${money(row.expenses)}</td><td class="profit">${money(row.actualProfit)}</td></tr>`).join("")}</tbody>
        </table>
      </div>
    </div>
  `;
}

async function renderDashboard() {
  state.view = "dashboard";
  shell(`
    <header class="hero">
      <div>
        <span>财务统计</span>
        <h1>把营业额和真实到账分开看</h1>
        <p>实际利润 = 实际到账 + 其他收入 - 交易成功后退款 - 支出</p>
      </div>
    </header>
    <form id="filterForm">${filters()}</form>
    <div id="summaryArea" class="fade-in"></div>
  `);
  const form = document.querySelector<HTMLFormElement>("#filterForm")!;
  await loadSummary(form);
  document.querySelector<HTMLDivElement>("#summaryArea")!.innerHTML = `${summaryCards()}${dailyTable()}`;
  document.querySelector<HTMLButtonElement>("#queryBtn")!.onclick = async (event) => {
    event.preventDefault();
    const button = event.currentTarget as HTMLButtonElement;
    setButtonBusy(button, true, "统计中");
    await loadSummary(form);
    document.querySelector<HTMLDivElement>("#summaryArea")!.innerHTML = `${summaryCards()}${dailyTable()}`;
    setButtonBusy(button, false);
  };
  document.querySelector<HTMLButtonElement>("#exportReport")?.addEventListener("click", (event) => exportReport(event, form));
}

function exportReport(event: Event, form: HTMLFormElement) {
  event.preventDefault();
  const params = new URLSearchParams(new FormData(form) as unknown as Record<string, string>);
  window.location.href = `/api/export?${params}`;
}

function entryTabLabel(key: EntryTab) {
  return {
    "daily-sales": "每日营业额",
    settlements: "实际到账",
    refunds: "退款登记",
    transactions: "收入/支出",
  }[key];
}

function entryTabs() {
  const tabs: EntryTab[] = ["daily-sales", "settlements", "refunds", "transactions"];
  return `
    <div class="records-tabs entry-tabs">
      ${tabs.map((tab) => `<button class="${state.entryUi.activeTab === tab ? "active" : ""}" data-entry-tab="${tab}">${entryTabLabel(tab)}</button>`).join("")}
    </div>
  `;
}

function entryFormHtml() {
  const forms: Record<EntryTab, string> = {
    "daily-sales": `
      <form class="panel entry-panel" data-endpoint="/api/daily-sales">
        <h2>每日营业额</h2>
        ${field("date", "日期", "date", today)}
        <label><span>店铺</span><select name="shop_id">${shopOptions()}</select></label>
        ${field("gross_sales", "营业额", "number", "", "0.00")}
        ${field("refund_before_success", "成功前退款", "number", "", "0.00")}
        ${field("refund_after_success", "成功后退款", "number", "", "0.00")}
        ${field("order_count", "订单数", "number", "", "0")}
        ${field("remark", "备注")}
        <button class="primary">保存营业额</button>
      </form>
    `,
    settlements: `
      <form class="panel entry-panel" data-endpoint="/api/settlements">
        <h2>实际到账</h2>
        ${field("date", "到账日期", "date", today)}
        <label><span>店铺</span><select name="shop_id">${shopOptions()}</select></label>
        ${field("amount", "到账金额", "number", "", "0.00")}
        ${field("source", "来源/批次")}
        ${field("order_date_range", "订单日期范围")}
        ${field("remark", "备注")}
        <button class="primary">保存到账</button>
      </form>
    `,
    refunds: `
      <form class="panel entry-panel" data-endpoint="/api/refunds">
        <h2>退款登记</h2>
        ${field("date", "退款日期", "date", today)}
        <label><span>店铺</span><select name="shop_id">${shopOptions()}</select></label>
        ${field("amount", "退款金额", "number", "", "0.00")}
        <label><span>退款类型</span><select name="refund_type"><option value="before_success">交易成功前</option><option value="after_success">交易成功后</option></select></label>
        ${field("remark", "备注")}
        <button class="primary">保存退款</button>
      </form>
    `,
    transactions: `
      <form class="panel entry-panel" data-endpoint="/api/transactions">
        <h2>其他收入/支出</h2>
        ${field("date", "日期", "date", today)}
        <label><span>类型</span><select name="type" id="txType"><option value="expense">支出</option><option value="income">其他收入</option></select></label>
        <label><span>分类</span><select name="category_id" id="categorySelect">${categoryOptions("expense")}</select></label>
        <label><span>店铺</span><select name="shop_id">${shopOptions(true)}</select></label>
        ${field("amount", "金额", "number", "", "0.00")}
        ${field("remark", "备注")}
        <div class="paste-label transaction-attachments">
          <span>附件（最多 10 张，支持 Ctrl+V 粘贴图片）</span>
          ${productImageField("", false, "attachments", 10)}
        </div>
        <button class="primary">保存流水</button>
      </form>
    `,
  };
  return forms[state.entryUi.activeTab];
}

function entryForms() {
  return `
    <header class="section-title">
      <div>
        <span>数据录入</span>
        <h1>每天录一点，账就清楚一点</h1>
      </div>
      <p>营业额用于经营统计，实际到账才进入利润计算。</p>
    </header>
    <section class="entry-board">
      ${entryTabs()}
      <div id="entryFormArea">${entryFormHtml()}</div>
    </section>
    <section class="records-board">
      <div class="records-header">
        <div>
          <span>记录查询</span>
          <h2>四类录入明细</h2>
        </div>
        <form id="recordsFilterForm" class="toolbar glass compact">
          ${field("start", "开始日期", "date", monthStart)}
          ${field("end", "结束日期", "date", today)}
          <label><span>店铺</span><select name="shopId"><option value="">全部店铺</option>${shopOptions()}</select></label>
          <label><span>平台</span><select name="platform"><option value="">全部平台</option>${state.platforms.map((p) => `<option value="${p.platform}">${p.platform}</option>`).join("")}</select></label>
          <button id="queryRecordsBtn" class="secondary">查询记录</button>
        </form>
      </div>
      <div id="recordsArea" class="fade-in"></div>
    </section>
  `;
}

function recordTableCard(title: string, count: number, headers: string[], rows: string) {
  return `
    <div class="table-card">
      <div class="table-head">
        <h2>${title}</h2>
        <span>${count} 条</span>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr>${headers.map((header) => `<th>${header}</th>`).join("")}</tr></thead>
          <tbody>${rows || `<tr><td colspan="${headers.length}">当前条件下暂无记录</td></tr>`}</tbody>
        </table>
      </div>
    </div>
  `;
}

function textInput(name: string, value: unknown, type = "text", widthClass = "") {
  const attrs = type === "number" ? ` step="${name === "order_count" || name === "quantity" ? "1" : "0.01"}"` : "";
  return `<input class="${widthClass}" name="${name}" type="${type}" value="${h(value ?? "")}"${attrs}>`;
}

function textareaInput(name: string, value: unknown, widthClass = "") {
  return `<textarea class="${widthClass}" name="${name}" rows="2">${h(value ?? "")}</textarea>`;
}

function shopSelect(name: string, selectedValue: unknown, includeEmpty = false) {
  const normalized = String(selectedValue ?? "");
  return `<select name="${name}">${includeEmpty ? '<option value="">全局/不绑定店铺</option>' : ""}${state.shops.map((shop) => `<option value="${shop.id}" ${String(shop.id) === normalized ? "selected" : ""}>${shop.platform} - ${shop.name}</option>`).join("")}</select>`;
}

function refundTypeSelect(value: unknown) {
  return `<select name="refund_type"><option value="before_success" ${value === "before_success" ? "selected" : ""}>交易成功前</option><option value="after_success" ${value === "after_success" ? "selected" : ""}>交易成功后</option></select>`;
}

function transactionTypeSelect(value: unknown) {
  return `<select name="type"><option value="expense" ${value === "expense" ? "selected" : ""}>支出</option><option value="income" ${value === "income" ? "selected" : ""}>收入</option></select>`;
}

function categorySelect(typeValue: unknown, selectedCategoryId: unknown) {
  const type = String(typeValue ?? "expense") as "income" | "expense";
  const selected = String(selectedCategoryId ?? "");
  return `<select name="category_id">${state.categories.filter((category) => category.type === type).map((category) => `<option value="${category.id}" ${String(category.id) === selected ? "selected" : ""}>${category.name}</option>`).join("")}</select>`;
}

function rowActions(recordType: string) {
  const saveDisabled = can("edit") ? "" : "disabled";
  const deleteDisabled = can("delete") ? "" : "disabled";
  return `<td class="actions"><button class="secondary" data-record-action="save" data-record-type="${recordType}" ${saveDisabled}>保存</button><button class="danger" data-record-action="delete" data-record-type="${recordType}" ${deleteDisabled}>删除</button></td>`;
}

function recordTabLabel(key: RecordTab) {
  return {
    dailySales: "每日营业额",
    settlements: "实际到账",
    refunds: "退款记录",
    transactions: "收入/支出",
  }[key];
}

function resetRecordPages() {
  state.recordsUi.pages = {
    dailySales: 1,
    settlements: 1,
    refunds: 1,
    transactions: 1,
  };
}

function pagedRows(key: RecordTab) {
  const rows = state.records[key];
  const totalPages = Math.max(1, Math.ceil(rows.length / state.recordsUi.pageSize));
  const page = Math.min(state.recordsUi.pages[key] || 1, totalPages);
  state.recordsUi.pages[key] = page;
  const start = (page - 1) * state.recordsUi.pageSize;
  return {
    rows: rows.slice(start, start + state.recordsUi.pageSize),
    page,
    totalPages,
    total: rows.length,
  };
}

function recordsTabs() {
  const tabs: RecordTab[] = ["dailySales", "settlements", "refunds", "transactions"];
  return `
    <div class="records-tabs">
      ${tabs.map((tab) => `<button class="${state.recordsUi.activeTab === tab ? "active" : ""}" data-record-tab="${tab}">${recordTabLabel(tab)}<span>${state.records[tab].length}</span></button>`).join("")}
    </div>
  `;
}

function recordsPager(key: RecordTab, page: number, totalPages: number, total: number) {
  return `
    <div class="records-pager">
      <span>共 ${total} 条，第 ${page} / ${totalPages} 页</span>
      <label><span>每页</span><select id="recordPageSize">
        <option value="10" ${state.recordsUi.pageSize === 10 ? "selected" : ""}>10</option>
        <option value="20" ${state.recordsUi.pageSize === 20 ? "selected" : ""}>20</option>
        <option value="50" ${state.recordsUi.pageSize === 50 ? "selected" : ""}>50</option>
      </select></label>
      <button class="secondary" data-page-action="prev" ${page <= 1 ? "disabled" : ""}>上一页</button>
      <button class="secondary" data-page-action="next" ${page >= totalPages ? "disabled" : ""}>下一页</button>
    </div>
  `;
}

function dailySalesRows(rows: Record<string, unknown>[]) {
  return rows.map((row) => `
    <tr data-record-id="${row.id}">
      <td>${textInput("date", row.date, "date")}</td>
      <td>${row.platform ?? ""}</td>
      <td>${shopSelect("shop_id", row.shop_id)}</td>
      <td>${textInput("gross_sales", row.gross_sales, "number")}</td>
      <td>${textInput("refund_before_success", row.refund_before_success, "number")}</td>
      <td>${textInput("refund_after_success", row.refund_after_success, "number")}</td>
      <td>${textInput("order_count", row.order_count, "number", "short-input")}</td>
      <td>${textInput("remark", row.remark)}</td>
      ${rowActions("daily-sales")}
    </tr>
  `).join("");
}

function settlementRows(rows: Record<string, unknown>[]) {
  return rows.map((row) => `
    <tr data-record-id="${row.id}">
      <td>${textInput("date", row.date, "date")}</td>
      <td>${row.platform ?? ""}</td>
      <td>${shopSelect("shop_id", row.shop_id)}</td>
      <td>${textInput("amount", row.amount, "number")}</td>
      <td>${textInput("source", row.source)}</td>
      <td>${textInput("order_date_range", row.order_date_range)}</td>
      <td>${textInput("remark", row.remark)}</td>
      ${rowActions("settlements")}
    </tr>
  `).join("");
}

function refundRows(rows: Record<string, unknown>[]) {
  return rows.map((row) => `
    <tr data-record-id="${row.id}">
      <td>${textInput("date", row.date, "date")}</td>
      <td>${row.platform ?? ""}</td>
      <td>${shopSelect("shop_id", row.shop_id)}</td>
      <td>${textInput("amount", row.amount, "number")}</td>
      <td>${refundTypeSelect(row.refund_type)}</td>
      <td>${textInput("remark", row.remark)}</td>
      ${rowActions("refunds")}
    </tr>
  `).join("");
}

function transactionRows(rows: Record<string, unknown>[]) {
  return rows.map((row) => `
    <tr data-record-id="${row.id}">
      <td>${textInput("date", row.date, "date")}</td>
      <td>${transactionTypeSelect(row.type)}</td>
      <td>${categorySelect(row.type, row.category_id)}</td>
      <td>${row.platform ?? (row.shop_name ? "" : "全局")}</td>
      <td>${shopSelect("shop_id", row.shop_id, true)}</td>
      <td>${textInput("amount", row.amount, "number")}</td>
      <td>${textInput("remark", row.remark)}</td>
      <td>${productImageField(String(row.attachments ?? ""), true, "attachments", 10)}</td>
      ${rowActions("transactions")}
    </tr>
  `).join("");
}

function recordsView() {
  const key = state.recordsUi.activeTab;
  const pageData = pagedRows(key);
  const config = {
    dailySales: {
      title: "每日营业额记录",
      headers: ["日期", "平台", "店铺", "营业额", "成功前退款", "成功后退款", "订单数", "备注", "操作"],
      rows: dailySalesRows(pageData.rows),
    },
    settlements: {
      title: "实际到账记录",
      headers: ["日期", "平台", "店铺", "到账金额", "来源/批次", "订单日期范围", "备注", "操作"],
      rows: settlementRows(pageData.rows),
    },
    refunds: {
      title: "退款记录",
      headers: ["日期", "平台", "店铺", "退款金额", "退款类型", "备注", "操作"],
      rows: refundRows(pageData.rows),
    },
    transactions: {
      title: "其他收入/支出记录",
      headers: ["日期", "类型", "分类", "平台", "店铺", "金额", "备注", "附件", "操作"],
      rows: transactionRows(pageData.rows),
    },
  }[key];
  return `
    <div class="records-grid">
      ${recordsTabs()}
      ${recordTableCard(config.title, pageData.total, config.headers, config.rows)}
      ${recordsPager(key, pageData.page, pageData.totalPages, pageData.total)}
    </div>
  `;
}

function renderRecordsArea() {
  document.querySelector<HTMLDivElement>("#recordsArea")!.innerHTML = recordsView();
  wireRecordControls();
  wireRecordActions();
  wireProductImagePaste(document.querySelector<HTMLDivElement>("#recordsArea")!);
}

function wireForms() {
  document.querySelectorAll<HTMLFormElement>("form[data-endpoint]").forEach((form) => {
    form.onsubmit = async (event) => {
      event.preventDefault();
      const button = form.querySelector<HTMLButtonElement>('button[type="submit"], button:not([type])');
      setButtonBusy(button, true, "保存中");
      try {
        await api(form.dataset.endpoint!, { method: "POST", body: JSON.stringify(formPayload(form)) });
        form.reset();
        const dateInput = form.querySelector<HTMLInputElement>('input[type="date"]');
        if (dateInput) dateInput.value = today;
        form.querySelectorAll<HTMLElement>("[data-image-paste]").forEach((box) => setProductImages(box));
        if (form.dataset.endpoint === "/api/shops" || form.dataset.endpoint === "/api/categories" || form.dataset.endpoint === "/api/users") {
          await loadBootstrap();
          if (state.view === "settings") {
            toast("保存成功");
            renderSettings();
            return;
          }
          if (state.view === "users") {
            toast("保存成功");
            await renderUsers();
            return;
          }
        }
        if (state.view === "entries") {
          const recordsForm = document.querySelector<HTMLFormElement>("#recordsFilterForm");
          if (recordsForm) {
            await loadRecords(recordsForm);
            resetRecordPages();
            renderRecordsArea();
          }
        }
        if (state.view === "orderSchedule" && form.dataset.endpoint === "/api/order-schedules") {
          const orderDateInput = form.querySelector<HTMLInputElement>('input[name="order_date"]');
          const deliveryDateInput = form.querySelector<HTMLInputElement>('input[name="delivery_date"]');
          if (orderDateInput) orderDateInput.value = today;
          if (deliveryDateInput) deliveryDateInput.value = today;
          form.querySelectorAll<HTMLElement>("[data-image-paste]").forEach((box) => setProductImages(box));
          updateOrderTotalPreview(form);
          await refreshOrderSchedules();
        }
        toast("保存成功");
      } catch (error) {
        toast(error instanceof Error ? error.message : "保存失败", "error");
      } finally {
        setButtonBusy(button, false);
      }
    };
  });
  document.querySelector<HTMLSelectElement>("#txType")?.addEventListener("change", (event) => {
    const type = (event.target as HTMLSelectElement).value as "income" | "expense";
    document.querySelector<HTMLSelectElement>("#categorySelect")!.innerHTML = categoryOptions(type);
  });
}

function wireEntryTabs() {
  document.querySelectorAll<HTMLButtonElement>("[data-entry-tab]").forEach((button) => {
    button.onclick = (event) => {
      event.preventDefault();
      state.entryUi.activeTab = button.dataset.entryTab as EntryTab;
      document.querySelectorAll<HTMLButtonElement>("[data-entry-tab]").forEach((tabButton) => {
        tabButton.classList.toggle("active", tabButton.dataset.entryTab === state.entryUi.activeTab);
      });
      document.querySelector<HTMLDivElement>("#entryFormArea")!.innerHTML = entryFormHtml();
      wireForms();
      wireProductImagePaste(document.querySelector<HTMLDivElement>("#entryFormArea")!);
    };
  });
}

function wireEntriesQuery() {
  const form = document.querySelector<HTMLFormElement>("#recordsFilterForm")!;
  const queryButton = document.querySelector<HTMLButtonElement>("#queryRecordsBtn");
  if (!queryButton) return;
  queryButton.onclick = async (event) => {
    event.preventDefault();
    const button = event.currentTarget as HTMLButtonElement;
    setButtonBusy(button, true, "查询中");
    await loadRecords(form);
    resetRecordPages();
    renderRecordsArea();
    setButtonBusy(button, false);
  };
}

async function renderEntries() {
  state.view = "entries";
  shell(entryForms());
  wireForms();
  wireProductImagePaste();
  wireEntryTabs();
  const form = document.querySelector<HTMLFormElement>("#recordsFilterForm")!;
  await loadRecords(form);
  resetRecordPages();
  renderRecordsArea();
  wireEntriesQuery();
}

function orderStatusSelect(value: unknown, name = "status") {
  const current = String(value || "未交付");
  return `<select name="${name}">
    <option value="未交付" ${current === "未交付" ? "selected" : ""}>未交付</option>
    <option value="已交付" ${current === "已交付" ? "selected" : ""}>已交付</option>
    <option value="已取消" ${current === "已取消" ? "selected" : ""}>已取消</option>
  </select>`;
}

function deliveryClass(order: OrderSchedule) {
  if (order.status === "已交付") return "order-delivered";
  if (order.status === "已取消") return "order-cancelled";
  const todayTime = Date.parse(today);
  const deliveryTime = Date.parse(order.delivery_date);
  const days = Math.ceil((deliveryTime - todayTime) / 86400000);
  if (days < 0) return "order-overdue";
  if (days <= 2) return "order-urgent";
  if (days <= 7) return "order-soon";
  return "order-normal";
}

function parseProductImages(value = "") {
  const trimmed = String(value || "").trim();
  if (!trimmed) return [] as string[];
  try {
    const parsed = JSON.parse(trimmed);
    if (Array.isArray(parsed)) return parsed.map((item) => String(item || "").trim()).filter(Boolean);
  } catch {
    // Old rows stored a single image string. Keep them readable.
  }
  return [trimmed];
}

function serializeProductImages(images: string[]) {
  const cleaned = images.map((image) => image.trim()).filter(Boolean);
  if (!cleaned.length) return "";
  return JSON.stringify(cleaned);
}

function productImageCell(value: string, removable = false) {
  const images = parseProductImages(value);
  if (!images.length) return "";
  return images.map((image, index) => `
    <span class="thumb-wrap">
      <button type="button" class="thumb-button" data-preview-image="${h(image)}" title="查看大图"><img class="product-thumb" src="${h(image)}" alt="图片"></button>
      ${removable ? `<button type="button" class="thumb-remove" data-remove-image="${index}" title="删除图片">×</button>` : ""}
    </span>
  `).join("");
}

function imagePastePreviewContent(stored: string, maxImages = 0) {
  const images = parseProductImages(stored);
  const canAdd = !maxImages || images.length < maxImages;
  return `
    ${productImageCell(stored, true)}
    ${canAdd ? `
      <label class="add-image-btn" title="点击或拖拽上传图片">
        <input type="file" accept="image/*" multiple data-upload-image>
        <span>+</span>
      </label>
    ` : ""}
    ${images.length ? (maxImages ? `<span class="paste-count">${images.length}/${maxImages}</span>` : "") : '<span>点击或 Ctrl+V 粘贴图片</span>'}
  `;
}

function productImageField(value = "", compact = false, inputName = "product_image", maxImages = 0) {
  const images = parseProductImages(value).slice(0, maxImages || undefined);
  const stored = serializeProductImages(images);
  return `
    <div class="paste-image ${compact ? "compact-paste" : ""}" tabindex="0" data-image-paste data-image-input="${h(inputName)}"${maxImages ? ` data-max-images="${maxImages}"` : ""}>
      <input type="hidden" name="${h(inputName)}" value="${h(stored)}">
      <div class="paste-preview">
        ${imagePastePreviewContent(stored, maxImages)}
      </div>
    </div>
  `;
}

function orderScheduleView() {
  const rows = state.orderSchedules.map((order) => `
    <tr class="${deliveryClass(order)}" data-order-id="${order.id}">
      <td>${order.order_date}</td>
      <td><strong>${order.platform}</strong><br><small>${order.shop_name}</small></td>
      <td data-image-paste>${productImageCell(order.product_image)}</td>
      <td class="money-col">${money(order.unit_price)}</td>
      <td class="qty-col">${order.quantity}</td>
      <td class="money-col total-cell">${money(order.total_amount)}</td>
      <td>${order.delivery_date}</td>
      <td>${order.status}</td>
      <td class="note-col" style="font-size: 12px; color: var(--muted); max-width: 200px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;" title="${h(order.remark)}">${order.remark}</td>
      <td class="actions" style="text-align: right">
        <button class="secondary btn-mini" data-order-action="edit-modal">编辑</button>
        <button class="danger btn-mini" data-order-action="delete" ${can("delete") ? "" : "disabled"}>删除</button>
      </td>
    </tr>
  `).join("");
  return `
    <div class="table-card">
      <div class="table-head">
        <h2>📋 订单排期预览</h2>
        <span>${state.orderSchedules.length} 条记录</span>
      </div>
      <div class="table-wrap">
        <table class="order-table-compact">
          <thead>
            <tr>
              <th>下单日期</th>
              <th>所属店铺</th>
              <th>产品图片</th>
              <th class="money-col">单价</th>
              <th class="qty-col">数量</th>
              <th class="money-col">总金额</th>
              <th>交付日期</th>
              <th>状态</th>
              <th>备注</th>
              <th style="text-align: right">操作</th>
            </tr>
          </thead>
          <tbody>${rows || '<tr><td colspan="9" style="text-align:center;padding:40px;color:var(--muted)">当前条件下暂无订单排期</td></tr>'}</tbody>
        </table>
      </div>
    </div>
  `;
}

function openEditOrderModal(orderId: number) {
  const order = state.orderSchedules.find(o => o.id === orderId);
  if (!order) return;

  const overlay = document.createElement("div");
  overlay.className = "modal-overlay";
  overlay.innerHTML = `
    <div class="edit-modal">
      <h2>✍️ 编辑订单排期</h2>
      <form id="editOrderForm" data-endpoint="/api/order-schedules/${order.id}">
        <div class="grid">
          ${field("order_date", "📅 下单日期", "date", order.order_date)}
          <label><span>🏪 店铺</span><select name="shop_id">${shopOptions()}</select></label>
          <label class="wide-form-field" style="grid-column: span 2;"><span>👤 用户信息</span><textarea name="user_info" rows="2">${h(order.user_info)}</textarea></label>
          <div class="paste-label" style="grid-column: span 2;"><span>🖼️ 产品图 (Ctrl+V 粘贴)</span>${productImageField(order.product_image)}</div>
          ${field("order_no", "🔢 订单号", "text", order.order_no)}
          <label><span>⚙️ 订单状态</span>${orderStatusSelect(order.status)}</label>
          ${field("unit_price", "💵 单价", "number", String(order.unit_price))}
          ${field("quantity", "📦 数量", "number", String(order.quantity))}
          <label><span>💰 总金额</span><input id="modalTotalPreview" type="text" value="${money(order.total_amount)}" readonly style="font-weight: 800; color: var(--primary);"></label>
          ${field("delivery_date", "🚚 交付日期", "date", order.delivery_date)}
          <label class="wide-form-field" style="grid-column: span 2;"><span>📝 备注</span><textarea name="remark" rows="2">${h(order.remark)}</textarea></label>
        </div>
        <div class="actions">
          <button type="button" class="secondary" id="closeModalBtn">取消</button>
          <button type="submit" class="primary">🔥 保存修改</button>
        </div>
      </form>
    </div>
  `;
  document.body.appendChild(overlay);

  const form = overlay.querySelector<HTMLFormElement>("#editOrderForm")!;
  form.querySelector<HTMLSelectElement>('select[name="shop_id"]')!.value = String(order.shop_id);
  
  // Real-time calculation in modal
  const unitInput = form.querySelector<HTMLInputElement>('input[name="unit_price"]')!;
  const qtyInput = form.querySelector<HTMLInputElement>('input[name="quantity"]')!;
  const preview = form.querySelector<HTMLInputElement>("#modalTotalPreview")!;
  const updatePreview = () => {
    preview.value = money(Number(unitInput.value || 0) * Number(qtyInput.value || 0));
  };
  unitInput.oninput = qtyInput.oninput = updatePreview;

  overlay.querySelector<HTMLButtonElement>("#closeModalBtn")!.onclick = () => overlay.remove();
  
  wireProductImagePaste(form);
  
  form.onsubmit = async (e) => {
    e.preventDefault();
    const btn = form.querySelector<HTMLButtonElement>('button[type="submit"]')!;
    setButtonBusy(btn, true, "正在保存...");
    try {
      await api(`/api/order-schedules/${order.id}`, {
        method: "PUT",
        body: JSON.stringify(formPayload(form))
      });
      toast("修改成功");
      overlay.remove();
      await refreshOrderSchedules();
    } catch (err) {
      toast(err instanceof Error ? err.message : "保存失败", "error");
    } finally {
      setButtonBusy(btn, false);
    }
  };
}

function orderSchedulePage() {
  return `
    <header class="section-title">
      <div>
        <span>订单排期</span>
        <h1>把交付临近的订单提前看见</h1>
      </div>
      <p>未交付订单会按交付日期临近程度变红，已交付为绿色，已取消为灰色。</p>
    </header>
    <section class="entry-board">
      <form class="panel entry-panel" id="orderScheduleForm" data-endpoint="/api/order-schedules">
        <h2>✨ 新建订单排期</h2>
        <div class="grid" style="grid-column: 1 / -1; display: grid; grid-template-columns: repeat(4, 1fr); gap: 20px; align-items: end; width: 100%;">
          ${field("order_date", "📅 下单日期", "date", today)}
          <label><span>🏪 店铺</span><select name="shop_id">${shopOptions()}</select></label>
          <label class="wide-form-field" style="grid-column: span 2;"><span>👤 用户信息</span><textarea name="user_info" rows="2" placeholder="客户联系方式、地址等"></textarea></label>
          
          <div class="paste-label" style="grid-column: span 2;"><span>🖼️ 产品图 (Ctrl+V 粘贴)</span>${productImageField()}</div>
          ${field("order_no", "🔢 订单号")}
          <label><span>⚙️ 订单状态</span>${orderStatusSelect("未交付")}</label>

          ${field("unit_price", "💵 单价", "number", "", "0.00")}
          ${field("quantity", "📦 数量", "number", "", "0")}
          <label><span>💰 总金额</span><input id="orderTotalPreview" type="text" value="0.00" readonly style="font-weight: 800; color: var(--primary);"></label>
          ${field("delivery_date", "🚚 交付日期", "date", today)}

          <label class="wide-form-field" style="grid-column: span 3;"><span>📝 备注</span><textarea name="remark" rows="2"></textarea></label>
          <button class="primary" style="height: 48px; margin-top: 10px;">🚀 保存订单排期</button>
        </div>
      </form>
    </section>
    <section class="records-board">
      <div class="records-header">
        <div>
          <span>订单查询</span>
          <h2>已有订单排期</h2>
        </div>
        <form id="orderFilterForm" class="toolbar glass compact">
          ${field("start", "交付开始", "date")}
          ${field("end", "交付结束", "date")}
          <label><span>店铺</span><select name="shopId"><option value="">全部店铺</option>${shopOptions()}</select></label>
          <label><span>状态</span><select name="status"><option value="">全部状态</option><option value="未交付">未交付</option><option value="已交付">已交付</option><option value="已取消">已取消</option></select></label>
          <button id="queryOrdersBtn" class="secondary">查询订单</button>
        </form>
      </div>
      <div id="orderScheduleArea" class="fade-in"></div>
    </section>
  `;
}

function updateOrderTotalPreview(root: ParentNode = document) {
  const unitInput = root.querySelector<HTMLInputElement>('input[name="unit_price"]');
  const quantityInput = root.querySelector<HTMLInputElement>('input[name="quantity"]');
  const preview = root.querySelector<HTMLInputElement>("#orderTotalPreview");
  if (!unitInput || !quantityInput || !preview) return;
  const total = Number(unitInput.value || 0) * Number(quantityInput.value || 0);
  preview.value = money(total);
}

function wireOrderTotalPreview() {
  const form = document.querySelector<HTMLFormElement>("#orderScheduleForm");
  if (!form) return;
  form.querySelectorAll<HTMLInputElement>('input[name="unit_price"], input[name="quantity"]').forEach((input) => {
    input.oninput = () => updateOrderTotalPreview(form);
  });
  updateOrderTotalPreview(form);
}

function imageFileToDataUrl(file: File) {
  return new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

function setProductImages(box: HTMLElement, images: string[] = []) {
  const maxImages = Number(box.dataset.maxImages || 0);
  const limitedImages = maxImages > 0 ? images.slice(0, maxImages) : images;
  const input = box.querySelector<HTMLInputElement>('input[type="hidden"][name]');
  const preview = box.querySelector<HTMLDivElement>(".paste-preview");
  const stored = serializeProductImages(limitedImages);
  if (input) input.value = stored;
  if (preview) preview.innerHTML = imagePastePreviewContent(stored, maxImages);
}

function currentProductImages(box: HTMLElement) {
  return parseProductImages(box.querySelector<HTMLInputElement>('input[type="hidden"][name]')?.value ?? "");
}

async function appendProductImageFiles(box: HTMLElement, files: File[]) {
  const images = currentProductImages(box);
  const maxImages = Number(box.dataset.maxImages || 0);
  const imageFiles = files.filter((file) => file.type.startsWith("image/"));
  if (!imageFiles.length) return;
  const availableSlots = maxImages > 0 ? maxImages - images.length : imageFiles.length;
  if (availableSlots <= 0) {
    toast(`最多上传 ${maxImages} 张图片`, "error");
    return;
  }
  const acceptedFiles = imageFiles.slice(0, availableSlots);
  if (acceptedFiles.length < imageFiles.length) {
    toast(`最多上传 ${maxImages} 张图片，已保留前 ${acceptedFiles.length} 张`, "error");
  }
  const dataUrls = await Promise.all(acceptedFiles.map(imageFileToDataUrl));
  setProductImages(box, [...images, ...dataUrls]);
}

function appendProductImageValue(box: HTMLElement, image: string) {
  const images = currentProductImages(box);
  const maxImages = Number(box.dataset.maxImages || 0);
  if (maxImages > 0 && images.length >= maxImages) {
    toast(`最多上传 ${maxImages} 张图片`, "error");
    return;
  }
  setProductImages(box, [...images, image]);
}

function showImagePreview(src: string) {
  document.querySelector(".image-modal")?.remove();
  const modal = document.createElement("div");
  modal.className = "image-modal";
  modal.innerHTML = `
    <button type="button" class="image-modal-close" title="关闭">×</button>
    <img src="${h(src)}" alt="产品图大图">
  `;
  modal.onclick = (event) => {
    if (event.target === modal || (event.target as HTMLElement).matches(".image-modal-close")) modal.remove();
  };
  document.body.appendChild(modal);
}

function wireProductImagePaste(root: ParentNode = document) {
  root.querySelectorAll<HTMLElement>("[data-image-paste]").forEach((box) => {
    box.onclick = (event) => {
      const target = event.target as HTMLElement;
      const previewButton = target.closest<HTMLElement>("[data-preview-image]");
      const removeButton = target.closest<HTMLElement>("[data-remove-image]");
      if (previewButton) {
        event.preventDefault();
        showImagePreview(previewButton.dataset.previewImage || "");
        return;
      }
      if (removeButton) {
        event.preventDefault();
        const removeIndex = Number(removeButton.dataset.removeImage);
        setProductImages(box, currentProductImages(box).filter((_, index) => index !== removeIndex));
        return;
      }
      if (target.matches("button, label, input")) return;
      box.focus();
    };
    box.onchange = async (event) => {
      const uploadInput = event.target instanceof HTMLInputElement && event.target.matches("[data-upload-image]") ? event.target : null;
      if (!uploadInput) return;
      await appendProductImageFiles(box, Array.from(uploadInput.files ?? []));
      uploadInput.value = "";
    };
    box.onpaste = async (event) => {
      const imageItems = Array.from(event.clipboardData?.items ?? []).filter((item) => item.kind === "file" && item.type.startsWith("image/"));
      if (imageItems.length) {
        event.preventDefault();
        await appendProductImageFiles(box, imageItems.map((item) => item.getAsFile()).filter((file): file is File => Boolean(file)));
        return;
      }
      const text = event.clipboardData?.getData("text/plain").trim();
      if (text && (/^https?:\/\//i.test(text) || /^data:image\//i.test(text))) {
        event.preventDefault();
        appendProductImageValue(box, text);
      }
    };
  });
}

async function refreshOrderSchedules() {
  const form = document.querySelector<HTMLFormElement>("#orderFilterForm");
  await loadOrderSchedules(form ?? undefined);
  document.querySelector<HTMLDivElement>("#orderScheduleArea")!.innerHTML = orderScheduleView();
  wireProductImagePaste(document.querySelector<HTMLDivElement>("#orderScheduleArea")!);
  wireOrderScheduleActions();
}

function wireOrderScheduleActions() {
  document.querySelectorAll<HTMLButtonElement>("[data-order-action]").forEach((button) => {
    button.onclick = async (event) => {
      event.preventDefault();
      const row = button.closest("tr") as HTMLTableRowElement | null;
      if (!row) return;
      const id = Number(row.dataset.orderId);
      const action = button.dataset.orderAction;

      if (action === "edit-modal") {
        openEditOrderModal(id);
        return;
      }

      const isDelete = action === "delete";
      if (isDelete && !confirm("确定删除这条订单排期吗？")) return;
      setButtonBusy(button, true, isDelete ? "删除中" : "处理中");
      try {
        await api(isDelete ? `/api/order-schedules/${id}/delete` : `/api/order-schedules/${id}`, {
          method: isDelete ? "POST" : "PUT",
        });
        toast(isDelete ? "删除成功" : "修改成功");
        await refreshOrderSchedules();
      } catch (error) {
        toast(error instanceof Error ? error.message : "操作失败", "error");
      } finally {
        setButtonBusy(button, false);
      }
    };
  });
}

async function renderOrderSchedule() {
  state.view = "orderSchedule";
  shell(orderSchedulePage());
  wireForms();
  wireOrderTotalPreview();
  wireProductImagePaste();
  await refreshOrderSchedules();
  document.querySelector<HTMLButtonElement>("#queryOrdersBtn")!.onclick = async (event) => {
    event.preventDefault();
    const button = event.currentTarget as HTMLButtonElement;
    setButtonBusy(button, true, "查询中");
    await refreshOrderSchedules();
    setButtonBusy(button, false);
  };
}

function renderSettings() {
  state.view = "settings";
  const shopRows = state.shops.map((shop) => `
    <tr data-shop-id="${shop.id}">
      <td><input name="name" value="${h(shop.name)}"></td>
      <td><input name="platform" value="${h(shop.platform)}"></td>
      <td><input name="remark" value="${h((shop as Shop & { remark?: string }).remark ?? "")}"></td>
      <td class="actions">
        <button class="secondary" data-action="save-shop">保存</button>
        <button class="danger" data-action="delete-shop">删除</button>
      </td>
    </tr>
  `).join("");
  const categoryRows = state.categories.map((category) => `
    <tr data-category-id="${category.id}">
      <td>
        <select name="type">
          <option value="expense" ${category.type === "expense" ? "selected" : ""}>支出</option>
          <option value="income" ${category.type === "income" ? "selected" : ""}>收入</option>
        </select>
      </td>
      <td><input name="name" value="${h(category.name)}"></td>
      <td class="actions">
        <button class="secondary" data-action="save-category">保存</button>
        <button class="danger" data-action="delete-category">删除</button>
      </td>
    </tr>
  `).join("");
  shell(`
    <header class="section-title">
      <div>
        <span>基础设置</span>
        <h1>店铺、平台、分类统一维护</h1>
      </div>
      <p>分类可以自行增加，店铺支持按平台分别统计。</p>
    </header>
    <section class="grid">
      <form class="panel" data-endpoint="/api/shops">
        <h2>新增店铺</h2>
        ${field("name", "店铺名称")}
        ${field("platform", "平台")}
        ${field("remark", "备注")}
        <button class="primary" ${can("settings") ? "" : "disabled"}>保存店铺</button>
      </form>
      <form class="panel" data-endpoint="/api/categories">
        <h2>新增分类</h2>
        <label><span>类型</span><select name="type"><option value="expense">支出</option><option value="income">收入</option></select></label>
        ${field("name", "分类名称")}
        <button class="primary" ${can("settings") ? "" : "disabled"}>保存分类</button>
      </form>
      <div class="panel wide">
        <h2>现有店铺</h2>
        <div class="table-wrap">
          <table class="edit-table">
            <thead><tr><th>店铺名称</th><th>平台</th><th>备注</th><th>操作</th></tr></thead>
            <tbody>${shopRows || '<tr><td colspan="4">暂无店铺</td></tr>'}</tbody>
          </table>
        </div>
      </div>
      <div class="panel wide">
        <h2>现有分类</h2>
        <div class="table-wrap">
          <table class="edit-table">
            <thead><tr><th>类型</th><th>分类名称</th><th>操作</th></tr></thead>
            <tbody>${categoryRows || '<tr><td colspan="3">暂无分类</td></tr>'}</tbody>
          </table>
        </div>
      </div>
    </section>
  `);
  wireForms();
  wireSettingsActions();
}

function rowData(row: HTMLTableRowElement) {
  const data: Record<string, string> = {};
  row.querySelectorAll<HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement>("input[name], select[name], textarea[name]").forEach((input) => {
    data[input.name] = input.value.trim();
  });
  return data;
}

async function refreshRecordsArea() {
  const form = document.querySelector<HTMLFormElement>("#recordsFilterForm");
  if (!form) return;
  await loadRecords(form);
  renderRecordsArea();
}

function wireRecordControls() {
  document.querySelectorAll<HTMLButtonElement>("[data-record-tab]").forEach((button) => {
    button.onclick = (event) => {
      event.preventDefault();
      state.recordsUi.activeTab = button.dataset.recordTab as RecordTab;
      renderRecordsArea();
    };
  });
  document.querySelector<HTMLSelectElement>("#recordPageSize")?.addEventListener("change", (event) => {
    state.recordsUi.pageSize = Number((event.currentTarget as HTMLSelectElement).value);
    resetRecordPages();
    renderRecordsArea();
  });
  document.querySelectorAll<HTMLButtonElement>("[data-page-action]").forEach((button) => {
    button.onclick = (event) => {
      event.preventDefault();
      const key = state.recordsUi.activeTab;
      const action = button.dataset.pageAction;
      state.recordsUi.pages[key] += action === "next" ? 1 : -1;
      renderRecordsArea();
    };
  });
}

function wireRecordActions() {
  document.querySelectorAll<HTMLButtonElement>("[data-record-action]").forEach((button) => {
    button.onclick = async (event) => {
      event.preventDefault();
      const action = button.dataset.recordAction!;
      const recordType = button.dataset.recordType!;
      const row = button.closest("tr") as HTMLTableRowElement | null;
      if (!row) return;
      const id = row.dataset.recordId;
      if (!id) return;
      const isDelete = action === "delete";
      if (isDelete && !confirm("确定删除这条记录吗？")) return;
      setButtonBusy(button, true, isDelete ? "删除中" : "保存中");
      try {
        const payload = rowData(row);
        const endpointBase = recordType === "daily-sales" ? "/api/daily-sales" : `/${["refunds", "settlements", "transactions"].includes(recordType) ? "api/" + recordType : ""}`;
        const endpoint = recordType === "daily-sales" ? `/api/daily-sales/${id}` : `/api/${recordType}/${id}`;
        await api(isDelete ? `${endpoint}/delete` : endpoint, {
          method: isDelete ? "POST" : "PUT",
          body: isDelete ? undefined : JSON.stringify(payload),
        });
        toast(isDelete ? "删除成功" : "修改成功");
        await refreshRecordsArea();
      } catch (error) {
        toast(error instanceof Error ? error.message : "操作失败", "error");
      } finally {
        setButtonBusy(button, false);
      }
    };
  });
  document.querySelectorAll<HTMLSelectElement>('tr[data-record-id] select[name="type"]').forEach((select) => {
    select.onchange = () => {
      const row = select.closest("tr");
      const categoryCell = row?.querySelector("select[name='category_id']") as HTMLSelectElement | null;
      if (categoryCell) categoryCell.outerHTML = categorySelect(select.value, "");
    };
  });
}

function wireSettingsActions() {
  document.querySelectorAll<HTMLButtonElement>("[data-action]").forEach((button) => {
    button.onclick = async (event) => {
      event.preventDefault();
      const action = button.dataset.action!;
      const row = button.closest("tr") as HTMLTableRowElement | null;
      if (!row) return;
      const isDelete = action.startsWith("delete");
      if (isDelete && !confirm("确定删除吗？历史记录会保留，但以后录入时不再显示。")) return;
      setButtonBusy(button, true, isDelete ? "删除中" : "保存中");
      try {
        if (action.endsWith("shop")) {
          const id = row.dataset.shopId;
          await api(isDelete ? `/api/shops/${id}/delete` : `/api/shops/${id}`, {
            method: isDelete ? "POST" : "PUT",
            body: isDelete ? undefined : JSON.stringify(rowData(row)),
          });
        } else {
          const id = row.dataset.categoryId;
          await api(isDelete ? `/api/categories/${id}/delete` : `/api/categories/${id}`, {
            method: isDelete ? "POST" : "PUT",
            body: isDelete ? undefined : JSON.stringify(rowData(row)),
          });
        }
        await loadBootstrap();
        toast(isDelete ? "删除成功" : "修改成功");
        renderSettings();
      } catch (error) {
        toast(error instanceof Error ? error.message : "操作失败", "error");
      } finally {
        setButtonBusy(button, false);
      }
    };
  });
}

async function renderUsers() {
  state.view = "users";
  const users = await api<{ users: { id: number; username: string; role: string; permissions: string; active: number }[] }>("/api/users");
  shell(`
    <header class="section-title">
      <div>
        <span>用户权限</span>
        <h1>给员工刚刚好的操作范围</h1>
      </div>
      <p>普通员工默认只能查看和新增，管理员可分配更多权限。</p>
    </header>
    <section class="grid">
      <form class="panel" data-endpoint="/api/users">
        <h2>新增用户</h2>
        ${field("username", "用户名")}
        ${field("password", "密码", "password", "123456")}
        <label><span>角色</span><select name="role"><option value="employee">普通员工</option><option value="admin">管理员</option></select></label>
        <fieldset>
          <legend>权限</legend>
          <label><input type="checkbox" name="permissions" value="view" checked>查看数据</label>
          <label><input type="checkbox" name="permissions" value="create" checked>新增记录</label>
          <label><input type="checkbox" name="permissions" value="edit">编辑记录</label>
          <label><input type="checkbox" name="permissions" value="delete">删除记录</label>
          <label><input type="checkbox" name="permissions" value="export">导出 Excel</label>
          <label><input type="checkbox" name="permissions" value="settings">基础设置</label>
          <label><input type="checkbox" name="permissions" value="users">用户管理</label>
        </fieldset>
        <button class="primary">保存用户</button>
      </form>
      <div class="panel wide">
        <h2>现有用户</h2>
        <div class="table-wrap">
          <table><thead><tr><th>ID</th><th>用户名</th><th>角色</th><th>权限</th><th>状态</th></tr></thead><tbody>${users.users.map((user) => `<tr><td>${user.id}</td><td>${user.username}</td><td>${user.role}</td><td>${JSON.parse(user.permissions).join(", ")}</td><td>${user.active ? "启用" : "停用"}</td></tr>`).join("")}</tbody></table>
        </div>
      </div>
    </section>
  `);
  wireForms();
}

async function render(view = "dashboard") {
  if (!state.bootstrapped) await loadBootstrap();
  if (view === "entries") await renderEntries();
  else if (view === "orderSchedule") await renderOrderSchedule();
  else if (view === "settings") renderSettings();
  else if (view === "users" && can("users")) await renderUsers();
  else await renderDashboard();
}

function renderLogin() {
  app.innerHTML = `
    <div class="toast-stack" aria-live="polite"></div>
    <div class="login">
      <form id="loginForm" class="login-card">
        <div class="login-mark">miniFMS</div>
        <h1>对账系统</h1>
        <p>局域网财务对账、实际到账利润统计</p>
        ${field("username", "用户名", "text", "admin")}
        ${field("password", "密码", "password", "admin")}
        <button class="primary">登录系统</button>
      </form>
    </div>
  `;
  document.querySelector<HTMLFormElement>("#loginForm")!.onsubmit = async (event) => {
    event.preventDefault();
    const button = document.querySelector<HTMLButtonElement>("#loginForm button");
    setButtonBusy(button, true, "登录中");
    try {
      const payload = formPayload(event.currentTarget as HTMLFormElement);
      const data = await api<{ user: SessionUser }>("/api/login", { method: "POST", body: JSON.stringify(payload) });
      state.user = data.user;
      await loadBootstrap();
      render("dashboard");
    } catch (error) {
      toast(error instanceof Error ? error.message : "登录失败", "error");
      setButtonBusy(button, false);
    }
  };
}

api<{ user: SessionUser | null }>("/api/me")
  .then(async (data) => {
    state.user = data.user;
    if (state.user) await render("dashboard");
    else renderLogin();
  })
  .catch(renderLogin);
