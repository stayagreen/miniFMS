import { createServer, IncomingMessage, ServerResponse } from "node:http";
import { DatabaseSync } from "node:sqlite";
import { createHash, randomBytes, timingSafeEqual } from "node:crypto";
import { existsSync, mkdirSync, readFileSync } from "node:fs";
import { extname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

type Role = "admin" | "employee";
type TxType = "income" | "expense";
type RefundType = "before_success" | "after_success";
type DbValue = string | number | null;

type Session = {
  userId: number;
  username: string;
  role: Role;
  permissions: string[];
  expiresAt: number;
};

const rootDir = resolve(fileURLToPath(new URL("..", import.meta.url)));
const dbDir = join(rootDir, "data");
const publicDir = join(rootDir, "dist", "public");
const sourcePublicDir = join(rootDir, "src", "public");
mkdirSync(dbDir, { recursive: true });

const db = new DatabaseSync(join(dbDir, "minifms.db"));
const sessions = new Map<string, Session>();

const defaultEmployeePermissions = ["view", "create"];
const adminPermissions = ["view", "create", "edit", "delete", "export", "users", "settings"];

function hashPassword(password: string) {
  return createHash("sha256").update(password).digest("hex");
}

function safeCompare(a: string, b: string) {
  const left = Buffer.from(a);
  const right = Buffer.from(b);
  return left.length === right.length && timingSafeEqual(left, right);
}

function initDb() {
  db.exec(`
    PRAGMA journal_mode = WAL;
    PRAGMA foreign_keys = ON;

    CREATE TABLE IF NOT EXISTS users (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      username TEXT NOT NULL UNIQUE,
      password_hash TEXT NOT NULL,
      role TEXT NOT NULL CHECK(role IN ('admin', 'employee')),
      permissions TEXT NOT NULL,
      active INTEGER NOT NULL DEFAULT 1,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS shops (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      name TEXT NOT NULL,
      platform TEXT NOT NULL,
      remark TEXT DEFAULT '',
      active INTEGER NOT NULL DEFAULT 1,
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS categories (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      type TEXT NOT NULL CHECK(type IN ('income', 'expense')),
      name TEXT NOT NULL,
      active INTEGER NOT NULL DEFAULT 1,
      UNIQUE(type, name)
    );

    CREATE TABLE IF NOT EXISTS daily_sales (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      date TEXT NOT NULL,
      shop_id INTEGER NOT NULL REFERENCES shops(id),
      gross_sales REAL NOT NULL DEFAULT 0,
      refund_before_success REAL NOT NULL DEFAULT 0,
      refund_after_success REAL NOT NULL DEFAULT 0,
      order_count INTEGER NOT NULL DEFAULT 0,
      remark TEXT DEFAULT '',
      created_by INTEGER REFERENCES users(id),
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS settlements (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      date TEXT NOT NULL,
      shop_id INTEGER NOT NULL REFERENCES shops(id),
      amount REAL NOT NULL DEFAULT 0,
      source TEXT DEFAULT '',
      order_date_range TEXT DEFAULT '',
      remark TEXT DEFAULT '',
      created_by INTEGER REFERENCES users(id),
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS refunds (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      date TEXT NOT NULL,
      shop_id INTEGER NOT NULL REFERENCES shops(id),
      amount REAL NOT NULL DEFAULT 0,
      refund_type TEXT NOT NULL CHECK(refund_type IN ('before_success', 'after_success')),
      remark TEXT DEFAULT '',
      created_by INTEGER REFERENCES users(id),
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS transactions (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      date TEXT NOT NULL,
      type TEXT NOT NULL CHECK(type IN ('income', 'expense')),
      category_id INTEGER REFERENCES categories(id),
      shop_id INTEGER REFERENCES shops(id),
      amount REAL NOT NULL DEFAULT 0,
      remark TEXT DEFAULT '',
      attachments TEXT DEFAULT '',
      created_by INTEGER REFERENCES users(id),
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS order_schedules (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      order_date TEXT NOT NULL,
      shop_id INTEGER NOT NULL REFERENCES shops(id),
      user_info TEXT DEFAULT '',
      product_image TEXT DEFAULT '',
      order_no TEXT NOT NULL,
      unit_price REAL NOT NULL DEFAULT 0,
      quantity INTEGER NOT NULL DEFAULT 0,
      total_amount REAL NOT NULL DEFAULT 0,
      delivery_date TEXT NOT NULL,
      status TEXT NOT NULL CHECK(status IN ('未交付', '已交付', '已取消')) DEFAULT '未交付',
      remark TEXT DEFAULT '',
      created_by INTEGER REFERENCES users(id),
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS audit_logs (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      user_id INTEGER REFERENCES users(id),
      action TEXT NOT NULL,
      target TEXT NOT NULL,
      detail TEXT DEFAULT '',
      created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );
  `);

  const orderScheduleColumns = db.prepare("PRAGMA table_info(order_schedules)").all() as { name: string }[];
  if (!orderScheduleColumns.some((column) => column.name === "user_info")) {
    db.exec("ALTER TABLE order_schedules ADD COLUMN user_info TEXT DEFAULT ''");
  }

  const transactionColumns = db.prepare("PRAGMA table_info(transactions)").all() as { name: string }[];
  if (!transactionColumns.some((column) => column.name === "attachments")) {
    db.exec("ALTER TABLE transactions ADD COLUMN attachments TEXT DEFAULT ''");
  }

  const admin = db.prepare("SELECT id FROM users WHERE username = ?").get("admin");
  if (!admin) {
    db.prepare("INSERT INTO users (username, password_hash, role, permissions) VALUES (?, ?, ?, ?)").run(
      "admin",
      hashPassword("admin"),
      "admin",
      JSON.stringify(adminPermissions),
    );
  }

  const categories = [
    ["expense", "进货"],
    ["expense", "快递"],
    ["expense", "人工"],
    ["expense", "广告"],
    ["expense", "平台费"],
    ["expense", "房租"],
    ["expense", "软件服务费"],
    ["expense", "售后成本"],
    ["expense", "其他支出"],
    ["income", "其他收入"],
    ["income", "补贴"],
    ["income", "返利"],
  ];
  const insertCategory = db.prepare("INSERT OR IGNORE INTO categories (type, name) VALUES (?, ?)");
  for (const category of categories) insertCategory.run(...category);
}

function json(res: ServerResponse, status: number, body: unknown) {
  const payload = JSON.stringify(body);
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": Buffer.byteLength(payload),
    "Cache-Control": "no-store",
  });
  res.end(payload);
}

