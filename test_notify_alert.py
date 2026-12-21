# -*- coding: utf-8 -*-
"""提醒发送与持仓记录的测试：python3 test_notify_alert.py（不联网，发送函数全部是假的）"""
import json, os, sys, tempfile, shutil, subprocess
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import notify_alert as na, record_position as rp
_pass = 0
def ok(n): 
    global _pass; _pass += 1; print("✅", n)

def alert(side=0, events=None, pd="2026-10-09", gate=True):
    return {"priceDate": pd, "side": side, "gate": {"ok": gate}, "events": events or []}
ENTRY = lambda side=1, pd="2026-10-09": {"type": "entry", "side": side, "key": f"entry|{pd}|{side}", "title": "做多", "body": "b"}
EXIT = lambda pd="2026-10-09": {"type": "exit", "key": f"exit|{pd}|2026-09-10|止损", "title": "平", "body": "b"}
class Rec:
    def __init__(s, ret=True): s.calls = []; s.ret = ret
    def __call__(s, env, t, b): s.calls.append(t); return s.ret

def test_entry_sent_once_then_not_repeated_while_signal_persists():
    r = Rec(); st, rep = na.run(alert(1, [ENTRY()]), {}, {}, "2026-10-12", {"x": r})
    assert r.calls == ["做多"] and st["lastSide"] == 1 and rep["sent"], (r.calls, st)
    r2 = Rec(); st2, _ = na.run(alert(1, [ENTRY(pd="2026-10-10")]), st, {}, "2026-10-12", {"x": r2})
    assert r2.calls == [], "信号持续（价格日变了）不重复发"
    st3, _ = na.run(alert(0), st2, {}, "2026-10-13", {"x": Rec()}); assert st3["lastSide"] == 0
    r4 = Rec(); na.run(alert(1, [ENTRY(pd="2026-10-14")], pd="2026-10-14"), st3, {}, "2026-10-14", {"x": r4}); assert r4.calls == ["做多"], "信号消失后再出现会再发"
    r5 = Rec(); na.run(alert(-1, [ENTRY(-1, "2026-10-15")], pd="2026-10-15"), dict(st3, lastSide=1), {}, "2026-10-15", {"x": r5}); assert r5.calls == ["做多"], "方向变了再发"
    ok("入场信号：从无变有/方向变了才发，持续不重复")

def test_failed_send_is_not_recorded_and_retries():
    r = Rec(False); st, rep = na.run(alert(1, [ENTRY()]), {}, {}, "2026-10-12", {"x": r})
    assert st.get("sent") == [] and st.get("lastSide") is None and rep["skipped"] == 1, st
    r2 = Rec(True); st2, _ = na.run(alert(1, [ENTRY()]), st, {}, "2026-10-12", {"x": r2}); assert r2.calls, "下一小时重试"
    ok("发送失败不记账，下一小时重试")

def test_unconfigured_channels_are_skipped_and_nothing_recorded():
    st, rep = na.run(alert(1, [ENTRY()]), {}, {}, "2026-10-12", {"a": lambda e, t, b: None})
    assert st["sent"] == [] and rep["channels"] == [] and rep["skipped"] == 1
    ok("一个渠道都没配：不记账（配好后还能收到）")

def test_stale_events_are_not_sent():
    r = Rec(); na.run(alert(1, [ENTRY(pd="2026-10-01")], pd="2026-10-01"), {}, {}, "2026-10-12", {"x": r}); assert r.calls == []
    r = Rec(); na.run(alert(0, [EXIT(pd="2026-10-01")], pd="2026-10-01"), {}, {}, "2026-10-12", {"x": r}); assert r.calls == []
    ok("价格日超过3天前的事件不补发")

def test_exit_repeats_each_new_price_day_until_position_closed():
    r = Rec(); st, _ = na.run(alert(0, [EXIT("2026-10-09")]), {}, {}, "2026-10-12", {"x": r}); assert len(r.calls) == 1
    r = Rec(); st, _ = na.run(alert(0, [EXIT("2026-10-09")]), st, {}, "2026-10-12", {"x": r}); assert r.calls == [], "同一个价格日不重复"
    r = Rec(); st, _ = na.run(alert(0, [EXIT("2026-10-12")], pd="2026-10-12"), st, {}, "2026-10-13", {"x": r}); assert len(r.calls) == 1, "下一个价格日还没平仓 → 再提醒"
    ok("离场提醒：同价格日只发一次，持仓没记平仓则次日再催")

