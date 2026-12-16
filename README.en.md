# Daizhang Desk (代账月结工作台)

[中文](README.md)

A month-end close board for bookkeepers who serve many small companies in mainland China. It lays out *client × month × task* in one table — documents to collect, bookkeeping, each tax filing, and closing — and counts down to the Chinese filing deadlines, marking items yellow when they are close and red when they are due or overdue.

Built for freelance accountants, small bookkeeping firms (5–100 clients), and group finance teams that manage several entities.

The user interface is in Simplified Chinese.

## Features

- **Client profiles and tax templates** — small-scale taxpayer (quarterly/monthly VAT), general taxpayer, and individual business templates; per-client items can be added or removed; custom tax types supported.
- **Filing calendar** — ships with the official 2026 monthly filing deadlines published by the State Taxation Administration and the 2026/2027 public holiday schedules. Months without official data are computed from the holiday schedule and clearly marked as estimates.
- **Monthly checklists** — collect / bookkeep / file / close tasks generated for every client every month; quarterly and annual filings appear only in their filing months. Generation is idempotent.
- **Red/yellow/green board** — counts working days to each deadline (defaults: ≤2 red, ≤5 yellow).
- **Login-free client uploads** — send a client a link; files they upload are filed under `client/period/document type/` and the matching collection task is marked as received.
- **Daily to-do push** for each accountant by email, WeCom group bot and/or Feishu group bot (with @-mentions).
- **Instant upload alerts**: when a client uploads, the responsible accountant is notified right away (what arrived, what is still missing).
- **Document reminders** — ready-to-send reminder text with the missing items and upload link, one-click email to the client, optional automatic reminders on chosen days of the month.
- **Excel import/export of clients**, bulk status changes, per-accountant progress, audit log, daily automatic backups.
- **Month-end Excel export** — summary, details, document list, overdue items.
- **Multiple users** — admins see all clients, accountants see their own.

## Install

Python 3.11+.

**Windows:** download the project, then in its folder run

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

It creates a virtual environment, installs dependencies, creates the admin account, and puts a desktop shortcut. Sign in as `admin` with the initial password shown (also saved in `初始管理员密码.txt` in the data directory).

**Docker:**

```bash
docker compose up -d
```

Set `DAIZHANG_BASE_URL` to the public URL so client upload links point to the right place.

**Plain Python:**

```bash
pip install .
python -m daizhang --data-dir ./data serve --open
```

## Demo

```bash
python -m daizhang --data-dir ./demo-data demo
python -m daizhang --data-dir ./demo-data serve --open
```

Users `admin`, `kuaiji1`, `kuaiji2`, password `demo1234`. All demo companies are fictional.

## Development

```bash
pip install -e ".[dev]"
pytest
ruff check daizhang tests
```

## License

[MIT](LICENSE) © 2026 zhangfang-xs (账房先生)

Deadlines computed by this tool are for planning only; always confirm with the tax authorities.