function text(res: ServerResponse, status: number, body: string, contentType = "text/plain; charset=utf-8") {
  res.writeHead(status, {
    "Content-Type": contentType,
    "Cache-Control": "no-store",
  });
  res.end(body);
}

function parseCookies(req: IncomingMessage) {
  const cookies = new Map<string, string>();
  for (const part of (req.headers.cookie ?? "").split(";")) {
    const [key, ...value] = part.trim().split("=");
    if (key) cookies.set(key, decodeURIComponent(value.join("=")));
  }
  return cookies;
}

function getSession(req: IncomingMessage) {
  const token = parseCookies(req).get("session");
  if (!token) return null;
  const session = sessions.get(token);
  if (!session || session.expiresAt < Date.now()) {
    if (token) sessions.delete(token);
    return null;
  }
  return session;
}

function requireAuth(req: IncomingMessage, res: ServerResponse, permission = "view") {
  const session = getSession(req);
  if (!session) {
    json(res, 401, { error: "请先登录" });
    return null;
  }
  if (!session.permissions.includes(permission)) {
    json(res, 403, { error: "当前账号没有此权限" });
    return null;
  }
  return session;
}

async function readBody(req: IncomingMessage) {
  const chunks: Buffer[] = [];
  for await (const chunk of req) chunks.push(Buffer.from(chunk));
  if (!chunks.length) return {};
  return JSON.parse(Buffer.concat(chunks).toString("utf8")) as Record<string, unknown>;
}

function str(body: Record<string, unknown>, key: string, fallback = "") {
  const value = body[key];
  return typeof value === "string" ? value.trim() : fallback;
}

function num(body: Record<string, unknown>, key: string, fallback = 0) {
  const value = Number(body[key]);
  return Number.isFinite(value) ? value : fallback;
}

function maybeId(body: Record<string, unknown>, key: string) {
  const value = Number(body[key]);
  return Number.isFinite(value) && value > 0 ? value : null;
}

function pathId(path: string, prefix: string) {
  const match = path.match(new RegExp(`^${prefix}/(\\d+)(?:/delete)?$`));
  return match ? Number(match[1]) : 0;
}

function requireText(body: Record<string, unknown>, key: string, label: string) {
  const value = str(body, key);
  if (!value) throw new Error(`${label}不能为空`);
  return value;
}

function parseImageList(value = "") {
  const trimmed = value.trim();
  if (!trimmed) return [] as string[];
  try {
    const parsed = JSON.parse(trimmed);
    if (Array.isArray(parsed)) return parsed.map((item) => String(item || "").trim()).filter(Boolean);
  } catch {
    // Keep legacy single-value image fields readable.
  }
  return [trimmed];
}

function serializeImageList(images: string[]) {
  const cleaned = images.map((image) => image.trim()).filter(Boolean);
  return cleaned.length ? JSON.stringify(cleaned) : "";
}

