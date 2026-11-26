"""单船交接账页面与 API 端到端测试（临时 SQLite）。"""

import pytest

from app import create_app, storage


@pytest.fixture()
def app(tmp_path):
    application = create_app(str(tmp_path / "handover_test.db"))
    application.config.update(TESTING=True)
    return application


@pytest.fixture()
def client(app):
    return app.test_client()


def _make_case(client, *, initial=100, final=90, capacity=1000, consume=10, refuel=0):
    payload = {
        "name": f"航次-{initial}-{final}-{consume}",
        "initial_stock": initial,
        "final_stock": final,
        "capacity": capacity,
        "fuel_limit": 9999,
        "shifts": [
            {
                "cur_refuel": refuel,
                "cur_consume": consume,
                "alt_refuel": refuel,
                "alt_consume": consume,
            }
        ],
    }
    resp = client.post("/api/cases", json=payload)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()["id"]


def _register(client, case_id, open_no="", close_no=""):
    return client.post(
        "/api/handover/register",
        json={"case_id": case_id, "open_no": open_no, "close_no": close_no},
    )


def test_handover_nav_and_empty_page(client):
    page = client.get("/handover")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "单船交接账" in body
    assert "一键放入可试的交接账" in body
    # 导航栏入口 + 首页横幅
    assert "/handover" in client.get("/").get_data(as_text=True)


def test_demo_ledger_full_scenario_html_and_api(client):
    resp = client.post("/handover/demo", follow_redirects=False)
    assert resp.status_code == 302
    assert "/handover" in resp.headers["Location"]

    body = client.get("/handover").get_data(as_text=True)
    # 总合计与各段合计
    assert "1,900" in body
    assert "950" in body
    assert "650" in body
    # 各类状态 / 断开原因文案
    assert "待查" in body
    assert "缺档" in body
    assert "成环" in body
    assert "多个期初" in body
    assert "实测存量不一致" in body
    assert "现用账不闭合" in body
    assert "不跨过缺档" in body or "不跨过本航次" in body

    led = client.get("/api/handover").get_json()["ledger"]
    assert led["counted_voyage_count"] == 7
    assert led["grand_total_consume"] == 1900
    assert [s["total_consume"] for s in led["segments"]] == [950, 650, 120, 180]
    statuses = {e["id"]: e["status_code"] for e in led["entries"]}
    assert sorted(k for k, v in statuses.items() if v == "pending_duplicate") == [6, 7]
    assert sorted(k for k, v in statuses.items() if v == "pending_cycle") == [8, 9]
    assert statuses[11] == "missing"
    assert statuses[13] == "unclosed"

    # 重复点击示例不会再造一套同号数据
    again = client.post("/handover/demo", follow_redirects=True)
    assert "示例已存在" in again.get_data(as_text=True)
    led2 = client.get("/api/handover").get_json()["ledger"]
    assert len(led2["entries"]) == 13


