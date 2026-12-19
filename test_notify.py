"""Offline tests: no real SSH, network, messages, or on-disk records."""
import copy
import json
import os
import unittest
from unittest.mock import patch, Mock
import subprocess

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "plugins/welink-npu-notify/skills/notify-npu-conflict/scripts"))
with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"LOCALAPPDATA": tmp}):
    config = Path(tmp) / "WelinkNpuNotify/config.json"
    config.parent.mkdir()
    config.write_bytes((ROOT / "config.example.json").read_bytes())
    import conflict_notice as n
    import settings
import host_probe
import monitor as m

NODE = "node-103"
OTHER = "x00123456"
PARTNER = "y00654321"
NOW = 1797687500


def fixture():
    row = dict(id="abc", employee=m.OWNER, state="active", activated=NOW-60,
               effective_requested_seconds=1200, allowed_people=[dict(employee=PARTNER)],
               allocations={NODE: [0, 1, 2, 3]})
    return dict(server_time=NOW, nodes=list(m.HOSTS), cards_per_node=16,
                tasks=[row], process_monitor_errors=[],
                card_usage={NODE: ["reserved_mixed", "reserved_other"] + ["reserved_empty"]*14})


def evidence():
    rows, regs, host = [], {}, dict(cards={str(i): [] for i in range(16)}, processes={})
    for pid, account, card in [(101, m.OWNER, 0), (102, PARTNER, 0), (103, OTHER, 0),
                               (104, OTHER, 1), (105, "z00111222", 8)]:
        key = "boot:%s:123" % pid
        rows.append((dict(pid=str(pid), process_key=key, npu_ids=str(card), employee_id=account,
                          employee_name="测试", cwd="/workspace", host_cwd="/home/"+account+"/project",
                          attribution="运行用户"), NOW))
        regs[key] = ("未登记使用", NOW)
        host["cards"][str(card)].append(pid)
        host["processes"][str(pid)] = dict(key=key, login="", user=account, cwd="/workspace")
    return (rows, regs, {i: NOW for i in range(16)},
            {int(k): len(v) for k, v in host["cards"].items()}), host


def inspect(ev=None, state=None):
    data, (metrics, host) = state or fixture(), ev or evidence()
    return m.inspect_slot(next(m.slots(data)), data["card_usage"][NODE], metrics, lambda *_: host)


def group():
    return inspect()[0][0]


