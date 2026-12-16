from datetime import date, datetime, timedelta
from io import BytesIO

import pytest
from openpyxl import load_workbook
from sqlalchemy import func, select

from daizhang import clock, demo, jobs, services
from daizhang.core.periods import WorkMonth
from daizhang.core.status import DONE, NA, RECEIVED, TODO
from daizhang.core.uploads import UploadError
from daizhang.models import Client, Document, HolidayRow, NotifyLog, Task, TaxDeadline
from daizhang.security import hash_password, password_problem, verify_password

from .conftest import TODAY

WM = WorkMonth(2026, 12)
SECRET = "test-secret-key"


def _users(s):
    admin = services.create_user(s, "admin", "管理员", "pass1234", "admin", "a@example.com")
    acc = services.create_user(s, "li", "李会计", "pass1234", "accountant", "li@example.com")
    other = services.create_user(s, "zhou", "周会计", "pass1234", "accountant", "")
    return admin, acc, other


def _client(s, owner, tpl="small_q", name="青禾商贸有限公司（示例）", **kw):
    return services.create_client(s, name=name, template_code=tpl, owner_user_id=owner.id, **kw)


# ---------- 种子数据 ----------


def test_seed_is_idempotent(session):
    services.seed(session)
    services.seed(session)
    n_deadlines = session.scalar(select(func.count()).select_from(TaxDeadline))
    assert n_deadlines == 12
    assert session.scalar(select(func.count()).select_from(HolidayRow).where(HolidayRow.year == 2027)) > 0


def test_calendar_from_db_matches_builtin(session):
    cal = services.load_calendar(session)
    assert cal.filing_deadline(2026, 10).date == date(2026, 10, 26)
    assert cal.filing_deadline(2026, 10).is_official
    assert not cal.filing_deadline(2027, 1).is_official
    assert cal.is_workday(date(2027, 1, 31))


def test_import_year_overwrite(session):
    y = {"year": 2027, "deadlines_source": "测试", "deadlines": {"1": "2027-01-21"}}
    msg = services.import_year(session, y, overwrite=False)
    assert "1 个月" in msg
    cal = services.load_calendar(session)
    assert cal.filing_deadline(2027, 1).date == date(2027, 1, 21)
    assert cal.filing_deadline(2027, 1).is_official
    services.import_year(session, {"year": 2027, "deadlines": {"1": "2027-01-22"}}, overwrite=False)
    assert services.load_calendar(session).filing_deadline(2027, 1).date == date(2027, 1, 21)
    services.import_year(session, {"year": 2027, "deadlines": {"1": "2027-01-22"}}, overwrite=True)
    assert services.load_calendar(session).filing_deadline(2027, 1).date == date(2027, 1, 22)


# ---------- 用户 ----------


def test_password_hash():
    h = hash_password("abc12345")
    assert verify_password("abc12345", h)
    assert not verify_password("abc12346", h)
    assert not verify_password("x", "garbage")
    assert password_problem("short1") is not None
    assert password_problem("abcdefgh") is not None
    assert password_problem("abcd1234") is None


def test_authenticate(session):
    admin, acc, _ = _users(session)
    assert services.authenticate(session, "li", "pass1234").id == acc.id
    assert services.authenticate(session, "li", "wrong") is None
    assert services.authenticate(session, "nobody", "pass1234") is None
    acc.active = False
    assert services.authenticate(session, "li", "pass1234") is None
    with pytest.raises(ValueError):
        services.create_user(session, "li", "重复", "pass1234")


# ---------- 客户与清单 ----------


def test_create_client_from_template(session):
    _, acc, _ = _users(session)
    c = _client(session, acc)
    assert c.code == "C001"
    types = sorted((i.item_type, i.ref_code, i.period) for i in c.items)
    assert ("file", "vat", "quarter") in types
    assert ("collect", "bank", "month") in types
    c2 = _client(session, acc, name="另一家（示例）")
    assert c2.code == "C002"
    with pytest.raises(ValueError):
        _client(session, acc, name="重复编号（示例）", code="C001")
    with pytest.raises(ValueError):
        _client(session, acc, tpl="nope")