def test_register_each_case_only_once(client):
    case_id = _make_case(client)

    # 页面表单 action 必须指向网页路由而不是 JSON 路由
    empty_page = client.get("/handover").get_data(as_text=True)
    assert 'action="/handover/register"' in empty_page

    # 走真实网页表单登记一次
    resp = client.post(
        "/handover/register",
        data={"case_id": str(case_id), "open_no": "A1", "close_no": "A2"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "已登记航次核查" in resp.get_data(as_text=True)

    # JSON 再登一次被拒
    second = _register(client, case_id, "B1", "B2")
    assert second.status_code == 400
    assert "一次" in second.get_json()["error"]

    # 网页表单重复登记也应被友好拒绝
    page = client.post(
        "/handover/register",
        data={"case_id": str(case_id), "open_no": "X", "close_no": "Y"},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "已经登记" in page or "只能登一次" in page


def test_successful_renumber_resegments(client):
    c1 = _make_case(client, initial=100, final=90, consume=10)
    c2 = _make_case(client, initial=90, final=80, consume=20, refuel=10)
    e1 = _register(client, c1, "H0", "H1").get_json()["entry_id"]
    e2 = _register(client, c2, "H1", "H2").get_json()["entry_id"]

    led = client.get("/api/handover").get_json()["ledger"]
    assert [[e["id"] for e in s["entries"]] for s in led["segments"]] == [[e1, e2]]

    # 改号：e2 期初 H1 -> H9，前一航次期末 H1 对不上，链条在 1/2 间断开
    resp = client.post(
        f"/api/handover/entries/{e2}/numbers",
        json={"open_no": "H9", "close_no": "H2"},
    )
    assert resp.status_code == 200
    led = resp.get_json()["ledger"]
    assert [[e["id"] for e in s["entries"]] for s in led["segments"]] == [[e1], [e2]]

    # 网页表单改号同样生效（再把期末改成 H8）
    page = client.post(
        f"/handover/entries/{e2}/numbers",
        data={"open_no": "H9", "close_no": "H8"},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "已更正" in page
    led = client.get("/api/handover").get_json()["ledger"]
    e2view = next(e for e in led["entries"] if e["id"] == e2)
    assert e2view["open_no"] == "H9" and e2view["close_no"] == "H8"


def test_failed_save_keeps_previous_numbers_and_summary(app, client, monkeypatch):
    c1 = _make_case(client, initial=100, final=90, consume=10)
    c2 = _make_case(client, initial=90, final=80, consume=20, refuel=10)
    e1 = _register(client, c1, "H0", "H1").get_json()["entry_id"]
    e2 = _register(client, c2, "H1", "H2").get_json()["entry_id"]

    def boom(*a, **k):
        raise RuntimeError("simulated disk failure")

    monkeypatch.setattr(storage, "update_handover_numbers", boom)

    # JSON：500 + kept_previous + 旧汇总
    resp = client.post(
        f"/api/handover/entries/{e2}/numbers",
        json={"open_no": "H1", "close_no": "CHANGED"},
    )
    assert resp.status_code == 500
    payload = resp.get_json()
    assert payload["ok"] is False and payload["kept_previous"] is True
    totals = [s["total_consume"] for s in payload["ledger"]["segments"]]
    assert totals == [30]

    # HTML 表单：提示保存失败，页面仍显示原号与原汇总
    page = client.post(
        f"/handover/entries/{e2}/numbers",
        data={"open_no": "H1", "close_no": "CHANGED"},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "保存失败" in page and "沿用原登记" in page
    assert "H2" in page and "CHANGED" not in page

    # 取消打桩后数据确实仍是旧值
    monkeypatch.undo()
    led = client.get("/api/handover").get_json()["ledger"]
    e2view = next(e for e in led["entries"] if e["id"] == e2)
    assert e2view["close_no"] == "H2"
    assert [[e["id"] for e in s["entries"]] for s in led["segments"]] == [[e1, e2]]


def test_validation_failure_keeps_old_value(client):
    c1 = _make_case(client)
    e1 = _register(client, c1, "OLD", "OLD2").get_json()["entry_id"]
    resp = client.post(
        f"/api/handover/entries/{e1}/numbers",
        json={"open_no": "X" * 100, "close_no": "Y"},
    )
    assert resp.status_code == 400
    assert resp.get_json()["kept_previous"] is True
    e = next(x for x in client.get("/api/handover").get_json()["ledger"]["entries"] if x["id"] == e1)
    assert e["open_no"] == "OLD"


def test_deleting_case_keeps_entry_as_missing_and_no_bridge(client):
    a = _make_case(client, initial=100, final=90, consume=10)
    m = _make_case(client, initial=90, final=60, consume=30)
    b = _make_case(client, initial=60, final=55, consume=5)
    ea = _register(client, a, "T0", "T1").get_json()["entry_id"]
    em = _register(client, m, "T1", "T2").get_json()["entry_id"]
    eb = _register(client, b, "T2", "T3").get_json()["entry_id"]

    # 删除中间核查
    del_resp = client.post(f"/cases/{m}/delete", follow_redirects=False)
    assert del_resp.status_code == 302

    led = client.get("/api/handover").get_json()["ledger"]
    view = {e["id"]: e for e in led["entries"]}
    assert view[em]["missing"] is True
    # 登记仍在，且不跨缺档合并
    assert {e["id"] for e in led["entries"]} == {ea, em, eb}
    seg_ids = [[e["id"] for e in s["entries"]] for s in led["segments"]]
    assert seg_ids == [[ea], [eb]]

    page = client.get("/handover").get_data(as_text=True)
    assert "缺档" in page
    assert "不跨过" in page


def test_unclosed_demo_case_not_counted(client):
    case_id, _ = _create_unclosed_demo(client)
    eid = _register(client, case_id, "U1", "U2").get_json()["entry_id"]
    led = client.get("/api/handover").get_json()["ledger"]
    e = next(x for x in led["entries"] if x["id"] == eid)
    assert e["closed"] is False and e["countable"] is False
    assert led["grand_total_consume"] == 0


def _create_unclosed_demo(client):
    resp = client.post("/cases/demo/unclosed", follow_redirects=False)
    location = resp.headers["Location"]
    return int(location.rstrip("/").split("/")[-1]), location


def test_get_demo_alias_and_case_detail_handover_link(client):
    # GET 也可一键放示例（便于直接给检查方链接）
    resp = client.get("/handover/demo", follow_redirects=False)
    assert resp.status_code == 302 and "/handover" in resp.headers["Location"]

    case_id = _make_case(client)
    detail = client.get(f"/cases/{case_id}").get_data(as_text=True)
    assert "/handover?case_id=" in detail and "登记到单船交接账" in detail

    page = client.get(f"/handover?case_id={case_id}").get_data(as_text=True)
    assert f'value="{case_id}" selected' in page


def test_unregister_keeps_case(client):
    case_id = _make_case(client)
    eid = _register(client, case_id, "A", "B").get_json()["entry_id"]
    resp = client.post(f"/handover/entries/{eid}/unregister", follow_redirects=False)
    assert resp.status_code == 302
    assert client.get(f"/api/cases/{case_id}").status_code == 200
    led = client.get("/api/handover").get_json()["ledger"]
    assert led["entries"] == []
    # 之后可以重新登记
    assert _register(client, case_id, "A", "B").status_code == 200