def test_channels_use_env_and_exact_requests():
    seen = []
    post = lambda url, data=None, js=None, headers=None: (seen.append((url, data, js, headers)) or (200, '{"code":0}' if "ftqq" in url else '{"code":200}' if "pushplus" in url else "{}"))
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t", "GITHUB_REPOSITORY_OWNER": "o", "SERVERCHAN_KEY": "SCT1", "PUSHPLUS_TOKEN": "pp"}
    assert na.send_issue(env, "T", "B", post) and na.send_serverchan(env, "T", "B", post) and na.send_pushplus(env, "T", "B", post)
    assert seen[0][0] == "https://api.github.com/repos/o/r/issues" and seen[0][2]["body"].startswith("@o") and seen[0][3]["Authorization"] == "Bearer t"
    assert seen[1][0] == "https://sctapi.ftqq.com/SCT1.send" and seen[1][1]["title"] == "T"
    assert seen[2][2]["token"] == "pp"
    assert na.send_issue({"GITHUB_REPOSITORY": "o/r", "GITHUB_TOKEN": "t", "ALERT_ISSUE": "0"}, "T", "B", post) is None
    assert na.send_serverchan({}, "T", "B", post) is None and na.send_pushplus({}, "T", "B", post) is None and na.send_smtp({}, "T", "B") is None
    ok("Issue/Server酱/PushPlus 请求地址和参数正确，没配密钥返回 None")

def test_smtp_sends_with_utf8():
    sent = {}
    class FakeSMTP:
        def __init__(s, host, port, timeout=0): sent["host"] = (host, port)
        def __enter__(s): return s
        def __exit__(s, *a): pass
        def login(s, u, p): sent["login"] = (u, p)
        def sendmail(s, f, to, msg): sent["to"] = to; sent["msg"] = msg
    assert na.send_smtp({"SMTP_HOST": "smtp.x.com", "SMTP_USER": "a@x.com", "SMTP_PASS": "pw"}, "豆粕提醒", "正文", FakeSMTP)
    assert sent["host"] == ("smtp.x.com", 465) and sent["to"] == ["a@x.com"] and "UTF-8" in sent["msg"].upper()
    ok("邮件：默认465、收件人默认自己、UTF-8")

def test_exception_in_one_channel_does_not_block_others():
    def boom(e, t, b): raise RuntimeError("down")
    r = Rec(); st, rep = na.run(alert(1, [ENTRY()]), {}, {}, "2026-10-12", {"bad": boom, "ok": r})
    assert r.calls and rep["sent"] and any("down" in f for f in rep["failed"])
    ok("一个渠道挂了不影响其它渠道，也不影响记账")

def test_record_position():
    o = rp.build("open", "多", "5", "2026-10-12", "3402", now="N"); assert o == {"side": 1, "lots": 5, "entryD": "2026-10-12", "entryPx": 3402.0, "updated": "N"}
    assert rp.build("open", "做空", 3, "2026-10-12", 3500, now="N")["side"] == -1
    assert rp.build("close", now="N") == {"flat": True, "updated": "N"}
    for bad in (("open", "上", 5, "2026-10-12", 3400), ("open", "多", 0, "2026-10-12", 3400), ("open", "多", 5, "2026/10/12", 3400), ("open", "多", 5, "2026-13-40", 3400), ("open", "多", 5, "2026-10-12", 34), ("open", "多", "x", "2026-10-12", 3400)):
        try: rp.build(*bad); assert False, bad
        except ValueError: pass
    d = tempfile.mkdtemp()
    try:
        out = os.path.join(d, "x", "position.json"); assert rp.main(["open", "--side", "空", "--lots", "2", "--date", "2026-10-12", "--price", "3400", "--out", out]) == 0 and json.load(open(out))["side"] == -1
        assert rp.main(["open", "--side", "上", "--lots", "2", "--date", "2026-10-12", "--price", "3400", "--out", out]) == 2
        assert rp.main(["close", "--out", out]) == 0 and json.load(open(out))["flat"]
    finally: shutil.rmtree(d, ignore_errors=True)
    ok("记录持仓：方向/手数/日期/价格校验，写文件，平仓写 flat")

