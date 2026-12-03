"""Archive one year of rolling ATM option minutes on the primary historical Drive."""
from datetime import date, timedelta
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import dhan_options_downloader as dhan


START, END = date(2025, 12, 4), date(2026, 12, 4)  # half-open
FAMILIES = {
    "SENSEX_WEEK": (51, "BSE_FNO", "WEEK"),
    "SENSEX_MONTH": (51, "BSE_FNO", "MONTH"),
    "FINNIFTY_MONTH": (27, "NSE_FNO", "MONTH"),
    "MIDCPNIFTY_MONTH": (442, "NSE_FNO", "MONTH"),
}
HISTORY_NAME = f"secondary-atm-iv_{START}_{END - timedelta(days=1)}"


def selectors(family, start, end):
    sid, exchange, cycle = FAMILIES[family]
    yield "spot", "charts/intraday", dict(
        securityId=str(sid), exchangeSegment="IDX_I", instrument="INDEX", interval="1", oi=False,
        fromDate=f"{start} 00:00:00", toDate=f"{end - timedelta(days=1)} 23:59:59")
    for ordinal in (1, 2):
        for side in ("CALL", "PUT"):
            yield f"{cycle}_{ordinal}_ATM_{side}", "charts/rollingoption", dict(
                securityId=sid, exchangeSegment=exchange, instrument="OPTIDX", interval="1",
                expiryFlag=cycle, expiryCode=ordinal, strike="ATM", drvOptionType=side,
                requiredData=dhan.OPTION_FIELDS, fromDate=str(start), toDate=str(end))


def archive(root, session, drive):
    folder = root / HISTORY_NAME
    folder.mkdir()
    incomplete = []
    # Prioritize recent sessions and visit every index before moving to the next window.
    for start, end in reversed(list(dhan.windows(START, END))):
        for family in FAMILIES:
            label = f"{family}_{start}_{end}"
            path = folder / (label + ".zip")
            if drive.has_remote_zip(path.name):
                continue
            print(f"Requesting {label}", flush=True)
            try:
                stats = dhan.collect_bundle(folder, family, start, end, False, session,
                                            selectors=selectors(family, start, end))
            except dhan.IncompleteOptionWindow as exc:
                # Preserve successful legs and smaller-span responses, including their selectors.
                partial = folder / (label + ".in-progress")
                diagnostic = folder / (label + ".partial.zip")
                with zipfile.ZipFile(diagnostic, "w", zipfile.ZIP_DEFLATED) as packed:
                    for item in sorted(partial.rglob("*")):
                        if item.is_file():
                            packed.write(item, item.relative_to(partial))
                drive._upload_file(drive.history_id, diagnostic, "application/zip")
                incomplete.append(label)
                print(f"Incomplete {label}: {sorted(exc.gaps)}", flush=True)
                continue
            drive._upload_file(drive.history_id, path, "application/zip")
            print(label, {key: row["positive_iv"] for key, row in stats.items() if key != "spot"}, flush=True)
    if incomplete:
        raise RuntimeError(f"{len(incomplete)} incomplete archive windows. Verified partial receipts are in Drive.")


def main():
    with TemporaryDirectory() as tmp, dhan.open_dhan_session_from_env() as session:
        root = Path(tmp)
        dhan.request_pacer = dhan.DownloadPacer(root / "options-request-budget.json")
        profile = dhan.call_api_with_retries(session, "profile")
        if str(profile.get("dataPlan", "")).strip().lower() != "active":
            raise RuntimeError("Dhan did not confirm an active historical data plan")
        session.headers["client-id"] = str(profile.get("dhanClientId") or profile["clientId"])
        drive = dhan.DriveMirror(os.environ["DHAN_STAGING_FOLDER_ID"], root, dhan.drive_credentials(),
                                 history_name=HISTORY_NAME)
        archive(root, session, drive)


if __name__ == "__main__":
    main()
