# miniFMS 对账系统

一个基于 TypeScript、Node.js 和 SQLite `.db` 的局域网网页版财务对账系统。

## 核心口径

实际利润按实际到账账面金额计算：

```text
实际利润 = 实际到账 + 其他收入 - 交易成功后退款 - 支出
```

营业额、交易成功前退款用于经营统计，不直接计入实际利润。

## 默认账号

```text
用户名：admin
密码：admin
```

## 启动

首次使用先安装依赖：

```powershell
npm.cmd install --cache .npm-cache
```

构建：

```powershell
npm.cmd run build
```

启动服务：

```powershell
npm.cmd start
```

本机访问：

```text
http://localhost:2000
```

局域网其他电脑访问：

```text
http://本机局域网IP:2000
```

数据库文件会自动创建在：

```text
data/minifms.db
```

## 已实现功能

- 用户名密码登录
- 默认管理员 `admin / admin`
- 普通员工默认权限：查看、新增
- 管理员可新增用户
- 店铺和平台管理
- 收入、支出分类预设和新增
- 每日营业额登记
- 实际到账登记
- 退款登记，区分交易成功前和交易成功后
- 其他收入、支出登记
- 自定义时间段统计
- 店铺、平台、全局统计
- 日报表、月报表 Excel 导出
