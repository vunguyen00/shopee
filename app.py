import atexit
import hashlib
import os
import threading
import webbrowser
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request

from shopee_automation import AuthenticationRequired, ShopeeAutomation
from storage import JsonStorage, parse_link_line


ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")


def configured_path(name: str, default: Path | str) -> Path:
    value = os.getenv(name)
    path = Path(os.path.expandvars(value)) if value else Path(default)
    return path if path.is_absolute() else ROOT / path

app = Flask(__name__)
app.secret_key = os.getenv("APP_SECRET", "local-only")
store = JsonStorage(ROOT / "data" / "store.json")
session_vouchers = []
automation = ShopeeAutomation(
    configured_path("EDGE_USER_DATA_DIR", r"%LOCALAPPDATA%\Microsoft\Edge\User Data"),
    os.getenv("EDGE_PROFILE", "Default"),
    os.getenv("EDGE_SHORTCUT", r"C:\Users\Public\Desktop\Microsoft Edge.lnk"),
    configured_path("EDGE_FALLBACK_USER_DATA_DIR", ROOT / "edge-profile"),
)
atexit.register(automation.close)


@app.get("/")
def index():
    data = store.get()
    data["vouchers"] = session_vouchers
    return render_template("index.html", data=data)


@app.post("/api/links")
def save_links():
    lines = request.json.get("links", "").splitlines()
    invalid = [line.strip() for line in lines if line.strip() and not parse_link_line(line)]
    if invalid:
        return jsonify({"ok": False, "message": "Mỗi dòng phải chứa một link bắt đầu bằng https://"}), 400
    return jsonify({"ok": True, "links": store.save_links(lines)})


@app.post("/api/scan")
def scan():
    global session_vouchers
    try:
        links = [item["url"] for item in store.get()["links"]]
        offers = automation.scan_voucher_offers(links)
        target_urls = list(dict.fromkeys(item["source_url"] for item in offers))
        converted = automation.convert_affiliate_links(target_urls) if target_urls else []
        converted_by_source = {item["source_url"]: item["affiliate_url"] for item in converted}
        session_vouchers = []
        for offer in offers:
            affiliate_url = converted_by_source.get(offer["source_url"], "")
            identity = f'{offer["label"]}|{offer["source_url"]}'
            session_vouchers.append({
                "id": hashlib.sha1(identity.encode("utf-8")).hexdigest(),
                "label": offer["label"],
                "title": f'{offer["label"]}: {affiliate_url or "[chưa lấy được custom link]"}',
                "description": offer["description"],
                "source_url": offer["source_url"],
                "affiliate_url": affiliate_url,
            })
        return jsonify({"ok": True, "vouchers": session_vouchers})
    except AuthenticationRequired as error:
        return jsonify({"ok": False, "message": str(error), "requires_auth": True}), 409
    except Exception as error:
        app.logger.exception("Scan failed; resetting browser context.")
        automation.reset_browser()
        return jsonify({"ok": False, "message": str(error)}), 500


@app.post("/api/affiliate")
def affiliate():
    try:
        link_items = store.get()["links"]
        results = automation.convert_affiliate_links([item["url"] for item in link_items])
        names = {item["url"]: item["name"] for item in link_items}
        for item in results:
            item["name"] = names.get(item["source_url"], "")
        return jsonify({"ok": True, "affiliate_links": store.save_affiliate_links(results)})
    except AuthenticationRequired as error:
        return jsonify({"ok": False, "message": str(error), "requires_auth": True}), 409
    except Exception as error:
        app.logger.exception("Affiliate conversion failed; resetting browser context.")
        automation.reset_browser()
        return jsonify({"ok": False, "message": str(error)}), 500


@app.post("/api/vouchers/delete")
def delete_voucher():
    global session_vouchers
    payload = request.json or {}
    session_vouchers = [item for item in session_vouchers if item.get("id") != payload.get("id")]
    return jsonify({"ok": True, "vouchers": session_vouchers, "message": "Đã xóa ưu đãi."})


@app.post("/api/vouchers/clear")
def clear_vouchers():
    global session_vouchers
    session_vouchers = []
    return jsonify({"ok": True, "vouchers": [], "message": "Đã xóa tất cả ưu đãi trong phiên."})


@app.post("/api/affiliate/delete")
def delete_affiliate_link():
    payload = request.json or {}
    links = store.delete_affiliate_link(payload.get("source_url", ""))
    return jsonify({"ok": True, "affiliate_links": links, "message": "Đã xóa link Affiliate."})


@app.post("/api/affiliate/clear")
def clear_affiliate_links():
    return jsonify({
        "ok": True,
        "affiliate_links": store.clear_affiliate_links(),
        "message": "Đã xóa tất cả link Affiliate.",
    })


if __name__ == "__main__":
    threading.Timer(1.2, lambda: webbrowser.open("http://127.0.0.1:5000")).start()
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=False)