def test_end_to_end_with_node_script():
    root = os.path.dirname(os.path.abspath(__file__))
    if not shutil.which("node"): print("⚠️ 跳过：没有 node"); return
    d = tempfile.mkdtemp()
    try:
        data = os.path.join(d, "data"); os.makedirs(os.path.join(data, "raw", "seasonal"))
        # 合成数据：350 天，前 300 天缓跌，之后 50 天急跌再反弹 → 低位+反弹确认；外资 5 日 +5000（没去杠杆）
        import datetime as dt
        days = []; x = dt.date(2025, 1, 1)
        while len(days) < 350:
            if x.weekday() < 5: days.append(x.isoformat())
            x += dt.timedelta(days=1)
        px = [3600 - i * 2 for i in range(300)] + [3000 - (i * 20) for i in range(40)] + [2200 + i * 20 for i in range(10)]
        open(os.path.join(data, "raw", "seasonal", "M0_daily.csv"), "w").write("date,open,high,low,close,volume,hold,settle\n" + "\n".join(f"{dd},{p},{p},{p},{p},1,1,0" for dd, p in zip(days, px)))
        json.dump({"d": days, "i": [round(p / px[0] * 100, 5) for p in px], "k": ["m2701"] * len(days)}, open(os.path.join(data, "main_adj.json"), "w"))
        json.dump({"marketCapital": {"members": {"摩根大通": {"foreign": True, "history": {"change5": {"change": 5000, "to": days[-1]}}}}}}, open(os.path.join(data, "latest.json"), "w"))
        out = os.path.join(d, "a.json")
        subprocess.run(["node", os.path.join(root, "scripts", "plan_alert.js"), "--data", data, "--out", out, "--today", days[-1]], check=True, capture_output=True)
        a = json.load(open(out))
        assert a["gate"]["ok"] and a["side"] == 1 and a["events"][0]["type"] == "entry" and "做多" in a["events"][0]["title"], a
        assert "限价单" in a["events"][0]["body"] and "做多 ≤" in a["events"][0]["body"] and "没成交就作废" in a["events"][0]["body"], a["events"][0]["body"]
        # 持仓：空单开在 2200，价格涨到 2380（−8%）→ 止损
        pos = os.path.join(d, "position.json"); json.dump({"side": -1, "lots": 3, "entryD": days[-10], "entryPx": 2200}, open(pos, "w"))
        subprocess.run(["node", os.path.join(root, "scripts", "plan_alert.js"), "--data", data, "--position", pos, "--out", out, "--today", days[-1]], check=True, capture_output=True)
        b = json.load(open(out)); assert b["position"] and b["manage"]["action"] == "止损" and [e["type"] for e in b["events"]] == ["exit"], b
        # 缺换月调整价 → 数据不足事件
        os.remove(os.path.join(data, "main_adj.json"))
        subprocess.run(["node", os.path.join(root, "scripts", "plan_alert.js"), "--data", data, "--out", out, "--today", days[-1]], check=True, capture_output=True)
        c = json.load(open(out)); assert not c["gate"]["ok"] and c["events"][0]["type"] == "gate" and c["side"] == 0, c
        # 全流程：notify 用假渠道
        st, rep = na.run(a, {}, {}, days[-1], {"x": Rec()}); assert rep["sent"]
    finally: shutil.rmtree(d, ignore_errors=True)
    ok("端到端：合成数据 → node 算出做多信号/止损离场/数据不足 → 发送记账")

