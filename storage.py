import json
import re
from pathlib import Path
from threading import Lock


DEFAULT_LINKS = [
    "https://shopee.vn/m/shopee-sieu-re",
    "https://shopee.vn/m/shopee-xu-ly",
    "https://shopee.vn/m/shopee-home",
    "https://shopee.vn/m/uu-dai-shopee-rewards",
    "https://shopee.vn/m/ma-giam-gia",
]


def display_name(url: str) -> str:
    slug = url.rstrip("/").rsplit("/", 1)[-1]
    words = re.sub(r"[-_]+", " ", slug).strip().split()
    return " ".join(word.capitalize() for word in words) or url


def parse_link_line(line: str) -> dict | None:
    match = re.search(r"https://\S+", line.strip(), re.IGNORECASE)
    if not match:
        return None
    url = match.group(0).strip()
    manual_name = line[:match.start()].strip().rstrip(":").strip()
    return {"name": manual_name or display_name(url), "url": url}


class JsonStorage:
    def __init__(self, path: Path):
        self.path = path
        self.lock = Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._write({
                "links": [{"name": display_name(url), "url": url} for url in DEFAULT_LINKS],
                "affiliate_links": [],
            })
        else:
            # Voucher/ưu đãi quét được chỉ được phép tồn tại trong RAM của app.
            data = self._read()
            if "vouchers" in data:
                data.pop("vouchers", None)
                self._write(data)

    def _read(self):
        with self.path.open("r", encoding="utf-8") as file:
            return json.load(file)

    def _write(self, data):
        temp = self.path.with_suffix(".tmp")
        with temp.open("w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
        temp.replace(self.path)

    def get(self):
        with self.lock:
            return self._read()

    def save_links(self, lines):
        links = []
        seen = set()
        for line in lines:
            item = parse_link_line(line)
            if item and item["url"] not in seen:
                links.append(item)
                seen.add(item["url"])
        with self.lock:
            data = self._read()
            data["links"] = links
            self._write(data)
        return links

    def save_affiliate_links(self, links):
        with self.lock:
            data = self._read()
            by_source = {item["source_url"]: item for item in data["affiliate_links"]}
            for item in links:
                by_source[item["source_url"]] = item
            data["affiliate_links"] = list(by_source.values())
            self._write(data)
            return data["affiliate_links"]

    def delete_affiliate_link(self, source_url: str):
        with self.lock:
            data = self._read()
            data["affiliate_links"] = [
                item for item in data["affiliate_links"]
                if item.get("source_url") != source_url
            ]
            self._write(data)
            return data["affiliate_links"]

    def clear_affiliate_links(self):
        with self.lock:
            data = self._read()
            data["affiliate_links"] = []
            self._write(data)
            return []
