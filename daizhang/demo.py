"""演示数据。公司、联系人、电话、邮箱全部虚构；信用代码用 DEMO 占位，不会与真实企业重复。"""

from __future__ import annotations

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import clock, services
from .core.periods import WorkMonth
from .core.status import DOING, DONE, NA, RECEIVED
from .models import Client, Task, User

DEMO_CLIENTS = [
    # 名称, 简称, 模板, 负责会计
    ("青禾商贸有限公司（示例）", "青禾商贸", "small_q", "kuaiji1"),
    ("北辰软件科技有限公司（示例）", "北辰软件", "general", "kuaiji1"),
    ("半山茶舍（示例）", "半山茶舍", "individual", "kuaiji1"),
    ("东篱餐饮管理有限公司（示例）", "东篱餐饮", "small_m", "kuaiji2"),
    ("远帆物流有限公司（示例）", "远帆物流", "general", "kuaiji2"),
    ("南溪设计工作室（示例）", "南溪设计", "small_q", "kuaiji2"),
    ("长川建材有限公司（示例）", "长川建材", "general", "admin"),
    ("小满文化传媒有限公司（示例）", "小满文化", "small_q", "admin"),
]

DEMO_USERS = [
    ("kuaiji1", "李会计（示例）", "accountant", "kuaiji1@example.com"),
    ("kuaiji2", "周会计（示例）", "accountant", "kuaiji2@example.com"),
]
DEMO_PASSWORD = "demo1234"


def load_demo(s: Session, today: date | None = None) -> dict:
    """在空库上写入演示数据。返回账号说明。已有客户时拒绝，避免弄乱真实数据。"""
    if s.scalar(select(Client).limit(1)) is not None:
        raise RuntimeError("库里已有客户，演示数据只能装在空库上")
    today = today or clock.today()
    services.seed(s)
    users = {u.username: u for u in s.scalars(select(User))}
    if "admin" not in users:
        users["admin"] = services.create_user(s, "admin", "管理员（示例）", DEMO_PASSWORD, "admin",
                                              "admin@example.com")
    for username, name, role, email in DEMO_USERS:
        if username not in users:
            users[username] = services.create_user(s, username, name, DEMO_PASSWORD, role, email)
    services.set_settings(s, {"firm_name": "示例代账事务所"})

    wm = WorkMonth(today.year, today.month)
    start = str(wm.add(-1))
    for i, (name, short, tpl, owner) in enumerate(DEMO_CLIENTS, 1):
        services.create_client(
            s, name=name, template_code=tpl, code=f"C{i:03d}", short_name=short,
            credit_code=f"DEMO{i:013d}", contact_name=f"联系人{i}（示例）",
            contact_phone=f"138-0000-{i:04d}", contact_email=f"client{i}@example.com",
            owner_user_id=users[owner].id, service_start=start,
        )
    s.flush()
    services.generate_month(s, wm.add(-1))
    services.generate_month(s, wm)
    services.generate_month(s, wm.add(1))

    # 上个月：基本做完，留一户没结账
    for t in s.scalars(select(Task).where(Task.work_month == str(wm.add(-1)))):
        if not (t.client.code == "C005" and t.item_key == "close"):
            services.set_task_status(s, t, DONE, users[t.client.owner.username])

    # 本月：做出深浅不一的进度
    progress = {"C001": 0.9, "C002": 0.5, "C003": 1.0, "C004": 0.2, "C005": 0.0,
                "C006": 0.6, "C007": 0.3, "C008": 0.75}
    for code, ratio in progress.items():
        tasks = list(s.scalars(select(Task).join(Client).where(
            Client.code == code, Task.work_month == str(wm)).order_by(Task.sort)))
        n = round(len(tasks) * ratio)
        for j, t in enumerate(tasks):
            if j < n:
                services.set_task_status(s, t, DONE, users[t.client.owner.username])
            elif j == n and t.category == "collect":
                services.set_task_status(s, t, RECEIVED, None)
            elif j == n:
                services.set_task_status(s, t, DOING, users[t.client.owner.username])
    t = s.scalar(select(Task).join(Client).where(Client.code == "C003", Task.work_month == str(wm),
                                                 Task.item_key == "collect:invoice_in"))
    if t is not None:
        services.set_task_status(s, t, NA, None, "本月无进项（示例备注）")
    s.flush()
    return {
        "accounts": [("admin", "管理员")] + [(u, n) for u, n, _, _ in DEMO_USERS],
        "password": DEMO_PASSWORD,
        "clients": len(DEMO_CLIENTS),
    }