def test_trailing_alerts_with_node_script():
    root = os.path.dirname(os.path.abspath(__file__))
    if not shutil.which("node"): print("⚠️ 跳过：没有 node"); return
    d = tempfile.mkdtemp()
    try:
        import datetime as dt
        data = os.path.join(d, "data"); os.makedirs(os.path.join(data, "raw", "seasonal"))
        days = []; x = dt.date(2025, 1, 1)
        while len(days) < 350:
            if x.weekday() < 5: days.append(x.isoformat())
            x += dt.timedelta(days=1)
        # 多单开在 3000：先涨到 3300（+10%，启动移动止盈，最高 3300 → 线 3168），再回落到 3180（距线 0.4%）
        px = [3000] * 330 + [3000 + i * 30 for i in range(11)] + [3300, 3290, 3250, 3220, 3200, 3190, 3185, 3182, 3181][: 9]
        px = px[:350] if len(px) >= 350 else px + [3180] * (350 - len(px))
        open(os.path.join(data, "raw", "seasonal", "M0_daily.csv"), "w").write("date,open,high,low,close,volume,hold,settle\n" + "\n".join(f"{dd},{p},{p},{p},{p},1,1,0" for dd, p in zip(days, px)))
        json.dump({"d": days, "i": [round(p / px[0] * 100, 5) for p in px], "k": ["m2701"] * len(days)}, open(os.path.join(data, "main_adj.json"), "w"))
        json.dump({"marketCapital": {"members": {"摩根大通": {"foreign": True, "history": {"change5": {"change": 5000, "to": days[-1]}}}}}}, open(os.path.join(data, "latest.json"), "w"))
        pos = os.path.join(d, "position.json"); json.dump({"side": 1, "lots": 3, "entryD": days[329], "entryPx": 3000}, open(pos, "w"))
        out = os.path.join(d, "a.json"); run = lambda *extra: subprocess.run(["node", os.path.join(root, "scripts", "plan_alert.js"), "--data", data, "--position", pos, "--out", out, "--today", days[-1], *extra], check=True, capture_output=True)
        run(); a = json.load(open(out)); ty = [e["type"] for e in a["events"]]
        assert a["manage"]["action"] == "持有" and "act" in ty and "trail" in ty, a
        ac = [e for e in a["events"] if e["type"] == "act"][0]; assert "止损改成移动止损" in ac["title"] and "建议止损价：3,168" in ac["body"] and "原固定止损 2,880 作废" in ac["body"], ac
        tr = [e for e in a["events"] if e["type"] == "trail"][0]; assert "止损上移到 3,168" in tr["title"] and "只往有利方向走" in tr["body"], tr
        assert "near" in ty, a   # 收盘 3180 距线 3168 只有 0.4%
        # 盘中价已跌破移动止盈线 → touch（用15分钟线）
        prices = os.path.join(d, "prices.json"); nd = (dt.date.fromisoformat(days[-1]) + dt.timedelta(days=1)).isoformat()
        json.dump({"contracts": {"M01": {"symbol": "M2701", "bars": [{"datetime": nd + " 10:15:00", "close": 3160}]}}}, open(prices, "w"))
        run("--prices", prices, "--contract", "M01"); b = json.load(open(out)); t2 = [e for e in b["events"] if e["type"] == "touch"]
        assert t2 and "盘中已跌破移动止损线" in t2[0]["title"] and "收盘还在线下才" in t2[0]["body"], b["events"]
        # 同一天同一条线只提醒一次（key 相同）；第二天换 key
        st, rep = na.run(b, {}, {}, nd, {"x": Rec()}); n1 = len(rep["sent"]); st2, rep2 = na.run(b, st, {}, nd, {"x": Rec()}); assert n1 >= 3 and not rep2["sent"], (rep, rep2)
        # 没有盘中数据 / 盘中价没到线 → 没有 touch
        json.dump({"contracts": {"M01": {"symbol": "M2701", "bars": [{"datetime": nd + " 10:15:00", "close": 3400}]}}}, open(prices, "w"))
        run("--prices", prices, "--contract", "M01"); assert not [e for e in json.load(open(out))["events"] if e["type"] in ("touch",)], "盘中价在线上方不该有 touch"
        # 还没到启动价：多单开在 3000，启动价 3240；现价 3230 → 提醒「快到启动价」；盘中最高碰到 3250 → 立刻出「改成移动止损」，建议价 3250×0.96=3,120
        px2 = [3000] * 349 + [3230]
        open(os.path.join(data, "raw", "seasonal", "M0_daily.csv"), "w").write("date,open,high,low,close,volume,hold,settle\n" + "\n".join(f"{dd},{p},{p},{p},{p},1,1,0" for dd, p in zip(days, px2)))
        json.dump({"d": days, "i": [round(p / px2[0] * 100, 5) for p in px2], "k": ["m2701"] * len(days)}, open(os.path.join(data, "main_adj.json"), "w"))
        os.remove(prices) if os.path.exists(prices) else None
        run(); e1 = json.load(open(out))["events"]; assert [e["type"] for e in e1] == ["near"] and "快到移动止损启动价 3,240" in e1[0]["title"], e1
        json.dump({"contracts": {"M01": {"symbol": "M2701", "bars": [{"datetime": nd + " 10:15:00", "high": 3250, "low": 3228, "close": 3245}]}}}, open(prices, "w"))
        run("--prices", prices, "--contract", "M01"); e2 = json.load(open(out))["events"]; a2 = [e for e in e2 if e["type"] == "act"]
        assert a2 and "建议止损价：3,120" in a2[0]["body"] and "锁住约 +4.0%" in a2[0]["body"], e2
        # 空单：镜像
        json.dump({"side": -1, "lots": 3, "entryD": days[329], "entryPx": 3000}, open(pos, "w")); run(); c = json.load(open(out)); assert c["manage"]["action"] != "持有" or not [e for e in c["events"] if e["type"] == "trail"]
    finally: shutil.rmtree(d, ignore_errors=True)
    ok("移动止损动态提示：到启动价→改成移动止损+建议价；上移提示；快到启动价；逼近≤1%、盘中触及；同日同线只发一次")

