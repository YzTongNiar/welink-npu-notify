"""Explicit, single-recipient WeLink notifications. Running without options only previews."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time

import monitor as mon
from monitor import OWNER, Blocked, require

from settings import DATA_DIR, SETTINGS

DB = DATA_DIR / "notifications.sqlite3"
DOMAINS = SETTINGS["no_proxy"]


def cli(*args):
    exe = shutil.which("welink-cli.exe")
    require(exe, "未找到 welink-cli.exe")
    env = os.environ.copy()
    existing = env.get("NO_PROXY", env.get("no_proxy", ""))
    env["NO_PROXY"] = env["no_proxy"] = ",".join(filter(None, [existing, *DOMAINS]))
    result = subprocess.run([exe, *args], env=env, capture_output=True, timeout=20,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    require(result.returncode == 0 and b"[ERROR]" not in result.stderr, "WeLink CLI 执行失败")
    return result.stdout.decode("utf-8").strip()


def auth():
    status = cli("auth", "status")
    require(re.findall(r"(?m)^\s*UID:\s*(\S+)\s*$", status) == [OWNER] and
            re.findall(r"(?m)^\s*User Token:[ \t]*(\S+)(?:[ \t]+\(expires in [0-9dhms ]+\))?\s*$", status) == ["valid"],
            "WeLink 账号不匹配或登录无效")


def directory(account, name):
    require(mon.ACCOUNT.fullmatch(account), "工号格式错误")
    raw = json.loads(cli("search", "person", "--text", account, "--page-size", "10"))
    result = raw["search_cli_person"]
    require(str(result["code"]) == "200", "通讯录查询未成功")
    matches = [p for p in result["data"] if p.get("welinkId") == account]
    require(len(matches) == 1 and matches[0].get("w3account") == account and
            matches[0].get("employeeNumber") == account[1:] and
            matches[0].get("chineseName") == name, "通讯录无唯一匹配或姓名工号不一致")
    return matches[0]["welinkId"]


def checked(output):
    payload = json.loads(output)
    require(isinstance(payload, dict), "WeLink 返回结构异常")
    codes = [str(payload[k]) for k in ("resultCode", "code") if k in payload]
    if "error" in payload:
        codes.append(str(payload["error"]["error_code"]))
    require(codes and all(code in {"0", "200", "000000", "IM.0000"} for code in codes)
            and not payload.get("errors")
            and payload.get("success", True) is True, "未取得明确业务成功码")
    return payload


def database(path=DB):
    if path == DB:
        DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=3, isolation_level=None)
    db.execute("""CREATE TABLE IF NOT EXISTS notices (
      ref TEXT PRIMARY KEY, preview TEXT UNIQUE NOT NULL, account TEXT NOT NULL,
      task TEXT NOT NULL, node TEXT NOT NULL, cards TEXT NOT NULL, proof TEXT NOT NULL,
      status TEXT NOT NULL, created TEXT NOT NULL, updated TEXT NOT NULL)""")
    return db


def select_group(report, preview):
    selected = [g for g in report["notices"] if g["preview"] == preview]
    require(len(selected) == 1, "预览已失效或没有相符冲突，请重新预览")
    return selected[0]


def check_slot(group):
    data = mon.state()
    slot = group["slot"]
    require(slot in list(mon.slots(data)), "预约或共同使用人变化")
    require(data["server_time"] + 30 < slot["end"], "距预约结束不足 30 秒")
    usage = data["card_usage"][slot["node"]]
    require(all(usage[c] in ("reserved_other", "reserved_mixed")
                for process in group["processes"] for c in process["cards"]), "卡占用状态已变化")
    require(all(-5 <= data["server_time"] - t <= 25 for t in group["samples"]), "复核采样已过期")


def deliver(db, preview, confirmed=None, source=None):
    first = select_group(mon.scan(), preview)
    account, ref = first["account"], first["ref"]
    require(account != OWNER and account not in first["slot"]["partners"], "禁止通知本人或共同使用人")
    require(not db.execute("SELECT 1 FROM notices WHERE ref=?", (ref,)).fetchone(),
            "本次预约已尝试通知该人，请查记录，禁止重复发送")
    if first["manual"] or confirmed or source:
        require(confirmed == account and source in ("operator", "admin"),
                "需实际操作者或管理员独立确认本批进程归属，目录、容器和通讯录均不足以确认")
    auth()
    receiver = directory(account, first["name"])
    # Require a new scrape of each relevant process, registration and chip after the first scan.
    deadline = time.monotonic() + 32
    while True:
        require(time.monotonic() < deadline, "未取得第二轮新采样")
        time.sleep(3)
        current = select_group(mon.scan(), preview)
        old, new = first["samples"], current["samples"]
        if len(old) == len(new) and all(b > a for a, b in zip(old, new)):
            break
    # Never let a slow CLI call turn the previous host verification into stale evidence.
    verified = time.monotonic()
    auth()
    check_slot(current)
    require(time.monotonic() - verified <= 5, "最终检查耗时过长，请重新预览")
    cards = sorted({c for p in current["processes"] for c in p["cards"]})
    slot = current["slot"]
    now = mon.stamp(time.time())
    # Autocommit BEFORE invoking CLI. A crash leaves a durable, non-retryable pending record.
    try:
        db.execute("INSERT INTO notices VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (ref, preview, receiver, slot["task"], slot["node"], json.dumps(cards),
                    source or "host", "pending", now, now))
    except sqlite3.IntegrityError:
        raise Blocked("并发发送已被拦截") from None
    try:
        require(time.monotonic() - verified <= 5, "发送前记录锁等待过长")
        encoded = current["text"].replace("\\", "\\\\").replace("\n", "\\n")
        checked(cli("im", "send-to-user", "--receiver", receiver, "--text", encoded))
    except Exception:
        db.execute("UPDATE notices SET status='unknown',updated=? WHERE ref=?",
                   (mon.stamp(time.time()), ref))
        raise Blocked(f"通知 {ref} 结果未知，已阻止重发，请核对会话") from None
    db.execute("UPDATE notices SET status='accepted',updated=? WHERE ref=?",
               (mon.stamp(time.time()), ref))
    return dict(ref=ref, receiver=receiver, status="accepted")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--send", metavar="PREVIEW")
    mode.add_argument("--records", action="store_true")
    mode.add_argument("--check-welink", action="store_true")
    parser.add_argument("--confirmed-account")
    parser.add_argument("--confirmed-by", choices=["operator", "admin"])
    args = parser.parse_args()
    if (args.confirmed_account or args.confirmed_by) and not args.send:
        parser.error("归属确认仅适用于 --send")
    if args.check_welink:
        auth()
        return dict(version=cli("--version"), account=directory(OWNER, SETTINGS["name"]), status="valid")
    if args.send or args.records:
        db = database()
        try:
            if args.send:
                return deliver(db, args.send, args.confirmed_account, args.confirmed_by)
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT * FROM notices ORDER BY created DESC")]
        finally:
            db.close()
    report = mon.scan()
    for g in report["notices"]:
        del g["samples"]
        g["status"] = "需独立核实实际操作者" if g["manual"] else "仅预览"
    return report


def run():
    try:
        print(json.dumps(main(), ensure_ascii=False, indent=2))
    except Exception as exc:
        # Never echo subprocess output, API payloads, or authentication data.
        print("已拦截：" + (str(exc) if isinstance(exc, Blocked) else type(exc).__name__ +
              "，请检查面板、SSH、CLI 和记录库"), file=sys.stderr)
        sys.exit(2)




if __name__ == "__main__":
    run()
