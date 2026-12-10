"""Read dated, final NSE and BSE index derivatives bhavcopies."""
import csv
from hashlib import sha256
from io import BytesIO, StringIO
from zipfile import ZipFile

import requests


SYMBOLS = {"NSE": {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY"}, "BSE": {"SENSEX"}}
URL = {"NSE": "https://archives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_{}_F_0000.csv.zip",
       "BSE": "https://www.bseindia.com/download/BhavCopy/Derivative/BhavCopy_BSE_FO_0_0_0_{}_F_0000.CSV"}


def exchange_file(exchange, day):
    url = URL[exchange].format(day.strftime("%Y%m%d"))
    response = requests.get(url, timeout=(8, 35), headers={"User-Agent": "Mozilla/5.0"})
    response.raise_for_status()
    data = response.content
    if exchange == "NSE":
        with ZipFile(BytesIO(data)) as archive:
            name, = archive.namelist()
            data = archive.read(name)
    rows = csv.DictReader(StringIO(data.decode("utf-8-sig")))
    if not {"TckrSymb", "ClsPric", "TtlTradgVol", "FininstrmActlXpryDt"} <= set(rows.fieldnames or []):
        raise ValueError("Unrecognized exchange closing report")
    return url, sha256(data).hexdigest(), [r for r in rows if r["TckrSymb"] in SYMBOLS[exchange]
        and r["TradDt"] == str(day) and r["BizDt"] == str(day) and r["FinInstrmTp"] in ("IDF", "IDO")]
