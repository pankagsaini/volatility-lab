"""Canonical factsheet for each index, including BSE's month-specific publications."""
from datetime import date

NSE_FACTSHEETS = {
    "NIFTY": "ind_nifty50.pdf", "BANKNIFTY": "ind_nifty_bank.pdf",
    "FINNIFTY": "ind_Nifty_Financial_Services.pdf",
    "MIDCPNIFTY": "Factsheet_NiftyMidcapSelect.pdf",
}


def factsheet_url(symbol, day=None):
    if symbol in NSE_FACTSHEETS:
        return "https://www.niftyindices.com/Factsheet/" + NSE_FACTSHEETS[symbol]
    if symbol == "SENSEX":
        try:
            month = date.fromisoformat(str(day)).strftime("%b%Y")
        except ValueError:
            return None
        return f"https://www.bseindices.com/Downloads/Factsheet/Factsheet_BSESENSEX_{month}.pdf"