function transactionAttachments(body: Record<string, unknown>) {
  const images = parseImageList(str(body, "attachments"));
  if (images.length > 10) throw new Error("附件最多上传 10 张图片");
  return serializeImageList(images);
}

function dateRange(url: URL) {
  const end = url.searchParams.get("end") || new Date().toISOString().slice(0, 10);
  const start = url.searchParams.get("start") || end.slice(0, 8) + "01";
  const shopId = Number(url.searchParams.get("shopId") || 0);
  const platform = url.searchParams.get("platform") || "";
  return { start, end, shopId, platform };
}

function scopeWhere(alias: string, shopId: number, platform: string) {
  const conditions = [`${alias}.date BETWEEN ? AND ?`];
  const params: DbValue[] = [];
  if (shopId > 0) {
    conditions.push(`${alias}.shop_id = ?`);
    params.push(shopId);
  }
  if (platform) {
    conditions.push("s.platform = ?");
    params.push(platform);
  }
  return { sql: conditions.join(" AND "), params };
}

function total(sql: string, params: DbValue[]) {
  const row = db.prepare(sql).get(...params) as { total?: number } | undefined;
  return Number(row?.total ?? 0);
}

function getSummary(start: string, end: string, shopId = 0, platform = "") {
  const salesWhere = scopeWhere("d", shopId, platform);
  const settlementWhere = scopeWhere("st", shopId, platform);
  const refundWhere = scopeWhere("r", shopId, platform);
  const txWhere = scopeWhere("t", shopId, platform);

  const salesParams = [start, end, ...salesWhere.params];
  const settlementParams = [start, end, ...settlementWhere.params];
  const refundParams = [start, end, ...refundWhere.params];
  const txParams = [start, end, ...txWhere.params];

  const grossSales = total(`SELECT SUM(d.gross_sales) total FROM daily_sales d JOIN shops s ON s.id = d.shop_id WHERE ${salesWhere.sql}`, salesParams);
  const refundBefore = total(`SELECT SUM(d.refund_before_success) total FROM daily_sales d JOIN shops s ON s.id = d.shop_id WHERE ${salesWhere.sql}`, salesParams)
    + total(`SELECT SUM(r.amount) total FROM refunds r JOIN shops s ON s.id = r.shop_id WHERE ${refundWhere.sql} AND r.refund_type = 'before_success'`, refundParams);
  const refundAfter = total(`SELECT SUM(d.refund_after_success) total FROM daily_sales d JOIN shops s ON s.id = d.shop_id WHERE ${salesWhere.sql}`, salesParams)
    + total(`SELECT SUM(r.amount) total FROM refunds r JOIN shops s ON s.id = r.shop_id WHERE ${refundWhere.sql} AND r.refund_type = 'after_success'`, refundParams);
  const settlements = total(`SELECT SUM(st.amount) total FROM settlements st JOIN shops s ON s.id = st.shop_id WHERE ${settlementWhere.sql}`, settlementParams);
  const otherIncome = total(`SELECT SUM(t.amount) total FROM transactions t LEFT JOIN shops s ON s.id = t.shop_id WHERE ${txWhere.sql} AND t.type = 'income'`, txParams);
  const expenses = total(`SELECT SUM(t.amount) total FROM transactions t LEFT JOIN shops s ON s.id = t.shop_id WHERE ${txWhere.sql} AND t.type = 'expense'`, txParams);
  const operatingNetSales = grossSales - refundBefore - refundAfter;
  const actualProfit = settlements + otherIncome - refundAfter - expenses;

  return {
    start,
    end,
    grossSales,
    refundBefore,
    refundAfter,
    operatingNetSales,
    settlements,
    otherIncome,
    expenses,
    actualProfit,
  };
}

function dailyRows(start: string, end: string, shopId = 0, platform = "") {
  const rows: Record<string, ReturnType<typeof getSummary>> = {};
  const dayMs = 24 * 60 * 60 * 1000;
  for (let time = Date.parse(start); time <= Date.parse(end); time += dayMs) {
    const date = new Date(time).toISOString().slice(0, 10);
    rows[date] = getSummary(date, date, shopId, platform);
  }
  return Object.values(rows);
}

function audit(session: Session, action: string, target: string, detail = "") {
  db.prepare("INSERT INTO audit_logs (user_id, action, target, detail) VALUES (?, ?, ?, ?)").run(session.userId, action, target, detail);
}