def test_generate_month_idempotent_and_keeps_status(session):
    _, acc, _ = _users(session)
    c = _client(session, acc, tpl="general")
    r1 = services.generate_month(session, WM)
    assert r1.created > 0
    t = session.scalar(select(Task).where(Task.item_key == "file:vat"))
    services.set_task_status(session, t, DONE, acc)
    r2 = services.generate_month(session, WM)
    assert r2.created == 0 and r2.existing == r1.created
    assert session.get(Task, t.id).status == DONE
    n = session.scalar(select(func.count()).select_from(Task).where(Task.client_id == c.id))
    assert n == r1.created
    assert t.assignee_id == acc.id


def test_paused_client_gets_no_tasks(session):
    _, acc, _ = _users(session)
    _client(session, acc, status="paused")
    assert services.generate_month(session, WM).created == 0


def test_regenerate_after_config_change(session):
    _, acc, _ = _users(session)
    c = _client(session, acc, tpl="small_q")
    services.generate_month(session, WorkMonth(2027, 1))
    # 停掉印花税、加一项残保金式的自定义税种
    for it in list(c.items):
        if it.ref_code == "stamp":
            c.items.remove(it)
    from daizhang.models import ClientItem, TaxKind
    session.add(TaxKind(code="disab", name="残保金", periods="year", due_rule="deadline", annual_month=1))
    c.items.append(ClientItem(item_type="file", ref_code="disab", period="year"))
    session.flush()
    r = services.regenerate_client_month(session, c, WorkMonth(2027, 1), acc)
    assert r.removed == 1 and r.created == 1
    keys = set(session.scalars(select(Task.item_key).where(Task.work_month == "2027-01")))
    assert "file:stamp" not in keys and "file:disab" in keys


def test_regenerate_keeps_touched_tasks(session):
    _, acc, _ = _users(session)
    c = _client(session, acc, tpl="small_q")
    services.generate_month(session, WorkMonth(2027, 1))
    t = session.scalar(select(Task).where(Task.item_key == "file:stamp"))
    services.set_task_status(session, t, DONE, acc)
    for it in list(c.items):
        if it.ref_code == "stamp":
            c.items.remove(it)
    session.flush()
    r = services.regenerate_client_month(session, c, WorkMonth(2027, 1), acc)
    assert r.removed == 0
    assert session.get(Task, t.id) is not None


def test_official_deadline_change_updates_open_tasks(session):
    _, acc, _ = _users(session)
    _client(session, acc, tpl="small_q")
    wm = WorkMonth(2027, 1)
    services.generate_month(session, wm)
    vat = session.scalar(select(Task).where(Task.item_key == "file:vat"))
    assert vat.due_date == date(2027, 1, 20)
    services.import_year(session, {"year": 2027, "deadlines": {"1": "2027-01-22"}}, overwrite=True)
    services.refresh_open_due_dates(session, wm)
    assert session.get(Task, vat.id).due_date == date(2027, 1, 22)


def test_set_task_status_records_done(session):
    _, acc, _ = _users(session)
    _client(session, acc)
    services.generate_month(session, WM)
    t = session.scalar(select(Task).limit(1))
    services.set_task_status(session, t, DONE, acc, "核对无误")
    assert t.done_by == acc.id and t.done_at is not None and t.note == "核对无误"
    services.set_task_status(session, t, TODO, acc)
    assert t.done_at is None and t.done_by is None
    with pytest.raises(ValueError):
        services.set_task_status(session, t, "bogus", acc)


# ---------- 看板与权限 ----------


