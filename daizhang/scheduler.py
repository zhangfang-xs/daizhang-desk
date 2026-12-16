"""程序内定时：每天生成清单、按设定时间推送待办。时区固定北京时间。"""

from __future__ import annotations

import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from . import backup, clock, jobs, remind, services

log = logging.getLogger("daizhang.scheduler")


def _parse_time(s: str) -> tuple[int, int]:
    try:
        h, m = s.strip().split(":")
        h, m = int(h), int(m)
        if 0 <= h < 24 and 0 <= m < 60:
            return h, m
    except ValueError:
        pass
    return 8, 30


def start(app) -> BackgroundScheduler:
    sched = BackgroundScheduler(timezone=clock.TZ)
    Session = app.state.Session

    def gen_job():
        with Session() as s:
            r = services.ensure_months(s)
            s.commit()
        log.info("生成清单：新增 %s 条", r.created)

    cfg = app.state.cfg

    def notify_job():
        with Session() as s:
            services.ensure_months(s)
            outcomes = jobs.send_daily_digests(s)
            s.commit()
        for o in outcomes:
            log.info("推送 %s %s：%s %s", o.channel, o.user, o.status, o.detail)
        with Session() as s:
            results = remind.auto_remind(s, secret=cfg.secret_key, base_url=cfg.base_url, link_days=cfg.link_days)
            s.commit()
        for r in results:
            log.info("自动催资料 %s：%s %s", r.client, r.status, r.detail)

    def backup_job():
        with Session() as s:
            st = services.get_settings(s)
        if st.get("backup_enabled") != "1":
            return
        b = backup.make_backup(cfg, keep=int(st.get("backup_keep") or 14))
        log.info("自动备份：%s（%.1f MB）", b.name, b.size / 1024 / 1024)

    sched.add_job(gen_job, CronTrigger(hour=0, minute=10, timezone=clock.TZ), id="gen",
                  replace_existing=True, misfire_grace_time=3600, coalesce=True)
    sched.add_job(backup_job, CronTrigger(hour=0, minute=20, timezone=clock.TZ), id="backup",
                  replace_existing=True, misfire_grace_time=6 * 3600, coalesce=True)
    with Session() as s:
        h, m = _parse_time(services.get_settings(s)["notify_time"])
    sched.add_job(notify_job, CronTrigger(hour=h, minute=m, timezone=clock.TZ), id="notify",
                  replace_existing=True, misfire_grace_time=1800, coalesce=True)
    sched.start()
    return sched


def reschedule_notify(app, time_str: str) -> None:
    sched = getattr(app.state, "scheduler", None)
    if sched is None:
        return
    h, m = _parse_time(time_str)
    sched.reschedule_job("notify", trigger=CronTrigger(hour=h, minute=m, timezone=clock.TZ))