function excelTable(title: string, headers: string[], rows: Record<string, unknown>[]) {
  const escape = (value: unknown) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
  return `<!doctype html><html><head><meta charset="utf-8"></head><body><h2>${escape(title)}</h2><table border="1"><thead><tr>${headers.map((h) => `<th>${escape(h)}</th>`).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${headers.map((h) => `<td>${escape(row[h])}</td>`).join("")}</tr>`).join("")}</tbody></table></body></html>`;
}

function exportRows(start: string, end: string, shopId = 0, platform = "") {
  return dailyRows(start, end, shopId, platform).map((row) => ({
    日期: row.start,
    营业额: row.grossSales,
    成功前退款: row.refundBefore,
    成功后退款: row.refundAfter,
    经营净销售额: row.operatingNetSales,
    实际到账: row.settlements,
    其他收入: row.otherIncome,
    支出: row.expenses,
    实际利润: row.actualProfit,
  }));
}

function serveStatic(req: IncomingMessage, res: ServerResponse, url: URL) {
  const pathname = url.pathname === "/" ? "/index.html" : url.pathname;
  let filePath = resolve(join(publicDir, pathname));
  if (!filePath.startsWith(publicDir) || !existsSync(filePath)) {
    filePath = resolve(join(sourcePublicDir, pathname));
  }
  if ((!filePath.startsWith(publicDir) && !filePath.startsWith(sourcePublicDir)) || !existsSync(filePath)) {
    text(res, 404, "Not found");
    return;
  }
  const types: Record<string, string> = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
  };
  text(res, 200, readFileSync(filePath, "utf8"), types[extname(filePath)] ?? "application/octet-stream");
}

async function handleApi(req: IncomingMessage, res: ServerResponse, url: URL) {
  try {
    const method = req.method ?? "GET";
    const path = url.pathname;

    if (method === "POST" && path === "/api/login") {
      const body = await readBody(req);
      const username = str(body, "username");
      const password = str(body, "password");
      const user = db.prepare("SELECT * FROM users WHERE username = ? AND active = 1").get(username) as
        | { id: number; username: string; password_hash: string; role: Role; permissions: string }
        | undefined;
      if (!user || !safeCompare(user.password_hash, hashPassword(password))) {
        json(res, 401, { error: "用户名或密码错误" });
        return;
      }
      const token = randomBytes(24).toString("hex");
      const session = {
        userId: user.id,
        username: user.username,
        role: user.role,
        permissions: JSON.parse(user.permissions) as string[],
        expiresAt: Date.now() + 1000 * 60 * 60 * 12,
      };
      sessions.set(token, session);
      res.setHeader("Set-Cookie", `session=${encodeURIComponent(token)}; HttpOnly; SameSite=Lax; Path=/; Max-Age=43200`);
      json(res, 200, { user: session });
      return;
    }

    if (method === "POST" && path === "/api/logout") {
      const token = parseCookies(req).get("session");
      if (token) sessions.delete(token);
      res.setHeader("Set-Cookie", "session=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0");
      json(res, 200, { ok: true });
      return;
    }

    if (method === "GET" && path === "/api/me") {
      const session = getSession(req);
      json(res, 200, { user: session });
      return;
    }

    if (method === "GET" && path === "/api/bootstrap") {
      const session = requireAuth(req, res);
      if (!session) return;
      const shops = db.prepare("SELECT * FROM shops WHERE active = 1 ORDER BY platform, name").all();
      const categories = db.prepare("SELECT * FROM categories WHERE active = 1 ORDER BY type, name").all();
      const platforms = db.prepare("SELECT DISTINCT platform FROM shops WHERE active = 1 ORDER BY platform").all();
      json(res, 200, { user: session, shops, categories, platforms, permissions: { employee: defaultEmployeePermissions, admin: adminPermissions } });
      return;
    }

    if (method === "GET" && path === "/api/summary") {
      const session = requireAuth(req, res);
      if (!session) return;
      const { start, end, shopId, platform } = dateRange(url);
      json(res, 200, { summary: getSummary(start, end, shopId, platform), daily: dailyRows(start, end, shopId, platform) });
      return;
    }

    if (method === "GET" && path === "/api/records") {
      const session = requireAuth(req, res);
      if (!session) return;
      const { start, end, shopId, platform } = dateRange(url);
      const scoped = (alias: string, shopRequired = true) => {
        const conditions = [`${alias}.date BETWEEN ? AND ?`];
        const params: DbValue[] = [start, end];
        if (shopId > 0) {
          conditions.push(`${alias}.shop_id = ?`);
          params.push(shopId);
        }
        if (platform) {
          conditions.push("s.platform = ?");
          params.push(platform);
        }
        if (!shopRequired && shopId === 0 && !platform) {
          return { where: `${alias}.date BETWEEN ? AND ?`, params: [start, end] as DbValue[] };
        }
        return { where: conditions.join(" AND "), params };
      };
      const salesScope = scoped("d");
      const settlementScope = scoped("st");
      const refundScope = scoped("r");
      const txScope = scoped("t", false);
      json(res, 200, {
        dailySales: db.prepare(`SELECT d.*, s.name shop_name, s.platform FROM daily_sales d JOIN shops s ON s.id = d.shop_id WHERE ${salesScope.where} ORDER BY d.date DESC, d.id DESC`).all(...salesScope.params),
        settlements: db.prepare(`SELECT st.*, s.name shop_name, s.platform FROM settlements st JOIN shops s ON s.id = st.shop_id WHERE ${settlementScope.where} ORDER BY st.date DESC, st.id DESC`).all(...settlementScope.params),
        refunds: db.prepare(`SELECT r.*, s.name shop_name, s.platform FROM refunds r JOIN shops s ON s.id = r.shop_id WHERE ${refundScope.where} ORDER BY r.date DESC, r.id DESC`).all(...refundScope.params),
        transactions: db.prepare(`SELECT t.*, c.name category_name, s.name shop_name, s.platform FROM transactions t LEFT JOIN categories c ON c.id = t.category_id LEFT JOIN shops s ON s.id = t.shop_id WHERE ${txScope.where} ORDER BY t.date DESC, t.id DESC`).all(...txScope.params),
      });
      return;
    }

    if (method === "GET" && path === "/api/order-schedules") {
      const session = requireAuth(req, res);
      if (!session) return;
      const start = url.searchParams.get("start") || "";
      const end = url.searchParams.get("end") || "";
      const shopId = Number(url.searchParams.get("shopId") || 0);
      const status = url.searchParams.get("status") || "";
      const conditions: string[] = [];
      const params: DbValue[] = [];
      if (start) {
        conditions.push("o.delivery_date >= ?");
        params.push(start);
      }
      if (end) {
        conditions.push("o.delivery_date <= ?");
        params.push(end);
      }
      if (shopId > 0) {
        conditions.push("o.shop_id = ?");
        params.push(shopId);
      }
      if (status) {
        conditions.push("o.status = ?");
        params.push(status);
      }
      const where = conditions.length ? `WHERE ${conditions.join(" AND ")}` : "";
      const orders = db.prepare(`
        SELECT o.*, s.name shop_name, s.platform
        FROM order_schedules o
        JOIN shops s ON s.id = o.shop_id
        ${where}
        ORDER BY o.delivery_date ASC, o.id DESC
      `).all(...params);
      json(res, 200, { orders });
      return;
    }

    if (method === "POST" && path === "/api/order-schedules") {
      const session = requireAuth(req, res, "create");
      if (!session) return;
      const body = await readBody(req);
      const unitPrice = num(body, "unit_price");
      const quantity = Math.max(0, Math.floor(num(body, "quantity")));
      const totalAmount = unitPrice * quantity;
      db.prepare("INSERT INTO order_schedules (order_date, shop_id, user_info, product_image, order_no, unit_price, quantity, total_amount, delivery_date, status, remark, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)").run(
        requireText(body, "order_date", "下单日期"),
        maybeId(body, "shop_id"),
        str(body, "user_info"),
        str(body, "product_image"),
        requireText(body, "order_no", "订单号"),
        unitPrice,
        quantity,
        totalAmount,
        requireText(body, "delivery_date", "交付日期"),
        str(body, "status", "未交付"),
        str(body, "remark"),
        session.userId,
      );
      audit(session, "create", "order_schedule", str(body, "order_no"));
      json(res, 200, { ok: true });
      return;
    }

    const orderScheduleId = pathId(path, "/api/order-schedules");
    if (orderScheduleId && method === "PUT") {
      const session = requireAuth(req, res, "edit");
      if (!session) return;
      const body = await readBody(req);
      const unitPrice = num(body, "unit_price");
      const quantity = Math.max(0, Math.floor(num(body, "quantity")));
      const totalAmount = unitPrice * quantity;
      db.prepare("UPDATE order_schedules SET order_date = ?, shop_id = ?, user_info = ?, product_image = ?, order_no = ?, unit_price = ?, quantity = ?, total_amount = ?, delivery_date = ?, status = ?, remark = ? WHERE id = ?").run(
        requireText(body, "order_date", "下单日期"),
        maybeId(body, "shop_id"),
        str(body, "user_info"),
        str(body, "product_image"),
        requireText(body, "order_no", "订单号"),
        unitPrice,
        quantity,
        totalAmount,
        requireText(body, "delivery_date", "交付日期"),
        str(body, "status", "未交付"),
        str(body, "remark"),
        orderScheduleId,
      );
      audit(session, "update", "order_schedule", String(orderScheduleId));
      json(res, 200, { ok: true });
      return;
    }

    if (orderScheduleId && (method === "DELETE" || (method === "POST" && path.endsWith("/delete")))) {
      const session = requireAuth(req, res, "delete");
      if (!session) return;
      db.prepare("DELETE FROM order_schedules WHERE id = ?").run(orderScheduleId);
      audit(session, "delete", "order_schedule", String(orderScheduleId));
      json(res, 200, { ok: true });
      return;
    }

    if (method === "POST" && path === "/api/shops") {
      const session = requireAuth(req, res, "settings");
      if (!session) return;
      const body = await readBody(req);
      const name = requireText(body, "name", "店铺名称");
      const platform = requireText(body, "platform", "平台");
      const duplicate = db.prepare("SELECT id FROM shops WHERE active = 1 AND name = ?").get(name);
      if (duplicate) {
        json(res, 409, { error: "店铺名称不能重复" });
        return;
      }
      db.prepare("INSERT INTO shops (name, platform, remark) VALUES (?, ?, ?)").run(name, platform, str(body, "remark"));
      audit(session, "create", "shop", name);
      json(res, 200, { ok: true });
      return;
    }

    const shopIdForUpdate = pathId(path, "/api/shops");
    if (shopIdForUpdate && method === "PUT") {
      const session = requireAuth(req, res, "settings");
      if (!session) return;
      const body = await readBody(req);
      const name = requireText(body, "name", "店铺名称");
      const platform = requireText(body, "platform", "平台");
      const duplicate = db.prepare("SELECT id FROM shops WHERE active = 1 AND name = ? AND id <> ?").get(name, shopIdForUpdate);
      if (duplicate) {
        json(res, 409, { error: "店铺名称不能重复" });
        return;
      }
      db.prepare("UPDATE shops SET name = ?, platform = ?, remark = ? WHERE id = ?").run(name, platform, str(body, "remark"), shopIdForUpdate);
      audit(session, "update", "shop", `${shopIdForUpdate}:${name}`);
      json(res, 200, { ok: true });
      return;
    }

    if (shopIdForUpdate && (method === "DELETE" || (method === "POST" && path.endsWith("/delete")))) {
      const session = requireAuth(req, res, "settings");
      if (!session) return;
      db.prepare("UPDATE shops SET active = 0 WHERE id = ?").run(shopIdForUpdate);
      audit(session, "delete", "shop", String(shopIdForUpdate));
      json(res, 200, { ok: true });
      return;
    }

    if (method === "POST" && path === "/api/categories") {
      const session = requireAuth(req, res, "settings");
      if (!session) return;
      const body = await readBody(req);
      const type = str(body, "type") as TxType;
      const name = requireText(body, "name", "分类名称");
      const duplicate = db.prepare("SELECT id FROM categories WHERE active = 1 AND type = ? AND name = ?").get(type, name);
      if (duplicate) {
        json(res, 409, { error: "同一收支类型下分类名称不能重复" });
        return;
      }
      const inactive = db.prepare("SELECT id FROM categories WHERE active = 0 AND type = ? AND name = ?").get(type, name) as { id: number } | undefined;
      if (inactive) {
        db.prepare("UPDATE categories SET active = 1 WHERE id = ?").run(inactive.id);
      } else {
        db.prepare("INSERT INTO categories (type, name) VALUES (?, ?)").run(type, name);
      }
      audit(session, "create", "category", name);
      json(res, 200, { ok: true });
      return;
    }

    const categoryIdForUpdate = pathId(path, "/api/categories");
    if (categoryIdForUpdate && method === "PUT") {
      const session = requireAuth(req, res, "settings");
      if (!session) return;
      const body = await readBody(req);
      const type = str(body, "type") as TxType;
      const name = requireText(body, "name", "分类名称");
      const duplicate = db.prepare("SELECT id FROM categories WHERE type = ? AND name = ? AND id <> ?").get(type, name, categoryIdForUpdate);
      if (duplicate) {
        json(res, 409, { error: "同一收支类型下分类名称不能重复" });
        return;
      }
      db.prepare("UPDATE categories SET type = ?, name = ? WHERE id = ?").run(type, name, categoryIdForUpdate);
      audit(session, "update", "category", `${categoryIdForUpdate}:${name}`);
      json(res, 200, { ok: true });
      return;
    }

    if (categoryIdForUpdate && (method === "DELETE" || (method === "POST" && path.endsWith("/delete")))) {
      const session = requireAuth(req, res, "settings");
      if (!session) return;
      db.prepare("UPDATE categories SET active = 0 WHERE id = ?").run(categoryIdForUpdate);
      audit(session, "delete", "category", String(categoryIdForUpdate));
      json(res, 200, { ok: true });
      return;
    }

    if (method === "POST" && path === "/api/daily-sales") {
      const session = requireAuth(req, res, "create");
      if (!session) return;
      const body = await readBody(req);
      db.prepare("INSERT INTO daily_sales (date, shop_id, gross_sales, refund_before_success, refund_after_success, order_count, remark, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)").run(
        str(body, "date"),
        maybeId(body, "shop_id"),
        num(body, "gross_sales"),
        num(body, "refund_before_success"),
        num(body, "refund_after_success"),
        num(body, "order_count"),
        str(body, "remark"),
        session.userId,
      );
      audit(session, "create", "daily_sales", str(body, "date"));
      json(res, 200, { ok: true });
      return;
    }

    const dailySalesId = pathId(path, "/api/daily-sales");
    if (dailySalesId && method === "PUT") {
      const session = requireAuth(req, res, "edit");
      if (!session) return;
      const body = await readBody(req);
      db.prepare("UPDATE daily_sales SET date = ?, shop_id = ?, gross_sales = ?, refund_before_success = ?, refund_after_success = ?, order_count = ?, remark = ? WHERE id = ?").run(
        str(body, "date"),
        maybeId(body, "shop_id"),
        num(body, "gross_sales"),
        num(body, "refund_before_success"),
        num(body, "refund_after_success"),
        num(body, "order_count"),
        str(body, "remark"),
        dailySalesId,
      );
      audit(session, "update", "daily_sales", String(dailySalesId));
      json(res, 200, { ok: true });
      return;
    }

    if (dailySalesId && (method === "DELETE" || (method === "POST" && path.endsWith("/delete")))) {
      const session = requireAuth(req, res, "delete");
      if (!session) return;
      db.prepare("DELETE FROM daily_sales WHERE id = ?").run(dailySalesId);
      audit(session, "delete", "daily_sales", String(dailySalesId));
      json(res, 200, { ok: true });
      return;
    }

    if (method === "POST" && path === "/api/settlements") {
      const session = requireAuth(req, res, "create");
      if (!session) return;
      const body = await readBody(req);
      db.prepare("INSERT INTO settlements (date, shop_id, amount, source, order_date_range, remark, created_by) VALUES (?, ?, ?, ?, ?, ?, ?)").run(
        str(body, "date"),
        maybeId(body, "shop_id"),
        num(body, "amount"),
        str(body, "source"),
        str(body, "order_date_range"),
        str(body, "remark"),
        session.userId,
      );
      audit(session, "create", "settlement", str(body, "date"));
      json(res, 200, { ok: true });
      return;
    }

    const settlementId = pathId(path, "/api/settlements");
    if (settlementId && method === "PUT") {
      const session = requireAuth(req, res, "edit");
      if (!session) return;
      const body = await readBody(req);
      db.prepare("UPDATE settlements SET date = ?, shop_id = ?, amount = ?, source = ?, order_date_range = ?, remark = ? WHERE id = ?").run(
        str(body, "date"),
        maybeId(body, "shop_id"),
        num(body, "amount"),
        str(body, "source"),
        str(body, "order_date_range"),
        str(body, "remark"),
        settlementId,
      );
      audit(session, "update", "settlement", String(settlementId));
      json(res, 200, { ok: true });
      return;
    }

    if (settlementId && (method === "DELETE" || (method === "POST" && path.endsWith("/delete")))) {
      const session = requireAuth(req, res, "delete");
      if (!session) return;
      db.prepare("DELETE FROM settlements WHERE id = ?").run(settlementId);
      audit(session, "delete", "settlement", String(settlementId));
      json(res, 200, { ok: true });
      return;
    }

    if (method === "POST" && path === "/api/refunds") {
      const session = requireAuth(req, res, "create");
      if (!session) return;
      const body = await readBody(req);
      db.prepare("INSERT INTO refunds (date, shop_id, amount, refund_type, remark, created_by) VALUES (?, ?, ?, ?, ?, ?)").run(
        str(body, "date"),
        maybeId(body, "shop_id"),
        num(body, "amount"),
        str(body, "refund_type") as RefundType,
        str(body, "remark"),
        session.userId,
      );
      audit(session, "create", "refund", str(body, "date"));
      json(res, 200, { ok: true });
      return;
    }

    const refundId = pathId(path, "/api/refunds");
    if (refundId && method === "PUT") {
      const session = requireAuth(req, res, "edit");
      if (!session) return;
      const body = await readBody(req);
      db.prepare("UPDATE refunds SET date = ?, shop_id = ?, amount = ?, refund_type = ?, remark = ? WHERE id = ?").run(
        str(body, "date"),
        maybeId(body, "shop_id"),
        num(body, "amount"),
        str(body, "refund_type") as RefundType,
        str(body, "remark"),
        refundId,
      );
      audit(session, "update", "refund", String(refundId));
      json(res, 200, { ok: true });
      return;
    }

    if (refundId && (method === "DELETE" || (method === "POST" && path.endsWith("/delete")))) {
      const session = requireAuth(req, res, "delete");
      if (!session) return;
      db.prepare("DELETE FROM refunds WHERE id = ?").run(refundId);
      audit(session, "delete", "refund", String(refundId));
      json(res, 200, { ok: true });
      return;
    }

    if (method === "POST" && path === "/api/transactions") {
      const session = requireAuth(req, res, "create");
      if (!session) return;
      const body = await readBody(req);
      db.prepare("INSERT INTO transactions (date, type, category_id, shop_id, amount, remark, attachments, created_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?)").run(
        str(body, "date"),
        str(body, "type") as TxType,
        maybeId(body, "category_id"),
        maybeId(body, "shop_id"),
        num(body, "amount"),
        str(body, "remark"),
        transactionAttachments(body),
        session.userId,
      );
      audit(session, "create", "transaction", str(body, "date"));
      json(res, 200, { ok: true });
      return;
    }

    const transactionId = pathId(path, "/api/transactions");
    if (transactionId && method === "PUT") {
      const session = requireAuth(req, res, "edit");
      if (!session) return;
      const body = await readBody(req);
      db.prepare("UPDATE transactions SET date = ?, type = ?, category_id = ?, shop_id = ?, amount = ?, remark = ?, attachments = ? WHERE id = ?").run(
        str(body, "date"),
        str(body, "type") as TxType,
        maybeId(body, "category_id"),
        maybeId(body, "shop_id"),
        num(body, "amount"),
        str(body, "remark"),
        transactionAttachments(body),
        transactionId,
      );
      audit(session, "update", "transaction", String(transactionId));
      json(res, 200, { ok: true });
      return;
    }

    if (transactionId && (method === "DELETE" || (method === "POST" && path.endsWith("/delete")))) {
      const session = requireAuth(req, res, "delete");
      if (!session) return;
      db.prepare("DELETE FROM transactions WHERE id = ?").run(transactionId);
      audit(session, "delete", "transaction", String(transactionId));
      json(res, 200, { ok: true });
      return;
    }

    if (method === "GET" && path === "/api/users") {
      const session = requireAuth(req, res, "users");
      if (!session) return;
      json(res, 200, { users: db.prepare("SELECT id, username, role, permissions, active, created_at FROM users ORDER BY id").all() });
      return;
    }

    if (method === "POST" && path === "/api/users") {
      const session = requireAuth(req, res, "users");
      if (!session) return;
      const body = await readBody(req);
      const role = str(body, "role", "employee") as Role;
      const permissions = Array.isArray(body.permissions) ? body.permissions : role === "admin" ? adminPermissions : defaultEmployeePermissions;
      db.prepare("INSERT INTO users (username, password_hash, role, permissions) VALUES (?, ?, ?, ?)").run(
        str(body, "username"),
        hashPassword(str(body, "password", "123456")),
        role,
        JSON.stringify(permissions),
      );
      audit(session, "create", "user", str(body, "username"));
      json(res, 200, { ok: true });
      return;
    }

    if (method === "GET" && path === "/api/export") {
      const session = requireAuth(req, res, "export");
      if (!session) return;
      const { start, end, shopId, platform } = dateRange(url);
      const rows = exportRows(start, end, shopId, platform);
      const headers = ["日期", "营业额", "成功前退款", "成功后退款", "经营净销售额", "实际到账", "其他收入", "支出", "实际利润"];
      const file = excelTable(`对账报表 ${start} 至 ${end}`, headers, rows);
      res.writeHead(200, {
        "Content-Type": "application/vnd.ms-excel; charset=utf-8",
        "Content-Disposition": `attachment; filename="${encodeURIComponent(`报表-${start}-${end}`)}.xls"`,
      });
      res.end(file);
      return;
    }

    json(res, 404, { error: "接口不存在" });
  } catch (error) {
    if (error instanceof Error && error.message.endsWith("不能为空")) {
      json(res, 400, { error: error.message });
      return;
    }
    json(res, 500, { error: error instanceof Error ? error.message : "服务器错误" });
  }
}

const port = Number(process.env.PORT || 2000);

initDb();

createServer((req, res) => {
  const url = new URL(req.url ?? "/", `http://${req.headers.host ?? "localhost"}`);
  if (url.pathname.startsWith("/api/")) {
    void handleApi(req, res, url);
    return;
  }
  serveStatic(req, res, url);
}).listen(port, "0.0.0.0", () => {
  console.log(`miniFMS running at http://localhost:${port}`);
});
