"""Add an independent OneBot event/API adapter to a local SnowLuma / NapCat instance."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import secrets
import urllib.request

ROOT = Path(__file__).resolve().parent


def request(base_url, path, data=None, token=None):
    headers = {"Origin": base_url}
    if token:
        headers["Authorization"] = "Bearer " + token
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        base_url + path,
        data=json.dumps(data, ensure_ascii=False).encode("utf-8") if data is not None else None,
        headers=headers,
    )
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.load(response)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", default=os.environ.get("QQ_ARCHIVE_ACCOUNT", ""), help="QQ account UIN")
    parser.add_argument("--snowluma-dir", default=os.environ.get("SNOWLUMA_DIR", ""), help="Path to SnowLuma directory")
    parser.add_argument("--snowluma-url", default="http://127.0.0.1:6294", help="SnowLuma WebUI URL")
    parser.add_argument("--disconnect", action="store_true")
    parser.add_argument("--init-only", action="store_true")
    args = parser.parse_args()

    path = ROOT / "config.json"
    if not path.exists():
        account = str(args.account or "YOUR_QQ_UIN").strip()
        home = Path.home()
        qqdump = home / "Apps" / "QQ-Dump"
        docs = home / "Documents" / "Tencent Files" / account / "nt_qq"
        config = {
            "account": account,
            "port": 6296,
            "source_token": secrets.token_urlsafe(32),
            "ui_token": secrets.token_urlsafe(32),
            "qqdump_dir": str(qqdump),
            "profile_db": str(qqdump / "data" / account / "profile_info.db"),
            "message_db": str(qqdump / "data" / account / "nt_msg.db"),
            "media_roots": [str(docs / "nt_data"), str(docs / "nt_temp")],
            "max_image_bytes": 64 * 1024 * 1024,
            "backfill_conversations": 20,
            "backfill_pages": 3,
        }
        path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    config = json.loads(path.read_text(encoding="utf-8"))
    if args.init_only:
        print("Local configuration initialized.")
        return

    snow_dir = Path(args.snowluma_dir) if args.snowluma_dir else (Path.home() / "Apps" / "QQ-Reply-Coach" / "snowluma")
    login_txt = (snow_dir / "webui-login.txt").read_text(encoding="utf-8")
    match = re.search(r"^Password: (.+)$", login_txt, re.M)
    if not match:
        raise SystemExit("Password not found in webui-login.txt")
    base_url = args.snowluma_url.rstrip("/")
    login = request(base_url, "/api/login", {"password": match.group(1)})
    if not login.get("success") or login.get("mustChangePassword"):
        raise SystemExit("SnowLuma login requires user action")

    token = login["token"]
    current = request(base_url, "/api/config/" + config["account"], token=token)["config"]
    backups = ROOT / "backups"
    backups.mkdir(exist_ok=True)
    backup = backups / ("snowluma-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ".json")
    backup.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")

    clients = current.setdefault("networks", {}).setdefault("wsClients", [])
    clients[:] = [c for c in clients if c.get("name") != "qq-chat-archive"]
    if not args.disconnect:
        clients.append({
            "name": "qq-chat-archive",
            "enabled": True,
            "accessToken": config["source_token"],
            "messageFormat": "array",
            "reportSelfMessage": True,
            "url": f"ws://127.0.0.1:{config['port']}/onebot/snowluma",
            "role": "Universal",
            "reconnectIntervalMs": 3000,
        })
    result = request(base_url, "/api/config/" + config["account"], current, token)
    print(json.dumps({k: result.get(k) for k in ("success", "saved", "applied", "online", "reloaded")}, ensure_ascii=False))
    if not result.get("saved") or not result.get("applied"):
        raise SystemExit("Configuration not fully applied; inspect SnowLuma")


if __name__ == "__main__":
    main()
