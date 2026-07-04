import re


LINE_RE = re.compile(
    r"\bMã\s+([A-Za-z0-9_-]+)\s+(.{0,400}?)(?=\bMã\s+[A-Za-z0-9_-]+\b|$)",
    re.IGNORECASE,
)
PERCENT_RE = re.compile(r"giảm\s+(\d+(?:[.,]\d+)?)\s*%", re.IGNORECASE)
MIN_RE = re.compile(r"(?:từ|đơn(?:\s+hàng)?(?:\s+hợp\s+lệ)?\s+từ)\s+([\d.,]+)\s*([kKmM]?)", re.IGNORECASE)


def _minimum_label(number: str, unit: str) -> str:
    value = number.replace(".", "").replace(",", "")
    suffix = unit.upper()
    return f"{value}{suffix}" if suffix else value


def parse_vouchers(text: str, source_url: str = "") -> list[dict]:
    results = []
    seen = set()
    # inner_text thường ngắt dòng giữa mã, % giảm và giá trị đơn. Chuẩn hóa
    # khoảng trắng để một voucher vẫn được đọc như một câu hoàn chỉnh.
    normalized_text = re.sub(r"\s+", " ", text).strip()
    for match in LINE_RE.finditer(normalized_text):
        code = match.group(1).strip()
        detail = re.split(r"[|•]", match.group(2), maxsplit=1)[0].strip()
        full_text = f"Mã {code} {detail}".strip()
        percent = PERCENT_RE.search(full_text)
        minimum = MIN_RE.search(full_text)
        if code in seen or not percent:
            continue
        seen.add(code)
        min_label = _minimum_label(minimum.group(1), minimum.group(2)) if minimum else "?"
        results.append({
            "code": code,
            "label": f"Giảm {percent.group(1)}% cho đơn từ {min_label}",
            "title": f"Giảm {percent.group(1)}% cho đơn từ {min_label}: {code}",
            "description": full_text,
            "source_url": source_url,
        })
    return results