def test_alert_uses_just_closed_daily_bar():
    root = os.path.dirname(os.path.abspath(__file__))
    if not shutil.which("node"): print("⚠️ 跳过：没有 node"); return
    d = tempfile.mkdtemp()
    try:
        import datetime as dt
        data = os.path.join(d, "data"); os.makedirs(os.path.join(data, "raw", "seasonal"))
        days = []; x = dt.date(2025, 1, 1)
        while len(days) < 350:
            if x.weekday() < 5: days.append(x.isoformat())
            x += dt.timedelta(days=1)
        px = [3000 + (i % 7) for i in range(350)]
        open(os.path.join(data, "raw", "seasonal", "M0_daily.csv"), "w").write("date,open,high,low,close,volume,hold,settle\n" + "\n".join(f"{dd},{p},{p},{p},{p},1,1,0" for dd, p in zip(days, px)))
        json.dump({"d": days, "i": [round(p / px[0] * 100, 5) for p in px], "k": ["m2701"] * len(days)}, open(os.path.join(data, "main_adj.json"), "w"))
        nxt = dt.date.fromisoformat(days[-1]); nxt += dt.timedelta(days=1)
        while nxt.weekday() >= 5: nxt += dt.timedelta(days=1)
        nxt = nxt.isoformat()
        bars = [{"date": days[-1], "close": px[-1]}, {"date": nxt, "close": px[-1] + 40}]
        json.dump({"dceM01Daily": {"symbol": "M2701", "bars": bars}, "marketCapital": {"members": {}}}, open(os.path.join(data, "latest.json"), "w"))
        out = os.path.join(d, "a.json")
        def run(h):
            now = int(dt.datetime.fromisoformat(nxt + "T%02d:%02d:00+08:00" % h).timestamp() * 1000)
            subprocess.run(["node", os.path.join(root, "scripts", "plan_alert.js"), "--data", data, "--out", out, "--today", nxt, "--now", str(now)], check=True, capture_output=True)
            return json.load(open(out))
        a = run((15, 20)); assert a["priceDate"] == nxt and abs(a["px"] - (px[-1] + 40)) < 1e-6, (a["priceDate"], a["px"])
        b = run((11, 0)); assert b["priceDate"] == days[-1], b["priceDate"]
        # 价格是昨天的，今天已经开盘却没有当天收盘 → 数据不足的判断仍然成立（不会拿旧价当新价）
    finally: shutil.rmtree(d, ignore_errors=True)
    ok("提醒：收盘（15:01 后）新浪日线有当天收盘价就接上，盘中不接")

def test_send_test_and_failure_reason():
    env = {"PUSHPLUS_TOKEN": "tok"}
    assert na.configured(env) == (["pushplus"], ["issue", "serverchan", "webpush", "smtp"]), na.configured(env)
    # 正常：测试消息发到 pushplus，其余渠道没配=none
    post = lambda url, data=None, js=None, headers=None: (200, '{"code":200,"msg":"请求成功"}')
    senders = {n: (lambda e, t, b, f=f: f(e, t, b, post)) for n, f in (("pushplus", na.send_pushplus), ("serverchan", na.send_serverchan))}
    r = na.send_test(env, "2026-10-12", senders); assert r["ok"] == ["pushplus"] and r["none"] == ["serverchan"] and not r["failed"], r
    # 对方返回错误：不再静悄悄，错误原因写进 failed
    bad = lambda url, data=None, js=None, headers=None: (200, '{"code":903,"msg":"用户token不正确"}')
    senders = {"pushplus": lambda e, t, b: na.send_pushplus(e, t, b, bad)}
    r = na.send_test(env, "2026-10-12", senders); assert not r["ok"] and "token不正确" in r["failed"][0], r
    # 正常运行里同样：发送失败写进 failed、不记账
    a = {"priceDate": "2026-10-09", "side": 1, "gate": {"ok": True}, "events": [{"type": "entry", "key": "entry|2026-10-09|1", "side": 1, "title": "T", "body": "B"}]}
    st, rep = na.run(a, {}, env, "2026-10-12", senders); assert rep["failed"] and not rep["sent"] and not st.get("sent"), rep
    # pushplus 必须走 https（http 会被重定向成 GET 而失败）
    seen = []
    na.send_pushplus(env, "T", "B", lambda url, data=None, js=None, headers=None: (seen.append(url) or (200, '{"code":200}')))
    assert seen[0].startswith("https://www.pushplus.plus"), seen
    ok("测试提醒：能看出哪个渠道配了、失败原因写进日志、pushplus走https")

