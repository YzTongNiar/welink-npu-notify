"""Load local, non-secret deployment settings from outside the plugin cache."""
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import re

DATA_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share")) / "WelinkNpuNotify"
CONFIG = DATA_DIR / "config.json"


def load_config(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    hosts = data["hosts"]
    if (not re.fullmatch(r"[a-z][0-9]{8}", data["account"])
            or not re.fullmatch(r"[^\\\x00-\x1f\x7f]{1,64}", data["name"])
            or not data["name"].strip()
            or set(hosts) != {"node-101", "node-103"}
            or not all(isinstance(addr, str) and str(IPv4Address(addr)) == addr
                       for addr in hosts.values())
            or len(set(hosts.values())) != 2
            or not isinstance(data["no_proxy"], list)
            or not all(re.fullmatch(r"[A-Za-z0-9.-]+", host) for host in data["no_proxy"])
            or type(data["port"]) is not int or not 1 <= data["port"] <= 65535
            or not re.fullmatch(r"[\w.-]{1,100}", data["ui_version"], re.ASCII)
            or not re.fullmatch(r"[\w.-]{1,100}", data["datasource"], re.ASCII)):
        raise ValueError("Invalid notification settings")
    return data


try:
    SETTINGS = load_config(CONFIG)
except (OSError, KeyError, TypeError, ValueError, AttributeError):
    raise SystemExit("请检查 %LOCALAPPDATA%\\WelinkNpuNotify\\config.json，格式见仓库 config.example.json") from None
