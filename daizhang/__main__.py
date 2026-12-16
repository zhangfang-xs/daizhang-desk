"""命令行入口：python -m daizhang <命令>"""

from __future__ import annotations

import argparse
import logging
import sys
import webbrowser
from datetime import date

from sqlalchemy import select

from . import __version__, clock, config, jobs, services
from .core.periods import WorkMonth
from .db import make_engine, make_sessionmaker, migrate
from .models import User
from .security import hash_password, random_password

INITIAL_PW_FILE = "初始管理员密码.txt"


def _session(cfg: config.Config):
    engine = make_engine(cfg.db_path)
    migrate(engine)
    return make_sessionmaker(engine)()


def ensure_admin(cfg: config.Config, s) -> str | None:
    """库里一个账号都没有时，建管理员 admin，随机密码写到数据目录。返回密码。"""
    if s.scalar(select(User).limit(1)) is not None:
        return None
    pw = random_password()
    services.create_user(s, "admin", "管理员", pw, "admin", must_change=True)
    s.commit()
    (cfg.data_dir / INITIAL_PW_FILE).write_text(
        f"代账月结工作台 初始管理员账号\n用户名：admin\n密码：{pw}\n\n首次登录后会要求修改密码，改完本文件自动删除。\n",
        encoding="utf-8",
    )
    return pw


def cmd_init(cfg, args) -> int:
    with _session(cfg) as s:
        services.seed(s)
        s.commit()
        pw = ensure_admin(cfg, s)
    print(f"数据目录：{cfg.data_dir.resolve()}")
    if pw:
        print(f"已建管理员 admin，初始密码：{pw}（也写在数据目录的 {INITIAL_PW_FILE} 里）")
    else:
        print("已有账号，没有新建。")
    return 0


def cmd_demo(cfg, args) -> int:
    from .demo import load_demo

    with _session(cfg) as s:
        try:
            info = load_demo(s)
        except RuntimeError as e:
            print(e, file=sys.stderr)
            return 1
        s.commit()
    print(f"已写入演示数据：{info['clients']} 户虚构客户。")
    print("演示账号（密码都是 " + info["password"] + "）：")
    for u, name in info["accounts"]:
        print(f"  {u}  {name}")
    return 0


def cmd_gen(cfg, args) -> int:
    with _session(cfg) as s:
        services.seed(s)
        if args.month:
            r = services.generate_month(s, WorkMonth.parse(args.month))
        else:
            r = services.ensure_months(s)
        s.commit()
    print(f"新增 {r.created} 项，已有 {r.existing} 项")
    return 0


def cmd_notify(cfg, args) -> int:
    day = date.fromisoformat(args.date) if args.date else clock.today()
    with _session(cfg) as s:
        services.ensure_months(s, day)
        outcomes = jobs.send_daily_digests(s, day, dry_run=args.dry_run)
        s.commit()
    failed = 0
    for o in outcomes:
        print(f"{o.user}\t{o.status}\t{o.detail}")
        failed += o.status == "failed"
    return 1 if failed else 0


def cmd_backup(cfg, args) -> int:
    from .backup import make_backup

    with _session(cfg) as s:
        keep = int(services.get_settings(s).get("backup_keep") or 14)
    b = make_backup(cfg, keep=args.keep or keep)
    print(f"已备份：{b.path}（{b.size / 1024 / 1024:.1f} MB）")
    return 0


def cmd_remind(cfg, args) -> int:
    from . import remind

    day = date.fromisoformat(args.date) if args.date else clock.today()
    with _session(cfg) as s:
        services.ensure_months(s, day)
        results = remind.auto_remind(s, secret=cfg.secret_key, base_url=cfg.base_url, link_days=cfg.link_days,
                                     today=day)
        s.commit()
    if not results:
        print("今天不发：没开自动催资料、今天不是催资料日，或没有要催的客户")
    for r in results:
        print(f"{r.client}\t{r.status}\t{r.detail}")
    return 1 if any(r.status == "failed" for r in results) else 0