class MonitorTests(unittest.TestCase):
    def test_settings_validation(self):
        for bad in ({"account": "root"}, {"hosts": {"node-101": "-V", "node-103": "127.0.0.1"}},
                    {"name": "bad\\ntext"}, {"no_proxy": ["*"]}, {"port": 70000}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                settings.load_config(Mock(read_text=lambda **kwargs: json.dumps(dict(settings.SETTINGS, **bad))))

    def test_notification_sender(self):
        self.assertIn(settings.SETTINGS["name"], group()["text"])
        self.assertIn(settings.SETTINGS["hosts"][NODE], group()["text"])

    def test_inactive(self):
        for change in [dict(state="queued"), dict(state="ready"), dict(overdue=True),
                       dict(activated=NOW+1), dict(window_expired=True), dict(night_unconfirmed=True),
                       dict(effective_requested_seconds=60), dict(finish_before=NOW),
                       dict(offer_end_before=NOW-1), dict(employee=OTHER), dict(activated=None),
                       dict(backfill_end_before=NOW)]:
            data = fixture()
            data["tasks"][0].update(change)
            self.assertEqual(list(m.slots(data)), [], change)

    def test_overlap(self):
        d = fixture()
        d["tasks"].append(dict(state="active", allocations={NODE: [1]}))
        with self.assertRaises(m.Blocked):
            list(m.slots(d))

    def test_stale_or_monitor_error(self):
        for change in [dict(server_time=NOW-16), dict(process_monitor_errors=["error"])]:
            with patch.object(m, "get", return_value=dict(fixture(), **change)), \
                 patch.object(m.time, "time", return_value=NOW), self.assertRaises(m.Blocked):
                m.state()

    def test_bad_sample_age(self):
        with patch.object(m, "query", return_value=[dict(metric=dict(node=NODE), value=[NOW, NOW-26])]), \
             self.assertRaises(m.Blocked):
            m.samples(NODE, NOW)

    def test_mixed_and_unrelated(self):
        groups, issues = inspect()
        self.assertFalse(issues)
        self.assertEqual([g["account"] for g in groups], [OTHER])
        self.assertEqual([p["pid"] for p in groups[0]["processes"]], [103, 104])
        self.assertIn("NPU 0,1", groups[0]["text"])
        self.assertIn("本消息由 Codex 使用 welink-cli 自动发送", groups[0]["text"])
        self.assertNotIn("/home", groups[0]["text"])

    def test_empty_and_owned(self):
        for status in ("reserved_user", "reserved_empty"):
            d = fixture()
            d["card_usage"][NODE] = [status]*16
            self.assertEqual(m.inspect_slot(next(m.slots(d)), d["card_usage"][NODE], None), ([], []))

    def test_host_changed_or_reused_pid(self):
        for change in ("key", "cwd", "card", "count"):
            ev, host = evidence()
            if change == "card":
                host["cards"]["0"].remove(103)
            elif change == "count":
                ev[3][0] += 1
            else:
                host["processes"]["103"][change] = "changed"
            with self.assertRaises(m.Blocked):
                inspect((ev, host))

    def test_no_directory_or_conflicting_evidence(self):
        for attr in ("unknown", "conflict", "registered", "directory", "no_reg"):
            ev, host = evidence()
            for row, _ in ev[0][2:4]:
                if attr == "unknown":
                    row.update(employee_id="", host_cwd="/srv/tmp", container=OTHER)
                if attr == "conflict":
                    host["processes"][row["pid"]]["login"] = PARTNER
                if attr == "directory":
                    row["host_cwd"] = "/mnt/share/" + m.OWNER
                if attr == "registered":
                    ev[1][row["process_key"]] = ("已登记使用", NOW)
                if attr == "no_reg":
                    ev[1].pop(row["process_key"])
            self.assertFalse(inspect((ev, host))[0], attr)

    def test_root_needs_confirmation(self):
        ev, host = evidence()
        host["processes"]["103"]["user"] = ""
        self.assertTrue(inspect((ev, host))[0][0]["manual"])
        self.assertFalse(group()["manual"])
        ev[1]["boot:104:123"] = ("待核实", NOW)
        self.assertTrue(inspect((ev, evidence()[1]))[0][0]["manual"])

    def test_unverified_and_missing_directory_are_review_only(self):
        data = fixture()
        data["card_usage"][NODE][:2] = ["reserved_unverified"] * 2
        ev, host = evidence()
        ev[0][2][0]["host_cwd"] = "/srv/jobs"
        ev[0][3][0]["host_cwd"] = "-"
        groups, issues = inspect((ev, host), data)
        self.assertEqual(groups, [])
        self.assertEqual([p["directory_status"] for p in issues], ["未见工号目录", "宿主机目录未知"])

    def test_unknown_card(self):
        data = fixture()
        data["card_usage"][NODE][0] = "reserved_unknown"
        with self.assertRaises(m.Blocked):
            inspect(state=data)

    def test_card_mapping(self):
        layout = "".join(f"| {i//2} Ascend910 | OK |\n| {i%2} {i} | 0000:9D:00.0 |\n"
                         for i in range(16))
        got = host_probe.npu_map(layout + "| Process id |\n| 3 1 | 888 | python |\n")
        self.assertEqual(got[7], [888])
        self.assertEqual(got[3], [])
        with self.assertRaises(ValueError):
            host_probe.npu_map("| Process id |")


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.db = n.database(":memory:")
        self.addCleanup(self.db.close)
        self.g = group()
        self.fresh = copy.deepcopy(self.g)
        self.fresh["samples"] = [NOW+1]*len(self.g["samples"])
        self.scan = self.enterContext(patch.object(m, "scan"))
        self.scan.side_effect = [dict(notices=[self.g]), dict(notices=[self.fresh])]
        self.state = self.enterContext(patch.object(m, "state", return_value=fixture()))
        self.enterContext(patch.object(n.time, "sleep"))
        self.cli = self.enterContext(patch.object(n, "cli", side_effect=self.fake))
        self.response = '{"resultCode":"0"}'
        self.person = dict(welinkId=OTHER, employeeNumber=OTHER[1:], w3account=OTHER, chineseName="测试")

    def fake(self, *args):
        if args[0] == "auth":
            return "User Token: valid (expires in 5m30s)\nUID: " + m.OWNER
        if args[0] == "search":
            return json.dumps(dict(search_cli_person=dict(code="200", data=[self.person])))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response

    def sent(self):
        return [c.args for c in self.cli.call_args_list if c.args[:2] == ("im", "send-to-user")]

    def send(self, *args):
        return n.deliver(self.db, self.g["preview"], *args)

    def test_success_and_repeat(self):
        self.assertEqual(self.send()["status"], "accepted")
        self.scan.side_effect = [dict(notices=[dict(self.g, preview="new-process")])]
        with self.assertRaises(m.Blocked):
            n.deliver(self.db, "new-process")
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual(self.sent()[0][3], OTHER)
        self.assertIn(r"\n本消息由 Codex 使用 welink-cli 自动发送", self.sent()[0][-1])

    def test_default_never_sends(self):
        with patch("sys.argv", ["notify.py"]):
            self.assertEqual(n.main()["notices"][0]["status"], "仅预览")
        self.cli.assert_not_called()

    def test_concurrent_send(self):
        def insert_pending(_):
            self.db.execute("INSERT INTO notices VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (self.g["ref"], "other", OTHER, "abc", NODE, "[]", "host",
                             "pending", "now", "now"))
        with patch.object(n, "check_slot", side_effect=insert_pending), self.assertRaises(m.Blocked):
            self.send()
        self.assertFalse(self.sent())

    def test_occupant_gone(self):
        self.state.return_value["card_usage"][NODE][0] = "reserved_user"
        with self.assertRaises(m.Blocked):
            self.send()
        self.assertFalse(self.sent())

    def test_manual(self):
        self.g["manual"] = True
        with self.assertRaises(m.Blocked):
            self.send()
        self.assertFalse(self.sent())

    def test_manual_mismatch(self):
        self.g["manual"] = True
        with self.assertRaises(m.Blocked):
            self.send(PARTNER, "admin")
        self.assertFalse(self.sent())

    def test_verified_by_operator(self):
        self.g["manual"] = self.fresh["manual"] = True
        self.assertEqual(self.send(OTHER, "operator")["status"], "accepted")

    def test_stale_preview(self):
        self.fresh["preview"] = "changed"
        with self.assertRaises(m.Blocked):
            self.send()
        self.assertFalse(self.sent())

    def test_no_new_scrape(self):
        self.fresh["samples"] = self.g["samples"]
        with patch.object(n.time, "monotonic", side_effect=[0, 1, 40]), self.assertRaises(m.Blocked):
            self.send()
        self.assertFalse(self.sent())

    def test_partner_added(self):
        self.state.return_value["tasks"][0]["allowed_people"].append(dict(employee=OTHER))
        with self.assertRaises(m.Blocked):
            self.send()
        self.assertFalse(self.sent())

    def test_near_deadline(self):
        self.state.return_value["server_time"] = NOW+1120
        with self.assertRaisesRegex(m.Blocked, "30"):
            self.send()
        self.assertFalse(self.sent())

    def test_directory_mismatch(self):
        self.person["welinkId"] = m.OWNER
        with self.assertRaises(m.Blocked):
            self.send()
        self.assertFalse(self.sent())

    def test_invalid_auth(self):
        for status in ("User Token: invalid\nUID: "+m.OWNER, "User Token: valid\nUID: "+OTHER):
            self.cli.side_effect = None
            self.cli.return_value = status
            with self.assertRaises(m.Blocked):
                n.auth()

    def test_unknown_no_retry(self):
        self.response = subprocess.TimeoutExpired("welink", 20)
        with self.assertRaises(m.Blocked):
            self.send()
        self.assertEqual(self.db.execute("select status from notices").fetchone(), ("unknown",))
        self.scan.side_effect = [dict(notices=[self.g])]
        with self.assertRaises(m.Blocked):
            self.send()
        self.assertEqual(len(self.sent()), 1)

    def test_api_failure(self):
        for raw in ('{}', '{"resultCode":"400"}', '{"code":200,"error":{"error_code":"oops"}}'):
            with self.assertRaises(m.Blocked):
                n.checked(raw)

    def test_process_only_proxy(self):
        with patch.dict(os.environ, {"NO_PROXY": "localhost"}), \
             patch.object(n.shutil, "which", return_value="welink-cli.exe"), \
             patch.object(n.subprocess, "run", return_value=Mock(returncode=0, stdout=b"ok", stderr=b"")) as run:
            # Exercise real wrapper through the original function saved before patching.
            real_cli("auth", "status")
            self.assertIn(n.DOMAINS[0], run.call_args.kwargs["env"]["NO_PROXY"])
            self.assertEqual(os.environ["NO_PROXY"], "localhost")


real_cli = n.cli
if __name__ == "__main__":
    unittest.main()
