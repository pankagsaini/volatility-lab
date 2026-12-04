"""Executable historical scenario definitions, shared with archive replay."""

PRESETS = {
    "S1": {
        "name": 'Scenario 1 · VRP Harvest Iron Condor (Calm HV)',
        "entry": '09:20',
        "exit": '15:15',
        "dte": (2, 10),
        "expiry_rank": 'Nearest',
        "bias": 'Neutral',
        "stop": 3000.0,
        "target": 4500.0,
        "filters": [('IV-RV Spread', 2.0, 15.0), ('HV30', 8.0, 16.0)],
    },
    "S2": {
        "name": 'Scenario 2 · Gamma Expansion Long Straddle (Compressed IV)',
        "entry": '09:25',
        "exit": '15:15',
        "dte": (3, 7),
        "expiry_rank": 'Nearest',
        "bias": 'Neutral',
        "stop": 2200.0,
        "target": 5500.0,
        "filters": [('IV-RV Spread', -15.0, -1.5)],
    },
}

ARCHIVE_METRICS = {"IV-RV Spread": "vrp", "HV30": "hv30"}
UNITS = {"IV-RV Spread": "pp", "HV30": "%"}


def settings(code):
    preset = PRESETS[code]
    lo, hi = preset["dte"]
    ranges = [f"{metric} {low:g} to {high:g} {UNITS[metric]}" for metric, low, high in preset["filters"]]
    conditions = ", ".join([f"{preset['expiry_rank']} eligible expiry, {lo} to {hi} DTE", *ranges])
    return dict(preset, filters=list(preset["filters"]), signal_description=conditions,
                hypothesis=f"{preset['name']} at {preset['entry']} when {conditions}.")


def archive_definition(code):
    rule = PRESETS[code]
    return dict(name=rule["name"].split(" · ", 1)[1], entry=rule["entry"], dte=rule["dte"],
                filters=[(ARCHIVE_METRICS[field], low, high) for field, low, high in rule["filters"]])