def cmd_reset_password(cfg, args) -> int:
    with _session(cfg) as s:
        u = s.scalar(select(User).where(User.username == args.username))
        if u is None:
            print(f"没有这个用户：{args.username}", file=sys.stderr)
            return 1
        pw = random_password()
        u.password_hash = hash_password(pw)
        u.must_change_password = True
        u.active = True
        s.commit()
    print(f"{args.username} 的临时密码：{pw}（登录后需修改）")
    return 0


def _already_running(url: str) -> bool:
    import json
    import urllib.request

    try:
        with urllib.request.urlopen(url + "healthz", timeout=2) as r:
            return bool(json.loads(r.read().decode("utf-8")).get("ok"))
    except (OSError, ValueError):
        return False


def cmd_serve(cfg, args) -> int:
    import uvicorn

    from .web.app import create_app

    host = args.host or cfg.host
    port = args.port or cfg.port
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}/"
    if _already_running(url):
        print(f"已经在运行：{url}")
        if args.open:
            webbrowser.open(url)
        return 0
    with _session(cfg) as s:
        services.seed(s)
        s.commit()
        pw = ensure_admin(cfg, s)
    print(f"代账月结工作台 {__version__}")
    print(f"数据目录：{cfg.data_dir.resolve()}")
    if pw:
        print(f"第一次运行：管理员 admin，初始密码 {pw}（也写在数据目录的 {INITIAL_PW_FILE} 里）")
    print(f"打开 {url}")
    app = create_app(cfg)
    if args.open:
        import threading

        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port, log_level="info", proxy_headers=args.proxy_headers,
                forwarded_allow_ips="*" if args.proxy_headers else None)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="daizhang", description="代账月结工作台")
    p.add_argument("--data-dir", help="数据目录（默认 ./data，或环境变量 DAIZHANG_DATA_DIR）")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd")

    sp = sub.add_parser("serve", help="启动网页服务")
    sp.add_argument("--host")
    sp.add_argument("--port", type=int)
    sp.add_argument("--open", action="store_true", help="启动后打开浏览器")
    sp.add_argument("--proxy-headers", action="store_true", help="在反向代理后面时打开，用真实访客 IP")
    sp.set_defaults(func=cmd_serve)

    sub.add_parser("init", help="建库并创建管理员").set_defaults(func=cmd_init)
    sub.add_parser("demo", help="在空库里写入演示数据（全部虚构）").set_defaults(func=cmd_demo)

    sp = sub.add_parser("gen-tasks", help="生成清单（默认本月和下月）")
    sp.add_argument("--month", help="申报月，如 2027-01")
    sp.set_defaults(func=cmd_gen)

    sp = sub.add_parser("notify", help="发每日待办（可配合系统计划任务）")
    sp.add_argument("--date", help="按哪天算，默认今天（北京时间）")
    sp.add_argument("--dry-run", action="store_true", help="只看要发什么，不真发")
    sp.set_defaults(func=cmd_notify)

    sp = sub.add_parser("remind", help="按设置自动给客户发催资料邮件（可配合系统计划任务）")
    sp.add_argument("--date", help="按哪天算，默认今天（北京时间）")
    sp.set_defaults(func=cmd_remind)

    sp = sub.add_parser("backup", help="备份数据库和客户资料到 <数据目录>/backups")
    sp.add_argument("--keep", type=int, help="保留最近几份（默认按设置，14 份）")
    sp.set_defaults(func=cmd_backup)

    sp = sub.add_parser("reset-password", help="重置某个账号的密码")
    sp.add_argument("username")
    sp.set_defaults(func=cmd_reset_password)
    return p


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = build_parser().parse_args(argv)
    if not getattr(args, "func", None):
        build_parser().print_help()
        return 0
    cfg = config.load(args.data_dir)
    return args.func(cfg, args) or 0


if __name__ == "__main__":
    sys.exit(main())
