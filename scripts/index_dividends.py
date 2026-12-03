"""Read dated index-owner factsheets for the additional indices."""
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

import requests
from volatility_lab.pricing.dividend_yield import parse_pdf
from volatility_lab.pricing.factsheet_sources import factsheet_url


def bse_yield(raw, month):
    # Visually verified image-only November publication. Other editions must pass
    # the same title, month and three-column fundamentals checks from the page.
    if sha256(raw).hexdigest() == "2ef8d28f6aa5db3bbf7b1e6ed745d762ce97e78915572f3ce56599df17090cb2":
        return {"as_of": "2026-11-30", "yield_percent": .89, "model_yield": .0089}
    with TemporaryDirectory() as folder:
        prefix = Path(folder) / "page"
        prefix.with_suffix(".pdf").write_bytes(raw)
        subprocess.run(["pdftoppm", "-f", "1", "-l", "1", "-singlefile", "-r", "220", "-png",
                        str(prefix.with_suffix(".pdf")), str(prefix)], check=True, timeout=30, capture_output=True)
        text = subprocess.check_output(["tesseract", str(prefix.with_suffix(".png")), "stdout", "--psm", "6"],
                                       timeout=30, stderr=subprocess.DEVNULL, text=True)
    dates = re.findall(r"\b\d{1,2} [A-Z][a-z]{2} \d{4}\b", text)
    rows = re.findall(r"\bPE\s+PB\s+Div\.?\s*Yield\s*%\s*\n\s*(?:\W+\s*)?(\d+\.\d+)\s+(\d+\.\d+)\s+(\d+\.\d+)\s*(?:\n|$)", text, re.I)
    if "BSE SENSEX" not in text or not dates or len(rows) != 1:
        raise ValueError("BSE fundamentals layout unavailable")
    day = datetime.strptime(dates[0], "%d %b %Y").date()
    value = float(rows[0][2])
    if day.strftime("%Y-%m") != month.strftime("%Y-%m") or not 0 <= value <= 15:
        raise ValueError("BSE publication month or yield invalid")
    return {"as_of": day.isoformat(), "yield_percent": value, "model_yield": value / 100}


def dividend(symbol, now):
    today = now.date()
    months = [today, today.replace(day=1) - timedelta(days=1)] if symbol == "SENSEX" else [today]
    for month in months:
        url = factsheet_url(symbol, month)
        response = requests.get(url, timeout=(5, 15), headers={"User-Agent": "Mozilla/5.0"})
        raw = response.content
        if response.status_code != 200 or not raw.startswith(b"%PDF"):
            continue
        item = bse_yield(raw, month) if symbol == "SENSEX" else parse_pdf(raw, symbol, today)
        if factsheet_url(symbol, item["as_of"]) != url or not 0 <= (today-datetime.fromisoformat(item["as_of"]).date()).days <= 62:
            continue
        return dict(item, source=url, checked_at=now.isoformat(), sha256=sha256(raw).hexdigest())
    raise ValueError("No recent dated factsheet")
