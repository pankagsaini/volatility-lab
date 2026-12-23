"""Reviewed equity derivatives circulars. Dated hours require separate evidence."""
from datetime import date

from volatility_lab.core.annual_calendar import validate_year


ISSUED = date(2026, 12, 22)
NOTICES = {
    "NSE": {
        "url": "https://nsearchives.nseindia.in/content/circulars/FAOP78112.pdf",
        "sha256": "e1253f0aafd0aa14ad1ab222eb2b50a7ca0f667f493b842043447cacfcfc8897",
    },
    "BSE": {
        "url": "https://www.bseindia.com/downloads/UploadDocs/Notices/20261222-8/20261222-8.pdf",
        "sha256": "fd86ced062c504e0ddae0fff9a822d612c415df327d29a1a8f6f3b20051e9678",
    },
}


def calendar_2027():
    """NSE/FAOP/78112 and BSE 20261222-8 agree on all ten regular closures."""
    record = {
        "closed": [
            "2027-01-26", "2027-03-10", "2027-03-22", "2027-03-26",
            "2027-04-14", "2027-04-15", "2027-04-19", "2027-05-17",
            "2027-06-16", "2027-10-29",
        ],
        "muhurat": "2027-10-29",
    }
    validate_year(2027, record)
    return record