def test_board_visibility_and_sorting(session):
    admin, acc, other = _users(session)
    c1 = _client(session, acc, name="甲公司（示例）")
    c2 = _client(session, acc, name="乙公司（示例）")
    c3 = _client(session, other, name="丙公司（示例）")
    services.generate_month(session, WM)
    # 甲全部完成 → 绿，排最后
    for t in session.scalars(select(Task).where(Task.client_id == c1.id)):
        services.set_task_status(session, t, DONE, acc)
    rows = services.board(session, acc, WM, TODAY)
    assert [r.client.id for r in rows] == [c2.id, c1.id]
    assert rows[-1].color == "green"
    assert rows[0].color in ("red", "yellow")
    assert {r.client.id for r in services.board(session, admin, WM, TODAY)} == {c1.id, c2.id, c3.id}
    assert [r.client.id for r in services.board(session, other, WM, TODAY)] == [c3.id]
    alert = services.board(session, admin, WM, TODAY, only_alert=True)
    assert c1.id not in {r.client.id for r in alert}
    assert [r.client.id for r in services.board(session, admin, WM, TODAY, keyword="丙")] == [c3.id]


def test_open_tasks_for_user(session):
    _, acc, other = _users(session)
    _client(session, acc)
    _client(session, other, name="别人的（示例）")
    services.generate_month(session, WM)
    mine = services.open_tasks_for_user(session, acc, TODAY)
    assert mine and all(tv.task.client.owner_user_id == acc.id for tv in mine)
    assert [tv.task.due_date for tv in mine] == sorted(tv.task.due_date for tv in mine)


# ---------- 上传 ----------


def test_upload_link_and_save_document(session, tmp_path):
    _, acc, _ = _users(session)
    c = _client(session, acc, short_name="青禾商贸")
    services.generate_month(session, WM)
    link, token = services.create_upload_link(session, c, WM, acc, 30, SECRET)
    assert services.find_link(session, token).id == link.id
    assert services.find_link(session, "x" + token) is None
    assert services.link_problem(link) is None

    doc = services.save_document(session, tmp_path, c, WM, "bank", "11月流水.pdf", b"%PDF-1.4 demo",
                                 source="link", max_bytes=1024, link=link)
    assert doc.belong_period == "2026-11"
    p = tmp_path / doc.stored_path
    assert p.read_bytes() == b"%PDF-1.4 demo"
    assert p.parent == tmp_path / "C001_青禾商贸" / "2026-11" / "银行流水"
    t = session.scalar(select(Task).where(Task.item_key == "collect:bank"))
    assert t.status == RECEIVED
    assert "collect:bank" not in [x.item_key for x in services.missing_docs(session, c, WM)]

    # 同名再传一次不覆盖
    doc2 = services.save_document(session, tmp_path, c, WM, "bank", "11月流水.pdf", b"second",
                                  source="link", max_bytes=1024, link=link)
    assert doc2.stored_path != doc.stored_path
    assert p.read_bytes() == b"%PDF-1.4 demo"

    with pytest.raises(UploadError):
        services.save_document(session, tmp_path, c, WM, "bank", "x.exe", b"MZ", source="link", max_bytes=1024)
    with pytest.raises(UploadError):
        services.save_document(session, tmp_path, c, WM, "bank", "x.pdf", b"a" * 2000, source="link",
                               max_bytes=1024)
    with pytest.raises(UploadError):
        services.save_document(session, tmp_path, c, WM, "nope", "x.pdf", b"a", source="link", max_bytes=1024)


def test_upload_link_expiry_and_revoke(session):
    _, acc, _ = _users(session)
    c = _client(session, acc)
    link, _ = services.create_upload_link(session, c, WM, acc, 1, SECRET)
    clock.freeze(datetime(2026, 12, 11, 9, 0, 1))
    assert services.link_problem(link) == "链接已过期"
    clock.freeze(datetime(2026, 12, 10, 9, 0, 0))
    services.revoke_link(session, link, acc)
    assert services.link_problem(link) == "链接已作废"
    link2, _ = services.create_upload_link(session, c, WM, acc, 30, SECRET)
    c.status = "paused"
    assert services.link_problem(link2) == "该客户已暂停服务"