def test_workflows_wired():
    root = os.path.dirname(os.path.abspath(__file__))
    w = open(os.path.join(root, ".github", "workflows", "update-data.yml"), encoding="utf-8").read()
    assert "issues: write" in w and "scripts/plan_alert.js" in w and "notify_alert.py" in w and "SERVERCHAN_KEY" in w and "PUSHPLUS_TOKEN" in w and "SMTP_PASS" in w and "VAPID_PRIVATE_KEY" in w
    assert "data/main_adj.json" in w and "data/alert_state.json" in w and w.index("plan_alert.js") < w.index("提交更新后的数据文件")
    t = open(os.path.join(root, ".github", "workflows", "test-alert.yml"), encoding="utf-8").read()
    assert "workflow_dispatch" in t and "notify_alert.py --test" in t and "PUSHPLUS_TOKEN" in t and "SERVERCHAN_KEY" in t
    r = open(os.path.join(root, ".github", "workflows", "record-position.yml"), encoding="utf-8").read()
    assert "workflow_dispatch" in r and "record_position.py" in r and "group: data-writes" in r and "data/position.json" in r
    ok("工作流接线：提醒步骤在提交之前、有 issues 权限和各渠道密钥；记录持仓工作流共用并发组")

def test_webpush_roundtrip_and_cleanup():
    import os, tempfile, json
    import webpush_send as wp
    from cryptography.hazmat.primitives.asymmetric import ec
    ua = ec.generate_private_key(ec.SECP256R1()); auth = os.urandom(16)
    sub = {"endpoint": "https://push.example.com/a", "keys": {"p256dh": wp.b64u(wp._pub_raw(ua.public_key())), "auth": wp.b64u(auth)}}
    dead = {"endpoint": "https://push.example.com/dead", "keys": sub["keys"]}
    d = tempfile.mkdtemp(); path = os.path.join(d, "push_subs.json"); json.dump({"subs": [sub, dead]}, open(path, "w"))
    priv, pub = wp.gen_vapid(); got = []
    def post(url, data, headers):
        got.append((url, data, headers)); return (410, "") if url.endswith("dead") else (201, "")
    nok, bad, nd = wp.send_all(path, {"title": "T", "body": "内容", "url": "u"}, priv, "mailto:a@b.c", post)
    assert (nok, bad, nd) == (1, [], 1)
    body = [g for g in got if g[0].endswith("/a")][0]
    assert json.loads(wp.decrypt(body[1], ua, wp.b64u(auth)).decode()) == {"title": "T", "body": "内容", "url": "u"}
    assert body[2]["Authorization"].startswith("vapid t=") and body[2]["Authorization"].endswith("k=" + pub) and body[2]["Content-Encoding"] == "aes128gcm"
    assert [s["endpoint"] for s in wp.load_subs(path)] == [sub["endpoint"]], "410 的订阅要从文件里删掉"
    # 通过 notify_alert 渠道：没私钥/没订阅 → None；有 → True；全失败 → 抛错
    env = {"PUSH_SUBS": path}
    assert na.send_webpush(env, "t", "b") is None
    env["VAPID_PRIVATE_KEY"] = priv
    assert na.send_webpush(env, "t", "b", send_all=lambda *a, **k: (1, [], 0)) is True
    try:
        na.send_webpush(env, "t", "b", send_all=lambda *a, **k: (0, ["HTTP 500"], 0)); assert False
    except RuntimeError as e:
        assert "全部失败" in str(e)
    json.dump({"subs": []}, open(path, "w")); assert na.send_webpush(env, "t", "b") is None
    ok("网页推送：加密可被订阅方解开、VAPID头正确、410订阅自动清理、渠道在无密钥/无订阅时跳过")


def test_vapid_jwt_signature_valid():
    import webpush_send as wp
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
    from cryptography.hazmat.primitives import hashes
    priv, pub = wp.gen_vapid(); a = wp.vapid_auth("https://web.push.apple.com/xyz", priv, "https://github.com/o/r", now=1000)
    t = a.split("t=")[1].split(",")[0]; h, c, sg = t.split("."); raw = wp.b64d(sg)
    wp_pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), wp.b64d(pub))
    wp_pub.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")), f"{h}.{c}".encode(), ec.ECDSA(hashes.SHA256()))
    import json; cl = json.loads(wp.b64d(c)); assert cl["aud"] == "https://web.push.apple.com" and cl["exp"] == 1000 + 43200 and cl["sub"].startswith("https://")
    ok("VAPID：JWT 签名可用公钥验证、aud 是推送服务域名")


