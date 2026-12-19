"""Read-only Ascend Monitor and host evidence for the local 101/103 installation."""
import datetime as dt
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import time
import urllib.parse
import urllib.request

from settings import SETTINGS

OWNER = SETTINGS["account"]
HOSTS = SETTINGS["hosts"]
BASE = "http://127.0.0.1:" + str(SETTINGS["port"])
VERSION = SETTINGS["ui_version"]
PROM = "/api/datasources/proxy/uid/" + SETTINGS["datasource"] + "/api/v1/query?"
CST = dt.timezone(dt.timedelta(hours=8))
ACCOUNT = re.compile(r"[a-z]\d{8}", re.ASCII)
CHECK_OCCUPANTS = {"reserved_other", "reserved_mixed", "reserved_unverified"}


class Blocked(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Blocked(message)


def stamp(ts):
    return dt.datetime.fromtimestamp(ts, CST).strftime("%Y-%m-%d %H:%M:%S")


def fingerprint(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()[:20]


class LocalOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise Blocked("面板出现重定向")


def get(path):
    req = urllib.request.Request(BASE + path, headers={
        "X-A5-Queue-UI-Version": VERSION, "Cache-Control": "no-cache"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({}), LocalOnly()).open(
            req, timeout=6) as response:
        return json.load(response)


def state():
    data = get("/a5-queue/api/state")
    require(abs(time.time() - data["server_time"]) <= 15, "面板时间偏差超过 15 秒")
    require(data["process_monitor_errors"] == [], "面板报告监控异常，请检查页面版本或采集状态")
    require(set(data["nodes"]) == set(HOSTS) and data["cards_per_node"] == 16, "面板拓扑不符")
    return data


def slots(data):
    now = data["server_time"]
    for row in data["tasks"]:
        if row["employee"] != OWNER or row["state"] != "active":
            continue
        if any(row.get(k) for k in ("overdue", "window_expired", "night_unconfirmed",
                                   "night_reclaimed", "night_end_overdue", "finished")):
            continue
        start = row["activated"] or 0
        end = start + (row["effective_requested_seconds"] or 0)
        for field in ("finish_before", "offer_end_before", "backfill_end_before"):
            bound = row.get(field)
            if bound:
                end = min(end, bound)
        if not (0 < start <= now < end and math.isfinite(end)):
            continue
        people = sorted({p["employee"] for p in row["allowed_people"]})
        require(all(ACCOUNT.fullmatch(p) for p in people), "共同使用人工号不明确")
        require(row["id"] and row["allocations"], "未取得预约 ID 或实际分配")
        for node, cards in row["allocations"].items():
            require(node in HOSTS and cards and len(set(cards)) == len(cards) and
                    all(type(c) is int and 0 <= c < 16 for c in cards), "分配卡号异常")
            for other in data["tasks"]:
                if other is not row and other["state"] in ("active", "ready"):
                    require(not set(cards).intersection((other.get("allocations") or {}).get(node, [])),
                            "多个有效或待领取任务的卡号重叠")
            yield dict(task=row["id"], node=node, cards=sorted(cards), start=start, end=end,
                       partners=people)


def query(expr):
    result = get(PROM + urllib.parse.urlencode({"query": expr}))
    require(result["status"] == "success" and not result.get("warnings"), "Prometheus 查询不完整")
    return result["data"]["result"]


def samples(node, now):
    # timestamp() exposes scrape time, not the evaluation time returned by instant queries.
    selector = '{node="' + node + '"}'
    expr = ('timestamp(ascend_process_start_time_seconds{node="' + node +
            '",npu_ids!="",npu_ids!="-"}) or timestamp(ascend_queue_process_registration' +
            selector + ') or timestamp(npu_chip_info_process_info_num' + selector + ')')
    rows, regs, clocks = [], {}, {}
    for item in query(expr):
        m, sampled = item["metric"], float(item["value"][1])
        require(m["node"] == node and -5 <= now - sampled <= 25, "进程或卡采样过期")
        if "queue_registration" in m:
            key = m["process_key"]
            require(key not in regs, "同一进程登记状态矛盾")
            regs[key] = (m["queue_registration"], sampled)
        elif "npu_ids" in m:
            require(m["host"] == HOSTS[node] and m["job"] == "processes", "进程节点不匹配")
            rows.append((m, sampled))
        else:
            require(m["host"] == HOSTS[node] and m["job"] == "npu", "卡节点不匹配")
            clocks[int(m["id"])] = sampled
    require(set(clocks) == set(range(16)), "卡采样缺失")
    counts = {int(r["metric"]["id"]): int(r["value"][1])
              for r in query("npu_chip_info_process_info_num" + selector)}
    return rows, regs, clocks, counts


def live(node, pids):
    require(node in HOSTS and all(type(p) is int and p > 0 for p in pids), "主机或 PID 无效")
    command = "python3 - " + " ".join(str(p) for p in sorted(pids))
    source = Path(__file__).with_name("host_probe.py").read_bytes().replace(b"\r\n", b"\n")
    result = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                             "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=5",
                             HOSTS[node], command], input=source, capture_output=True, timeout=16)
    require(result.returncode == 0, "主机只读复核失败，可能已退出或无法连接")
    return json.loads(result.stdout)


def message(group):
    s = group["slot"]
    cards = sorted({card for p in group["processes"] for card in p["cards"]})
    return (f"你好，我是{SETTINGS['name']}（{OWNER}）。我在 {HOSTS[s['node']]} 的预约时段为北京时间 "
            f"{stamp(s['start'])} 至 {stamp(s['end'])}。监控显示你的任务仍在使用其中的 "
            f"NPU {','.join(map(str, cards))}。请尽快核对并释放这些卡。如需协调或归属有误，"
            f"请直接回复，谢谢！\n本消息由 Codex 使用 welink-cli 自动发送\n通知编号 {group['ref']}")


def inspect_slot(slot, usage, evidence, probe=live):
    node = slot["node"]
    busy = {c for c in slot["cards"] if usage[c] in CHECK_OCCUPANTS}
    require(all(usage[c] in CHECK_OCCUPANTS | {"reserved_empty", "reserved_user"}
                for c in slot["cards"]), "卡状态未知或预约冲突")
    if not busy:
        return [], []
    rows, regs, clocks, counts = evidence
    targets, by_card = {}, {c: set() for c in busy}
    for m, sample in rows:
        require(re.fullmatch(r"\d+(?:,\s*\d+)*", m["npu_ids"]), "无法解析 NPU 列表")
        cards = busy.intersection(map(int, m["npu_ids"].split(",")))
        if not cards:
            continue
        pid = int(m["pid"])
        require(pid > 0 and pid not in targets, "进程记录重复或无效")
        targets[pid] = (m, sample, sorted(cards))
        for c in cards:
            by_card[c].add(pid)
    require(all(ids and len(ids) == counts.get(c) for c, ids in by_card.items()),
            "面板进程数不符，等待采样更新")
    host = probe(node, set(targets))
    for c, ids in by_card.items():
        require(sorted(ids) == sorted(host["cards"][str(c)]), "主机 NPU 进程已变化")
    groups, issues = {}, []
    for pid, (m, sample, cards) in sorted(targets.items()):
        key = m["process_key"]
        proc = host["processes"][str(pid)]
        require(key == proc["key"] and m["cwd"] == proc["cwd"], "进程启动标识或目录已变化")
        emp = m.get("employee_id", "")
        registration, reg_time = regs.get(key, ("无登记数据", 0))
        if emp in (OWNER, *slot["partners"]) or registration == "已登记使用":
            continue
        path_ids = set(re.findall(r"(?:^|/)([a-z][0-9]{8})(?=/|$)", m.get("host_cwd", "")))
        # A directory is a lead, never proof. Do not parse container names for identities.
        info = dict(pid=pid, cards=cards, key=key, origin=m.get("attribution", ""),
                    registration=registration, directory=sorted(path_ids),
                    directory_status=("工号目录" if path_ids else
                                      "未见工号目录" if m.get("host_cwd") not in (None, "", "-")
                                      else "宿主机目录未知"),
                    path_hash=fingerprint([m["cwd"], m.get("host_cwd"), m.get("container")]))
        identities = {proc["user"], proc["login"]} - {"", "root"}
        if (any(usage[c] == "reserved_unverified" for c in cards) or
                not ACCOUNT.fullmatch(emp) or not m.get("employee_name") or
                identities - {emp} or path_ids - {emp} or registration not in ("待核实", "未登记使用", "未登记")):
            issues.append(dict(info, reason="身份缺失、相互矛盾或登记状态不明确，禁止发送"))
            continue
        group = groups.setdefault(emp, dict(slot=slot, account=emp, name=m["employee_name"],
                                           processes=[], manual=False, samples=[]))
        require(group["name"] == m["employee_name"], "同一工号关联多个姓名")
        info["verified_account"] = emp in identities
        group["manual"] |= not info["verified_account"] or registration == "待核实"
        group["processes"].append(info)
        group["samples"].extend([sample, reg_time, *(clocks[c] for c in cards)])
    for g in groups.values():
        g["ref"] = fingerprint([slot["task"], node, g["account"]])
        g["text"] = message(g)
        g["preview"] = fingerprint({k: v for k, v in g.items() if k != "samples"})
    return list(groups.values()), issues


def scan():
    data = state()
    active = list(slots(data))
    report = dict(server_time=stamp(data["server_time"]), owner=OWNER,
                  reservations=[], notices=[], review=[])
    for s in active:
        node = s["node"]
        usage = data["card_usage"][node]
        require(len(usage) == 16, "卡信息缺失")
        report["reservations"].append(dict(s, start=stamp(s["start"]), end=stamp(s["end"]),
                                           usage={str(c): usage[c] for c in s["cards"]}))
        busy = any(usage[c] in CHECK_OCCUPANTS for c in s["cards"])
        groups, issues = inspect_slot(s, usage, samples(node, data["server_time"]) if busy else None)
        report["notices"].extend(groups)
        report["review"].extend(dict(item, node=node) for item in issues)
    return report