def test_received_does_not_downgrade_done(session, tmp_path):
    _, acc, _ = _users(session)
    c = _client(session, acc)
    services.generate_month(session, WM)
    t = session.scalar(select(Task).where(Task.item_key == "collect:bank"))
    services.set_task_status(session, t, NA, acc)
    services.save_document(session, tmp_path, c, WM, "bank", "a.pdf", b"1", source="staff", max_bytes=10)
    assert t.status == NA


# ---------- 推送与导出 ----------


def test_digest_and_dry_run(session):
    admin, acc, other = _users(session)
    _client(session, acc)
    services.generate_month(session, WM)
    d = jobs.digest_for_user(session, acc, TODAY)
    assert not d.is_empty
    assert d.overdue  # 12/5 的催资料已过期
    assert all(it.due_date <= date(2026, 12, 15) for it in d.due_today + d.upcoming)
    text = d.to_text()
    assert "李会计" in text and "已过期" in text
    out = jobs.send_daily_digests(session, TODAY, dry_run=True)
    status = {o.user: o.status for o in out}
    assert status["周会计"] == "skipped"  # 没有客户
    assert status["李会计"] == "dry-run"
    assert session.scalar(select(func.count()).select_from(NotifyLog)) == 0


def test_send_without_smtp_logs_failure(session):
    _, acc, _ = _users(session)
    _client(session, acc)
    services.generate_month(session, WM)
    out = jobs.send_daily_digests(session, TODAY, only_user_id=acc.id)
    assert out[0].status == "failed" and "SMTP" in out[0].detail
    log = session.scalar(select(NotifyLog))
    assert log.status == "failed"


def test_export_month(session, tmp_path):
    admin, acc, _ = _users(session)
    c1 = _client(session, acc, name="甲公司（示例）")
    _client(session, acc, name="乙公司（示例）")
    services.generate_month(session, WM)
    for t in session.scalars(select(Task).where(Task.client_id == c1.id)):
        services.set_task_status(session, t, DONE, acc)
    services.save_document(session, tmp_path, c1, WM, "bank", "a.pdf", b"1", source="staff", max_bytes=10)
    name, data = jobs.export_month(session, admin, WM, TODAY)
    assert name == "代账月结汇总_2026-12.xlsx"
    wb = load_workbook(BytesIO(data))
    assert wb.sheetnames == ["汇总", "明细", "资料清单", "逾期"]
    summary = list(wb["汇总"].iter_rows(min_row=4, values_only=True))
    assert len(summary) == 2
    assert summary[0][1] == "甲公司（示例）" and summary[0][8] == "已完成"
    n_tasks = session.scalar(select(func.count()).select_from(Task))
    assert wb["明细"].max_row - 3 == n_tasks
    assert wb["资料清单"].max_row - 3 == 1
    overdue = list(wb["逾期"].iter_rows(min_row=4, values_only=True))
    # 乙：未完成已过期；甲：12-10 才完成 12-04 到期的催资料，算晚完成
    assert {r[6] for r in overdue if r[1] == "乙公司（示例）"} == {"已过期，截至 2026-12-10 未完成"}
    assert {r[6] for r in overdue if r[1] == "甲公司（示例）"} == {"完成晚于截止日"}
    assert all(r[2].startswith("催资料") for r in overdue if r[1] == "甲公司（示例）")
    # 会计只导出自己的
    _, data2 = jobs.export_month(session, acc, WM, TODAY)
    assert len(list(load_workbook(BytesIO(data2))["汇总"].iter_rows(min_row=4))) == 2


def test_demo_data(session):
    info = demo.load_demo(session, TODAY)
    assert info["clients"] == 8
    names = session.scalars(select(Client.name)).all()
    assert all(n.endswith("（示例）") for n in names)
    assert all(c.startswith("DEMO") for c in session.scalars(select(Client.credit_code)))
    rows = services.board(session, services.authenticate(session, "admin", "demo1234"), WM, TODAY)
    colors = {r.color for r in rows}
    assert "green" in colors and ("red" in colors or "yellow" in colors)
    with pytest.raises(RuntimeError):
        demo.load_demo(session, TODAY)
    assert timedelta  # 保持导入
    assert session.scalar(select(func.count()).select_from(Document)) == 0