def test_webpush_rfc8291_vector():
    import webpush_send as wp
    from cryptography.hazmat.primitives.asymmetric import ec
    eph = ec.derive_private_key(int.from_bytes(wp.b64d("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"), ec.SECP256R1())
    body = wp.encrypt(wp.b64d("V2hlbiBJIGdyb3cgdXAsIEkgd2FudCB0byBiZSBhIHdhdGVybWVsb24"), "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4", "BTBZMqHH6r4Tts7J_aSIgg", salt=wp.b64d("DGv6ra1nlYgDCS1FRnbzlw"), eph=eph)
    assert wp.b64u(body).startswith("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")
    ok("网页推送加密：和 RFC 8291 附录A的标准向量逐字节一致")


def test_webpush_diagnose_and_test_message():
    import json, tempfile, os
    import webpush_send as wp
    d = tempfile.mkdtemp(); subs = os.path.join(d, "subs.json"); vap = os.path.join(d, "vapid.json")
    priv, pub = wp.gen_vapid(); priv2, pub2 = wp.gen_vapid()
    ua = __import__("cryptography.hazmat.primitives.asymmetric.ec", fromlist=["x"]).generate_private_key(__import__("cryptography.hazmat.primitives.asymmetric.ec", fromlist=["x"]).SECP256R1())
    sub = {"endpoint": "https://push.example.com/a", "keys": {"p256dh": wp.b64u(wp._pub_raw(ua.public_key())), "auth": wp.b64u(b"0123456789abcdef")}, "pub": pub}
    # 1 什么都没有：私钥缺、公钥缺、没设备——三条都要说
    r = wp.diagnose("", vap, subs); assert len(r) == 3 and "VAPID_PRIVATE_KEY" in r[0] and "push_vapid.json" in r[1] and "push_subs.json" in r[2], r
    json.dump({"publicKey": pub}, open(vap, "w")); json.dump({"subs": [sub]}, open(subs, "w"))
    assert wp.diagnose(priv, vap, subs) == [], "配对、有设备 → 没问题"
    r = wp.diagnose(priv2, vap, subs); assert len(r) == 1 and "不是一对" in r[0], r          # 两台设备各生成一次的典型事故
    r = wp.diagnose("not-a-key!!", vap, subs); assert any("格式不对" in x for x in r), r
    json.dump({"publicKey": pub2}, open(vap, "w")); r = wp.diagnose(priv2, vap, subs); assert len(r) == 1 and "旧公钥" in r[0], r   # 设备用旧公钥订阅
    ok("网页推送诊断：缺私钥/缺公钥/没设备/私钥公钥不配对/格式错/设备用旧公钥，逐条说清")
    # 2 测试提醒：网页推送没发时不能静默——报 failed（Actions 变红）并通过已通的渠道把原因发出去
    json.dump({"publicKey": pub}, open(vap, "w")); sent = []
    env = {"VAPID_PRIVATE_KEY": priv2, "PUSH_SUBS": subs, "PUSH_VAPID": vap}
    senders = {"pushplus": lambda e, t, b: (sent.append((t, b)) or True), "webpush": na.send_webpush}
    rep = na.send_test(env, "2026-10-14", senders)
    assert rep["ok"] == ["pushplus"] and any("webpush" in x and "不是一对" in x for x in rep["failed"]), rep
    assert any("网页推送没发出去" in t and "不是一对" in b for t, b in sent), sent
    env2 = {"PUSH_SUBS": subs, "PUSH_VAPID": vap}; sent.clear()
    rep = na.send_test(env2, "2026-10-14", senders)
    assert "webpush" not in rep["none"] and any("VAPID_PRIVATE_KEY" in x for x in rep["failed"]), rep
    ok("测试提醒：网页推送被跳过时报 failed（不再静默），并把原因发到微信/邮箱")
    # 3 配好了就是 ok，不多发诊断
    sent.clear(); env3 = {"VAPID_PRIVATE_KEY": priv, "PUSH_SUBS": subs, "PUSH_VAPID": vap}
    senders3 = {"pushplus": senders["pushplus"], "webpush": lambda e, t, b: na.send_webpush(e, t, b, send_all=lambda *a, **k: (1, [], 0))}
    rep = na.send_test(env3, "2026-10-14", senders3); assert rep["ok"] == ["pushplus", "webpush"] and not rep["failed"] and len(sent) == 1, (rep, sent)
    ok("配置正确时网页推送算成功，没有多余诊断")
    # 4 推送服务返回的原因要带进错误里
    bad_post = lambda url, data, headers, timeout=20: (403, "invalid JWT provided")
    nok, bad, nd = wp.send_all(subs, {"title": "T", "body": "b", "url": "u"}, priv, "mailto:a@b.c", bad_post)
    assert nok == 0 and "403" in bad[0] and "invalid JWT" in bad[0], bad
    ok("推送服务的拒绝原因（HTTP 状态 + 返回正文）会写进失败信息")


def test_intraday_price_follows_held_contract_not_january():
    """12月持仓在 M2705。盘中价必须用 M05，不能拿 M2701。M2701 的 3155 离启动价 3186 只有 1%，会误报「快到」。"""
    root = os.path.dirname(os.path.abspath(__file__))
    if not shutil.which("node"): print("⚠️ 跳过：没有 node"); return
    d = tempfile.mkdtemp()
    try:
        import datetime as dt
        data = os.path.join(d, "data"); os.makedirs(os.path.join(data, "raw", "seasonal"))
        days = []; x = dt.date(2026, 10, 1)
        while x <= dt.date(2026, 12, 18):
            if x.weekday() < 5: days.append(x.isoformat())
            x += dt.timedelta(days=1)
        px = [2902] * len(days)
        open(os.path.join(data, "raw", "seasonal", "M0_daily.csv"), "w").write("date,open,high,low,close,volume,hold,settle\n" + "\n".join(f"{dd},{p},{p},{p},{p},1,1,0" for dd, p in zip(days, px)))
        json.dump({"d": days, "i": px, "k": ["m2705"] * len(days)}, open(os.path.join(data, "main_adj.json"), "w"))
        json.dump({}, open(os.path.join(data, "latest.json"), "w"))
        pos = os.path.join(d, "position.json")
        json.dump({"side": 1, "lots": 50, "entryD": "2026-12-21", "entryPx": 2950, "contract": "m2705"}, open(pos, "w"))
        prices = os.path.join(d, "prices.json")
        bar = lambda sym, c: {"symbol": sym, "bars": [{"datetime": "2026-12-21 11:30:00", "open": c, "high": c, "low": c, "close": c}]}
        json.dump({"contracts": {"M01": bar("M2701", 3155), "M05": bar("M2705", 2956)}}, open(prices, "w"))
        out = os.path.join(d, "a.json")
        now = str(int(dt.datetime(2026, 12, 21, 3, 31, tzinfo=dt.timezone.utc).timestamp() * 1000))
        subprocess.run(["node", os.path.join(root, "scripts", "plan_alert.js"), "--data", data, "--position", pos, "--prices", prices, "--out", out, "--today", "2026-12-21", "--now", now], check=True, capture_output=True)
        ev = json.load(open(out))["events"]
        blob = json.dumps(ev, ensure_ascii=False)
        assert "3,155" not in blob and "3155" not in blob, ev
        assert not [e for e in ev if e["type"] == "near" and "启动价" in e["title"]], ev
        # 同一时刻如果 5 月合约自己到了 3155，才该报，并且现价写 3,155
        json.dump({"contracts": {"M01": bar("M2701", 2800), "M05": bar("M2705", 3155)}}, open(prices, "w"))
        subprocess.run(["node", os.path.join(root, "scripts", "plan_alert.js"), "--data", data, "--position", pos, "--prices", prices, "--out", out, "--today", "2026-12-21", "--now", now], check=True, capture_output=True)
        ev2 = json.load(open(out))["events"]
        near = [e for e in ev2 if e["type"] == "near" and "启动价" in e["title"]]
        assert near and "现价 3,155" in near[0]["body"] and "3,186" in near[0]["title"], ev2
    finally:
        shutil.rmtree(d, ignore_errors=True)
    ok("盘中价跟持仓合约：12月 M2705 不用 M2701 的 3155；M2705 自己到 3155 才报快到启动价")


if __name__ == "__main__":
    import traceback
    fails = []
    for n, t in list(globals().items()):
        if n.startswith("test_") and callable(t):
            try: t()
            except Exception:
                fails.append(n); print("❌", n); traceback.print_exc()
    print(f"\n结果：{_pass}项通过，{len(fails)}项失败" + (f"：{fails}" if fails else "")); sys.exit(1 if fails else 0)
